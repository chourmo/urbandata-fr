"""Search and download resources of www.data.gouv.fr datasets."""

from __future__ import annotations

import json
import re
import urllib.parse
from pathlib import Path

import pandas as pd

from .provider import Provider, _value, log

API_URL = "https://www.data.gouv.fr/api/1"

RESOURCE_COLUMNS = [
    "dataset_id",
    "dataset_slug",
    "resource_id",
    "title",
    "format",
    "type",
    "edition",
    "updated",
    "url",
    "size",
    "checksum",
]

DATASET_COLUMNS = [
    "id",
    "slug",
    "title",
    "organization",
    "license",
    "frequency",
    "last_update",
    "resources",
]

# A year, a month or a day in a title or file name: 2025, 2026-11, 2026_03_15
_DATE = re.compile(
    r"(?<!\d)((?:19|20)\d{2})(?:[-_](0[1-9]|1[0-2])(?:[-_](0[1-9]|[12]\d|3[01]))?)?(?!\d)"
)


def edition_of(text: str) -> str | None:
    """ISO edition written in a title or file name, None if there is none.

    The most precise date wins (2026-03-15, then 2026-11, then 2025); two
    different dates (e.g. "de 2005 à 2010") give no edition.
    """
    found = {"-".join(p for p in m.groups() if p) for m in _DATE.finditer(text or "")}
    if not found:
        return None
    longest = max(len(f) for f in found)
    found = {f for f in found if len(f) == longest}
    return found.pop() if len(found) == 1 else None


class DataGouv(Provider):
    """Search and download the resources of datasets of https://www.data.gouv.fr.

    Uses the public API (https://www.data.gouv.fr/api/1). Each resource
    (file) gets an edition, the ISO date written in its title or file name
    (2025, 2026-11...), its size and its checksum (mostly SHA-1), checked
    after download.

    Parameters
    ----------
    timeout : float
        Network timeout in seconds, for each network operation.

    Examples
    --------
    >>> dg = DataGouv()
    >>> dg.search_datasets(
    ...     "accidents corporels", organization="Ministère de l'intérieur"
    ... )
    >>> baac = dg.search("53698f4ca3a729239d2036df", latest=True)
    >>> dg.download("baac", resources=baac, by_edition=True)  # baac/2025/...
    """

    def __init__(self, timeout: float = 60):
        super().__init__(timeout)
        self._datasets: dict[str, dict] = {}

    def _get_json(self, path: str, **params):
        url = f"{API_URL}/{path.lstrip('/')}"
        if params:
            url += "?" + urllib.parse.urlencode(params)
        return json.loads(self._get(url))

    # ------------------------------------------------------------ datasets
    def dataset(self, dataset: str, refresh: bool = False) -> dict:
        """A dataset as returned by the API, from its id or slug (cached)."""
        if refresh or dataset not in self._datasets:
            self._datasets[dataset] = self._get_json(
                f"datasets/{urllib.parse.quote(dataset)}/"
            )
        return self._datasets[dataset]

    def search_datasets(
        self, query: str, organization: str | None = None, max_results: int = 20
    ) -> pd.DataFrame:
        """Datasets matching a text, from the search of data.gouv.fr.

        Parameters
        ----------
        query : str
            Text searched in the datasets, e.g. "accidents corporels".
        organization : str, optional
            Text contained in the name of the publishing organization
            (case and accent sensitive), e.g. "Ministère de l'intérieur".
        max_results : int
            Number of datasets read from the search, in its order of relevance.
        """
        rows, page = [], 1
        while len(rows) < max_results:
            data = self._get_json("datasets/", q=query, page=page, page_size=20)
            for d in data.get("data") or []:
                org = (d.get("organization") or {}).get("name")
                rows.append(
                    {
                        "id": d.get("id"),
                        "slug": d.get("slug"),
                        "title": d.get("title"),
                        "organization": org,
                        "license": d.get("license"),
                        "frequency": d.get("frequency"),
                        "last_update": d.get("last_update"),
                        "resources": len(d.get("resources") or []),
                    }
                )
            if not data.get("next_page"):
                break
            page += 1
        df = pd.DataFrame(rows[:max_results], columns=DATASET_COLUMNS)
        if organization:
            df = df[
                df["organization"].fillna("").str.contains(organization, regex=False)
            ]
        return df

    # ------------------------------------------------------------- search
    def search(
        self,
        dataset: str,
        title: str | None = None,
        format: str | None = None,
        type: str | None = "main",
        exclude_title: str | None = None,
        edition: str | None = None,
        latest: bool = False,
    ) -> pd.DataFrame:
        """Resources of a dataset matching the criteria, one row per file.

        Parameters
        ----------
        dataset : str
            Dataset id or slug.
        title : str, optional
            Text contained in the resource title, case insensitive.
        exclude_title : str, optional
            Leave out the resources whose title contains this text, case
            insensitive, e.g. a variant published beside the main file.
        format : str, optional
            Resource format, e.g. "csv", "zip" (case insensitive).
        type : str, optional
            Resource type: "main" (default), "documentation", "update"...
            None for all.
        edition : str, optional
            Edition, or its beginning: "2025", "2026-11".
        latest : bool
            Only keep the resources of the most recent edition.

        Returns
        -------
        DataFrame
            One row per file, with the columns dataset_id, dataset_slug,
            resource_id, title, format, type, edition (ISO date from the title
            or file name, None if there is none), updated, url, size (bytes)
            and checksum (``"sha1:<hex>"``...).
        """
        ds = self.dataset(dataset)
        rows = []
        for r in ds.get("resources") or []:
            if title and title.lower() not in (r.get("title") or "").lower():
                continue
            if (
                exclude_title
                and exclude_title.lower() in (r.get("title") or "").lower()
            ):
                continue
            if format and (r.get("format") or "").lower() != format.lower():
                continue
            if type and r.get("type") != type:
                continue
            url = r.get("url")
            name = Path(urllib.parse.urlparse(url or "").path).name
            checksum = r.get("checksum") or {}
            rows.append(
                {
                    "dataset_id": ds.get("id"),
                    "dataset_slug": ds.get("slug"),
                    "resource_id": r.get("id"),
                    "title": r.get("title"),
                    "format": r.get("format"),
                    "type": r.get("type"),
                    "edition": edition_of(r.get("title")) or edition_of(name),
                    "updated": r.get("last_modified"),
                    "url": url,
                    "size": r.get("filesize"),
                    "checksum": (
                        f"{checksum['type']}:{checksum['value']}"
                        if checksum.get("type") and checksum.get("value")
                        else None
                    ),
                }
            )
        df = pd.DataFrame(rows, columns=RESOURCE_COLUMNS)
        df["size"] = df["size"].astype("Int64")
        if edition:
            df = df[df["edition"].fillna("").str.startswith(edition)]
        if latest and df["edition"].notna().any():
            df = df[df["edition"] == df["edition"].dropna().max()]
        if df.empty:
            log.warning("No resource of %s matches the search criteria", dataset)
        return df

    # ----------------------------------------------------------- download
    @staticmethod
    def _filename(row) -> str:
        """The resource title when it is a file name, else the URL file name."""
        title = _value(row.get("title")) or ""
        fmt = (_value(row.get("format")) or "").lower()
        if fmt and title.lower().endswith(f".{fmt}") and "/" not in title:
            return re.sub(r"[^\w.-]+", "_", title)
        return Provider._filename(row)
