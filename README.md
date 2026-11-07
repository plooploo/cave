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
tag `v*` : `git tag v1.2 && git push --tags` publie une nouvelle release.

## Au quotidien

- Bouton **+** : ajouter un vin. Sur téléphone, « Photo » ouvre l'appareil photo et la fiche
  se remplit toute seule si une clé API est renseignée.
- **J'ouvre** : retire une bouteille du stock et l'inscrit au journal (date, note, commentaire).
- **Ce soir** : choisis le plat, la cave propose en commençant par ce qui doit partir.
- **Horizon** : toutes les fenêtres de garde sur une frise, avec l'année en cours.
- **Lot de photos** : plusieurs étiquettes d'un coup (galerie du téléphone). Chaque photo est lue,
  les doublons sont regroupés en quantité, tu vérifies puis tu ajoutes tout.
- **Cave** : bouton « Compact » pour une ligne par vin ; filtre et tri par classe (1 quotidien … 5 grand cru).
- Filtre de lieu en haut (Partout / Maison / …). Mode sombre automatique ou forcé dans les réglages.

Sur un téléphone connecté au même wifi que l'ordinateur qui fait tourner le serveur :
l'adresse à taper s'affiche dans le terminal au lancement (du type `http://192.168.1.xx:8766/`).
Pas de mot de passe : réservé au réseau local. Astuce : ajouter `http://…:8766/#ajouter` à
l'écran d'accueil du téléphone ouvre directement la fiche d'ajout.

## Clé API (reconnaissance photo)

Une clé Anthropic s'obtient sur https://console.anthropic.com/ (compte + quelques euros de crédit).
Compter 2 à 5 centimes par photo. La clé se saisit à la première ouverture ou dans ⚙ Réglages ;
elle est stockée dans `config.json` sur l'ordinateur, jamais envoyée au navigateur, et ignorée
par git. Sans clé, tout fonctionne en saisie manuelle.

Le bouton « Compléter avec l'IA » dans une fiche marche aussi sans photo, à partir du nom et
du millésime tapés : pratique pour obtenir une fenêtre de garde et des accords.

## Données et sauvegarde

- Tout est dans `data.json` (vins, stock par lieu, journal) et `photos/`. Ces fichiers sont
  propres à chaque installation et ignorés par git.
- ⚙ Réglages → « Exporter » produit un fichier JSON de sauvegarde ; « Importer » le restaure
  (aussi proposé sur l'écran de bienvenue pour reprendre une cave existante).
- Le navigateur garde une copie de secours (localStorage).

## Fenêtre de garde

Chaque vin a une fenêtre « à boire entre X et Y ». C'est une estimation (de l'IA ou la tienne),
modifiable dans la fiche. Les statuts : à garder, à point, à boire vite (fenêtre qui se ferme
l'an prochain), à boire sans attendre (fenêtre passée).
