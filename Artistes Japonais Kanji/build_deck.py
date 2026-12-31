#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = [
#   "genanki>=0.13.1",
#   "pillow>=11.0",
# ]
# ///
"""Construit ou met à jour le deck Anki « Artistes japonais — Kanji ».

Usage :
    uv run build_deck.py

Le script lit la bibliothèque Lidarr, vérifie que chaque artiste est classé
(carte ou exclusion), génère les collages de pochettes puis écrit le paquet
Anki dans deck/artistes-japonais-kanji.apkg.
"""

from __future__ import annotations

import argparse
import hashlib
import html
import io
import json
import os
import re
import shutil
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import genanki
from PIL import Image, ImageDraw, ImageOps

ROOT = Path(__file__).resolve().parent
ENV_PATH = ROOT / ".env"
MANIFEST_PATH = ROOT / "data" / "artists.json"
COVERS_ROOT = ROOT / "assets" / "covers"
BUILD_DIR = ROOT / "build"
MEDIA_DIR = BUILD_DIR / "media"
DECK_DIR = ROOT / "deck"
DECK_PATH = DECK_DIR / "artistes-japonais-kanji.apkg"

DEFAULT_LIDARR_URL = "http://100.89.21.95:8686"
DECK_ID = 1783202401
MODEL_ID = 1783202402
NOTE_TYPE_NAME = "Artiste japonais — Kanji"
TEMPLATE_NAME = "Artiste"
COLLAGE_SIZE = 1600
COLLAGE_VERSION = 1
COLLAGE_BACKGROUND = (244, 241, 234)

USER_AGENT = "AnkiDeckBuilder/1.0 (personal music deck)"

# Le champ Furigana est du HTML <ruby> : le filtre furigana d'Anki appliquerait
# la lecture à tout le texte précédant le crochet, kana compris. Ici, seuls les
# kanji situés juste avant chaque lecture sont enveloppés dans une balise ruby.
KANJI_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
FURIGANA_MARKUP_RE = re.compile(r"^[^\[\]]*(?:\[[^\[\]]+\][^\[\]]*)*$")
ARTIST_ID_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")

MODEL_CSS = """\
.card {
  font-family: "Noto Sans JP", "Yu Gothic", "Yu Gothic UI", "Hiragino Sans", "Meiryo", sans-serif;
  font-size: 16px;
  text-align: center;
  color: #1f1c18;
  background-color: #f6f3ec;
  margin: 0;
  padding: 22px 14px 26px;
}
.artist {
  font-size: clamp(1.75rem, 5.2vw, 2.85rem);
  font-weight: 700;
  line-height: 1.5;
  letter-spacing: 0.035em;
  margin: 0 auto 16px;
  max-width: 960px;
  text-wrap: balance;
}
.artist ruby {
  ruby-position: over;
  ruby-align: center;
}
.artist rt {
  font-size: 0.42em;
  font-weight: 600;
  color: #77664f;
  letter-spacing: 0;
}
.collage {
  margin: 0;
  line-height: 0;
}
.collage img {
  width: 560px;
  max-width: 86vw;
  max-height: 62vh;
  height: auto;
  border-radius: 18px;
  box-shadow: 0 8px 26px rgba(40, 32, 20, 0.20);
  vertical-align: middle;
}
@supports (width: min(86vw, 62vh, 580px)) {
  .collage img {
    width: min(86vw, 62vh, 580px);
    max-width: none;
    max-height: none;
  }
}
.nightMode.card, .night_mode.card, .nightMode .card, .night_mode .card {
  background-color: #1b1917;
  color: #f5efe3;
}
.nightMode .artist rt, .night_mode .artist rt,
.nightMode.card .artist rt, .night_mode.card .artist rt {
  color: #d2bea0;
}
.nightMode .collage img, .night_mode .collage img,
.nightMode.card .collage img, .night_mode.card .collage img {
  box-shadow: 0 8px 28px rgba(0, 0, 0, 0.55);
}
"""

FRONT_TEMPLATE = """\
<div class="artist">{{Kanji}}</div>
<div class="collage">{{Image}}</div>
"""

BACK_TEMPLATE = """\
<div class="artist">{{Furigana}}</div>
<div class="collage">{{Image}}</div>
"""


class BuildError(RuntimeError):
    """Erreur attendue, présentable sans traceback à l'utilisateur."""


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
    for line_no, raw_line in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        if "=" not in line:
            raise BuildError(f".env, ligne {line_no} : format attendu NOM=valeur.")
        name, value = line.split("=", 1)
        name = name.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[name] = value
    return values


def load_config() -> tuple[str, str]:
    env = read_env_file(ENV_PATH)
    # Les variables d'environnement (CI) priment sur le fichier .env local.
    base_url = (
        os.environ.get("LIDARR_URL")
        or os.environ.get("LIDAAR_URL")
        or env.get("LIDARR_URL")
        or env.get("LIDAAR_URL")
        or DEFAULT_LIDARR_URL
    )
    api_key = (
        os.environ.get("LIDARR_API_KEY")
        or os.environ.get("LIDAAR_API_KEY")
        or env.get("LIDARR_API_KEY")
        or env.get("LIDAAR_API_KEY")
    )
    if not api_key:
        raise BuildError(
            "Clé API Lidarr absente : renseignez LIDARR_API_KEY (ou LIDAAR_API_KEY) "
            "dans .env ou dans les variables d'environnement."
        )
    base_url = base_url.strip().rstrip("/")
    if not re.match(r"^https?://", base_url):
        raise BuildError("LIDARR_URL / LIDAAR_URL doit commencer par http:// ou https://.")
    api_root = base_url if base_url.endswith("/api/v1") else base_url + "/api/v1"
    return api_root, api_key


def http_get(url: str, headers: dict[str, str] | None = None, attempts: int = 3, timeout: int = 45) -> bytes:
    merged_headers = {"User-Agent": USER_AGENT}
    if headers:
        merged_headers.update(headers)
    last_error: Exception | None = None
    for attempt in range(attempts):
        try:
            request = urllib.request.Request(url, headers=merged_headers)
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return response.read()
        except urllib.error.HTTPError as exc:
            last_error = exc
            if exc.code in (400, 401, 403, 404):
                raise
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last_error = exc
        if attempt + 1 < attempts:
            time.sleep(2 * (attempt + 1))
    assert last_error is not None
    raise last_error


def fetch_lidarr_artists(api_root: str, api_key: str) -> list[dict]:
    try:
        payload = http_get(
            api_root + "/artist",
            headers={"X-Api-Key": api_key, "Accept": "application/json"},
            attempts=2,
            timeout=30,
        )
    except urllib.error.HTTPError as exc:
        if exc.code == 401:
            raise BuildError("Lidarr a refusé la clé API (HTTP 401). Vérifiez .env.") from exc
        raise BuildError(f"Lidarr a répondu HTTP {exc.code} sur /api/v1/artist.") from exc
    except Exception as exc:  # noqa: BLE001
        raise BuildError(f"Lidarr est injoignable ({api_root}) : {exc}") from exc
    try:
        artists = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise BuildError("Réponse Lidarr invalide sur /api/v1/artist.") from exc
    if not isinstance(artists, list):
        raise BuildError("Réponse Lidarr inattendue : une liste d'artistes était attendue.")
    for item in artists:
        if (
            not isinstance(item, dict)
            or not isinstance(item.get("id"), int)
            or isinstance(item.get("id"), bool)
            or not isinstance(item.get("artistName"), str)
        ):
            raise BuildError("Un artiste Lidarr ne contient pas les champs id/artistName attendus.")
    return artists


def load_manifest(path: Path) -> dict:
    if not path.exists():
        raise BuildError(f"Manifeste introuvable : {path}")
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise BuildError(f"JSON invalide dans {path} : {exc}") from exc
    if manifest.get("schemaVersion") != 1:
        raise BuildError("Version de manifeste non prise en charge (schemaVersion doit valoir 1).")
    if not isinstance(manifest.get("deckName"), str) or not manifest["deckName"].strip():
        raise BuildError("Le manifeste doit définir un deckName non vide.")
    if not isinstance(manifest.get("artists"), list) or not manifest["artists"]:
        raise BuildError("Le manifeste ne contient aucun artiste.")
    if not isinstance(manifest.get("excludedLidarrArtists"), list):
        raise BuildError("Le manifeste doit contenir la liste excludedLidarrArtists.")
    return manifest


def validate_furigana(artist: dict) -> None:
    name = artist["name"]
    markup = artist["furigana"]
    if not isinstance(name, str) or not name.strip():
        raise BuildError(f"{artist.get('id', '?')} : nom vide.")
    if not isinstance(markup, str) or not markup.strip():
        raise BuildError(f"{artist.get('id', '?')} : furigana vide.")
    if not FURIGANA_MARKUP_RE.match(markup):
        raise BuildError(f"{artist['id']} : syntaxe furigana invalide (crochets mal formés).")
    parts = re.split(r"\[([^\[\]]+)\]", markup)
    plain_parts = parts[0::2]
    readings = parts[1::2]
    if "".join(plain_parts) != name:
        raise BuildError(
            f"{artist['id']} : le furigana sans les lectures ({''.join(plain_parts)!r}) "
            f"ne correspond pas au nom ({name!r})."
        )
    for reading in readings:
        if not reading.strip() or "[" in reading or "]" in reading:
            raise BuildError(f"{artist['id']} : lecture furigana invalide : {reading!r}.")
    # Chaque lecture doit porter sur une suite terminale de kanji du texte qui la précède.
    for index, reading in enumerate(readings):
        text_before = parts[2 * index]
        # Détermine la suite terminale de kanji.
        cut = len(text_before)
        while cut > 0 and KANJI_RE.fullmatch(text_before[cut - 1]):
            cut -= 1
        trailing_kanji = text_before[cut:]
        prefix = text_before[:cut]
        if not trailing_kanji:
            raise BuildError(
                f"{artist['id']} : la lecture [{reading}] doit suivre immédiatement un kanji."
            )
        if any(KANJI_RE.match(char) for char in prefix):
            raise BuildError(
                f"{artist['id']} : tous les kanji doivent avoir leur furigana ({reading!r})."
            )
    tail = plain_parts[-1]
    if any(KANJI_RE.match(char) for char in tail):
        raise BuildError(f"{artist['id']} : un kanji du nom n'a pas de furigana.")


def furigana_to_html(markup: str, expected_name: str) -> str:
    """Convertit ``漢字[かんじ]`` en HTML ruby, uniquement sur les kanji."""
    parts = re.split(r"\[([^\[\]]+)\]", markup)
    plain_parts = parts[0::2]
    readings = parts[1::2]
    if "".join(plain_parts) != expected_name:
        raise BuildError("Incohérence interne entre le nom et le furigana.")

    chunks: list[str] = []
    for index, reading in enumerate(readings):
        text_before = parts[2 * index]
        cut = len(text_before)
        while cut > 0 and KANJI_RE.fullmatch(text_before[cut - 1]):
            cut -= 1
        prefix = text_before[:cut]
        trailing_kanji = text_before[cut:]
        if not trailing_kanji or any(KANJI_RE.match(char) for char in prefix):
            raise BuildError(f"Furigana invalide pour {expected_name!r}.")
        if prefix:
            chunks.append(html.escape(prefix, quote=False))
        chunks.append(
            f"<ruby>{html.escape(trailing_kanji, quote=False)}"
            f"<rt>{html.escape(reading, quote=False)}</rt></ruby>"
        )
    if plain_parts[-1]:
        chunks.append(html.escape(plain_parts[-1], quote=False))
    return "".join(chunks)


def validate_manifest(manifest: dict) -> None:
    seen_ids: set[str] = set()
    seen_lidarr: dict[int, str] = {}

    for position, artist in enumerate(manifest["artists"], 1):
        if not isinstance(artist, dict):
            raise BuildError(f"Artiste #{position} invalide.")
        artist_id = artist.get("id")
        if not isinstance(artist_id, str) or not ARTIST_ID_RE.match(artist_id):
            raise BuildError(f"Artiste #{position} : identifiant invalide ({artist_id!r}).")
        if artist_id in seen_ids:
            raise BuildError(f"Identifiant d'artiste en double : {artist_id}.")
        seen_ids.add(artist_id)

        lidarr_ids = artist.get("lidarrIds")
        if (
            not isinstance(lidarr_ids, list)
            or not lidarr_ids
            or any(not isinstance(value, int) or isinstance(value, bool) for value in lidarr_ids)
        ):
            raise BuildError(f"{artist_id} : lidarrIds doit être une liste non vide d'entiers.")
        for lidarr_id in lidarr_ids:
            if lidarr_id in seen_lidarr:
                raise BuildError(
                    f"L'identifiant Lidarr {lidarr_id} est utilisé par {seen_lidarr[lidarr_id]} et {artist_id}."
                )
            seen_lidarr[lidarr_id] = artist_id

        validate_furigana(artist)
        furigana_to_html(artist["furigana"], artist["name"])

        albums = artist.get("albums")
        if not isinstance(albums, list) or len(albums) not in (1, 2, 3, 4):
            raise BuildError(f"{artist_id} : il faut 1 à 4 albums par artiste.")
        titles: set[str] = set()
        for index, album in enumerate(albums, 1):
            if not isinstance(album, dict):
                raise BuildError(f"{artist_id} : album #{index} invalide.")
            title = album.get("title")
            if not isinstance(title, str) or not title.strip():
                raise BuildError(f"{artist_id} : album #{index} sans titre.")
            if title in titles:
                raise BuildError(f"{artist_id} : album en double ({title}).")
            titles.add(title)
            year = album.get("year")
            if not isinstance(year, int) or isinstance(year, bool) or not 1900 <= year <= 2100:
                raise BuildError(f"{artist_id} : année invalide pour {title}.")
            cover = album.get("cover")
            if not isinstance(cover, str) or not cover.strip():
                raise BuildError(f"{artist_id} : pochette manquante pour {title}.")
            cover_path = (ROOT / cover).resolve()
            expected_dir = (COVERS_ROOT / artist_id).resolve()
            if cover_path.parent != expected_dir:
                raise BuildError(f"{artist_id} : la pochette de {title} doit être dans {expected_dir}.")
            if not isinstance(album.get("sourceUrl"), str) or not album["sourceUrl"].startswith(
                ("http://", "https://")
            ):
                raise BuildError(f"{artist_id} : sourceUrl invalide pour {title}.")
            if not isinstance(album.get("source"), str) or not album["source"].strip():
                raise BuildError(f"{artist_id} : source manquante pour {title}.")

    for position, entry in enumerate(manifest["excludedLidarrArtists"], 1):
        if not isinstance(entry, dict):
            raise BuildError(f"Exclusion #{position} invalide.")
        lidarr_id = entry.get("lidarrId")
        if not isinstance(lidarr_id, int) or isinstance(lidarr_id, bool):
            raise BuildError(f"Exclusion #{position} : lidarrId invalide.")
        if lidarr_id in seen_lidarr:
            raise BuildError(
                f"L'identifiant Lidarr {lidarr_id} est à la fois inclus ({seen_lidarr[lidarr_id]}) et exclu."
            )
        seen_lidarr[lidarr_id] = "excluded"
        if not isinstance(entry.get("name"), str) or not entry["name"].strip():
            raise BuildError(f"Exclusion #{position} : nom manquant.")
        if not isinstance(entry.get("reason"), str) or not entry["reason"].strip():
            raise BuildError(f"Exclusion #{position} : raison manquante.")


def check_library_coverage(manifest: dict, lidarr_artists: list[dict]) -> list[dict]:
    included: dict[int, dict] = {}
    for artist in manifest["artists"]:
        for lidarr_id in artist["lidarrIds"]:
            included[lidarr_id] = artist
    excluded_ids = {entry["lidarrId"] for entry in manifest["excludedLidarrArtists"]}

    unknown = [
        item
        for item in lidarr_artists
        if item["id"] not in included and item["id"] not in excluded_ids
    ]
    if unknown:
        details = "\n".join(
            f"  - [{item['id']}] {item['artistName']} ({item.get('foreignArtistId', 'sans MBID')})"
            for item in sorted(unknown, key=lambda value: (value["artistName"].casefold(), value["id"]))
        )
        raise BuildError(
            "Artiste(s) Lidarr non classé(s) :\n"
            f"{details}\n"
            "Ajoutez une fiche complète dans data/artists.json (artists), ou une entrée dans "
            "excludedLidarrArtists si l'artiste doit être ignoré, puis relancez la commande."
        )

    live_ids = {item["id"] for item in lidarr_artists}
    active: list[dict] = []
    for artist in manifest["artists"]:
        if any(lidarr_id in live_ids for lidarr_id in artist["lidarrIds"]):
            active.append(artist)
        else:
            print(
                f"AVERTISSEMENT : {artist['name']} ({artist['id']}) est curaté mais absent de Lidarr ; "
                "la carte est ignorée.",
                file=sys.stderr,
            )
    if not active:
        raise BuildError("Aucun artiste du manifeste n'est présent dans Lidarr.")
    return active


def ensure_cover(artist_id: str, index: int, album: dict) -> Path:
    cover_path = (ROOT / album["cover"]).resolve()
    if cover_path.exists():
        try:
            with Image.open(cover_path) as image:
                image.verify()
            return cover_path
        except Exception as exc:  # noqa: BLE001
            raise BuildError(f"Pochette illisible : {album['cover']} ({exc})") from exc

    print(
        f"  téléchargement de la pochette {artist_id} #{index} ({album['title']})…",
        flush=True,
    )
    try:
        data = http_get(album["sourceUrl"], attempts=3, timeout=45)
    except Exception as exc:  # noqa: BLE001
        raise BuildError(
            f"Impossible de télécharger la pochette de {artist_id} #{index} : {exc}"
        ) from exc
    try:
        with Image.open(io.BytesIO(data)) as image:
            rgb = ImageOps.exif_transpose(image).convert("RGB")
            cover_path.parent.mkdir(parents=True, exist_ok=True)
            rgb.save(cover_path, "JPEG", quality=94, optimize=True, progressive=True)
    except Exception as exc:  # noqa: BLE001
        raise BuildError(
            f"Image invalide pour {artist_id} #{index} ({album['sourceUrl']}) : {exc}"
        ) from exc
    return cover_path


def load_square_cover(path: Path, cell: int) -> Image.Image:
    try:
        with Image.open(path) as image:
            rgb = ImageOps.exif_transpose(image).convert("RGB")
            return ImageOps.fit(
                rgb, (cell, cell), method=Image.Resampling.LANCZOS, centering=(0.5, 0.5)
            )
    except Exception as exc:  # noqa: BLE001
        raise BuildError(f"Pochette illisible : {path} ({exc})") from exc


def rounded_mask(size: int, radius: int) -> Image.Image:
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, size - 1, size - 1), radius=radius, fill=255)
    return mask


def layout_slots(count: int) -> tuple[list[tuple[int, int]], int, int]:
    """Retourne (positions, taille de vignette, rayon des coins)."""
    gap = 16
    margin = 16
    if count == 4:
        cell = (COLLAGE_SIZE - 2 * margin - gap) // 2
        return (
            [
                (margin, margin),
                (margin + cell + gap, margin),
                (margin, margin + cell + gap),
                (margin + cell + gap, margin + cell + gap),
            ],
            cell,
            24,
        )
    if count == 3:
        cell = (COLLAGE_SIZE - 2 * margin - gap) // 2
        bottom_x = (COLLAGE_SIZE - cell) // 2
        return (
            [
                (margin, margin),
                (margin + cell + gap, margin),
                (bottom_x, margin + cell + gap),
            ],
            cell,
            24,
        )
    if count == 2:
        cell = (COLLAGE_SIZE - 2 * margin - gap) // 2
        y = (COLLAGE_SIZE - cell) // 2
        return ([(margin, y), (margin + cell + gap, y)], cell, 24)
    if count == 1:
        cell = 1400
        margin = (COLLAGE_SIZE - cell) // 2
        return ([(margin, margin)], cell, 36)
    raise BuildError(f"Nombre de pochettes non pris en charge : {count}.")


def build_collage(artist_id: str, cover_paths: list[Path], media_dir: Path) -> tuple[str, Path, int, int]:
    slots, cell, radius = layout_slots(len(cover_paths))
    if len(slots) != len(cover_paths):
        raise BuildError("Incohérence interne de mise en page.")

    canvas = Image.new("RGB", (COLLAGE_SIZE, COLLAGE_SIZE), COLLAGE_BACKGROUND)
    mask = rounded_mask(cell, radius)
    digest = hashlib.sha256()
    digest.update(f"collage-v{COLLAGE_VERSION}:{artist_id}:".encode("utf-8"))
    for cover_path, (x, y) in zip(cover_paths, slots):
        digest.update(cover_path.read_bytes())
        tile = load_square_cover(cover_path, cell)
        canvas.paste(tile, (x, y), mask)
    digest.update(f":{COLLAGE_SIZE}:{cell}".encode("utf-8"))
    content_hash = digest.hexdigest()[:10]
    filename = f"artiste-{artist_id}-{content_hash}.jpg"
    output = media_dir / filename
    canvas.save(output, "JPEG", quality=91, optimize=True, progressive=True)
    return filename, output, canvas.width, canvas.height


def build_model() -> genanki.Model:
    return genanki.Model(
        MODEL_ID,
        NOTE_TYPE_NAME,
        fields=[
            {"name": "Kanji"},
            {"name": "Furigana"},
            {"name": "Image"},
        ],
        templates=[
            {
                "name": TEMPLATE_NAME,
                "qfmt": FRONT_TEMPLATE,
                "afmt": BACK_TEMPLATE,
            }
        ],
        css=MODEL_CSS,
        sort_field_index=0,
    )


def print_library_summary(lidarr_artists: list[dict], manifest: dict, active: list[dict]) -> None:
    included_ids = {i for artist in manifest["artists"] for i in artist["lidarrIds"]}
    excluded_ids = {entry["lidarrId"] for entry in manifest["excludedLidarrArtists"]}
    counts = {
        "included": sum(1 for item in lidarr_artists if item["id"] in included_ids),
        "excluded": sum(1 for item in lidarr_artists if item["id"] in excluded_ids),
    }
    print(
        f"Lidarr : {len(lidarr_artists)} artistes "
        f"({counts['included']} entrées pour {len(active)} cartes, {counts['excluded']} exclues)."
    )


def build(manifest: dict, lidarr_artists: list[dict], *, dry_run: bool = False) -> None:
    active = check_library_coverage(manifest, lidarr_artists)
    print_library_summary(lidarr_artists, manifest, active)

    if dry_run:
        for artist in active:
            for index, album in enumerate(artist["albums"], 1):
                path = (ROOT / album["cover"]).resolve()
                if not path.exists():
                    raise BuildError(
                        f"Pochette manquante pour {artist['id']} #{index} : {album['cover']} "
                        "(relancez sans --check pour la télécharger)."
                    )
                ensure_cover(artist["id"], index, album)
        print(f"Vérification OK : {len(active)} cartes prêtes, aucune modification écrite.")
        return

    # Prépare les dossiers de travail.
    if MEDIA_DIR.exists():
        shutil.rmtree(MEDIA_DIR)
    MEDIA_DIR.mkdir(parents=True, exist_ok=True)
    DECK_DIR.mkdir(parents=True, exist_ok=True)
    BUILD_DIR.mkdir(parents=True, exist_ok=True)

    model = build_model()
    deck = genanki.Deck(DECK_ID, manifest["deckName"])
    media_files: list[str] = []
    total_covers = 0
    for artist in active:
        cover_paths = [
            ensure_cover(artist["id"], index, album)
            for index, album in enumerate(artist["albums"], 1)
        ]
        total_covers += len(cover_paths)
        filename, media_path, width, height = build_collage(artist["id"], cover_paths, MEDIA_DIR)
        media_files.append(str(media_path))
        image_field = f'<img src="{html.escape(filename, quote=True)}" alt="">'
        furigana_field = furigana_to_html(artist["furigana"], artist["name"])
        note = genanki.Note(
            model=model,
            fields=[artist["name"], furigana_field, image_field],
            guid=genanki.guid_for("artistes-japonais-kanji", "note-v1", artist["id"]),
        )
        deck.add_note(note)
        print(f"  carte {artist['name']} ({len(cover_paths)} pochette(s), collage {width}×{height})")

    package = genanki.Package(deck)
    package.media_files = media_files
    temp_package = BUILD_DIR / "artistes-japonais-kanji.apkg"
    if temp_package.exists():
        temp_package.unlink()
    package.write_to_file(str(temp_package))
    os.replace(temp_package, DECK_PATH)
    deck_size_mb = DECK_PATH.stat().st_size / (1024 * 1024)
    print(
        f"\nDeck écrit : {DECK_PATH.relative_to(ROOT)} "
        f"({len(active)} cartes, {total_covers} pochettes source, {deck_size_mb:.1f} Mo)."
    )


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Construit ou met à jour le deck Anki « Artistes japonais — Kanji »."
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Valide le manifeste, la bibliothèque Lidarr et les pochettes sans écrire le deck.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    configure_console()
    args = parse_args(argv)
    try:
        manifest = load_manifest(MANIFEST_PATH)
        validate_manifest(manifest)
        api_root, api_key = load_config()
        lidarr_artists = fetch_lidarr_artists(api_root, api_key)
        build(manifest, lidarr_artists, dry_run=args.check)
    except BuildError as exc:
        print(f"ERREUR : {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
