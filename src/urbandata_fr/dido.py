"""Search and download the statistics of the SDES (DiDo platform)."""

from __future__ import annotations

import csv
import json
import re
import unicodedata
import urllib.parse
from pathlib import Path

import pandas as pd

from .convert import convert
from .provider import Provider, _value, log

API_URL = "https://data.statistiques.developpement-durable.gouv.fr/dido/api/v1"

RESOURCE_COLUMNS = [
    "resource_id",
    "title",
    "format",
    "url",
    "dataset_id",
    "datafile",
    "edition",
    "updated",
    "rows",
]

DATASET_COLUMNS = ["id", "title", "topic", "license", "frequency", "last_update"]


class DiDo(Provider):
    """Search and download the statistics of the SDES, on the platform DiDo.

    The statistical service of the ministries of environment, energy, housing and
    transport publishes there the fleet and the registrations of road vehicles, the
    logistic warehouses, housing permits, energy consumption... A dataset has one or
    several data files, and each one has editions, called "millésimes" (year and
    month of publication).

    The service gives neither the size nor a checksum of a file, but its number of
    rows: it is checked after each download.

    Parameters
    ----------
    timeout : float
        Network timeout in seconds, for each network operation.

    Examples
    --------
    >>> dido = DiDo()
    >>> dido.search_datasets("véhicules")
    >>> fleet = dido.search("682c33e7d455a8571c7d00ff", latest=True)
    >>> dido.download("fleet/", resources=fleet, parquet=True)
    """

    API_URL = API_URL

    def _get_json(self, path: str, **params):
        url = f"{self.API_URL}/{path}"
        if params:
            url += "?" + urllib.parse.urlencode(params)
        return json.loads(self._get(url))

    def search_datasets(self, text: str | None = None) -> pd.DataFrame:
        """Datasets whose title or description contains a text, all by default."""
        params = {"text": text} if text else {}
        found = self._get_json("datasets", page=1, pageSize="all", **params)["data"]
        rows = [{c: d.get(c) for c in DATASET_COLUMNS} for d in found]
        return pd.DataFrame(rows, columns=DATASET_COLUMNS)

    def search(
        self,
        dataset: str,
        title: str | None = None,
        edition: str | None = None,
        latest: bool = False,
    ) -> pd.DataFrame:
        """Data files of a dataset, one row per file and edition.

        Parameters
        ----------
        dataset : str
            Id of the dataset, see `search_datasets`.
        title : str, optional
            Text contained in the title of the data file, case insensitive.
        edition : str, optional
            Edition, or its beginning: "2026", "2026-06".
        latest : bool
            Only the most recent edition of each data file.

        Returns
        -------
        DataFrame
            Columns resource_id, title, format, url, dataset_id, datafile (its id),
            edition (year and month), updated and rows (number of rows).
        """
        found = self._get_json(f"datasets/{urllib.parse.quote(dataset, safe='')}")
        rows = []
        for f in found.get("datafiles") or []:
            if title and title.lower() not in f["title"].lower():
                continue
            for m in f.get("millesimes") or []:
                query = urllib.parse.urlencode(
                    {
                        "millesime": m["millesime"],
                        "withColumnName": "true",
                        "withColumnDescription": "false",
                        "withColumnUnit": "false",
                    }
                )
                rows.append(
                    {
                        "resource_id": f"{f['rid']}-{m['millesime']}",
                        "title": f["title"],
                        "format": "csv",
                        "url": f"{self.API_URL}/datafiles/{f['rid']}/csv?{query}",
                        "dataset_id": found["id"],
                        "datafile": f["rid"],
                        "edition": m["millesime"],
                        "updated": m.get("date_diffusion"),
                        "rows": m.get("rows"),
                    }
                )
        df = pd.DataFrame(rows, columns=RESOURCE_COLUMNS)
        df["rows"] = df["rows"].astype("Int64")
        if edition is not None:
            df = df[df["edition"].str.startswith(str(edition))]
        if latest:
            df = df[df["edition"] == df.groupby("datafile")["edition"].transform("max")]
        if df.empty:
            log.warning("No data file of %s matches the search criteria", dataset)
        return df.sort_values(["title", "edition"], ignore_index=True)

    # ------------------------------------------------------------ download
    async def download_async(
        self,
        folder,
        resources: pd.DataFrame | None = None,
        overwrite: bool = False,
        max_concurrent: int = 2,
        parquet: bool = False,
        types: dict | None = None,
        by_edition: bool = False,
        strict: bool = False,
        **criteria,
    ) -> list[Path]:
        """Download data files and return their paths.

        Parameters
        ----------
        folder : Path or string
            Destination folder, created if needed.
        resources : DataFrame, optional
            Result of `search`. If None, `search` is called with `criteria`.
        overwrite : bool
            Download again files already present.
        max_concurrent : int
            Maximum number of simultaneous downloads.
        parquet : bool
            Convert each file with `convert` and delete the CSV file. The types come
            from the values: those the service declares are not reliable (counts
            declared as text). A code with a leading zero in a row stays text.
        types : dict, optional
            With ``parquet``, types imposed on columns, see `convert`.
        by_edition : bool
            Put each file in a subfolder named by its edition.
        strict : bool
            Raise OSError at the end if a download failed.
        **criteria
            Arguments of `search`.
        """
        if types and not parquet:
            raise ValueError("types applies to parquet=True only")
        return await self._download(
            folder,
            resources,
            overwrite,
            max_concurrent,
            criteria,
            {"parquet": parquet, "types": types},
            by_edition,
            strict,
        )

    @staticmethod
    def _filename(row) -> str:
        """Title of the data file without accents, and its edition."""
        text = unicodedata.normalize("NFKD", str(row["title"]))
        text = text.encode("ascii", "ignore").decode()
        name = re.sub(r"[^A-Za-z0-9]+", "-", text).strip("-").lower()
        return f"{name}_{row['edition']}.csv"

    def _done(self, row, folder: Path, options: dict) -> list[Path] | None:
        path = folder / self._filename(row)
        if options.get("parquet"):
            path = path.with_suffix(".parquet")
        return [path] if path.exists() else None

    def _finish(self, path: Path, row, folder: Path, options: dict) -> list[Path]:
        expected = _value(row.get("rows"))
        if expected is not None and (got := _count_rows(path)) != expected:
            path.unlink()
            raise OSError(f"{path.name}: {got} rows received, {expected} expected")
        if not options.get("parquet"):
            return [path]
        dest = convert(
            path,
            path.with_suffix(".parquet"),
            types=options.get("types"),
            delimiter=";",
            encoding="utf-8",
            edition=row["edition"],
            overwrite=True,
        )
        path.unlink()
        return [dest]


def _count_rows(path: Path) -> int:
    """Rows of a CSV file without its header."""
    with open(path, encoding="utf-8", newline="") as f:
        return max(sum(1 for row in csv.reader(f, delimiter=";") if row) - 1, 0)
