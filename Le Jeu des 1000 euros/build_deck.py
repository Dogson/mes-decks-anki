#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = [
#   "genanki>=0.13.1",
# ]
# ///
"""Construit ou met à jour le deck Anki « Le jeu des 1000 euros ».

Usage :
    uv run build_deck.py
    uv run build_deck.py --check
    uv run build_deck.py --input questions-reponses.json

Le script télécharge la liste des questions-réponses du jeu, dédoublonne les
paires question/réponse strictement identiques puis écrit le paquet Anki dans
deck/le-jeu-des-1000-euros.apkg.
"""

from __future__ import annotations

import argparse
import html
import json
import os
import sys
import time
import unicodedata
import urllib.error
import urllib.request
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

import genanki

ROOT = Path(__file__).resolve().parent
BUILD_DIR = ROOT / "build"
DECK_DIR = ROOT / "deck"
DECK_PATH = DECK_DIR / "le-jeu-des-1000-euros.apkg"

SOURCE_URL = (
    "https://raw.githubusercontent.com/Dogson/1000-euros-transcript/"
    "master/output/questions-reponses.json"
)
DECK_ID = 1783202501
MODEL_ID = 1783202502
NOTE_TYPE_NAME = "Le jeu des 1000 euros"
TEMPLATE_NAME = "Question"
USER_AGENT = "AnkiDeckBuilder/1.0 (personal 1000 euros deck)"

# Types présents dans la source -> (clé de style, libellé affiché dans la pastille).
SOURCE_TYPE_TO_TAG: dict[str, tuple[str, str]] = {
    "bleu": ("bleu", "Bleu"),
    "blanc": ("blanc", "Blanc"),
    "blanche": ("blanc", "Blanc"),
    "rouge": ("rouge", "Rouge"),
    "banco": ("banco", "Banco"),
    "super": ("super", "Super"),
    "super banco": ("super", "Super"),
}
TAG_ORDER = ("bleu", "blanc", "rouge", "banco", "super")

MODEL_CSS = """\
.card {
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;
  font-size: 20px;
  line-height: 1.5;
  text-align: center;
  color: #111827;
  background-color: #f4f6fb;
  margin: 0;
  padding: 26px 16px 34px;
}
.sheet {
  max-width: 680px;
  margin: 0 auto;
}
.tag-row {
  margin: 0 0 22px;
  line-height: 0;
}
.tag {
  display: inline-block;
  padding: 6px 18px 5px;
  border: 1px solid transparent;
  border-radius: 999px;
  font-size: 0.72rem;
  font-weight: 800;
  letter-spacing: 0.14em;
  line-height: 1.35;
  text-transform: uppercase;
  white-space: nowrap;
}
.tag--bleu {
  background-color: #2563eb;
  color: #ffffff;
}
.tag--blanc {
  background-color: #ffffff;
  color: #1f2937;
  border-color: #cbd5e1;
  box-shadow: 0 1px 2px rgba(15, 23, 42, 0.08);
}
.tag--rouge {
  background-color: #dc2626;
  color: #ffffff;
}
.tag--banco {
  background: linear-gradient(135deg, #fbbf24 0%, #f97316 55%, #ea580c 100%);
  color: #3b1500;
  box-shadow: 0 4px 14px rgba(249, 115, 22, 0.35);
}
.tag--super {
  background: linear-gradient(135deg, #7c3aed 0%, #c026d3 55%, #ec4899 100%);
  color: #ffffff;
  box-shadow: 0 4px 16px rgba(168, 85, 247, 0.4);
}
.question {
  margin: 0 auto;
  font-size: clamp(1.15rem, 3.7vw, 1.65rem);
  font-weight: 600;
  line-height: 1.45;
  color: #111827;
  text-wrap: balance;
  overflow-wrap: anywhere;
  white-space: pre-line;
}
.question--back {
  font-size: clamp(1rem, 3vw, 1.3rem);
  font-weight: 500;
  color: #4b5563;
}
.answer {
  margin: 22px auto 0;
  padding: 18px 22px;
  font-size: clamp(1.15rem, 3.5vw, 1.55rem);
  font-weight: 700;
  line-height: 1.45;
  color: #0f172a;
  background-color: #ffffff;
  border: 1px solid #e2e8f0;
  border-radius: 16px;
  box-shadow: 0 6px 20px rgba(15, 23, 42, 0.07);
  overflow-wrap: anywhere;
  white-space: pre-line;
}
.nightMode.card, .night_mode.card, .nightMode .card, .night_mode .card {
  background-color: #0f172a;
  color: #e2e8f0;
}
.nightMode .question, .night_mode .question,
.nightMode.card .question, .night_mode.card .question {
  color: #f8fafc;
}
.nightMode .question--back, .night_mode .question--back,
.nightMode.card .question--back, .night_mode.card .question--back {
  color: #cbd5e1;
}
.nightMode .answer, .night_mode .answer,
.nightMode.card .answer, .night_mode.card .answer {
  color: #f8fafc;
  background-color: #1e293b;
  border-color: #334155;
  box-shadow: 0 6px 20px rgba(0, 0, 0, 0.35);
}
.nightMode .tag--blanc, .night_mode .tag--blanc,
.nightMode.card .tag--blanc, .night_mode.card .tag--blanc {
  background-color: #f8fafc;
  color: #0f172a;
  border-color: #e2e8f0;
}
"""

FRONT_TEMPLATE = """\
<div class="sheet">
  <div class="tag-row">{{Tag}}</div>
  <div class="question">{{Question}}</div>
</div>
"""

BACK_TEMPLATE = """\
<div class="sheet">
  <div class="tag-row">{{Tag}}</div>
  <div class="question question--back">{{Question}}</div>
  <div class="answer">{{Réponse}}</div>
</div>
"""


class BuildError(RuntimeError):
    """Erreur attendue, présentable sans traceback à l'utilisateur."""


@dataclass(frozen=True)
class Card:
    question: str
    answer: str
    tag_key: str
    tag_label: str


def configure_console() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except (OSError, ValueError):
                pass


def read_source(input_path: Path | None) -> tuple[bytes, str]:
    if input_path is not None:
        if not input_path.exists():
            raise BuildError(f"Fichier introuvable : {input_path}")
        return input_path.read_bytes(), str(input_path)
    return http_get(SOURCE_URL), SOURCE_URL


def http_get(url: str, attempts: int = 3, timeout: int = 60) -> bytes:
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    last_error: Exception | None = None
    for attempt in range(attempts):
        try:
            request = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return response.read()
        except urllib.error.HTTPError as exc:
            last_error = exc
            if exc.code in (400, 401, 403, 404):
                break
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last_error = exc
        if attempt + 1 < attempts:
            time.sleep(2 * (attempt + 1))
    raise BuildError(f"Impossible de télécharger la source ({url}) : {last_error}")


def parse_payload(payload: bytes) -> dict:
    try:
        data = json.loads(payload.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise BuildError(f"JSON invalide dans la source : {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("episodes"), list):
        raise BuildError("Source invalide : une liste « episodes » était attendue.")
    return data


def clean_text(value: object, where: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise BuildError(f"{where} : texte vide ou invalide.")
    return unicodedata.normalize("NFC", value).strip()


def map_tag(value: object, where: str) -> tuple[str, str]:
    if not isinstance(value, str) or not value.strip():
        raise BuildError(f"{where} : type de question vide ou invalide.")
    normalized = " ".join(unicodedata.normalize("NFC", value).casefold().split())
    try:
        return SOURCE_TYPE_TO_TAG[normalized]
    except KeyError as exc:
        raise BuildError(
            f"{where} : type de question non pris en charge ({value!r}). "
            f"Types attendus : Bleu, Blanche, Rouge, Banco, Super Banco."
        ) from exc


def collect_cards(data: dict) -> tuple[list[Card], int, Counter[str]]:
    cards: list[Card] = []
    seen: set[tuple[str, str]] = set()
    duplicates = 0
    counts: Counter[str] = Counter()

    for episode_index, episode in enumerate(data["episodes"], 1):
        if not isinstance(episode, dict):
            raise BuildError(f"Épisode #{episode_index} invalide.")
        questions = episode.get("questions")
        if not isinstance(questions, list):
            raise BuildError(f"Épisode #{episode_index} : liste « questions » manquante.")
        for question_index, item in enumerate(questions, 1):
            where = f"Épisode #{episode_index}, question #{question_index}"
            if not isinstance(item, dict):
                raise BuildError(f"{where} : entrée invalide.")
            question = clean_text(item.get("question"), where)
            answer = clean_text(item.get("answer"), where)
            tag_key, tag_label = map_tag(item.get("type"), where)
            identity = (question, answer)
            if identity in seen:
                duplicates += 1
                continue
            seen.add(identity)
            counts[tag_key] += 1
            cards.append(Card(question, answer, tag_key, tag_label))

    if not cards:
        raise BuildError("La source ne contient aucune question.")
    return cards, duplicates, counts


def tag_html(card: Card) -> str:
    return (
        f'<span class="tag tag--{card.tag_key}">'
        f"{html.escape(card.tag_label, quote=False)}</span>"
    )


def build_model() -> genanki.Model:
    return genanki.Model(
        MODEL_ID,
        NOTE_TYPE_NAME,
        fields=[
            {"name": "Question"},
            {"name": "Réponse"},
            {"name": "Tag"},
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


def print_summary(source_label: str, cards: list[Card], duplicates: int, counts: Counter[str]) -> None:
    print(f"Source : {source_label}")
    print(
        f"{len(cards) + duplicates} entrées lues, {duplicates} doublon(s) exact(s) ignoré(s), "
        f"{len(cards)} carte(s) prête(s)."
    )
    details = ", ".join(f"{key} : {counts[key]}" for key in TAG_ORDER if counts[key])
    print(f"Répartition : {details}.")


def build(cards: list[Card], *, dry_run: bool = False) -> None:
    if dry_run:
        print("Vérification OK : aucune modification écrite.")
        return

    model = build_model()
    deck = genanki.Deck(DECK_ID, NOTE_TYPE_NAME)
    for card in cards:
        note = genanki.Note(
            model=model,
            fields=[
                html.escape(card.question, quote=False),
                html.escape(card.answer, quote=False),
                tag_html(card),
            ],
            tags=[card.tag_key],
            guid=genanki.guid_for(
                "le-jeu-des-1000-euros", "note-v1", card.question, card.answer
            ),
        )
        deck.add_note(note)

    BUILD_DIR.mkdir(parents=True, exist_ok=True)
    DECK_DIR.mkdir(parents=True, exist_ok=True)
    package = genanki.Package(deck)
    temp_package = BUILD_DIR / "le-jeu-des-1000-euros.apkg"
    if temp_package.exists():
        temp_package.unlink()
    package.write_to_file(str(temp_package))
    os.replace(temp_package, DECK_PATH)
    deck_size_mb = DECK_PATH.stat().st_size / (1024 * 1024)
    print(
        f"\nDeck écrit : {DECK_PATH.relative_to(ROOT)} "
        f"({len(cards)} cartes, {deck_size_mb:.1f} Mo)."
    )


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Construit ou met à jour le deck Anki « Le jeu des 1000 euros »."
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Valide la source et affiche les statistiques sans écrire le deck.",
    )
    parser.add_argument(
        "--input",
        type=Path,
        metavar="FICHIER",
        help="Lit un fichier JSON local au lieu de télécharger la source.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    configure_console()
    args = parse_args(argv)
    try:
        input_path = args.input.resolve() if args.input is not None else None
        payload, source_label = read_source(input_path)
        data = parse_payload(payload)
        cards, duplicates, counts = collect_cards(data)
        print_summary(source_label, cards, duplicates, counts)
        build(cards, dry_run=args.check)
    except BuildError as exc:
        print(f"ERREUR : {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
