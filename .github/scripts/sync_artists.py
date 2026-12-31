#!/usr/bin/env python3
"""Classe automatiquement les nouveaux artistes Lidarr dans artists.json.

Le script interroge Lidarr, collecte des albums candidats via l'API iTunes
Search puis demande à l'API OpenCode Console de proposer une fiche (ou une
exclusion). La réponse du modèle est validée localement avant toute écriture ;
le téléchargement et la vérification des pochettes sont faits ensuite par
build_deck.py.
"""

from __future__ import annotations

import argparse
import copy
import json
import os
import re
import sys
import time
import unicodedata
import urllib.error
import uuid
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
DECK_SOURCE_DIRNAME = "Artistes Japonais Kanji"
MANIFEST_RELPATH = Path("data") / "artists.json"
DEFAULT_LIDARR_URL = "http://100.89.21.95:8686"
OPENCODE_BASE_URL = "https://opencode.ai"
ITUNES_SEARCH_URL = "https://itunes.apple.com/search"
USER_AGENT = "AnkiDeckSync/1.0 (personal music deck)"

KANJI_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
KANA_RE = re.compile(r"[\u3040-\u30ff]")
FURIGANA_MARKUP_RE = re.compile(r"^[^\[\]]*(?:\[[^\[\]]+\][^\[\]]*)*$")
ARTIST_ID_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
ALLOWED_EXCLUSION_REASONS = ("Artiste non japonais", "Nom officiel en romaji")
SUPPORTED_PROTOCOLS = ("chat-completions", "responses", "messages")
MAX_ALBUM_CANDIDATES = 40


class SyncError(RuntimeError):
    """Erreur attendue, présentable sans traceback."""


class HttpStatusError(SyncError):
    def __init__(self, status: int, body: str, url: str):
        super().__init__(f"HTTP {status} sur {url} : {body[:300]}")
        self.status = status
        self.body = body
        self.url = url


class ModelOutputError(SyncError):
    """Réponse du modèle invalide ; peut être retentée."""


def configure_console() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except (OSError, ValueError):
                pass


def read_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.exists():
        return values
    try:
        lines = path.read_text(encoding="utf-8-sig").splitlines()
    except OSError:
        return values
    for line_no, raw_line in enumerate(lines, 1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        if "=" not in line:
            raise SyncError(f"{path.name}, ligne {line_no} : format attendu NOM=valeur.")
        name, value = line.split("=", 1)
        name = name.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[name] = value
    return values


def http_json(
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    payload: Any | None = None,
    timeout: int = 60,
    attempts: int = 3,
) -> Any:
    merged_headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    if headers:
        merged_headers.update(headers)
    data = None
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        merged_headers.setdefault("Content-Type", "application/json")

    last_error: Exception | None = None
    for attempt in range(attempts):
        request = urllib.request.Request(url, data=data, headers=merged_headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                raw = response.read()
            if not raw:
                return None
            try:
                return json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise SyncError(f"Réponse JSON invalide de {url} : {exc}") from exc
        except urllib.error.HTTPError as exc:
            try:
                body = exc.read().decode("utf-8", errors="replace")
            except Exception:  # noqa: BLE001
                body = ""
            if exc.code in (429, 500, 502, 503, 504) and attempt + 1 < attempts:
                delay = 2 * (attempt + 1)
                retry_after = exc.headers.get("Retry-After")
                if retry_after:
                    try:
                        delay = min(max(int(retry_after), 1), 30)
                    except ValueError:
                        pass
                time.sleep(delay)
                continue
            raise HttpStatusError(exc.code, body, url) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last_error = exc
            if attempt + 1 < attempts:
                time.sleep(2 * (attempt + 1))
                continue
            break
    raise SyncError(f"Requête impossible vers {url} : {last_error}")


def load_lidarr_config(source_dir: Path) -> tuple[str, str]:
    env_file = read_env_file(source_dir / ".env")
    base_url = (
        os.environ.get("LIDARR_URL")
        or os.environ.get("LIDAAR_URL")
        or env_file.get("LIDARR_URL")
        or env_file.get("LIDAAR_URL")
        or DEFAULT_LIDARR_URL
    )
    api_key = (
        os.environ.get("LIDARR_API_KEY")
        or os.environ.get("LIDAAR_API_KEY")
        or env_file.get("LIDARR_API_KEY")
        or env_file.get("LIDAAR_API_KEY")
    )
    if not api_key:
        raise SyncError(
            "Clé API Lidarr absente : renseignez LIDARR_API_KEY (ou LIDAAR_API_KEY) "
            "dans l'environnement ou dans .env."
        )
    base_url = base_url.strip().rstrip("/")
    if not re.match(r"^https?://", base_url):
        raise SyncError("LIDARR_URL doit commencer par http:// ou https://.")
    api_root = base_url if base_url.endswith("/api/v1") else base_url + "/api/v1"
    return api_root, api_key.strip()


def fetch_lidarr_artists(api_root: str, api_key: str) -> list[dict[str, Any]]:
    try:
        data = http_json(
            "GET",
            api_root + "/artist",
            headers={"X-Api-Key": api_key, "Accept": "application/json"},
            attempts=2,
            timeout=30,
        )
    except HttpStatusError as exc:
        if exc.status == 401:
            raise SyncError("Lidarr a refusé la clé API (HTTP 401).") from exc
        raise SyncError(f"Lidarr a répondu HTTP {exc.status} sur /api/v1/artist.") from exc
    if not isinstance(data, list):
        raise SyncError("Réponse Lidarr inattendue sur /api/v1/artist.")
    artists: list[dict[str, Any]] = []
    for item in data:
        if (
            not isinstance(item, dict)
            or not isinstance(item.get("id"), int)
            or isinstance(item.get("id"), bool)
            or not isinstance(item.get("artistName"), str)
        ):
            raise SyncError("Un artiste Lidarr ne contient pas les champs id/artistName attendus.")
        artists.append(item)
    return artists


def load_manifest(path: Path) -> dict[str, Any]:
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise SyncError(f"Manifeste introuvable : {path}") from exc
    except (OSError, json.JSONDecodeError) as exc:
        raise SyncError(f"Manifeste illisible ({path}) : {exc}") from exc
    if not isinstance(manifest, dict) or manifest.get("schemaVersion") != 1:
        raise SyncError("Manifeste invalide (schemaVersion 1 attendu).")
    if not isinstance(manifest.get("artists"), list) or not isinstance(
        manifest.get("excludedLidarrArtists"), list
    ):
        raise SyncError("Manifeste invalide (listes artists/excludedLidarrArtists manquantes).")
    return manifest


def find_unknown_artists(
    manifest: dict[str, Any], lidarr_artists: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    covered: set[int] = set()
    for artist in manifest["artists"]:
        covered.update(int(value) for value in artist.get("lidarrIds", []))
    for entry in manifest["excludedLidarrArtists"]:
        covered.add(int(entry["lidarrId"]))
    unknown = [item for item in lidarr_artists if item["id"] not in covered]
    return sorted(unknown, key=lambda item: (item["artistName"].casefold(), item["id"]))


def artwork_url_1200(url: Any) -> str | None:
    if not isinstance(url, str) or not url:
        return None
    result = re.sub(r"/\d+x\d+bb\.(?:jpe?g|png|webp)$", "/1200x1200bb.jpg", url, flags=re.IGNORECASE)
    if not result.startswith("https://"):
        return None
    return result


def fetch_album_candidates(artist: dict[str, Any]) -> list[dict[str, Any]]:
    params = urllib.parse.urlencode(
        {
            "term": artist["artistName"],
            "entity": "album",
            "limit": 50,
            "country": "jp",
        }
    )
    try:
        data = http_json(
            "GET",
            ITUNES_SEARCH_URL + "?" + params,
            headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
            attempts=3,
            timeout=30,
        )
    except HttpStatusError as exc:
        raise SyncError(f"iTunes Search a répondu HTTP {exc.status} pour « {artist['artistName']} ».") from exc
    if not isinstance(data, dict) or not isinstance(data.get("results"), list):
        raise SyncError(f"Réponse iTunes invalide pour « {artist['artistName']} ».")

    candidates: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in data["results"]:
        if not isinstance(item, dict):
            continue
        if item.get("wrapperType") not in (None, "collection"):
            continue
        if item.get("collectionType") not in (None, "Album"):
            continue
        collection_id = item.get("collectionId")
        if not isinstance(collection_id, int) or isinstance(collection_id, bool):
            continue
        key = str(collection_id)
        if key in seen:
            continue
        title = item.get("collectionName")
        artist_name = item.get("artistName")
        artwork = artwork_url_1200(item.get("artworkUrl100"))
        if not isinstance(title, str) or not title.strip():
            continue
        if not isinstance(artist_name, str) or not artist_name.strip():
            continue
        if artwork is None:
            continue
        track_count = item.get("trackCount")
        if isinstance(track_count, int) and track_count <= 1:
            continue
        release_date = item.get("releaseDate")
        year = None
        if isinstance(release_date, str) and len(release_date) >= 4 and release_date[:4].isdigit():
            year = int(release_date[:4])
        candidates.append(
            {
                "collectionId": key,
                "title": unicodedata.normalize("NFC", title.strip()),
                "artist": unicodedata.normalize("NFC", artist_name.strip()),
                "year": year,
                "tracks": track_count if isinstance(track_count, int) else None,
                "artworkUrl": artwork,
            }
        )
        seen.add(key)
        if len(candidates) >= MAX_ALBUM_CANDIDATES:
            break
    return candidates


def load_opencode_config() -> tuple[str, str, str | None]:
    api_key = (os.environ.get("OPENCODE_API_KEY") or "").strip()
    model = (os.environ.get("OPENCODE_MODEL") or "").strip()
    provider = (os.environ.get("OPENCODE_PROVIDER") or "").strip() or None
    if not api_key:
        raise SyncError(
            "Secret OPENCODE_API_KEY manquant : impossible de classer un nouvel artiste."
        )
    if not model:
        raise SyncError(
            "Variable OPENCODE_MODEL manquante : indiquez un modèle Chat Completions, "
            "Responses ou Messages accessible dans votre workspace OpenCode Console."
        )
    return api_key, model, provider


def opencode_headers(api_key: str, session_id: str | None = None) -> dict[str, str]:
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    if session_id:
        headers["x-opencode-session"] = session_id
    return headers


def summarize_error_body(body: str) -> str:
    text = body.strip()
    if not text:
        return ""
    detail = ""
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        detail = text
    else:
        if isinstance(data, dict):
            error = data.get("error")
            if isinstance(error, dict):
                detail = str(error.get("message") or error.get("detail") or error.get("type") or "")
            elif isinstance(error, str):
                detail = error
            if not detail:
                for key in ("message", "detail", "title"):
                    value = data.get(key)
                    if isinstance(value, str) and value.strip():
                        detail = value
                        break
        elif isinstance(data, str):
            detail = data
        if not detail:
            detail = text
    return " ".join(detail.split())[:600]


def opencode_failure(action: str, exc: HttpStatusError) -> SyncError:
    if exc.status == 401:
        hint = "clé OPENCODE_API_KEY invalide, expirée ou révoquée"
    elif exc.status == 402:
        hint = "solde ou budget OpenCode Console insuffisant"
    elif exc.status == 403:
        hint = "la clé n'a pas la permission Models › Request (ou l'accès au modèle)"
    elif exc.status == 400:
        hint = "requête refusée par l'API OpenCode"
    elif exc.status == 429:
        hint = "limite de débit OpenCode atteinte"
    else:
        hint = "erreur de l'API OpenCode"
    detail = summarize_error_body(exc.body)
    suffix = f" Détail : {detail}" if detail else ""
    return SyncError(f"API OpenCode ({action}) : HTTP {exc.status} — {hint}.{suffix}")


def resolve_model(
    api_key: str, model_id: str, provider_hint: str | None
) -> dict[str, str]:
    try:
        data = http_json(
            "GET",
            OPENCODE_BASE_URL + "/console/api/v1/models",
            headers=opencode_headers(api_key),
            attempts=2,
            timeout=60,
        )
    except HttpStatusError as exc:
        raise opencode_failure("liste des modèles", exc) from exc
    if not isinstance(data, dict):
        raise SyncError("Réponse inattendue de la liste des modèles OpenCode.")

    if provider_hint:
        provider = data.get(provider_hint)
        if not isinstance(provider, dict):
            raise SyncError(
                f"Provider OpenCode « {provider_hint} » introuvable. "
                f"Disponibles : {', '.join(sorted(data))}."
            )
        providers = [(provider_hint, provider)]
    else:
        order = {"opencode-go": 0, "opencode": 1}
        providers = sorted(
            data.items(),
            key=lambda item: (order.get(item[0], 2), item[0]),
        )

    available: list[str] = []
    for provider_id, provider in providers:
        if not isinstance(provider, dict):
            continue
        models = provider.get("models")
        if not isinstance(models, dict):
            continue
        for candidate_id, model in models.items():
            if not isinstance(model, dict):
                continue
            api = model.get("api")
            if not isinstance(api, dict):
                continue
            for protocol in SUPPORTED_PROTOCOLS:
                if isinstance(api.get(protocol), dict) and api[protocol].get("base_url"):
                    available.append(f"{provider_id}/{candidate_id}")
                    break
            if candidate_id != model_id:
                continue
            for protocol in SUPPORTED_PROTOCOLS:
                entry = api.get(protocol)
                if isinstance(entry, dict) and isinstance(entry.get("base_url"), str):
                    base_url = entry["base_url"].rstrip("/")
                    suffix = {
                        "chat-completions": "/chat/completions",
                        "responses": "/responses",
                        "messages": "/messages",
                    }[protocol]
                    return {
                        "provider": provider_id,
                        "model": candidate_id,
                        "protocol": protocol,
                        "url": base_url + suffix,
                    }

    sample = ", ".join(sorted(set(available))[:30])
    suffix = f" Modèles compatibles disponibles : {sample}." if sample else ""
    raise SyncError(
        f"Modèle OpenCode « {model_id} » introuvable ou sans protocole compatible "
        f"(chat-completions, responses ou messages).{suffix}"
    )


def extract_model_text(protocol: str, data: Any) -> str:
    if not isinstance(data, dict):
        raise ModelOutputError("Réponse du modèle inattendue.")
    if protocol == "chat-completions":
        choices = data.get("choices")
        if not isinstance(choices, list) or not choices:
            raise ModelOutputError("Réponse Chat Completions sans choix.")
        message = choices[0].get("message") if isinstance(choices[0], dict) else None
        content = message.get("content") if isinstance(message, dict) else None
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            parts = [
                part.get("text", "")
                for part in content
                if isinstance(part, dict) and isinstance(part.get("text"), str)
            ]
            if parts:
                return "".join(parts)
        raise ModelOutputError("Réponse Chat Completions sans contenu texte.")

    if protocol == "responses":
        output_text = data.get("output_text")
        if isinstance(output_text, str) and output_text.strip():
            return output_text
        output = data.get("output")
        texts: list[str] = []
        if isinstance(output, list):
            for item in output:
                if not isinstance(item, dict):
                    continue
                content = item.get("content")
                if isinstance(content, list):
                    for part in content:
                        if isinstance(part, dict) and part.get("type") in ("output_text", "text"):
                            text = part.get("text")
                            if isinstance(text, str):
                                texts.append(text)
        if texts:
            return "".join(texts)
        raise ModelOutputError("Réponse Responses sans texte de sortie.")

    if protocol == "messages":
        content = data.get("content")
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            texts = [
                part.get("text", "")
                for part in content
                if isinstance(part, dict)
                and part.get("type") == "text"
                and isinstance(part.get("text"), str)
            ]
            if texts:
                return "".join(texts)
        raise ModelOutputError("Réponse Messages sans contenu texte.")

    raise ModelOutputError(f"Protocole non pris en charge : {protocol}.")


def call_model(
    resolved: dict[str, str],
    api_key: str,
    system_prompt: str,
    user_prompt: str,
    session_id: str,
) -> str:
    protocol = resolved["protocol"]
    if protocol == "chat-completions":
        payload: dict[str, Any] = {
            "model": resolved["model"],
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
    elif protocol == "responses":
        payload = {
            "model": resolved["model"],
            "instructions": system_prompt,
            "input": user_prompt,
        }
    else:
        payload = {
            "model": resolved["model"],
            "max_tokens": 4096,
            "system": system_prompt,
            "messages": [{"role": "user", "content": user_prompt}],
        }
    try:
        data = http_json(
            "POST",
            resolved["url"],
            headers=opencode_headers(api_key, session_id),
            payload=payload,
            timeout=180,
            attempts=2,
        )
    except HttpStatusError as exc:
        raise opencode_failure(f"appel du modèle {resolved['model']}", exc) from exc
    return extract_model_text(protocol, data)


def fetch_web_context(api_key: str, artist_name: str) -> list[dict[str, str]]:
    query = " ".join(f"{artist_name} アーティスト 歌手 読み方 プロフィール".split())[:500]
    try:
        data = http_json(
            "POST",
            OPENCODE_BASE_URL + "/console/api/websearch",
            headers=opencode_headers(api_key),
            payload={"query": query},
            timeout=60,
            attempts=1,
        )
    except HttpStatusError as exc:
        print(
            f"  recherche web indisponible (HTTP {exc.status}) ; poursuite sans extraits.",
            file=sys.stderr,
        )
        return []
    except SyncError as exc:
        print(f"  recherche web indisponible ({exc}) ; poursuite sans extraits.", file=sys.stderr)
        return []
    results = data.get("results") if isinstance(data, dict) else None
    if not isinstance(results, list):
        return []
    compact: list[dict[str, str]] = []
    for item in results[:5]:
        if not isinstance(item, dict):
            continue
        url = item.get("url")
        content = item.get("content")
        if not isinstance(url, str) or not isinstance(content, str):
            continue
        compact.append(
            {
                "title": str(item.get("title") or ""),
                "url": url,
                "content": " ".join(content.split())[:800],
            }
        )
    return compact


SYSTEM_PROMPT = """\
Tu es un curateur musical spécialisé dans la scène japonaise pour le deck Anki \
« Artistes japonais — Kanji ». Tu réponds exclusivement par un objet JSON valide, \
sans texte autour ni balises Markdown. Tu n'inventes jamais d'URL de pochette ni \
d'identifiant d'album : tu utilises uniquement les albums candidats fournis.\
"""


def build_user_prompt(
    artist: dict[str, Any],
    candidates: list[dict[str, Any]],
    web_results: list[dict[str, str]],
) -> str:
    links = artist.get("links")
    if not isinstance(links, list):
        links = []
    artist_info = {
        "lidarrId": artist["id"],
        "artistName": artist["artistName"],
        "foreignArtistId": artist.get("foreignArtistId"),
        "overview": str(artist.get("overview") or "")[:1500],
        "genres": artist.get("genres"),
        "links": [
            link.get("url")
            for link in links
            if isinstance(link, dict) and isinstance(link.get("url"), str)
        ][:8],
    }
    candidate_payload = [
        {
            "collectionId": item["collectionId"],
            "title": item["title"],
            "artist": item["artist"],
            "year": item["year"],
            "tracks": item["tracks"],
        }
        for item in candidates
    ]
    if web_results:
        web_lines = ["Extraits de recherche web (non exhaustifs, à recouper) :"]
        for result in web_results:
            title = result["title"] or "Sans titre"
            web_lines.append(f"- {title} ({result['url']}) : {result['content']}")
        web_context = "\n".join(web_lines)
    else:
        web_context = "Aucun extrait de recherche web disponible."

    return f"""\
Artiste Lidarr à classer :
{json.dumps(artist_info, ensure_ascii=False, indent=2)}

Albums candidats Apple Music (à utiliser pour choisir les albums et les pochettes) :
{json.dumps(candidate_payload, ensure_ascii=False, indent=2)}

{web_context}

Décide si cet artiste doit avoir une carte dans le deck « Artistes japonais — Kanji » \
(deck de noms d'artistes japonais en kanji ou kana avec furigana) ou être exclu.

Réponse 1 — artiste à inclure :
{{
  "decision": "include",
  "confidence": "high",
  "id": "takeuchi-mariya",
  "name": "竹内まりや",
  "furigana": "竹内[たけうち]まりや",
  "note": "note courte facultative en français",
  "albums": [
    {{"collectionId": "1535982685", "title": "BEGINNING", "year": 1978}}
  ]
}}

Réponse 2 — artiste à exclure :
{{
  "decision": "exclude",
  "confidence": "high",
  "reason": "Artiste non japonais"
}}

Règles obligatoires :
- Pour un artiste inclus :
  - `id` : minuscules ASCII, chiffres et tirets uniquement (ex. `takeuchi-mariya`).
  - `name` : nom japonais officiel tel qu'il apparaît sur la carte (kanji et/ou kana).
  - `furigana` : même texte que `name`, avec la lecture en hiragana entre crochets \
immédiatement après chaque suite de kanji, par exemple `杏里[あんり]`, \
`藤井[ふじい]風[かぜ]`, `細野[ほその]晴臣[はるおみ]＆イエロー・マジック・バンド`. \
Les kana et tout autre texte restent hors crochets ; un nom sans kanji (ex. \
`カシオペア`) s'écrit sans crochets. Tous les kanji du nom doivent avoir leur lecture \
et aucune lecture ne doit porter sur autre chose qu'une suite de kanji.
  - `note` : facultative, courte, en français, sans répéter le nom ni le furigana.
  - `albums` : 1 à 4 albums, les plus notables de l'artiste (de préférence des albums \
studio), chacun avec un `collectionId` présent dans les albums candidats, un titre \
canonique sans mention d'édition/remaster et l'année de sortie originale. \
Ne jamais réutiliser deux fois le même `collectionId`.
- Pour une exclusion :
  - `reason` doit être exactement `"Artiste non japonais"` ou \
`"Nom officiel en romaji"`.
- `confidence` doit valoir `"high"` uniquement si tu es certain de la décision, du nom \
et de la lecture ; sinon `"low"`.
- Inclure uniquement les artistes japonais dont le nom officiel est en kanji ou kana. \
Exclure les artistes non japonais et les artistes japonais au nom officiel en romaji.
- Ne renvoyer qu'un seul objet JSON, sans commentaire ni Markdown.
"""


def parse_model_json(text: str) -> Any:
    stripped = text.strip()
    if stripped.startswith("```"):
        stripped = re.sub(r"^```(?:json)?\s*", "", stripped)
        stripped = re.sub(r"\s*```$", "", stripped)
    start = stripped.find("{")
    end = stripped.rfind("}")
    if start < 0 or end < start:
        raise ModelOutputError("aucun objet JSON trouvé dans la réponse.")
    try:
        return json.loads(stripped[start : end + 1])
    except json.JSONDecodeError as exc:
        raise ModelOutputError(f"JSON invalide : {exc}") from exc


def validate_furigana(name: str, markup: str) -> None:
    if not name.strip():
        raise ModelOutputError("nom vide.")
    if not isinstance(markup, str) or not markup.strip():
        raise ModelOutputError("furigana vide.")
    if not FURIGANA_MARKUP_RE.match(markup):
        raise ModelOutputError("syntaxe furigana invalide (crochets mal formés).")
    parts = re.split(r"\[([^\[\]]+)\]", markup)
    plain_parts = parts[0::2]
    readings = parts[1::2]
    if "".join(plain_parts) != name:
        raise ModelOutputError(
            f"le furigana sans les lectures ({''.join(plain_parts)!r}) ne correspond pas au nom ({name!r})."
        )
    for reading in readings:
        if not reading.strip() or "[" in reading or "]" in reading:
            raise ModelOutputError(f"lecture furigana invalide : {reading!r}.")
        if KANJI_RE.search(reading):
            raise ModelOutputError(f"la lecture {reading!r} ne doit pas contenir de kanji.")
    for index, reading in enumerate(readings):
        text_before = parts[2 * index]
        cut = len(text_before)
        while cut > 0 and KANJI_RE.fullmatch(text_before[cut - 1]):
            cut -= 1
        trailing_kanji = text_before[cut:]
        prefix = text_before[:cut]
        if not trailing_kanji:
            raise ModelOutputError(
                f"la lecture [{reading}] doit suivre immédiatement une suite de kanji."
            )
        if any(KANJI_RE.match(char) for char in prefix):
            raise ModelOutputError(
                f"tous les kanji doivent avoir leur furigana ({reading!r})."
            )
    tail = plain_parts[-1]
    if any(KANJI_RE.match(char) for char in tail):
        raise ModelOutputError("un kanji du nom n'a pas de furigana.")


def validate_decision(
    decision: Any,
    artist: dict[str, Any],
    candidates_by_id: dict[str, dict[str, Any]],
    existing_ids: set[str],
) -> tuple[str, dict[str, Any]]:
    if not isinstance(decision, dict):
        raise ModelOutputError("objet JSON attendu.")
    if decision.get("confidence") != "high":
        raise ModelOutputError(f"confiance insuffisante ({decision.get('confidence')!r}).")
    kind = decision.get("decision")
    if kind == "exclude":
        reason = decision.get("reason")
        if reason not in ALLOWED_EXCLUSION_REASONS:
            raise ModelOutputError(f"raison d'exclusion invalide ({reason!r}).")
        entry = {
            "lidarrId": artist["id"],
            "name": artist["artistName"],
            "foreignArtistId": str(artist.get("foreignArtistId") or ""),
            "reason": reason,
        }
        return "exclude", entry
    if kind != "include":
        raise ModelOutputError(f"décision invalide ({kind!r}).")

    artist_id = decision.get("id")
    if not isinstance(artist_id, str) or not ARTIST_ID_RE.fullmatch(artist_id):
        raise ModelOutputError(f"identifiant d'artiste invalide ({artist_id!r}).")
    if artist_id in existing_ids:
        raise ModelOutputError(f"l'identifiant {artist_id!r} existe déjà.")

    name = decision.get("name")
    furigana = decision.get("furigana")
    if not isinstance(name, str) or not isinstance(furigana, str):
        raise ModelOutputError("name et furigana doivent être des chaînes.")
    name = unicodedata.normalize("NFC", name.strip())
    furigana = unicodedata.normalize("NFC", furigana.strip())
    if not KANJI_RE.search(name) and not KANA_RE.search(name):
        raise ModelOutputError("le nom d'un artiste inclus doit contenir des kanji ou des kana.")
    validate_furigana(name, furigana)

    note = decision.get("note")
    if note is not None:
        if not isinstance(note, str):
            raise ModelOutputError("note doit être une chaîne.")
        note = unicodedata.normalize("NFC", note.strip())
        if len(note) > 500:
            raise ModelOutputError("note trop longue (500 caractères maximum).")

    albums_raw = decision.get("albums")
    if not isinstance(albums_raw, list) or not 1 <= len(albums_raw) <= 4:
        raise ModelOutputError("albums doit contenir 1 à 4 albums.")
    albums: list[dict[str, Any]] = []
    seen_collection_ids: set[str] = set()
    seen_titles: set[str] = set()
    for index, album in enumerate(albums_raw, 1):
        if not isinstance(album, dict):
            raise ModelOutputError(f"album #{index} invalide.")
        collection_id = album.get("collectionId")
        if isinstance(collection_id, int) and not isinstance(collection_id, bool):
            collection_id = str(collection_id)
        if not isinstance(collection_id, str) or collection_id not in candidates_by_id:
            raise ModelOutputError(
                f"album #{index} : collectionId {collection_id!r} absent des candidats."
            )
        if collection_id in seen_collection_ids:
            raise ModelOutputError(f"album #{index} : collectionId en double.")
        seen_collection_ids.add(collection_id)
        title = album.get("title")
        if not isinstance(title, str) or not title.strip():
            raise ModelOutputError(f"album #{index} : titre manquant.")
        title = unicodedata.normalize("NFC", title.strip())
        if title in seen_titles:
            raise ModelOutputError(f"album #{index} : titre en double ({title}).")
        seen_titles.add(title)
        year = album.get("year")
        if not isinstance(year, int) or isinstance(year, bool) or not 1900 <= year <= 2100:
            raise ModelOutputError(f"album #{index} : année invalide ({year!r}).")
        candidate = candidates_by_id[collection_id]
        albums.append(
            {
                "title": title,
                "year": year,
                "cover": f"assets/covers/{artist_id}/{index}.jpg",
                "source": "Apple Music",
                "sourceUrl": candidate["artworkUrl"],
            }
        )

    entry: dict[str, Any] = {
        "id": artist_id,
        "lidarrIds": [artist["id"]],
        "lidarrNames": [artist["artistName"]],
        "name": name,
        "furigana": furigana,
    }
    if note:
        entry["note"] = note
    entry["albums"] = albums
    return "include", entry


def classify_artist(
    resolved_model: dict[str, str],
    api_key: str,
    artist: dict[str, Any],
    candidates: list[dict[str, Any]],
    web_results: list[dict[str, str]],
    existing_ids: set[str],
) -> tuple[str, dict[str, Any]]:
    candidates_by_id = {item["collectionId"]: item for item in candidates}
    base_prompt = build_user_prompt(artist, candidates, web_results)
    session_id = f"ses_{uuid.uuid4().hex}"
    last_error: ModelOutputError | None = None
    for attempt in range(1, 3):
        prompt = base_prompt
        if last_error is not None:
            prompt += (
                "\n\nTa réponse précédente était invalide : "
                f"{last_error}\nRenvoie uniquement un JSON valide conforme aux règles."
            )
        text = call_model(resolved_model, api_key, SYSTEM_PROMPT, prompt, session_id)
        try:
            decision = parse_model_json(text)
            return validate_decision(decision, artist, candidates_by_id, existing_ids)
        except ModelOutputError as exc:
            last_error = exc
            print(
                f"  réponse du modèle invalide (tentative {attempt}/2) : {exc}",
                file=sys.stderr,
            )
    raise SyncError(
        f"Impossible d'obtenir une réponse valide pour « {artist['artistName']} » : {last_error}"
    )


def sync_artists(repo_root: Path, *, dry_run: bool = False) -> int:
    source_dir = repo_root / DECK_SOURCE_DIRNAME
    manifest_path = source_dir / MANIFEST_RELPATH
    manifest = load_manifest(manifest_path)
    api_root, lidarr_key = load_lidarr_config(source_dir)
    lidarr_artists = fetch_lidarr_artists(api_root, lidarr_key)
    unknown = find_unknown_artists(manifest, lidarr_artists)
    if not unknown:
        print("Aucun nouvel artiste Lidarr à classer.")
        return 0

    names = ", ".join(f"{item['artistName']} (#{item['id']})" for item in unknown)
    print(f"{len(unknown)} nouvel/nouveaux artiste(s) Lidarr à classer : {names}")

    opencode_api_key, model_id, provider_hint = load_opencode_config()
    resolved_model = resolve_model(opencode_api_key, model_id, provider_hint)
    print(
        f"Modèle OpenCode : {resolved_model['provider']}/{resolved_model['model']} "
        f"({resolved_model['protocol']})"
    )

    updated = copy.deepcopy(manifest)
    existing_ids = {artist["id"] for artist in updated["artists"]}
    added_includes: list[dict[str, Any]] = []
    added_excludes: list[dict[str, Any]] = []

    for artist in unknown:
        name = artist["artistName"]
        print(f"→ Classification de « {name} » (Lidarr #{artist['id']})…", flush=True)
        candidates = fetch_album_candidates(artist)
        if not candidates:
            raise SyncError(f"Aucun album candidat iTunes trouvé pour « {name} ».")
        print(f"  {len(candidates)} album(s) candidat(s) iTunes.")
        web_results = fetch_web_context(opencode_api_key, name)
        kind, entry = classify_artist(
            resolved_model,
            opencode_api_key,
            artist,
            candidates,
            web_results,
            existing_ids,
        )
        if kind == "include":
            updated["artists"].append(entry)
            existing_ids.add(entry["id"])
            added_includes.append(entry)
            print(
                f"  inclus : {entry['name']} ({entry['furigana']}) — "
                f"{len(entry['albums'])} album(s)."
            )
        else:
            updated["excludedLidarrArtists"].append(entry)
            added_excludes.append(entry)
            print(f"  exclu : {entry['reason']}.")

    if dry_run:
        print("Dry-run : aucune modification écrite.")
        print(
            json.dumps(
                {"included": added_includes, "excluded": added_excludes},
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    manifest_path.write_text(
        json.dumps(updated, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(
        f"Manifeste mis à jour : {len(added_includes)} artiste(s) inclus, "
        f"{len(added_excludes)} exclu(s) → {manifest_path}"
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Classe les nouveaux artistes Lidarr dans artists.json via l'API OpenCode."
    )
    parser.add_argument(
        "--repo",
        default=str(REPO_ROOT),
        help="Racine du dépôt (par défaut : racine de ce dépôt).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Affiche les fiches proposées sans modifier artists.json.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    configure_console()
    args = build_parser().parse_args(argv)
    try:
        return sync_artists(Path(args.repo).resolve(), dry_run=args.dry_run)
    except SyncError as exc:
        print(f"ERREUR : {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
