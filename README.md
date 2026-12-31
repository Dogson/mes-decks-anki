# mes-decks-anki

Decks Anki personnels, reconstruits automatiquement et publiés en assets de release.

## Télécharger les decks

Les paquets `.apkg` sont disponibles dans la [dernière release](../../releases/latest) :

- `artistes-japonais-kanji.apkg` — [Artistes japonais — Kanji](Artistes%20Japonais%20Kanji/deck/README.md)
- `le-jeu-des-1000-euros.apkg` — [Le jeu des 1000 euros](Le%20Jeu%20des%201000%20euros/deck/README.md)

Chaque release contient **tous les decks** et un fichier `manifest.json` (empreintes des decks publiés).

## Releases automatiques

Le workflow [`.github/workflows/rebuild-decks.yml`](.github/workflows/rebuild-decks.yml) tourne tous les jours à 04:17 UTC (et peut être lancé manuellement) :

- il classe automatiquement les nouveaux artistes Lidarr dans `Artistes Japonais Kanji/data/artists.json` via l'API OpenCode Console, puis commite les fiches et pochettes sur `develop` ;
- il reconstruit chaque deck à partir des dossiers contenant un `build_deck.py` ;
- il compare l'empreinte sémantique des paquets à celle de la dernière release ;
- si rien n'a changé, aucune release n'est créée ;
- si un deck existant change, la version mineure est incrémentée (`v1.0.0` → `v1.1.0`) ;
- si un deck est ajouté ou supprimé, la version majeure est incrémentée (`v1.1.0` → `v2.0.0`).

Les `.apkg` ne sont pas suivis dans Git. Le workflow nécessite les secrets de dépôt `TS_OAUTH_CLIENT_ID`, `TS_OAUTH_SECRET`, `LIDARR_API_KEY` et `OPENCODE_API_KEY` (clé de service OpenCode Console avec accès aux modèles), ainsi que les variables `OPENCODE_MODEL` (et éventuellement `OPENCODE_PROVIDER` et `LIDARR_URL`) pour joindre Lidarr via Tailscale et classer les nouveaux artistes.

## Régénérer localement

Chaque deck se reconstruit depuis son dossier avec `uv` :

```powershell
cd "Artistes Japonais Kanji"; uv run build_deck.py
cd "Le Jeu des 1000 euros"; uv run build_deck.py
```

Voir les README de chaque deck pour les détails ([Artistes japonais — Kanji](Artistes%20Japonais%20Kanji/deck/README.md), [Le jeu des 1000 euros](Le%20Jeu%20des%201000%20euros/deck/README.md)).
