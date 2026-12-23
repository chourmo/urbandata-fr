# Downloading from data.gouv.fr

The annual databases of road accidents (BAAC, *bulletins d'analyse des
accidents corporels*) are published on data.gouv.fr as one dataset with more
than a hundred files: four tables a year since 2005, their documentation and
some aggregated files. This tutorial finds the dataset, chooses its files,
downloads them by edition and gets the next edition when it is published.

The code blocks of this page run one after the other, in an empty folder. The
comments show the results at the time of writing (December 2026); the
publisher may have changed the dataset since.

## Find the dataset

`search_datasets` uses the search of data.gouv.fr, and keeps the datasets of an
organization whose name contains a text (case and accents count):

```python
from urbandata_fr import DataGouv

dg = DataGouv()
found = dg.search_datasets("accidents corporels", organization="Ministère de l'intérieur")
found[["id", "title", "license", "frequency"]]
# 53698f4ca3a729239d2036df  Bases de données annuelles des accidents corporels…  fr-lo  annual
```

A dataset is then given by its id or its slug. The id does not change when the
title does, so it is the one to keep in code:

```python
BAAC = "53698f4ca3a729239d2036df"
```

## List its files

`search` returns one row per file of the dataset, with its edition, size and
checksum. By default only the main files are listed (`type="main"`); `type=None`
adds the documentation:

```python
files = dg.search(BAAC)
files[["title", "edition", "size"]].head()
# vehicules-immatricule-baac-2025.csv  2025  5434794
# Vehicules_2025.csv                   2025  6450935
# Usagers_2025.csv                     2025  13967977
# …
```

The edition is the ISO date written in the title, or else in the file name of
the URL: `2025` for `Usagers_2025.csv`. A title with two different dates has
no edition, as the aggregated files "de 2005 à 2010":

```python
files.loc[files["edition"].isna(), "title"]
# Base de données agrégée des accidents corporels de la circulation sur 6 années de 2006 à 2011
# …
```

## Choose the files

The table of the characteristics of the accidents (date, place, weather…) has a
title starting with `Caract` or `caract`; `title` keeps the files whose title
contains a text, case ignored:

```python
caract = dg.search(BAAC, title="caract")
caract["edition"].tolist()
# ['2025', '2024', '2023', '2020', '2019', …, '2005']
```

2021 and 2022 are missing: their files are named `carcteristiques-2021.csv`
and `carcteristiques-2022.csv`. A filter on titles depends on how the publisher
names its files: compare the editions found with those expected. Other
criteria: `exclude_title` leaves out a variant published beside the main file,
`format` keeps a format (`"csv"`), `edition` an edition or its beginning
(`"2024"`, `"2026-11"`), and `latest=True` the files of the most recent
edition:

```python
latest = dg.search(BAAC, title="caract", latest=True)
latest[["title", "edition", "size", "checksum"]]
# Caract_2025.csv  2025  6622493  sha1:0e55b17b…
```

## Download

`download` downloads the rows of a search. With `by_edition=True`, each file
goes to a subfolder named by its edition:

```python
paths = dg.download("baac", resources=latest, by_edition=True)
paths
# [PosixPath('baac/2025/Caract_2025.csv')]
```

The size and the checksum of each file are checked; a file is written under a
`.part` name and renamed when complete, and an interrupted download resumes
where it stopped at the next call. A file already there is not downloaded
again (`overwrite=True` forces it):

```python
dg.download("baac", resources=latest, by_edition=True) == paths
# True, nothing downloaded
```

Downloads run in parallel (`max_concurrent`, 5 by default). A failed download
is logged and the others go on; `strict=True` raises an error at the end
instead.

## The next edition

When the 2026 files are published, the same search with `latest=True` finds
them, and the same call downloads them into `baac/2026`. To complete the
history, give an edition instead:

```python
older = dg.search(BAAC, title="caract", edition="2024")
dg.download("baac", resources=older, by_edition=True)
# [PosixPath('baac/2024/Caract_2024.csv')]
```

A catalog does this bookkeeping itself: [Keeping a catalog up to
date](catalog.md) stores the search in the description of the dataset,
downloads only the editions it lacks and converts them to Parquet.

## Other providers

`Geoplateforme` (IGN products, such as the BD TOPO) and `TransportDataGouv`
(transport.data.gouv.fr) have the same `search` and `download`, with their own
criteria: see the home page and the [API reference](../api.rst).
