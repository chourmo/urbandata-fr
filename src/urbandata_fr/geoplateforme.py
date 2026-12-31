"""Search and download IGN products from the download service of the Géoplateforme."""

from __future__ import annotations

import fnmatch
import io
import re
import shutil
import urllib.parse
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path, PurePosixPath

import pandas as pd
import py7zr

from .provider import Provider, _value, log

DOWNLOAD_URL = "https://data.geopf.fr/telechargement"

NS = {
    "atom": "http://www.w3.org/2005/Atom",
    "gpf": "https://data.geopf.fr/annexes/ressources/xsd/gpf_dl.xsd",
}
GPF = "{" + NS["gpf"] + "}"

RESOURCE_COLUMNS = [
    "product",
    "resource_id",
    "title",
    "zone",
    "format",
    "edition",
    "updated",
    "url",
    "size",
    "checksum",
]

# Files kept from an archive: data files beside each other in the folder,
# documentation in its _docs subfolder.
DATA_PATTERNS = ("*.gpkg",)
DOC_PATTERNS = ("*.pdf", "*.xml", "*.html")
DOC_FOLDER = "_docs"

# Version numbers (3-5) and dates of the titles, removed to group the
# editions of the same series in `search(latest=True)`.
_SERIES = re.compile(r"_\d+-\d+(?=_)|_?\d{4}-\d{2}-\d{2}")


def _text(element, path: str) -> str | None:
    found = element.find(path, NS)
    return found.text.strip() if found is not None and found.text else None


def _series(title: str) -> str:
    """Title without its version number and edition date."""
    return _SERIES.sub("", title)


def _matches(name: str, patterns) -> bool:
    return any(fnmatch.fnmatch(name.lower(), p.lower()) for p in patterns)


class _RemoteFile(io.RawIOBase):
    """Read-only seekable view of a remote file, through HTTP Range requests.

    Lets py7zr read the header of a 7z archive (at its end) without
    downloading the whole archive.
    """

    def __init__(self, provider: Provider, url: str, size: int):
        self.provider, self.url, self.size, self.pos = provider, url, size, 0

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self.pos

    def seek(self, offset: int, whence: int = io.SEEK_SET) -> int:
        base = {io.SEEK_SET: 0, io.SEEK_CUR: self.pos, io.SEEK_END: self.size}[whence]
        self.pos = base + offset
        return self.pos

    def readinto(self, buffer) -> int:
        if self.pos >= self.size:
            return 0
        end = min(self.pos + len(buffer), self.size) - 1
        with self.provider._open(
            self.url, {"Range": f"bytes={self.pos}-{end}"}
        ) as resp:
            if resp.status != 206:
                raise OSError(f"{self.url}: the server does not accept Range requests")
            data = resp.read()
        buffer[: len(data)] = data
        self.pos += len(data)
        return len(data)


class Geoplateforme(Provider):
    """Search and download IGN products (BD TOPO, ADMIN EXPRESS...).

    Uses the Atom feeds of the download service of the Géoplateforme
    (https://data.geopf.fr/telechargement/capabilities): a product (e.g.
    "BDTOPO") has entries, one per zone, format and edition, each with one
    or more files, mostly 7z archives, with their size and MD5 checksum.

    `download` checks the size and checksum of each archive, resumes an
    interrupted download, and by default extracts the data files (GeoPackage)
    side by side in the folder and the documentation in its _docs subfolder,
    then deletes the archive.

    Parameters
    ----------
    timeout : float
        Network timeout in seconds, for each network operation.

    Examples
    --------
    >>> ign = Geoplateforme()
    >>> ign.zones("BDTOPO")
    >>> bdtopo = ign.search("BDTOPO", zone="R93", format="GPKG", latest=True)
    >>> ign.download("bdtopo_r93/" + bdtopo["edition"].iloc[0], resources=bdtopo)
    """

    def __init__(self, timeout: float = 60):
        super().__init__(timeout)
        self._products: pd.DataFrame | None = None

    # ------------------------------------------------------------- feeds
    def _feed(self, path: str, **params) -> ET.Element:
        url = f"{DOWNLOAD_URL}/{path.lstrip('/')}"
        if params:
            url += "?" + urllib.parse.urlencode(params)
        return ET.fromstring(self._get(url))

    def _pages(self, path: str, **params) -> list[ET.Element]:
        """All the pages of a paginated feed (50 entries a page)."""
        pages = [self._feed(path, **params, page=1)]
        count = int(pages[0].get(GPF + "pagecount") or 1)
        pages += [self._feed(path, **params, page=n) for n in range(2, count + 1)]
        return pages

    def products(self, refresh: bool = False) -> pd.DataFrame:
        """Products of the download service: product, description, updated (cached)."""
        if refresh or self._products is None:
            rows = []
            for page in self._pages("capabilities"):
                for e in page.findall("atom:entry", NS):
                    rows.append(
                        {
                            "product": _text(e, "atom:title"),
                            "description": _text(e, "atom:content"),
                            "updated": _text(e, "atom:updated"),
                        }
                    )
            self._products = pd.DataFrame(
                rows, columns=["product", "description", "updated"]
            )
        return self._products

    def zones(self, product: str) -> pd.DataFrame:
        """Zones of a product (e.g. D013, R93, FXX), with their label."""
        feed = self._feed(f"resource/{urllib.parse.quote(product)}", limit=1)
        rows = [
            {"zone": z.get("term"), "label": z.get("label")}
            for z in feed.findall("gpf:zone", NS)
        ]
        return pd.DataFrame(rows, columns=["zone", "label"]).sort_values(
            "zone", ignore_index=True
        )

    def _entries(
        self, product: str, zone: str | None, format: str | None
    ) -> list[dict]:
        params = {k: v for k, v in {"zone": zone, "format": format}.items() if v}
        entries = []
        for page in self._pages(f"resource/{urllib.parse.quote(product)}", **params):
            for e in page.findall("atom:entry", NS):
                z, f = e.find("gpf:zone", NS), e.find("gpf:format", NS)
                entries.append(
                    {
                        "product": product,
                        "resource_id": _text(e, "atom:title"),
                        "title": _text(e, "atom:title"),
                        "zone": z.get("term") if z is not None else None,
                        "format": f.get("term") if f is not None else None,
                        "edition": _text(e, "gpf:editionDate"),
                        "updated": _text(e, "atom:updated"),
                    }
                )
        return entries

    def _files(self, entry: dict) -> list[dict]:
        """One row per file of an entry, with url, size and checksum."""
        path = f"resource/{urllib.parse.quote(entry['product'])}/"
        feed = self._feed(path + urllib.parse.quote(entry["resource_id"]))
        rows = []
        for e in feed.findall("atom:entry", NS):
            link = e.find("atom:link", NS)
            if link is None or not link.get("href"):
                continue
            size, md5 = link.get(GPF + "length"), _text(e, "atom:content")
            rows.append(
                {
                    **entry,
                    "url": link.get("href"),
                    "size": int(size) if size else None,
                    "checksum": f"md5:{md5}"
                    if md5 and re.fullmatch(r"[0-9a-f]{32}", md5)
                    else None,
                }
            )
        # some entries (CoSIA) also list the checksum of the archive as a file
        kept = [r for r in rows if not r["url"].lower().endswith(".md5")]
        return kept or rows

    # ------------------------------------------------------------ search
    def search(
        self,
        product: str,
        zone: str | None = None,
        format: str | None = None,
        title: str | None = None,
        edition: str | None = None,
        latest: bool = False,
    ) -> pd.DataFrame:
        """Files of a product matching the criteria, one row per file.

        Parameters
        ----------
        product : str
            Product name, as in `products()`, e.g. "BDTOPO", "ADMIN-EXPRESS-COG".
        zone : str, optional
            Zone code, as in `zones(product)`, e.g. "R93", "D013", "FXX".
        format : str, optional
            File format, e.g. "GPKG", "SHP".
        title : str, optional
            Text contained in the entry title, case insensitive, e.g.
            "TOUSTHEMES" (all themes of the BD TOPO) or "LAMB93".
        edition : str, optional
            Edition date, or its beginning: "2026-03-15", "2026".
        latest : bool
            Only keep the most recent edition of each zone, format and series
            (the title without its version number and date).

        Returns
        -------
        DataFrame
            One row per file, with the columns product, resource_id (entry
            name), title, zone, format, edition (ISO date), updated, url, size
            (bytes) and checksum (``"md5:<hex>"``).
        """
        entries = pd.DataFrame(
            self._entries(product, zone, format), columns=RESOURCE_COLUMNS[:7]
        )
        if title:
            entries = entries[
                entries["title"].str.lower().str.contains(title.lower(), regex=False)
            ]
        if edition:
            entries = entries[entries["edition"].fillna("").str.startswith(edition)]
        if latest and not entries.empty:
            series = entries["title"].map(_series)
            order = entries.assign(_s=series).sort_values("edition", kind="stable")
            last = order.drop_duplicates(["zone", "format", "_s"], keep="last")
            entries = entries.loc[entries.index.isin(last.index)]
        if len(entries) > 20:
            log.info("Reading the files of %d entries", len(entries))
        with ThreadPoolExecutor(5) as pool:
            files = pool.map(self._files, entries.to_dict("records"))
        rows = [row for entry_files in files for row in entry_files]
        if not rows:
            log.warning("No file matches the search criteria")
        return pd.DataFrame(rows, columns=RESOURCE_COLUMNS)

    # ---------------------------------------------------------- download
    def archive_members(self, row) -> list[tuple[str, int]]:
        """Files of a remote 7z archive, (name, size), read from its header only."""
        remote = _RemoteFile(self, row["url"], int(row["size"]))
        with py7zr.SevenZipFile(io.BufferedReader(remote, 1 << 16)) as z:
            return [
                (f.filename, f.uncompressed) for f in z.list() if not f.is_directory
            ]

    @staticmethod
    def _targets(members, folder: Path, data, docs) -> dict[str, Path]:
        """Where each kept archive member goes: data files in folder, docs in _docs."""
        targets: dict[str, Path] = {}
        for name in members:
            base = PurePosixPath(name).name
            if _matches(base, data):
                target = folder / base
            elif _matches(base, docs):
                target = folder / DOC_FOLDER / base
            else:
                continue
            if target in targets.values():
                raise ValueError(
                    f"Two files of the archive would be written to {target}"
                )
            targets[name] = target
        return targets

    @staticmethod
    def _is_archive(row, options: dict) -> bool:
        return options.get("extract", False) and str(row["url"]).lower().endswith(".7z")

    def _done(self, row, folder: Path, options: dict) -> list[Path] | None:
        if not self._is_archive(row, options):
            return super()._done(row, folder, options)
        if (folder / self._filename(row)).exists():
            return None  # downloaded, not yet extracted: _finish extracts it
        if _value(row.get("size")) is None:
            return None
        try:
            members = dict(self.archive_members(row))
        except (OSError, py7zr.exceptions.ArchiveError) as e:
            log.info("Cannot read the archive header of %s: %s", row["url"], e)
            return None
        targets = self._targets(members, folder, options["data"], options["docs"])
        if targets and all(
            t.exists() and t.stat().st_size == members[n] for n, t in targets.items()
        ):
            return sorted(targets.values())
        return None

    def _finish(self, path: Path, row, folder: Path, options: dict) -> list[Path]:
        if not self._is_archive(row, options):
            return [path]
        return self.extract(path, folder, data=options["data"], docs=options["docs"])

    def extract(
        self,
        archive: Path,
        folder: Path,
        data=DATA_PATTERNS,
        docs=DOC_PATTERNS,
        delete: bool = True,
    ) -> list[Path]:
        """Extract the data files of a 7z archive side by side in folder.

        The files matching `data` go to folder, those matching `docs` to
        folder/_docs, whatever their folder in the archive; the others are
        not extracted. Files already there are replaced. The archive is
        deleted afterwards when `delete` is True.
        """
        archive, folder = Path(archive), Path(folder)
        with py7zr.SevenZipFile(archive) as z:
            names = [f.filename for f in z.list() if not f.is_directory]
            targets = self._targets(names, folder, data, docs)
            if not targets:
                log.warning("No file of %s matches %s or %s", archive.name, data, docs)
            tmp = folder / f".{archive.name}.extract"
            shutil.rmtree(tmp, ignore_errors=True)
            try:
                if targets:
                    log.info("Extracting %d files of %s", len(targets), archive.name)
                    z.extract(path=tmp, targets=list(targets))
                for name, target in targets.items():
                    target.parent.mkdir(parents=True, exist_ok=True)
                    (tmp / name).replace(target)
            finally:
                shutil.rmtree(tmp, ignore_errors=True)
        if delete:
            archive.unlink()
        return sorted(targets.values())

    async def download_async(
        self,
        folder,
        resources: pd.DataFrame | None = None,
        overwrite: bool = False,
        max_concurrent: int = 2,
        extract: bool = True,
        data=DATA_PATTERNS,
        docs=DOC_PATTERNS,
        by_edition: bool = False,
        strict: bool = False,
        **criteria,
    ) -> list[Path]:
        """Download files of `search` and return the paths of the files kept.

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
        extract : bool
            Extract the 7z archives (data files in folder, documentation in
            folder/_docs) and delete them. A file already extracted with the
            size given by the archive header is not downloaded again.
        data, docs : patterns
            File name patterns of the data and documentation files to extract.
        by_edition : bool
            Put the files of each entry in a subfolder named by its edition,
            e.g. folder/2026-09-15/.
        strict : bool
            Raise OSError at the end if a download failed.
        **criteria
            Arguments of `search` (product, zone, format, title, edition, latest).
        """
        options = {"extract": extract, "data": tuple(data), "docs": tuple(docs)}
        return await self._download(
            folder,
            resources,
            overwrite,
            max_concurrent,
            criteria,
            options,
            by_edition,
            strict,
        )
