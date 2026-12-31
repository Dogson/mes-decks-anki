#!/usr/bin/env python3
"""Construit tous les decks Anki et prépare les releases.

Le script ne dépend que de la bibliothèque standard (hors builds, lancés via uv).
Les empreintes sont calculées sur le contenu sémantique des paquets : les
horodatages générés par genanki (notes, cartes, modèle) sont ignorés.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1
FINGERPRINT_FORMAT = 1
BUILD_PYTHON = "3.12"
REPO_ROOT = Path(__file__).resolve().parents[2]
SEMVER_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")
FINGERPRINT_RE = re.compile(r"^[0-9a-f]{64}$")
IGNORED_DIRS = {
    ".git",
    ".github",
    ".venv",
    "__pycache__",
    "build",
    "node_modules",
    "venv",
}


class ReleaseError(RuntimeError):
    """Erreur attendue, présentable sans traceback."""


def configure_console() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except (OSError, ValueError):
                pass


def write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def load_json_file(path: Path, label: str) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ReleaseError(f"{label} introuvable : {path}") from exc
    except (OSError, json.JSONDecodeError) as exc:
        raise ReleaseError(f"Impossible de lire {label} ({path}) : {exc}") from exc


def find_build_scripts(repo_root: Path) -> list[Path]:
    scripts: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(repo_root):
        dirnames[:] = sorted(
            name
            for name in dirnames
            if name not in IGNORED_DIRS and not name.startswith(".")
        )
        if "build_deck.py" in filenames:
            scripts.append(Path(dirpath) / "build_deck.py")
    return sorted(scripts, key=lambda path: path.relative_to(repo_root).as_posix())


def run_builds(repo_root: Path, scripts: list[Path]) -> None:
    uv = shutil.which("uv")
    if uv is None:
        raise ReleaseError("uv est introuvable dans le PATH.")
    for script in scripts:
        source_dir = script.parent
        relative = source_dir.relative_to(repo_root).as_posix()
        print(f"=== Construction du deck : {relative} ===", flush=True)
        result = subprocess.run(
            [uv, "run", "--python", BUILD_PYTHON, "build_deck.py"],
            cwd=source_dir,
            check=False,
        )
        if result.returncode != 0:
            raise ReleaseError(
                f"Le build de « {relative} » a échoué (code {result.returncode})."
            )


def find_package_paths(repo_root: Path, scripts: list[Path]) -> list[Path]:
    packages: list[Path] = []
    for script in scripts:
        source_dir = script.parent
        deck_dir = source_dir / "deck"
        built = sorted(deck_dir.glob("*.apkg")) if deck_dir.is_dir() else []
        if not built:
            relative = source_dir.relative_to(repo_root).as_posix()
            raise ReleaseError(
                f"Le build de « {relative} » n'a produit aucun paquet .apkg dans deck/."
            )
        packages.extend(built)
    return packages


def fingerprint_package(package_path: Path) -> tuple[str, dict[str, int]]:
    """Calcule l'empreinte sémantique d'un paquet Anki (.apkg)."""
    try:
        with zipfile.ZipFile(package_path) as archive:
            names = set(archive.namelist())
            collection_name = next(
                (
                    name
                    for name in ("collection.anki2", "collection.anki21")
                    if name in names
                ),
                None,
            )
            if collection_name is None:
                raise ReleaseError(
                    f"{package_path.name} : collection Anki introuvable dans le paquet."
                )
            collection_bytes = archive.read(collection_name)

            media_map: dict[str, str] = {}
            if "media" in names:
                try:
                    raw_media = json.loads(archive.read("media").decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                    raise ReleaseError(f"{package_path.name} : index média invalide ({exc}).") from exc
                if not isinstance(raw_media, dict):
                    raise ReleaseError(f"{package_path.name} : index média inattendu.")
                for index, filename in raw_media.items():
                    if not isinstance(index, str) or not isinstance(filename, str):
                        raise ReleaseError(f"{package_path.name} : entrée média invalide.")
                    media_map[index] = filename

            media: list[list[str]] = []
            for index, filename in sorted(media_map.items(), key=lambda item: (item[1], item[0])):
                if index not in names:
                    raise ReleaseError(
                        f"{package_path.name} : fichier média manquant pour « {filename} »."
                    )
                media.append(
                    [filename, hashlib.sha256(archive.read(index)).hexdigest()]
                )
    except (OSError, zipfile.BadZipFile) as exc:
        raise ReleaseError(f"Paquet illisible : {package_path} ({exc})") from exc

    with tempfile.TemporaryDirectory() as temp_dir:
        db_path = Path(temp_dir) / "collection.db"
        db_path.write_bytes(collection_bytes)
        connection = sqlite3.connect(db_path)
        try:
            row = connection.execute("SELECT models, decks FROM col").fetchone()
            if row is None:
                raise ReleaseError(f"{package_path.name} : table col vide.")
            try:
                models = json.loads(row[0])
                decks = json.loads(row[1])
            except (TypeError, json.JSONDecodeError) as exc:
                raise ReleaseError(
                    f"{package_path.name} : métadonnées Anki invalides ({exc})."
                ) from exc
            if not isinstance(models, dict) or not isinstance(decks, dict):
                raise ReleaseError(f"{package_path.name} : métadonnées Anki inattendues.")

            canonical_models: list[dict[str, Any]] = []
            model_ids: set[str] = set()
            for model_id, model in models.items():
                if not isinstance(model, dict):
                    raise ReleaseError(f"{package_path.name} : modèle invalide ({model_id}).")
                model_ids.add(str(model_id))
                canonical = {
                    key: value
                    for key, value in model.items()
                    if key not in ("mod", "usn")
                }
                canonical_models.append(canonical)

            canonical_decks: dict[str, dict[str, Any]] = {}
            for deck_id, deck in decks.items():
                if not isinstance(deck, dict):
                    raise ReleaseError(f"{package_path.name} : deck invalide ({deck_id}).")
                canonical_decks[str(deck_id)] = {
                    "name": deck.get("name"),
                    "desc": deck.get("desc", ""),
                }

            notes: list[dict[str, Any]] = []
            nid_to_guid: dict[int, str] = {}
            for nid, guid, mid, tags, fields in connection.execute(
                "SELECT id, guid, mid, tags, flds FROM notes"
            ):
                if str(mid) not in model_ids:
                    raise ReleaseError(
                        f"{package_path.name} : la note {guid} référence un modèle inconnu."
                    )
                nid_to_guid[nid] = guid
                notes.append(
                    {
                        "guid": guid,
                        "model": str(mid),
                        "tags": sorted(str(tags).split()),
                        "fields": fields,
                    }
                )
            notes.sort(key=lambda note: (note["guid"], note["model"], note["fields"]))

            cards: list[list[Any]] = []
            for nid, did, ord_value in connection.execute(
                "SELECT nid, did, ord FROM cards"
            ):
                if nid not in nid_to_guid:
                    raise ReleaseError(f"{package_path.name} : carte orpheline.")
                if str(did) not in canonical_decks:
                    raise ReleaseError(
                        f"{package_path.name} : la carte de {nid_to_guid[nid]} référence un deck inconnu."
                    )
                cards.append([nid_to_guid[nid], int(ord_value), str(did)])
            cards.sort()
        finally:
            connection.close()

    state = {
        "format": FINGERPRINT_FORMAT,
        "models": sorted(
            canonical_models,
            key=lambda model: (str(model.get("id")), str(model.get("name"))),
        ),
        "decks": canonical_decks,
        "notes": notes,
        "cards": cards,
        "media": media,
    }
    payload = json.dumps(
        state, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    fingerprint = hashlib.sha256(payload).hexdigest()
    stats = {"notes": len(notes), "cards": len(cards), "media": len(media)}
    return fingerprint, stats


def build_manifest(repo_root: Path, packages: list[Path]) -> dict[str, Any]:
    decks: dict[str, dict[str, Any]] = {}
    assets: dict[str, str] = {}
    for package in packages:
        deck_id = package.resolve().relative_to(repo_root.resolve()).as_posix()
        asset = package.name
        if asset in assets:
            raise ReleaseError(
                f"Le nom de paquet « {asset} » est utilisé par {assets[asset]} et {deck_id} ; "
                "les assets d'une release doivent avoir des noms uniques."
            )
        assets[asset] = deck_id
        fingerprint, stats = fingerprint_package(package)
        decks[deck_id] = {
            "asset": asset,
            "fingerprint": fingerprint,
            **stats,
        }
        print(
            f"  {deck_id} : {stats['notes']} note(s), {stats['cards']} carte(s), "
            f"{stats['media']} média(s), empreinte {fingerprint[:12]}…"
        )
    return {"schemaVersion": SCHEMA_VERSION, "decks": decks}


def validate_manifest(data: Any, label: str, *, require_version: bool) -> dict[str, Any]:
    if not isinstance(data, dict) or data.get("schemaVersion") != SCHEMA_VERSION:
        raise ReleaseError(
            f"{label} : manifeste invalide (schemaVersion {SCHEMA_VERSION} attendu)."
        )
    if require_version:
        version = data.get("version")
        if not isinstance(version, str) or not SEMVER_RE.fullmatch(version):
            raise ReleaseError(f"{label} : version absente ou invalide ({version!r}).")
    decks = data.get("decks")
    if not isinstance(decks, dict) or not decks:
        raise ReleaseError(f"{label} : champ decks absent ou vide.")
    for deck_id, entry in decks.items():
        if not isinstance(deck_id, str) or not isinstance(entry, dict):
            raise ReleaseError(f"{label} : entrée de deck invalide ({deck_id!r}).")
        asset = entry.get("asset")
        if not isinstance(asset, str) or not asset:
            raise ReleaseError(f"{label} : asset manquant pour {deck_id}.")
        fingerprint = entry.get("fingerprint")
        if not isinstance(fingerprint, str) or not FINGERPRINT_RE.fullmatch(fingerprint):
            raise ReleaseError(f"{label} : empreinte invalide pour {deck_id}.")
    return data


def stats_text(entry: dict[str, Any]) -> str:
    labels = (("notes", "note"), ("cards", "carte"), ("media", "média"))
    parts: list[str] = []
    for key, label in labels:
        value = entry.get(key)
        if isinstance(value, int):
            parts.append(f"{value} {label}{'s' if value > 1 else ''}")
    return ", ".join(parts) if parts else "contenu du paquet"


def format_release_notes(
    current_decks: dict[str, Any],
    previous_decks: dict[str, Any] | None,
    added: list[str],
    updated: list[str],
    removed: list[str],
) -> str:
    initial = previous_decks is None
    if initial:
        lines = ["Release initiale des decks Anki.", "", "### Decks publiés", ""]
    else:
        lines = ["Mise à jour automatique des decks Anki.", ""]
        sections = (
            ("Nouveaux decks", added, current_decks),
            ("Decks mis à jour", updated, current_decks),
            ("Decks supprimés", removed, previous_decks or {}),
        )
        for title, deck_ids, source in sections:
            if not deck_ids:
                continue
            lines.extend([f"### {title}", ""])
            for deck_id in deck_ids:
                entry = source[deck_id]
                lines.append(f"- `{entry['asset']}` — {stats_text(entry)}")
            lines.append("")
        lines.extend(["### Decks publiés", ""])

    for deck_id in sorted(current_decks):
        entry = current_decks[deck_id]
        lines.append(f"- `{entry['asset']}` — {stats_text(entry)}")
    lines.extend(
        [
            "",
            "Tous les paquets `.apkg` de cette release sont attachés aux assets.",
            "",
        ]
    )
    return "\n".join(lines)


def build_release_plan(
    current: dict[str, Any], previous: dict[str, Any] | None
) -> dict[str, Any]:
    current_decks = current["decks"]
    if previous is None:
        added = sorted(current_decks)
        removed: list[str] = []
        updated: list[str] = []
        version = "1.0.0"
        release = True
    else:
        previous_decks = previous["decks"]
        added = sorted(set(current_decks) - set(previous_decks))
        removed = sorted(set(previous_decks) - set(current_decks))
        updated = sorted(
            deck_id
            for deck_id in set(current_decks) & set(previous_decks)
            if current_decks[deck_id]["fingerprint"]
            != previous_decks[deck_id]["fingerprint"]
        )
        match = SEMVER_RE.fullmatch(previous["version"])
        assert match is not None
        major, minor, _patch = (int(part) for part in match.groups())
        if added or removed:
            version = f"{major + 1}.0.0"
            release = True
        elif updated:
            version = f"{major}.{minor + 1}.0"
            release = True
        else:
            version = previous["version"]
            release = False

    manifest = {
        "schemaVersion": SCHEMA_VERSION,
        "version": version,
        "decks": current_decks,
    }
    notes = (
        format_release_notes(
            current_decks,
            None if previous is None else previous["decks"],
            added,
            updated,
            removed,
        )
        if release
        else ""
    )
    return {
        "release": release,
        "version": version,
        "tag": f"v{version}" if release else "",
        "added": added,
        "updated": updated,
        "removed": removed,
        "manifest": manifest,
        "notes": notes,
    }


def write_github_output(path: Path, values: dict[str, str]) -> None:
    try:
        with path.open("a", encoding="utf-8") as stream:
            for key, value in values.items():
                if "\n" in value or "\r" in value:
                    raise ReleaseError(f"Sortie GitHub invalide pour {key}.")
                stream.write(f"{key}={value}\n")
    except OSError as exc:
        raise ReleaseError(f"Impossible d'écrire les sorties GitHub ({path}) : {exc}") from exc


def cmd_build(args: argparse.Namespace) -> int:
    repo_root = Path(args.repo).resolve()
    scripts = find_build_scripts(repo_root)
    if not scripts:
        raise ReleaseError(f"Aucun script build_deck.py trouvé dans {repo_root}.")
    print(
        f"{len(scripts)} deck(s) à construire : "
        + ", ".join(script.parent.relative_to(repo_root).as_posix() for script in scripts)
    )
    run_builds(repo_root, scripts)
    packages = find_package_paths(repo_root, scripts)
    manifest = build_manifest(repo_root, packages)
    write_json(Path(args.manifest).resolve(), manifest)
    print(f"Manifeste courant écrit : {args.manifest}")
    return 0


def cmd_plan(args: argparse.Namespace) -> int:
    current_raw = load_json_file(Path(args.current), "manifeste courant")
    current = validate_manifest(current_raw, "manifeste courant", require_version=False)

    previous_arg = (args.previous or "").strip()
    previous: dict[str, Any] | None = None
    if previous_arg:
        previous_raw = load_json_file(Path(previous_arg), "manifeste précédent")
        previous = validate_manifest(
            previous_raw, "manifeste précédent", require_version=True
        )

    plan = build_release_plan(current, previous)

    if plan["release"]:
        if args.notes_file:
            notes_path = Path(args.notes_file)
            notes_path.parent.mkdir(parents=True, exist_ok=True)
            notes_path.write_text(plan["notes"], encoding="utf-8")
        if args.manifest_out:
            write_json(Path(args.manifest_out), plan["manifest"])
        print(f"Release à créer : {plan['tag']}")
        if plan["added"]:
            print("  Nouveaux decks : " + ", ".join(plan["added"]))
        if plan["updated"]:
            print("  Decks mis à jour : " + ", ".join(plan["updated"]))
        if plan["removed"]:
            print("  Decks supprimés : " + ", ".join(plan["removed"]))
    else:
        print("Aucun changement de deck : aucune release ne sera créée.")

    if args.github_output:
        write_github_output(
            Path(args.github_output),
            {
                "release": "true" if plan["release"] else "false",
                "version": plan["version"] if plan["release"] else "",
                "tag": plan["tag"],
            },
        )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Construit les decks Anki et prépare les releases."
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    build_parser = subparsers.add_parser(
        "build", help="Construit tous les decks et écrit le manifeste courant."
    )
    build_parser.add_argument(
        "--manifest", required=True, help="Chemin du manifeste courant à écrire."
    )
    build_parser.add_argument(
        "--repo",
        default=str(REPO_ROOT),
        help="Racine du dépôt (par défaut : racine de ce dépôt).",
    )
    build_parser.set_defaults(handler=cmd_build)

    plan_parser = subparsers.add_parser(
        "plan", help="Compare les manifestes et décide de la release à créer."
    )
    plan_parser.add_argument("--current", required=True, help="Manifeste courant.")
    plan_parser.add_argument(
        "--previous",
        nargs="?",
        const="",
        default="",
        help="Manifeste de la dernière release (vide ou absent = première release).",
    )
    plan_parser.add_argument(
        "--notes-file", help="Fichier où écrire les notes de release."
    )
    plan_parser.add_argument(
        "--manifest-out", help="Fichier où écrire le manifeste versionné de la release."
    )
    plan_parser.add_argument(
        "--github-output", help="Fichier de sorties GitHub Actions ($GITHUB_OUTPUT)."
    )
    plan_parser.set_defaults(handler=cmd_plan)
    return parser


def main(argv: list[str] | None = None) -> int:
    configure_console()
    args = build_parser().parse_args(argv)
    try:
        return args.handler(args)
    except ReleaseError as exc:
        print(f"ERREUR : {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
