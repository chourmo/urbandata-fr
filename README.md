# urbandata-fr

Python tools to search and download French open data useful for urban
analysis, and to convert it to Parquet:

- [transport.data.gouv.fr](https://transport.data.gouv.fr), the national access
  point to transport data (class `TransportDataGouv`, and the command line);
- the [download service of the Géoplateforme](https://data.geopf.fr/telechargement/capabilities)
  of the IGN: BD TOPO, ADMIN EXPRESS and the other downloadable products
  (class `Geoplateforme`);
- the LiDAR HD elevation models of the IGN, by area: surface, ground and height
  (class `LidarHD`);
- the orthophoto of the IGN at 20 cm, by area, in colors or infrared
  (class `BDOrtho`);
- the datasets of [data.gouv.fr](https://www.data.gouv.fr): BAAC (road
  accidents), carpooling proof register… (class `DataGouv`);
- [OpenStreetMap](https://www.openstreetmap.org), from the extracts of
  [Geofabrik](https://download.geofabrik.de), filtered by tags (class
  `OpenStreetMap`);
- the statistics of the SDES, on its platform
  [DiDo](https://data.statistiques.developpement-durable.gouv.fr/dido/api/v1/apidoc.html):
  fleet and registrations of vehicles, warehouses… (class `DiDo`).

Each provider has the same interface: `search(...)` returns a DataFrame, one
row per downloadable file, and `download(folder, ...)` downloads the rows of a
search.

Documentation: <https://chourmo.github.io/urbandata-fr/>, with tutorials
(downloading from data.gouv.fr, keeping a catalog up to date) and the API
reference.

For transport.data.gouv.fr, the package can:

- search resources by AOM (autorité organisatrice de la mobilité, the local
  transport authority), departement, region, dataset type, format or title;
- keep only the most recent version of each resource;
- download resources in parallel, resuming where a previous download stopped;
- query the AOM API by commune INSEE code, by coordinates or by departement.

## Installation

The project uses [pixi](https://pixi.sh):

```bash
git clone https://github.com/chourmo/urbandata-fr
cd urbandata-fr
pixi install
```

## Command line

The commands are run from the project folder.

List, without downloading, the most recent GTFS of the AOMs of the
Bouches-du-Rhône:

```bash
pixi run urbandata-fr --aom-departement 13 --format GTFS --last --dry-run
```

Download these files into the `gtfs/` folder:

```bash
pixi run urbandata-fr --aom-departement 13 --format GTFS --last --output-dir gtfs
```

Files already there are not downloaded again, unless `--overwrite` is given.

Main options:

| Option | Use |
|---|---|
| `--aom` | AOM by SIREN, INSEE code of its main commune or name, accents optional (repeatable) |
| `--aom-departement` | AOMs of a departement (repeatable) |
| `--region` | region, by INSEE code or by name, e.g. `Bretagne` |
| `--type` | dataset type (`public-transit` by default; `all` for all) |
| `--format` | file format, e.g. `GTFS`, `NeTEx`, `GeoJSON` |
| `--resource-type` | resource type, e.g. `main` or `documentation` |
| `--dataset` | id, slug or text of the title of the dataset |
| `--title` | text of the title of the resource |
| `--last` | keep only the most recent resource of each dataset, type and format |
| `--realtime` | keep real-time feeds (GTFS-RT, GBFS, SIRI), left out by default |
| `--unavailable` | keep resources flagged as unavailable, left out by default |
| `--dry-run` | list the resources without downloading them |
| `--output-dir` | destination folder (`downloads` by default) |
| `--list-filters`, `--list-aoms`, `--list-types`, `--list-formats` | list the possible values of the filters |

The full list is shown by `pixi run urbandata-fr --help`.

## transport.data.gouv.fr in Python

```python
from urbandata_fr import TransportDataGouv

api = TransportDataGouv()

# Search: a DataFrame, one row per resource
gtfs = api.search(region="Bretagne", format="GTFS", latest=True)

# Download the result of a search, possibly filtered further
paths = api.download("data", resources=gtfs)

# Or search and download in one step
paths = api.download("data", aom="Île-de-France Mobilités", format="GTFS")

# AOMs
api.aom_of_commune("13055")          # by commune INSEE code
api.aom_at(5.37, 43.30)              # by coordinates (longitude, latitude)
api.aoms_in_departement(["2A", "2B"])
```

`download` works in a notebook too. In asynchronous code, use
`await api.download_async(...)`.

An interrupted download leaves no incomplete file: the data is written to a
`.part` file, renamed at the end.

The token of the API is optional. It is obtained in the
[reuser space](https://transport.data.gouv.fr/espace_reutilisateur) of
transport.data.gouv.fr and given with `--token` or `TransportDataGouv(token=...)`.

## IGN products (Géoplateforme)

```python
from urbandata_fr import Geoplateforme

ign = Geoplateforme()
ign.products()          # downloadable products: BDTOPO, ADMIN-EXPRESS-COG...
ign.zones("BDTOPO")     # zones of a product: D013, R93, FXX...

# Latest edition of the BD TOPO of region 93, all themes, as GeoPackage
bdtopo = ign.search("BDTOPO", zone="R93", format="GPKG", title="TOUSTHEMES", latest=True)

# Download and extraction into a folder per edition
edition = bdtopo["edition"].iloc[0]          # e.g. "2026-09-15"
paths = ign.download(f"bdtopo_r93/{edition}", resources=bdtopo)
```

`search` returns one row per file, with the edition (ISO date), the size and
the MD5 checksum published by the IGN. Criteria: `zone`, `format`, `title`
(text contained in the name of the entry, e.g. `TOUSTHEMES` or `TRANSPORT` for
the BD TOPO), `edition` (a date or its beginning, e.g. `"2026"`) and `latest`
(latest edition of each zone, format and series; a series is the name of the
entry without its version number or date).

`download`:

- checks the size and checksum of each archive; an interrupted download resumes
  where it stopped at the next call (the `.part` file is kept);
- extracts the 7z archives: the GeoPackages side by side in the folder, the
  documentation (`*.pdf`, `*.xml`, `*.html`) in its `_docs` subfolder, then
  deletes the archive; patterns set with `data` and `docs`, extraction turned
  off with `extract=False`;
- does not download again an archive whose files are already extracted with
  the right size: it only reads the header of the remote archive (a few tens
  of KB).

The structure of the archives depends on the zone: the BD TOPO of a region
holds a single GeoPackage, that of a territory such as Saint-Pierre-et-Miquelon
one GeoPackage per layer.

## LiDAR HD elevation models

```python
import shapely
from urbandata_fr import LidarHD

lidar = LidarHD()
area = shapely.box(892000, 6247000, 894000, 6248000)   # Lambert 93, or a GeoDataFrame
tiles = lidar.search(area, layer="mnt")                # one row per tile of 1 km
paths = lidar.download("lidar/mnt", resources=tiles)
```

Three layers, in tiles of 1 km with pixels of 50 cm, in Lambert 93
(EPSG:2154): `mns` (surface, with buildings and trees), `mnt` (ground) and
`mnh` (height above the ground). The tiles and their acquisition dates come
from the index of the Géoplateforme (WFS); each tile is one request of its
image service. The coverage of the LiDAR HD is not complete: `search` warns
when parts of the area have no tile.

`download` writes each tile as a GeoTIFF with internal tiles and zlib
compression, with the EPSG code of the projection, without changing the
pixels, so that [rasterhelpers](https://github.com/chourmo/rasterhelpers) can
read a folder as one raster: `RasterSeries.from_folder("lidar/mnt")`. Keep one
folder per layer. A tile already there is not downloaded again. A tile of the
ground or surface in a city takes about 14 MB.

## Orthophoto (20 cm)

```python
import shapely
from urbandata_fr import BDOrtho

ortho = BDOrtho()
area = shapely.box(892000, 6247000, 894000, 6248000)   # Lambert 93, or a GeoDataFrame
tiles = ortho.search(area)                             # or layer="irc"
paths = ortho.download("ortho/rgb", resources=tiles)
```

Tiles of 1 km (5000 x 5000 pixels) in Lambert 93, `rgb` (colors) or `irc`
(infrared, red, green), with the date of the flight in the column `edition`.
A tile takes about 40 MB. As for the LiDAR HD, keep one folder per layer; a
tile already there is not downloaded again, also after a new flight (use
`overwrite=True`). Read a folder with rasterhelpers:
`RasterSeries.from_folder("ortho/rgb", bands=["red", "green", "blue"])`.

The image service gives the most recent orthophoto, computed from tiles stored
in Web Mercator and compressed in JPEG: slightly less sharp than the original
BD ORTHO. The original files, by departement (JPEG 2000, about 25 GB for the
colors of the Bouches-du-Rhône), can be downloaded with `Geoplateforme`
(product `BDORTHO`).

White pixels (255, 255, 255), which fill the places without photo, are
declared as no data: a saturated white roof is then missing too.

### Land cover (CoSIA)

CoSIA, the land cover that the IGN reads in the BD ORTHO, is a product of
`Geoplateforme`: polygons in one archive by departement and edition.

```python
ign.search("COSIA", zone="D013", format="GPKG", edition="2023")
```

In the `search` of a catalog, `edition: "2023"` keeps this edition; without it,
`sync` takes the latest one.

## Datasets of data.gouv.fr

```python
from urbandata_fr import DataGouv

dg = DataGouv()
dg.search_datasets("accidents corporels", organization="Ministère de l'intérieur")

# Files of the latest edition of the BAAC (id or slug of the dataset)
baac = dg.search("53698f4ca3a729239d2036df", latest=True)

# One subfolder per edition: baac/2025/...
paths = dg.download("baac", resources=baac, by_edition=True)
```

`search` returns one row per file (resource) of the dataset, with its size and
checksum (SHA-1 most often), checked after the download. The edition of each
file is the ISO date written in its title or file name: `2025` for
`Usagers_2025.csv`, `2026-11` for `2026-11.csv`; the most precise date wins,
and a title with two different dates ("de 2005 à 2010") has no edition.
Criteria: `title`, `exclude_title` (files whose title contains this text are
left out), `format`, `type` (`main` by default, `None` for all), `edition` and
`latest` (files of the most recent edition).

Files are named by their title when it is a file name, else by their URL.

See the tutorial [Downloading from data.gouv.fr](https://chourmo.github.io/urbandata-fr/tutorials/datagouv.html).

## OpenStreetMap

```python
from urbandata_fr import OpenStreetMap, read_osm

osm = OpenStreetMap()
osm.zones("provence")                 # zones with an extract
found = osm.search("provence-alpes-cote-d-azur", latest=True)

# Only the car and bicycle parkings, as GeoParquet: the PBF file is deleted
tags = {"amenity": ["parking", "bicycle_parking"]}
paths = osm.download("osm", resources=found, tags=tags,
                     columns=["amenity", "access", "capacity"])

# A PBF file already there
parkings = read_osm("extract.osm.pbf", tags)
```

There is one extract by region and date: the last days, the first day of the
last months, and the first of January of the years since 2014. The regions of
France are the ones before 2016. Without `tags`, `download` keeps the PBF file.

The result has one row per object, in longitude and latitude (EPSG:4326): its
type and id, one column per key asked, all its tags as JSON text in `tags`, and
its geometry. A closed way is a polygon or a line depending on its tags (`area`
decides otherwise).

OpenStreetMap data is under the
[ODbL](https://www.openstreetmap.org/copyright): credit "© OpenStreetMap
contributors", and share under the same licence a database derived from it.

## Statistics of the SDES (DiDo)

```python
from urbandata_fr import DiDo

dido = DiDo()
dido.search_datasets("véhicules")     # id and title of the datasets

# Fleet of vehicles by commune, engine and Crit'Air, on the 1st of January
fleet = dido.search("682c33e7d455a8571c7d00ff", latest=True)
paths = dido.download("fleet", resources=fleet, parquet=True)
```

`search` returns one row per data file and edition (year and month). The service
gives neither size nor checksum: `download` checks the number of rows. The CSV
file is kept, or converted with `convert` when `parquet` is true.

## Common download options

- `by_edition=True` puts each file in a subfolder named by its edition (`2025`,
  `2026-11`, `2026-03-15`), as the editions of a cataloghelpers catalog; a
  resource without edition is refused.
- Two resources that would be written to the same file are refused before any
  download.

## Synchronisation

`sync` keeps a dataset up to date: a folder with one sub-folder per edition,
and a download configuration that says where its editions come from:

```python
download = {
    "provider": "geoplateforme",  # or datagouv, openstreetmap, dido (lidarhd, bdortho: below)
    "search": {"product": "BDTOPO", "zone": "R93", "format": "GPKG", "title": "TOUSTHEMES"},
    "options": {"extract": True},  # optional: arguments of download
}
```

`search` takes the arguments of the `search` method of the provider, `options`
those of its `download` (except `by_edition` and `strict`, set by `sync`).
`validate_download(config)` lists the problems of a configuration.

```python
from urbandata_fr import sync

sync("bdtopo_r93", download)                  # dry run: files of the editions to download, with their size
sync("bdtopo_r93", download, apply=True)      # downloads
sync("bdtopo_r93", download, since="2024")    # also completes the history since 2024
```

`sync` only downloads the published editions more recent than the latest
edition of the folder (the latest published one if it is empty): an
edition deleted by the purge of cataloghelpers is not downloaded again. Each
edition is downloaded into a hidden folder `_<edition>.download` of the
folder, renamed `<edition>` once all its files are there and checked; an
interrupted download resumes at the next call, and
`urbandata_fr.sync.clean(folder)` deletes these folders.

urbandata-fr does not depend on any catalog: the caller gives the folder and
the download configuration, wherever they are kept (the tutorial below reads
them from a [cataloghelpers](https://github.com/chourmo/cataloghelpers)
catalog). Files without edition (e.g. the
aggregated data "de 2005 à 2010" of the BAAC) are left out, and
transport.data.gouv.fr is not supported yet (GTFS are stored by week).

A cache of raster tiles (`provider: lidarhd` or `bdortho`, without `search`) has
no editions: `sync` accepts it, returns an empty table and leaves the folder as
it is, so that a script can synchronise every dataset it knows. Its tiles
are downloaded by area with `LidarHD` or `BDOrtho`, and can be limited in size
by the purge of cataloghelpers (`retention: {max_size: 20 GB}`).

See the tutorial [Keeping a catalog up to date](https://chourmo.github.io/urbandata-fr/tutorials/catalog.html).

## Conversion to Parquet

`convert` writes a CSV, Shapefile or GeoJSON file to Parquet (GeoParquet for
geographic data), as close as possible to the source: same columns, same
names, same values. Only the storage is optimized: types chosen from the
values, ZSTD compression (level 9) and row groups of 100,000 rows. Corrections
and harmonizations belong to the domain libraries.

```python
from urbandata_fr import convert, infer_types

convert("bpe18_ensemble_xy.zip", "bpe.parquet", edition="2018")   # zipped file, read without extracting
convert("communes.zip", "communes.parquet", member="dir/communes.shp")  # archive with several files
convert("trajets.csv", "trajets.parquet", types={"code_insee": "string"})  # imposed types
infer_types("trajets.csv")      # types convert would give to the columns of a CSV
```

- CSV: delimiter (`;`, `,`, tab, `|`) and encoding (UTF-8, else cp1252)
  detected; streamed in two passes (types, then writing), so in bounded memory
  whatever the size of the file. A column is text unless all its values are
  integers (smallest possible type), decimals, ISO dates or ISO timestamps (in
  UTC if every value has a time offset). Values with a leading zero (`01`,
  `0123`) and integers too large keep the column as text, as codes do. Empty
  fields are missing values.
- A code without a leading zero (INSEE codes of a regional file, SIREN…) is
  read as an integer: impose `types={"column": "string"}` to keep the same
  schema from one edition to the next.
- Shapefile and GeoJSON: read with geopandas (pyogrio), original coordinate
  reference system kept.
- Shapefile and GeoJSON read by small areas afterwards: `spatial_sort=True`
  sorts the features along a Hilbert curve and adds their bounding box, so
  that `geopandas.read_parquet(path, bbox=...)` only reads the row groups
  around the area. `split_size=500` also cuts the polygons wider than 500 m
  that have many points (land cover, forests, flood areas): otherwise one of
  them, spread over the whole file, is read with any area. The pieces repeat
  the attributes and have the number of their feature in the column `feature`:
  group by it before counting features or summing an attribute.

  ```python
  convert("land_cover.shp", "land_cover.parquet",
          spatial_sort=True, split_size=500, row_group_size=20_000)
  ```
- The file is written under a hidden name (`_<name>.part`), then renamed once
  complete; it holds the provenance block of
  [provenancehelpers](https://github.com/chourmo/provenancehelpers) (name of
  the source file, never its folder; edition and dataset if given; delimiter,
  encoding and imposed types).
- Excel files will come later (sheets, headers and ranges to set).

## Development

```bash
pixi run test                     # tests, without network
pixi run pytest -m network        # tests calling the real APIs
pixi run lint                     # check with ruff
pixi run format                   # format with ruff
pixi run -e docs docs             # documentation, in docs/_build/html
```

## License

MIT
