# Cave

Outil local pour gérer une cave à vins : ce qu'on a, où, ce qu'il faut boire en priorité,
quoi ouvrir selon le plat, et un journal des bouteilles bues. Les photos d'étiquettes
remplissent les fiches toutes seules (via l'API Claude, optionnel).

## Installer sans rien configurer (exécutable)

Dans l'onglet **Releases** du dépôt GitHub, télécharger `Cave-Windows.zip` ou `Cave-Mac.zip`,
décompresser, et double-cliquer sur `Cave` (ou `Cave.exe`). Une fenêtre noire s'ouvre (c'est le
serveur, la laisser ouverte) puis le navigateur affiche la cave. Fermer la fenêtre noire arrête l'appli.
Les données (`data.json`, `photos/`, `config.json`) se créent à côté de l'exécutable : mettre `Cave`
dans un dossier à lui, pas en vrac dans Téléchargements.

Premier lancement, l'ordinateur se méfie d'un programme inconnu :
- **Windows** : « Windows a protégé votre PC » → *Informations complémentaires* → *Exécuter quand même*.
- **Mac** : clic droit sur `Cave` → *Ouvrir*. Si ça ne suffit pas : Réglages Système → Confidentialité et
  sécurité → bouton *Ouvrir quand même* en bas, puis relancer. À faire une seule fois.
  La version Mac est compilée pour les Mac Apple Silicon (depuis 2020) ; sur un Mac Intel, passer
  par la méthode ci-dessous (Python est déjà installé sur Mac).

### Mises à jour

À partir de la version 2.2, l'exécutable se met à jour seul : au lancement, il regarde s'il existe une release
plus récente, la télécharge, l'essaie, prend sa place et se relance. S'il reste ouvert plusieurs jours, une barre
« Mettre à jour » apparaît dans la page. Sans internet, il démarre normalement. Seul le fichier `Cave` est remplacé :
la cave, les photos et les réglages ne bougent pas. La version installée est dans Réglages → Général.

Depuis une version plus ancienne (2.1 ou avant), une dernière mise à jour à la main : fermer Cave, télécharger le zip,
et remplacer l'ancien `Cave` par le nouveau **dans le même dossier**, à côté de `data.json`.

## Installer depuis les sources (5 minutes)

1. Installer Python 3 si besoin : https://www.python.org/downloads/
   (sur Windows, cocher « Add python to PATH » pendant l'installation ; sur Mac il est déjà là).
2. Récupérer le dossier : `git clone <adresse du repo>` ou télécharger le zip et le décompresser.
3. Lancer :
   - Mac : double-clic sur `start.command` (la première fois, clic droit → Ouvrir si macOS bloque).
   - Windows : double-clic sur `start.bat`.
   - Ou dans un terminal : `python3 server.py`.
4. Le navigateur s'ouvre sur http://127.0.0.1:8766/ et un écran de bienvenue demande :
   le nom de la cave, les lieux de rangement, et (optionnel) une clé API Anthropic.

C'est tout. Chaque personne qui installe l'appli a sa propre cave, ses données restent
sur son ordinateur.

Les exécutables sont construits par GitHub Actions (`.github/workflows/build.yml`) à chaque
tag `v*`. Pour publier : augmenter `VERSION` dans `maj.py`, committer, puis `git tag v2.3 && git push origin v2.3`
(le tag doit correspondre à `VERSION`). Toutes les caves installées reçoivent alors cette version au lancement suivant.
`python3 test_maj.py`, après un build, essaie une vraie mise à jour en local.

## Fichiers locaux (jamais sur git)

`data.json` (cave et journal), `photos/`, `config.json` (clé API, modèle du sommelier),
`catalogue/` et `catalogue.json` (catalogue du caviste).

## Au quotidien

- **Ajouter** : une étiquette en photo (la fiche se remplit toute seule si une clé API est renseignée),
  plusieurs photos, un tableau Excel, ou à la main.
- **J'ouvre** : retire une bouteille du stock et l'inscrit au journal (date, note, commentaire). « Annuler » reste proposé quelques secondes.
- **Fiche** : cliquer sur un vin ouvre sa fiche à lire, avec le stock par lieu à ajuster ; « Modifier » ouvre la saisie. La taille de la bouteille y figure
  (75 cl si rien n'est précisé) ; magnums et demi-bouteilles sont signalés dans la cave et comptés à part.
- **Journal** : les bouteilles ouvertes dans l'année, mois par mois, avec ta note et ton mot (« Noter » ou « Modifier » pour les compléter après coup, ou pour remettre une bouteille en cave).
- **Ce soir** : l'écran d'accueil. Choisis le plat et l'occasion, la cave propose trois bouteilles (la plus urgente qui va avec, la plus belle, une pour changer) avec une description, pourquoi maintenant et comment la servir. Les descriptions sont écrites une fois par l'IA (environ 15 centimes pour 25 vins) et gardées dans chaque fiche.
- **Horizon** : les fenêtres de garde sur une frise, rangées par état (à boire maintenant, à point, à laisser dormir) ; la partie passée de chaque barre est estompée.
- **Plusieurs photos** (dans « Ajouter ») : une par bouteille, ou le recto et le verso quand le nom est d'un côté et
  le millésime de l'autre. Chaque photo est lue, puis l'IA rapproche celles qui vont ensemble : un recto et son verso font
  une seule bouteille, deux rectos identiques en font deux. « Séparer » défait un rapprochement, « Répartir » range les
  bouteilles d'un même vin dans plusieurs lieux. Tu vérifies puis tu ajoutes tout.
- **Importer un tableau Excel** (dans « Ajouter », dans Réglages, ou dès l'écran de bienvenue) : un fichier .xlsx, .ods ou .csv, une ligne par vin. L'appli devine les colonnes (nom, domaine, appellation, millésime, quantité, lieu, garde, prix, commentaire…), on corrige si besoin ; les titres de section du tableau (« BORDEAUX », « ROUGES ») servent d'indices et les lignes identiques sont additionnées. Avec une clé API, deux chemins : « Laisser l'IA lire le tableau » (elle lit les lignes brutes, même en vrac, et en tire les vins ; les lignes non reprises sont listées) ou « Utiliser mes colonnes » puis l'IA vérifie chaque vin (environ 1 centime par vin ou par ligne) et complète région, cépages, garde et accords. L'écran suivant sépare les vins **reconnus** de ceux **à vérifier** (vin pas reconnu, millésime ou quantité absents, nom douteux), avec le numéro de ligne du tableau. Les anciens fichiers .xls sont à réenregistrer en .xlsx.
- **La cave** : un rond par bouteille, en trois groupes (à boire maintenant, à point, à laisser dormir) sur lesquels on clique pour filtrer ; dessous, les bouteilles en étagères ou en liste, rangées par région, état, classe ou millésime. Trois couleurs seulement : bordeaux pour les rouges, jaune pour les blancs et les bulles, rose pour les rosés.
- **Sommelier** : une conversation avec un sommelier qui connaît ta cave (stock, gardes, journal, catalogue du caviste). À gauche, tes conversations précédentes, gardées dans le navigateur, et ce qu'il sait de toi. Dans ses réponses, les vins de ta cave sont cliquables et apparaissent dessous avec un bouton « J'ouvre » ; il propose des relances. Il cherche sur le web quand un prix ou une disponibilité compte.
- **Catalogue du caviste** (Réglages) : le site cagc.fr demande une connexion avec reCAPTCHA, l'appli
  ne peut pas le lire seule. Glisse une fois le bouton « Envoyer à la cave » dans la barre de favoris
  du navigateur ; ensuite, connecté sur cagc.fr, page « Tous les vins », un clic sur ce favori parcourt
  toutes les pages et envoie vins, prix et promos à l'appli. Plan B : Fichier → Enregistrer la page,
  puis « Importer une page ». Le sommelier s'en sert comme d'une source parmi d'autres.
- Filtre de lieu en haut (Partout / Maison / …). Mode sombre automatique ou forcé dans les réglages.

Sur un téléphone connecté au même wifi que l'ordinateur qui fait tourner le serveur :
l'adresse à taper s'affiche dans le terminal au lancement (du type `http://192.168.1.xx:8766/`).
Pas de mot de passe : réservé au réseau local. Astuce : ajouter `http://…:8766/#ajouter` à
l'écran d'accueil du téléphone ouvre directement la fiche d'ajout.

## Clé API (reconnaissance photo)

Une clé Anthropic s'obtient sur https://console.anthropic.com/ (compte + quelques euros de crédit).
Compter 2 à 5 centimes par photo, plus quelques centimes par import pour rapprocher les photos. La clé se saisit à la première ouverture ou dans Réglages ;
elle est stockée dans `config.json` sur l'ordinateur, jamais envoyée au navigateur, et ignorée
par git. Sans clé, tout fonctionne en saisie manuelle.

Modèle : Claude Opus 5.6 partout par défaut. Pour le sommelier, `"chat_model": "claude-sonnet-5-6"`
dans `config.json` donne des réponses deux fois moins chères et plus rapides, un peu moins fines.
Le catalogue du caviste n'est joint que sur une demande d'achat explicite (« acheter », « budget 100 € »…) :
environ 25 centimes la première fois avec Opus, 12 avec Sonnet, puis nettement moins dans les 5 minutes.

Le bouton « Compléter avec l'IA » dans une fiche marche aussi sans photo, à partir du nom et
du millésime tapés : pratique pour obtenir une fenêtre de garde et des accords.

## Données et sauvegarde

- Tout est dans `data.json` (vins, stock par lieu, journal) et `photos/`. Ces fichiers sont
  propres à chaque installation et ignorés par git.
- Réglages → « Exporter » produit un fichier JSON de sauvegarde ; « Reprendre une sauvegarde » le restaure
  (aussi proposé sur l'écran de bienvenue pour reprendre une cave existante).
- Le navigateur garde une copie de secours (localStorage).

## Fenêtre de garde

Chaque vin a une fenêtre « à boire entre X et Y ». C'est une estimation (de l'IA ou la tienne),
modifiable dans la fiche. Les statuts : à laisser dormir, à point, à boire maintenant
(fenêtre passée ou qui se ferme avant la fin de l'an prochain).
