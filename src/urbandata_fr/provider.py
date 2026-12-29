"""Common base of the data providers: search a table of resources, download them."""

from __future__ import annotations

import asyncio
import hashlib
import http.client
import logging
import re
import shutil
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pandas as pd

log = logging.getLogger("urbandata_fr")

USER_AGENT = "urbandata-fr"

# Columns every provider returns from `search`; providers add their own.
# Optional columns used by `download` when present: size (bytes) and checksum
# ("md5:<hex>", "sha1:<hex>"), checked after the download, and edition (ISO date).
COMMON_COLUMNS = ["resource_id", "title", "format", "url"]

CHUNK = 1 << 20

# Editions usable as folder names: 2026, 2026-11, 2026-03-15
EDITION = re.compile(r"\d{4}(-\d{2}(-\d{2})?)?")


def _value(x):
    """x, or None if it is missing (None, NaN or empty string)."""
    if x is None or (isinstance(x, float) and pd.isna(x)) or x is pd.NA or x == "":
        return None
    return x


def file_checksum(path: Path, algorithm: str) -> str:
    """Hexadecimal digest of a file, e.g. file_checksum(path, "md5")."""
    h = hashlib.new(algorithm)
    with open(path, "rb") as f:
        while chunk := f.read(CHUNK):
            h.update(chunk)
    return h.hexdigest()


def check_checksum(path: Path, checksum: str) -> bool:
    """Whether the file matches a checksum written "<algorithm>:<hex>"."""
    algorithm, _, expected = checksum.partition(":")
    if not expected:
        raise ValueError(f"Checksum {checksum!r} is not written '<algorithm>:<hex>'")
    return file_checksum(path, algorithm.lower()) == expected.lower()


class Provider:
    """Base of the providers of urbandata-fr.

    A provider has a `search(**criteria)` method returning a DataFrame with
    one row per downloadable resource, with at least the columns
    resource_id, title, format and url, and `download(folder, ...)`, which
    downloads the rows of a search (or searches with the criteria) into a
    folder. When the table has the columns size and checksum, the files are
    checked after download, and an interrupted download resumes where it
    stopped the next time.

    Parameters
    ----------
    timeout : float
        Network timeout in seconds, for each network operation: a large file
        can take longer to download as long as data keeps coming.
    """

    def __init__(self, timeout: float = 60):
        self.timeout = timeout

    # ------------------------------------------------------------- network
    def _headers(self) -> dict[str, str]:
        return {"User-Agent": USER_AGENT}

    def _open(self, url: str, headers: dict[str, str] | None = None):
        req = urllib.request.Request(
            url, headers={**self._headers(), **(headers or {})}
        )
        return urllib.request.urlopen(req, timeout=self.timeout)

    def _get(self, url: str) -> bytes:
        with self._open(url) as resp:
            return resp.read()

    # -------------------------------------------------------------- search
    def search(self, **criteria) -> pd.DataFrame:
        """Resources matching the criteria, one row per resource."""
        raise NotImplementedError

    # ------------------------------------------------------------ download
    @staticmethod
    def _filename(row) -> str:
        """File name of a resource: the last part of its URL path."""
        name = Path(urllib.parse.urlparse(str(row["url"])).path).name
        name = re.sub(r"[^\w.-]+", "_", urllib.parse.unquote(name))
        return name or f"{row['resource_id']}.bin"

    def _fetch_to(
        self, url: str, path: Path, size: int | None = None, checksum: str | None = None
    ) -> None:
        """Stream url to path through a temporary .part file.

        With a checksum, an interrupted download keeps its .part file and the
        next call resumes it (HTTP Range request); the file is checked
        against size and checksum before being renamed. Without a checksum,
        the .part file is removed on any error.
        """
        tmp = path.with_name(path.name + ".part")
        offset = tmp.stat().st_size if checksum and tmp.exists() else 0
        if size is not None and offset > size:
            tmp.unlink()
            offset = 0
        try:
            if size is None or offset < size:
                headers = {"Range": f"bytes={offset}-"} if offset else {}
                with self._open(url, headers) as resp:
                    if offset and resp.status != 206:  # range ignored: restart
                        offset = 0
                    if offset:
                        log.info("Resuming %s at %d bytes", path.name, offset)
                    with open(tmp, "ab" if offset else "wb") as f:
                        shutil.copyfileobj(resp, f, CHUNK)
        except BaseException:
            if not checksum:
                tmp.unlink(missing_ok=True)
            raise
        got = tmp.stat().st_size
        if size is not None and got != size:
            if got > size or not checksum:
                tmp.unlink()
            raise OSError(f"{path.name}: {got} bytes received, {size} expected")
        if checksum and not check_checksum(tmp, checksum):
            tmp.unlink()
            raise ValueError(f"{path.name}: checksum differs from {checksum}")
        tmp.replace(path)

    def _done(self, row, folder: Path, options: dict) -> list[Path] | None:
        """Paths of the resource already in folder, None if it must be fetched."""
        path = folder / self._filename(row)
        return [path] if path.exists() else None

    def _finish(self, path: Path, row, folder: Path, options: dict) -> list[Path]:
        """Work after a download (e.g. extraction): returns the final paths."""
        return [path]

    def _get_one(self, row, folder: Path, overwrite: bool, options: dict) -> list[Path]:
        """Download one resource (in a worker thread) and return its paths."""
        if not overwrite and (done := self._done(row, folder, options)) is not None:
            log.info("Skipping %s: already downloaded", row["resource_id"])
            return done
        path = folder / self._filename(row)
        if overwrite or not path.exists():
            log.info("Downloading %s", row["url"])
            size = _value(row.get("size"))
            self._fetch_to(
                row["url"],
                path,
                size=int(size) if size is not None else None,
                checksum=_value(row.get("checksum")),
            )
        return self._finish(path, row, folder, options)

    async def download_async(
        self,
        folder,
        resources: pd.DataFrame | None = None,
        overwrite: bool = False,
        max_concurrent: int = 5,
        by_edition: bool = False,
        strict: bool = False,
        **criteria,
    ) -> list[Path]:
        """Download resources concurrently and return the file paths.

        A failed download is logged and skipped: the other downloads go on
        and only the paths of the files present on disk are returned (or an
        error is raised at the end, with ``strict``).

        Parameters
        ----------
        folder : Path or string
            Destination folder for downloaded files, created if needed.
        resources : DataFrame, optional
            Result of `search` (possibly further filtered). If None, `search`
            is called with `criteria`.
        overwrite : bool
            Re-download files that already exist.
        max_concurrent : int
            Maximum number of simultaneous downloads.
        by_edition : bool
            Put each file in a subfolder named by its edition, e.g.
            folder/2025/; needs an edition column.
        strict : bool
            Raise OSError at the end if a download failed.
        **criteria
            Arguments of `search`.
        """
        return await self._download(
            folder,
            resources,
            overwrite,
            max_concurrent,
            criteria,
            {},
            by_edition,
            strict,
        )

    @staticmethod
    def _edition_folder(row, folder: Path) -> Path:
        edition = _value(row.get("edition"))
        if edition is None:
            raise ValueError(f"Resource {row['resource_id']} has no edition")
        if not EDITION.fullmatch(str(edition)):
            raise ValueError(
                f"Edition {edition!r} is not an ISO date (2026, 2026-11...)"
            )
        return folder / str(edition)

    async def _download(
        self,
        folder,
        resources: pd.DataFrame | None,
        overwrite: bool,
        max_concurrent: int,
        criteria: dict,
        options: dict,
        by_edition: bool = False,
        strict: bool = False,
    ) -> list[Path]:
        """download_async, with provider options passed to _done and _finish."""
        if resources is None:
            resources = await asyncio.to_thread(self.search, **criteria)
        elif criteria:
            raise ValueError("Pass either resources or search criteria, not both")

        resources = resources.drop_duplicates("resource_id")
        if resources.empty:
            log.warning("No resource to download")
            return []

        folder = Path(folder)
        rows = [row for _, row in resources.iterrows()]
        folders = [
            self._edition_folder(r, folder) if by_edition else folder for r in rows
        ]
        paths = [f / self._filename(r) for f, r in zip(folders, rows, strict=True)]
        twice = sorted({str(p) for p in paths if paths.count(p) > 1})
        if twice:
            raise ValueError(
                f"Several resources would be written to {', '.join(twice)}"
            )
        for f in set(folders):
            f.mkdir(parents=True, exist_ok=True)
        sem = asyncio.Semaphore(max(1, max_concurrent))

        async def fetch(row, folder: Path) -> list[Path] | None:
            async with sem:
                try:
                    return await asyncio.to_thread(
                        self._get_one, row, folder, overwrite, options
                    )
                except (OSError, http.client.HTTPException, ValueError) as e:
                    log.error(
                        "Failed to download resource %s (%s): %s",
                        row["resource_id"],
                        row["url"],
                        e,
                    )
                    return None

        results = await asyncio.gather(
            *(fetch(r, f) for r, f in zip(rows, folders, strict=True))
        )
        failed = sum(r is None for r in results)
        if failed:
            log.warning("%d of %d downloads failed", failed, len(rows))
            if strict:
                raise OSError(f"{failed} of {len(rows)} downloads failed")
        return [p for r in results if r is not None for p in r]

    def download(self, *args, **kwargs) -> list[Path]:
        """Blocking wrapper around `download_async` (same arguments).

        Safe to call from a running event loop (e.g. Jupyter); in async code
        prefer awaiting `download_async`.
        """
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(self.download_async(*args, **kwargs))
        with ThreadPoolExecutor(1) as pool:
            return pool.submit(
                asyncio.run, self.download_async(*args, **kwargs)
            ).result()
