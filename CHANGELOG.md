# Changelog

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
