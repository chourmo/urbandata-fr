# Changelog

## 0.10.0 (2027-01-01)

- **Breaking**: `sync`, `pending` and `clean` no longer take a dataset of a
  catalog but its folder, and `sync` and `pending` the download configuration:
  `sync(folder, config)` instead of `sync(dataset)`. With a cataloghelpers
  dataset: `sync(dataset.path, dataset.metadata()["download"])`. The editions
  already there are the sub-folders named with an ISO date.

## 0.9.0 (2026-12-31)

- `convert`: two options for the geographic files read by small areas.
  `spatial_sort` sorts the features along a Hilbert curve and adds the `bbox`
  column of GeoParquet 1.1; `split_size` cuts the wide polygons, whose pieces
  keep the number of their feature. Without them, nothing changes.
- geometryhelpers is a new dependency, and geopandas 1.2 or later is required.

## 0.8.2 (2026-12-31)

- provenancehelpers 0.3 is accepted (`>=0.2.0,<0.4`), so that the package installs
  beside cataloghelpers 1.2.

## 0.8.1 (2026-12-31)

- `Geoplateforme.search` leaves out the `.md5` files that some entries (CoSIA) list
  beside their archives: they were downloaded as data.

## 0.8.0 (2026-12-30)

- `OpenStreetMap`: searches and downloads the extracts of OpenStreetMap published
  by Geofabrik, by region and date; with `tags`, keeps only the objects asked, as
  GeoParquet. `read_osm` and `convert_osm` read any PBF file by tags.
- `DiDo`: searches and downloads the statistics of the SDES (fleet and
  registrations of vehicles, warehouses...), by edition, with an optional
  conversion to Parquet; the number of rows is checked after each download.
- Both can be used by `sync` (`provider: openstreetmap` or `dido`).
- New dependency: osmium (pyosmium on conda-forge).
- Lower bounds which can be installed together, tested by the CI: Python 3.12
  (3.10 was announced but pandas did not install), pandas 3.0.5, geopandas
  1.1.4, pyogrio 0.12, shapely 2.1.2, provenancehelpers 0.2.0.
- Tests on Linux, macOS and Windows; code checked by ruff at 88 columns.

## 0.7.1 (2026-12-29)

- `sync` accepts the download configuration of a cache of tiles (`provider:
  lidarhd` or `bdortho`) and leaves the dataset as it is, instead of raising an
  unknown provider error.

## 0.7.0 (2026-12-29)

- `LidarHD`: searches the LiDAR HD elevation tiles (surface, ground, height) of
  an area, and downloads them as GeoTIFF files with internal tiles and zlib
  compression, which rasterhelpers can read.
- `BDOrtho`: the same for the orthophoto at 20 cm, in colors or infrared, from
  the image service of the Géoplateforme.
- New dependencies: tifffile, and shapely (already installed with geopandas).

## 0.6.2 (2026-12-23)

- Documentation site (Sphinx, published on GitHub Pages:
  https://chourmo.github.io/urbandata-fr/) with the API reference and two
  tutorials, "Downloading from data.gouv.fr" and "Keeping a catalog up to
  date" (sync and convert with a cataloghelpers catalog); their code is
  tested, offline against a fake data.gouv.fr and with the `network` marker
  against the real one.
- README in English, like the documentation and the docstrings.
- Docstrings: the Returns sections of `DataGouv.search`,
  `Geoplateforme.search`, `TransportDataGouv.filters` and `sync` are
  rendered correctly.
- Development environment: cataloghelpers (tutorials) and a `docs`
  environment (`pixi run -e docs docs`).

## 0.6.1 (2026-12-23)

- Accepts provenancehelpers 0.2 (`>=0.1.0,<0.3`), so that urbandata-fr can be
  installed with cataloghelpers 0.9 and urbanstreets 0.5; the development
  environment tests with 0.2.

## 0.6.0 (2026-12-23)

- New `convert(source, dest)`: writes a CSV, Shapefile or GeoJSON file (or
  one inside a zip archive, read without extracting it) to Parquet or
  GeoParquet, as close as possible to the source (same columns, names and
  values). Only the storage is optimized: column types inferred from the
  values (smallest integers, decimals, ISO dates and timestamps; values with
  leading zeros and integers beyond int64 stay text), ZSTD level 9, row
  groups of 100,000 rows, provenance block of provenancehelpers. CSV files
  are streamed in two passes (bounded memory); delimiter and encoding
  (UTF-8 or cp1252) are detected; `types` imposes column types.
- New `infer_types(source)`: the column types `convert` would give to a CSV.
- New dependencies: pyarrow, geopandas, pyogrio and provenancehelpers.

## 0.5.1 (2026-12-23)

- `DataGouv.search(exclude_title=...)`: leaves out the resources whose title
  contains a text, e.g. a variant published beside the main monthly file.
  Usable in the `search` of a download configuration.

## 0.5.0 (2026-12-23)

- New `sync(dataset, apply=False, since=None)`: downloads the new editions of
  a cataloghelpers Sources dataset from the `download` key of its
  `metadata.yaml` (`provider`, `search`, `options`). Dry run by default.
  Only the editions more recent than the latest one of the dataset are
  downloaded (the latest published one for an empty dataset), or all the
  missing ones from `since` on. Each edition is downloaded in a hidden
  `_<edition>.download` folder, renamed once complete. cataloghelpers is not
  imported: only `path`, `metadata()` and `editions()` are used.
- `pending(dataset, since)`, `validate_download(config)` and
  `sync.clean(dataset)` (removes the folders of interrupted syncs).
- `download(..., strict=True)` raises `OSError` when a download failed.

## 0.4.0 (2026-12-23)

- New provider `DataGouv`: resources of www.data.gouv.fr datasets.
  `search_datasets(query, organization)`, `dataset(id_or_slug)` and
  `search(dataset, title, format, type, edition, latest)`, one row per
  resource with its edition (the ISO date written in its title or file name,
  e.g. 2025 or 2026-11), size and checksum (mostly SHA-1), checked after
  download. Files are named by their title when it is a file name.
- `download(..., by_edition=True)` (all providers) puts each file in a
  subfolder named by its edition, as the editions of a cataloghelpers
  dataset.
- `download` refuses, before downloading, several resources that would be
  written to the same file.

## 0.3.0 (2026-12-23)

- New provider `Geoplateforme`: IGN products (BD TOPO, ADMIN EXPRESS...) from
  the Atom feeds of the download service of the Géoplateforme
  (https://data.geopf.fr/telechargement): `products()`, `zones(product)`,
  `search(product, zone, format, title, edition, latest)`, one row per file
  with its edition (ISO date), size and MD5 checksum.
- `Geoplateforme.download` checks the size and checksum of each archive,
  resumes an interrupted download (HTTP Range), extracts the 7z archives (data
  files side by side, documentation in `_docs`) and deletes them; it does not
  download again an archive whose files are already extracted, reading only
  the header of the remote archive. `extract()` and `archive_members()` are
  public.
- New base class `Provider`, shared by `TransportDataGouv` and
  `Geoplateforme`: `search()` returns a table with at least `resource_id`,
  `title`, `format` and `url`; `download()` checks the optional `size` and
  `checksum` (`"md5:<hex>"`, `"sha1:<hex>"`) columns.
- New dependency: py7zr (>=1.1.4), to read and extract the 7z archives.

## 0.2.0

- Rebuilt on the downloader of urbantransit: search and download of
  transport.data.gouv.fr resources, AOM lookups, command line.
