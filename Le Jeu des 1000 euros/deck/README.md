# Le jeu des 1000 euros

Deck Anki généré depuis la liste de questions-réponses du Jeu des 1000 euros : [questions-reponses.json](https://github.com/Dogson/1000-euros-transcript/blob/master/output/questions-reponses.json).

Le nombre de cartes évolue avec la source ; chaque release publie un deck reconstruit à partir de la dernière version disponible (lors de la dernière vérification manuelle : 8 771 cartes, à partir de 8 874 entrées dont 103 doublons exacts ignorés).

## Contenu des cartes

- **Recto** : pastille colorée du type de question, puis la question.
- **Verso** : la même pastille, la question et la réponse.
- **Pastilles** : fond uni bleu, blanc ou rouge ; dégradés ambre → orange pour banco et violet → fuchsia pour super.
- Aucune date, aucun nom d'épisode ni aucune autre métadonnée n'apparaît sur les cartes.
- Chaque note porte aussi le tag Anki natif `bleu`, `blanc`, `rouge`, `banco` ou `super` pour filtrer dans le navigateur.
- Les paires question/réponse strictement identiques ne donnent qu'une carte (la première occurrence et son tag sont conservés). Les questions identiques avec une réponse différente restent des cartes distinctes.

## Importer ou mettre à jour

Téléchargez `le-jeu-des-1000-euros.apkg` depuis la [dernière release](https://github.com/Dogson/mes-decks-anki/releases/latest). Dans Anki : **Fichier → Importer** puis choisir le fichier (ou le glisser-déposer). Réimporter ce même fichier met à jour les notes existantes sans créer de doublons grâce aux identifiants stables dérivés du couple question/réponse. Une question retirée de la source n'est pas supprimée automatiquement de la collection Anki.

Le paquet n'est pas suivi dans Git : il est reconstruit automatiquement et publié en asset de release.

## Régénérer le deck

Depuis le dossier parent `Le Jeu des 1000 euros` :

```powershell
uv run build_deck.py
```

La commande télécharge la source, vérifie les types de questions, dédoublonne les paires identiques et écrit le paquet Anki dans `deck/`. `uv run build_deck.py --check` effectue les mêmes vérifications sans écrire de fichier. `uv run build_deck.py --input chemin\vers\questions-reponses.json` lit un fichier local à la place de la source en ligne.

Un type de question inconnu (autre que Bleu, Blanche, Rouge, Banco ou Super Banco) arrête la génération avec un message explicite.

## Fichiers

- `README.md` : cette notice.
- `le-jeu-des-1000-euros.apkg` : paquet Anki généré localement dans ce dossier (ignoré par Git) et publié en asset de release.

Le script `build_deck.py` se trouve dans le dossier parent.
