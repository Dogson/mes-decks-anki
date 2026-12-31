# Le jeu des 1000 euros

Deck Anki généré depuis la liste de questions-réponses du Jeu des 1000 euros : [questions-reponses.json](https://github.com/Dogson/1000-euros-transcript/blob/master/output/questions-reponses.json).

Dernière génération : **8 771 cartes** (3 636 bleu, 2 416 blanc, 1 214 rouge, 920 banco, 585 super), à partir de 8 874 entrées dont 103 doublons exacts ignorés. Ces chiffres évoluent avec la source.

## Contenu des cartes

- **Recto** : pastille colorée du type de question, puis la question.
- **Verso** : la même pastille, la question et la réponse.
- **Pastilles** : fond uni bleu, blanc ou rouge ; dégradés ambre → orange pour banco et violet → fuchsia pour super.
- Aucune date, aucun nom d'épisode ni aucune autre métadonnée n'apparaît sur les cartes.
- Chaque note porte aussi le tag Anki natif `bleu`, `blanc`, `rouge`, `banco` ou `super` pour filtrer dans le navigateur.
- Les paires question/réponse strictement identiques ne donnent qu'une carte (la première occurrence et son tag sont conservés). Les questions identiques avec une réponse différente restent des cartes distinctes.

## Importer ou mettre à jour

Dans Anki : **Fichier → Importer** puis choisir `le-jeu-des-1000-euros.apkg` (ou glisser-déposer le fichier). Réimporter ce même fichier met à jour les notes existantes sans créer de doublons grâce aux identifiants stables dérivés du couple question/réponse. Une question retirée de la source n'est pas supprimée automatiquement de la collection Anki.

## Régénérer le deck

Depuis le dossier parent `Le Jeu des 1000 euros` :

```powershell
uv run build_deck.py
```

La commande télécharge la source, vérifie les types de questions, dédoublonne les paires identiques et écrit le paquet Anki dans `deck/`. `uv run build_deck.py --check` effectue les mêmes vérifications sans écrire de fichier. `uv run build_deck.py --input chemin\vers\questions-reponses.json` lit un fichier local à la place de la source en ligne.

Un type de question inconnu (autre que Bleu, Blanche, Rouge, Banco ou Super Banco) arrête la génération avec un message explicite.

## Fichiers

- `le-jeu-des-1000-euros.apkg` : paquet Anki à importer.
- `README.md` : cette notice.

Le script `build_deck.py` se trouve dans le dossier parent.
