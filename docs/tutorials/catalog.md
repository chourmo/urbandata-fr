# Keeping a catalog up to date

A [cataloghelpers](https://chourmo.github.io/cataloghelpers/) catalog keeps the
files as published in a Sources dataset, one folder per edition, and their
Parquet version in a Data dataset. urbandata-fr fills the first with `sync` and
the second with `convert`. This tutorial follows the characteristics of the
road accidents (BAAC) of data.gouv.fr, as in [Downloading from
data.gouv.fr](datagouv.md).

The code blocks of this page run one after the other, in an empty folder;
cataloghelpers must be installed. The comments show the results at the time of
writing (December 2026).

## The Sources dataset and its download

```python
from cataloghelpers import Catalog

catalog = Catalog("catalog", create=True)
catalog.create_theme("Safety")
source = catalog.create_dataset("Safety", "sources", "baac_caract")
```

urbandata-fr does not know the catalog: `sync` takes the folder of the dataset
and a download configuration, which is kept here in the `download` key of the
`metadata.yaml`. It says where the editions come from: the provider (`datagouv` or `geoplateforme`), the arguments of its `search`
and, optionally, `options`, the arguments of its `download`:

```python
source.metadata_path.write_text(
    """\
metadata_version: 1
title: Road accidents, characteristics (BAAC)
description: Characteristics of the road accidents with casualties, one file a year.
license: etalab-2.0
providers:
  - name: Ministère de l'intérieur
    roles: [producer, licensor]
via: https://www.data.gouv.fr/datasets/53698f4ca3a729239d2036df/
download:
  provider: datagouv
  search: {dataset: 53698f4ca3a729239d2036df, title: caract}
""",
    encoding="utf-8",
)
```

`validate_download` lists the problems of a configuration: unknown keys,
provider, search arguments or download options. cataloghelpers validates the
rest of the file:

```python
from urbandata_fr import validate_download

download = source.metadata()["download"]
validate_download(download)
# []
validate_download({"provider": "datagouv", "search": {"dataset": "x", "zone": "R93"}})
# ['unknown search arguments of datagouv: zone']
```

## Synchronise

Without `apply`, `sync` only lists the files it would download: those of the
latest published edition when the dataset is empty, else those of the editions
more recent than its latest one:

```python
from urbandata_fr import sync

sync(source.path, download)[["title", "edition", "size"]]
# Caract_2025.csv  2025  6622493
```

```python
sync(source.path, download, apply=True)
source.editions()
# ['2025']
```

Each edition is downloaded into a hidden folder `_<edition>.download` of the
dataset, renamed `<edition>` once all its files are there and checked: an
interrupted synchronisation resumes at the next call, and never looks like an
edition (`urbandata_fr.sync.clean(source.path)` deletes such folders). Once up to
date, there is nothing to download:

```python
sync(source.path, download).empty
# True
```

`since` completes the history: all the published editions from `since` on
that the dataset lacks.

```python
sync(source.path, download, since="2024", apply=True)
source.editions()
# ['2024', '2025']
```

An edition deleted by the purge of cataloghelpers (`retention` key) is older
than the latest one, so it is not downloaded again. Call `sync` with
`apply=True` again when a new edition is expected: a notebook or a scheduled
task can synchronise every Sources dataset with a `download` key.

## Convert to Parquet

`convert` writes a CSV to Parquet as close as possible to the source: same
columns, names and values, with types chosen from the values. The types can
change from one edition to the next:

```python
from urbandata_fr import infer_types

types = {e: infer_types(source.files("*.csv", edition=e)[0]) for e in source.editions()}
{c: (str(types["2024"][c]), str(types["2025"][c])) for c in types["2025"] if types["2024"][c] != types["2025"][c]}
# {'atm': ('int8', 'string'), 'col': ('string', 'int8')}
```

A single value ` -1`, with a leading space, makes `atm` a text column in 2025
and `col` in 2024. `convert` keeps the values as published; `types` imposes
a type on some columns, so that every edition has the same schema:

```python
from urbandata_fr import convert

data = catalog.create_dataset("Safety", "data", "baac_caract")
for edition in source.editions():
    (csv,) = source.files("*.csv", edition=edition)
    convert(
        csv,
        data.write_path(f"year={edition}/caract.parquet", overwrite=True),
        types={"atm": "string", "col": "string"},
        edition=edition,
        dataset=source.ref,
        overwrite=True,
    )
```

Each file records its source in its provenance block: the name of the CSV
(never its folder), its edition and the dataset it comes from. The other
changes, such as reading the coordinates written with a decimal comma
(`lat`, `long`), belong to the analyses, not to the conversion.

## Describe, check and record

The Data dataset is partitioned by year, from the column `an`:

```python
data.metadata_path.write_text(
    """\
metadata_version: 1
title: Road accidents, characteristics (BAAC)
description: Characteristics of the road accidents with casualties, in Parquet, one file a year.
license: etalab-2.0
derived_from: [Safety/Sources/baac_caract]
partitioning:
  year: {column: an}
""",
    encoding="utf-8",
)
```

`check()` lists the problems of the datasets (schemas that differ between
files, partitions that do not match their values, missing metadata…), then a
snapshot records the files and their schema:

```python
assert source.check() == []
assert data.check() == []
data.write_snapshot(tags=["baac-2025"])
data.latest_snapshot().rows
# 109495
```

When the 2026 edition is published, `sync(source.path, download, apply=True)`
downloads it,
the loop converts it (and, with `overwrite=True`, the other years again; loop
on the new editions only to avoid it), and a new snapshot records it; `data.changes()` tells what
changed since the last one. See the
[cataloghelpers tutorials](https://chourmo.github.io/cataloghelpers/tutorials/index.html)
for the rest: documenting columns, purging old editions, READMEs and STAC.
