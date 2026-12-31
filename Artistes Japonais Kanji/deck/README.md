# Artistes japonais — Kanji

Deck Anki de **26 cartes** : une carte par artiste japonais de la bibliothèque Lidarr (27 entrées Lidarr ; le doublon Casiopea est fusionné en une seule carte).

## Contenu des cartes

- **Recto** : nom de l'artiste en kanji (ou en kana quand c'est son nom japonais officiel) et collage 2×2 de ses 4 albums les plus connus.
- **Verso** : le même nom avec les furigana au-dessus des kanji uniquement, et le même collage.
- **Noms en kana** (pas de kanji officiel) : ヨルシカ, サカナクション, カシオペア, サーカス, アトラスサウンドチーム.
- **Exclus** : les artistes non japonais et les artistes japonais dont le nom officiel est en romaji (Yellow Magic Orchestra, T-SQUARE, Nujabes, haruka nakamura, GENTLE LOVE, Joji, Trooper Salute, ATLUS GAME MUSIC).

Cas particuliers :

- **細野晴臣＆イエロー・マジック・バンド**, **間宮貴子** et **東北新幹線** n'ont qu'un seul album : leur collage contient une seule pochette.
- **藤井風** inclut son album de reprises *HELP EVER HURT COVER*.
- **鈴木克崇** est représenté par quatre bandes originales de jeux auxquelles il est crédité.

## Importer ou mettre à jour

Téléchargez `artistes-japonais-kanji.apkg` depuis la [dernière release](https://github.com/Dogson/mes-decks-anki/releases/latest). Dans Anki : **Fichier → Importer** puis choisir le fichier (ou le glisser-déposer). Réimporter ce même fichier met à jour les notes existantes sans créer de doublons grâce aux identifiants stables des notes. Une carte dont l'artiste est retiré de Lidarr n'est pas supprimée automatiquement de la collection Anki.

Le paquet n'est pas suivi dans Git : il est reconstruit automatiquement et publié en asset de release.

## Régénérer le deck

Depuis le dossier parent `Artistes Japonais Kanji` :

```powershell
uv run build_deck.py
```

La commande installe automatiquement ses dépendances si besoin, lit les identifiants Lidarr depuis les variables d'environnement (`LIDARR_URL` et `LIDARR_API_KEY`) ou à défaut depuis le fichier `.env` du dossier parent (modèle dans `.env.example`), récupère les artistes dans Lidarr, vérifie que chacun est classé dans `data/artists.json`, reconstruit les collages et écrit le paquet Anki dans `deck/`. `uv run build_deck.py --check` effectue les mêmes vérifications sans écrire de fichier.

Si un nouvel artiste Lidarr n'est pas classé, la commande s'arrête en l'indiquant : compléter `artists` (pour créer une carte) ou `excludedLidarrArtists` (pour l'ignorer) dans `data/artists.json`, puis relancer la commande. En CI, le script `.github/scripts/sync_artists.py` classe automatiquement les nouveaux artistes via l'API OpenCode Console avant le build. Les pochettes sources sont dans `assets/covers/` (Apple Music, Cover Art Archive, Discogs) et peuvent être retéléchargées depuis leur `sourceUrl` si elles manquent.

## Fichiers

- `README.md` : cette notice.
- `artistes-japonais-kanji.apkg` : paquet Anki généré localement dans ce dossier (ignoré par Git) et publié en asset de release.

Le script `build_deck.py`, le manifeste `data/artists.json` et les pochettes `assets/covers/` se trouvent dans le dossier parent.
