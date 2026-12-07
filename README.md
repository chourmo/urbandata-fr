# urbandata-fr

Outils Python pour chercher et télécharger les données ouvertes de [transport.data.gouv.fr](https://transport.data.gouv.fr), le point d'accès national (PAN) aux données de transport.

Le paquet permet :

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

## Token d'API

Le token est facultatif. Il s'obtient dans l'[espace réutilisateur](https://transport.data.gouv.fr/espace_reutilisateur) de transport.data.gouv.fr et se transmet avec `--token` ou `TransportDataGouv(token=...)`.

## Développement

```bash
pixi run test                     # tests, sans réseau
pixi run pytest -m network        # tests qui interrogent les vraies API
pixi run lint                     # vérification avec ruff
pixi run format                   # formatage avec ruff
```

## Licence

MIT
