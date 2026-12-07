# urbandata-fr

Outils Python pour lister et télécharger les données ouvertes de [transport.data.gouv.fr](https://transport.data.gouv.fr), le point d'accès national (PAN) aux données de transport.

Le paquet permet :

- de charger la liste des jeux de données du PAN et de filtrer leurs ressources par AOM, type de données, format ou titre ;
- de télécharger les ressources retenues en parallèle ;
- d'interroger l'API des AOM (autorités organisatrices de la mobilité) par code INSEE, coordonnées ou département.

## Installation

Le projet utilise [pixi](https://pixi.sh) :

```bash
git clone https://github.com/chourmo/urbandata-fr
cd urbandata-fr
pixi install
```

## Utilisation en ligne de commande

Les commandes se lancent depuis le dossier du projet.

Lister les AOM, types de données et formats disponibles :

```bash
pixi run python -m urbandata_fr.cli --list-filters
```

Voir, sans télécharger, les GTFS les plus récents des AOM des Bouches-du-Rhône :

```bash
pixi run python -m urbandata_fr.cli --aom-departement 13 --format GTFS --last --dry-run
```

Télécharger ces fichiers dans le dossier `gtfs/` :

```bash
pixi run python -m urbandata_fr.cli --aom-departement 13 --format GTFS --last --output-dir gtfs
```

Principales options :

| Option | Rôle |
|---|---|
| `--aom` | AOM par SIREN ou par nom (répétable) |
| `--aom-departement` | AOM d'un département (répétable) |
| `--data-type` | type de ressource, par exemple `public-transit` (répétable) |
| `--format` | format de fichier, par exemple `GTFS`, `NeTEx`, `GeoJSON` |
| `--contains` | texte contenu dans le titre du jeu de données |
| `--last` | ne garder que la ressource la plus récente par jeu, type et format |
| `--dry-run` | afficher les ressources sans les télécharger |
| `--output-dir` | dossier de destination (par défaut `downloads`) |
| `--concurrency` | nombre de téléchargements simultanés (par défaut 5) |
| `--token` | token de l'API, facultatif |

La liste complète s'affiche avec `pixi run python -m urbandata_fr.cli --help`.

## Utilisation en Python

Le paquet s'importe sous le nom `urbandata_fr`.

Sélectionner des ressources :

```python
from urbandata_fr import select_resources_sync

resources = select_resources_sync(
    aoms="Île-de-France Mobilités",
    resource_formats=["GTFS"],
    last_only=True,
)
for item in resources:
    print(item.dataset_title, item.resource_format, item.url)
```

Rechercher des AOM :

```python
from urbandata_fr import AomDatasetCollection

client = AomDatasetCollection()
aom = client.by_insee_sync("13055")
aoms_13 = client.by_departement_list_sync(["13"])
```

Les méthodes existent en version asynchrone (`by_insee`, `select_resources`…) et en version synchrone, suffixée par `_sync`, pour les scripts et les notebooks.

## Token d'API

Le token est facultatif. Il s'obtient dans l'[espace réutilisateur](https://transport.data.gouv.fr/espace_reutilisateur) de transport.data.gouv.fr et se transmet avec `--token` ou le paramètre `token`.

## Développement

```bash
pixi run test     # tests
pixi run lint     # vérification avec ruff
pixi run format   # formatage avec ruff
```

## Licence

MIT
