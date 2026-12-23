# urbandata-fr

Outils Python pour chercher et télécharger des données ouvertes françaises utiles à l'analyse urbaine :

- [transport.data.gouv.fr](https://transport.data.gouv.fr), le point d'accès national (PAN) aux données de transport (classe `TransportDataGouv`, et la ligne de commande) ;
- le [service de téléchargement de la Géoplateforme](https://data.geopf.fr/telechargement/capabilities) de l'IGN : BD TOPO, ADMIN EXPRESS et les autres produits téléchargeables (classe `Geoplateforme`) ;
- les jeux de données de [data.gouv.fr](https://www.data.gouv.fr) : BAAC, registre de preuve de covoiturage… (classe `DataGouv`).

Chaque fournisseur a la même interface : `search(...)` renvoie un DataFrame, une ligne par fichier téléchargeable, et `download(dossier, ...)` télécharge les lignes d'une recherche.

Pour transport.data.gouv.fr, le paquet permet :

- de chercher des ressources par AOM (autorité organisatrice de la mobilité), département, région, type de jeu de données, format ou titre ;
- de ne garder que la version la plus récente de chaque ressource ;
- de télécharger les ressources en parallèle, en reprenant là où un téléchargement précédent s'est arrêté ;
- d'interroger l'API des AOM par code INSEE de commune, par coordonnées ou par département.

## Installation

Le projet utilise [pixi](https://pixi.sh) :

```bash
git clone https://github.com/chourmo/urbandata-fr
cd urbandata-fr
pixi install
```

## Utilisation en ligne de commande

Les commandes se lancent depuis le dossier du projet.

Voir, sans télécharger, les GTFS les plus récents des AOM des Bouches-du-Rhône :

```bash
pixi run urbandata-fr --aom-departement 13 --format GTFS --last --dry-run
```

Télécharger ces fichiers dans le dossier `gtfs/` :

```bash
pixi run urbandata-fr --aom-departement 13 --format GTFS --last --output-dir gtfs
```

Les fichiers déjà présents ne sont pas retéléchargés, sauf avec `--overwrite`.

Principales options :

| Option | Rôle |
|---|---|
| `--aom` | AOM par SIREN, code INSEE de sa commune principale ou nom, accents facultatifs (répétable) |
| `--aom-departement` | AOM d'un département (répétable) |
| `--region` | région, par code INSEE ou par nom, par exemple `Bretagne` |
| `--type` | type de jeu de données (par défaut `public-transit` ; `all` pour tous) |
| `--format` | format de fichier, par exemple `GTFS`, `NeTEx`, `GeoJSON` |
| `--resource-type` | type de ressource, par exemple `main` ou `documentation` |
| `--dataset` | identifiant, slug ou texte du titre du jeu de données |
| `--title` | texte du titre de la ressource |
| `--last` | ne garder que la ressource la plus récente par jeu, type et format |
| `--realtime` | garder les flux temps réel (GTFS-RT, GBFS, SIRI), exclus par défaut |
| `--unavailable` | garder les ressources signalées comme indisponibles, exclues par défaut |
| `--dry-run` | afficher les ressources sans les télécharger |
| `--output-dir` | dossier de destination (par défaut `downloads`) |
| `--list-filters`, `--list-aoms`, `--list-types`, `--list-formats` | lister les valeurs possibles des filtres |

La liste complète s'affiche avec `pixi run urbandata-fr --help`.

## Utilisation en Python

```python
from urbandata_fr import TransportDataGouv

api = TransportDataGouv()

# Chercher : un DataFrame, une ligne par ressource
gtfs = api.search(region="Bretagne", format="GTFS", latest=True)

# Télécharger le résultat d'une recherche, éventuellement filtré
paths = api.download("data", resources=gtfs)

# Ou chercher et télécharger en une étape
paths = api.download("data", aom="Île-de-France Mobilités", format="GTFS")

# AOM
api.aom_of_commune("13055")          # par code INSEE de commune
api.aom_at(5.37, 43.30)              # par coordonnées (longitude, latitude)
api.aoms_in_departement(["2A", "2B"])
```

`download` fonctionne aussi dans un notebook. Dans du code asynchrone, utiliser `await api.download_async(...)`.

Un téléchargement interrompu ne laisse pas de fichier incomplet : les données sont écrites dans un fichier `.part`, renommé à la fin.

## Produits de l'IGN (Géoplateforme)

```python
from urbandata_fr import Geoplateforme

ign = Geoplateforme()
ign.products()          # produits téléchargeables : BDTOPO, ADMIN-EXPRESS-COG...
ign.zones("BDTOPO")     # zones d'un produit : D013, R93, FXX...

# Dernière édition de la BD TOPO de la région 93, tous thèmes, en GeoPackage
bdtopo = ign.search("BDTOPO", zone="R93", format="GPKG", title="TOUSTHEMES", latest=True)

# Téléchargement et extraction dans un dossier par édition
edition = bdtopo["edition"].iloc[0]          # par exemple "2026-09-15"
paths = ign.download(f"bdtopo_r93/{edition}", resources=bdtopo)
```

`search` renvoie une ligne par fichier, avec l'édition (date ISO), la taille et l'empreinte MD5 publiées par l'IGN. Critères : `zone`, `format`, `title` (texte contenu dans le nom de l'entrée, par exemple `TOUSTHEMES` ou `TRANSPORT` pour la BD TOPO), `edition` (date ou début de date, par exemple `"2026"`) et `latest` (dernière édition de chaque zone, format et série ; une série est le nom de l'entrée sans numéro de version ni date).

`download` :

- vérifie la taille et l'empreinte de chaque archive ; un téléchargement interrompu reprend là où il s'est arrêté au prochain appel (fichier `.part` gardé) ;
- extrait les archives 7z : les GeoPackage côte à côte dans le dossier, la documentation (`*.pdf`, `*.xml`, `*.html`) dans son sous-dossier `_docs`, puis supprime l'archive ; motifs modifiables avec `data` et `docs`, extraction désactivée avec `extract=False` ;
- ne retélécharge pas une archive dont les fichiers sont déjà extraits avec la bonne taille : il ne lit que l'en-tête de l'archive distante (quelques dizaines de Ko).

La structure des archives dépend de la zone : la BD TOPO d'une région contient un seul GeoPackage, celle d'un territoire comme Saint-Pierre-et-Miquelon un GeoPackage par couche.

## Jeux de données de data.gouv.fr

```python
from urbandata_fr import DataGouv

dg = DataGouv()
dg.search_datasets("accidents corporels", organization="Ministère de l'intérieur")

# Fichiers de la dernière édition des BAAC (identifiant ou slug du jeu)
baac = dg.search("53698f4ca3a729239d2036df", latest=True)

# Un sous-dossier par édition : baac/2025/...
paths = dg.download("baac", resources=baac, by_edition=True)
```

`search` renvoie une ligne par fichier (ressource) du jeu, avec sa taille et son empreinte (SHA-1 le plus souvent), vérifiées après le téléchargement. L'édition de chaque fichier est la date ISO écrite dans son titre ou son nom de fichier : `2025` pour `Usagers_2025.csv`, `2026-11` pour `2026-11.csv` ; la date la plus précise l'emporte, et un titre avec deux dates différentes (« de 2005 à 2010 ») n'a pas d'édition. Critères : `title`, `exclude_title` (fichiers dont le titre contient ce texte écartés), `format`, `type` (`main` par défaut, `None` pour tous), `edition` et `latest` (fichiers de l'édition la plus récente).

Les fichiers prennent le nom de leur titre quand c'est un nom de fichier, sinon celui de leur URL.

## Options communes de téléchargement

- `by_edition=True` range chaque fichier dans un sous-dossier nommé par son édition (`2025`, `2026-11`, `2026-03-15`), comme les éditions d'un catalogue cataloghelpers ; une ressource sans édition est refusée.
- Deux ressources qui seraient écrites dans le même fichier sont refusées avant tout téléchargement.

## Synchronisation avec un catalogue cataloghelpers

Un jeu Sources d'un catalogue [cataloghelpers](https://github.com/chourmo/cataloghelpers) décrit son téléchargement dans la clé `download` de son `metadata.yaml` :

```yaml
download:
  provider: geoplateforme      # geoplateforme ou datagouv
  search: {product: BDTOPO, zone: R93, format: GPKG, title: TOUSTHEMES}
  options: {extract: true}     # facultatif : arguments de download
```

`search` reçoit les arguments de la méthode `search` du fournisseur, `options` ceux de son `download` (sauf `by_edition` et `strict`, fixés par `sync`). `validate_download(config)` liste les problèmes d'une configuration.

```python
from urbandata_fr import sync

dataset = catalog.dataset("BDTOPO", "Sources", "bdtopo_r93")
sync(dataset)                   # à blanc : fichiers des éditions à télécharger, avec leur taille
sync(dataset, apply=True)       # télécharge
sync(dataset, since="2024")     # complète aussi l'historique depuis 2024
```

`sync` ne télécharge que les éditions publiées plus récentes que la dernière édition du jeu (la dernière publiée si le jeu est vide) : une édition supprimée par la purge de cataloghelpers n'est pas retéléchargée. Chaque édition est téléchargée dans un dossier caché `_<édition>.download` du jeu, renommé `<édition>` une fois tous ses fichiers présents et vérifiés ; un téléchargement interrompu reprend au prochain appel, et `urbandata_fr.sync.clean(dataset)` supprime ces dossiers.

urbandata-fr n'importe pas cataloghelpers : `sync` n'utilise que `path`, `metadata()` et `editions()` du jeu. Les fichiers sans édition (par exemple les données agrégées « de 2005 à 2010 » des BAAC) sont laissés de côté, et transport.data.gouv.fr n'est pas encore pris en charge (les GTFS sont rangés par semaine).

## Conversion en Parquet

`convert` écrit un fichier CSV, Shapefile ou GeoJSON en Parquet (GeoParquet pour les données géographiques), au plus près de la source : mêmes colonnes, mêmes noms, mêmes valeurs. Seul le stockage est optimisé : types choisis d'après les valeurs, compression ZSTD (niveau 9) et row groups de 100 000 lignes. Les corrections et harmonisations relèvent des librairies de domaine.

```python
from urbandata_fr import convert, infer_types

convert("bpe18_ensemble_xy.zip", "bpe.parquet", edition="2018")   # fichier zippé, lu sans extraction
convert("communes.zip", "communes.parquet", member="dir/communes.shp")  # archive à plusieurs fichiers
convert("trajets.csv", "trajets.parquet", types={"code_insee": "string"})  # types imposés
infer_types("trajets.csv")      # types que convert donnerait aux colonnes d'un CSV
```

- CSV : séparateur (`;`, `,`, tabulation, `|`) et encodage (UTF-8, sinon cp1252) détectés ; lecture en flux, en deux passes (types, puis écriture), donc en mémoire bornée quelle que soit la taille du fichier. Une colonne est du texte sauf si toutes ses valeurs sont des entiers (type le plus petit possible), des décimaux, des dates ISO ou des dates-heures ISO (en UTC si chaque valeur a un décalage horaire). Les valeurs à zéro initial (`01`, `0123`) et les entiers trop grands gardent la colonne en texte, comme les codes. Les champs vides sont des valeurs manquantes.
- Un code sans zéro initial (codes INSEE d'un fichier régional, SIREN…) est lu comme un entier : imposer `types={"colonne": "string"}` pour garder le même schéma d'une édition à l'autre.
- Shapefile et GeoJSON : lus avec geopandas (pyogrio), système de coordonnées d'origine conservé.
- Le fichier est écrit sous un nom caché (`_<nom>.part`), puis renommé une fois complet ; il contient le bloc de provenance de [provenancehelpers](https://github.com/chourmo/provenancehelpers) (nom du fichier source, jamais son dossier ; édition et jeu si donnés ; séparateur, encodage et types imposés).
- Les fichiers Excel viendront plus tard (feuilles, en-têtes et plages à paramétrer).

## Token d'API

Pour transport.data.gouv.fr, le token est facultatif. Il s'obtient dans l'[espace réutilisateur](https://transport.data.gouv.fr/espace_reutilisateur) de transport.data.gouv.fr et se transmet avec `--token` ou `TransportDataGouv(token=...)`.

## Développement

```bash
pixi run test                     # tests, sans réseau
pixi run pytest -m network        # tests qui interrogent les vraies API
pixi run lint                     # vérification avec ruff
pixi run format                   # formatage avec ruff
```

## Licence

MIT
