# Tutorials

Each tutorial runs in an empty folder; its code runs as written (it is tested
with the package, against the real data.gouv.fr and against a local copy of
its answers).

- [Downloading from data.gouv.fr](datagouv.md): find a dataset, choose its
  files, download them by edition, then the next edition, with the road
  accidents (BAAC) as example.
- [Keeping a catalog up to date](catalog.md): describe the download of a
  Sources dataset of a cataloghelpers catalog, synchronise it, convert its
  editions to a partitioned Parquet dataset with a stable schema, check and
  record it.

The [cataloghelpers tutorials](https://chourmo.github.io/cataloghelpers/tutorials/index.html)
explain the catalog itself.

```{toctree}
:hidden:

datagouv
catalog
```
