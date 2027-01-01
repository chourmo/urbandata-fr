"""Download the new editions of a dataset, from its download configuration.

A dataset is a folder with one sub-folder per edition, named with its ISO date
(``2026``, ``2026-09`` or ``2026-03-15``). The download configuration says where
its editions come from; the caller gives it, read from wherever it is kept::

    {
        "provider": "geoplateforme",  # or datagouv, openstreetmap, dido
        "search": {"product": "BDTOPO", "zone": "R93", "format": "GPKG"},
        "options": {"extract": True},  # optional, arguments of download
    }

A configuration whose provider is ``lidarhd`` or ``bdortho`` is the one of a
cache of raster tiles, downloaded by area: it has no editions, and sync leaves
the folder as it is.
"""

from __future__ import annotations

import inspect
import os
import shutil
from collections.abc import Mapping
from pathlib import Path

import pandas as pd

from .datagouv import DataGouv
from .dido import DiDo
from .geoplateforme import Geoplateforme
from .lidar import LidarHD
from .ortho import BDOrtho
from .osm import OpenStreetMap
from .provider import EDITION, Provider, log

PROVIDERS: dict[str, type[Provider]] = {
    "geoplateforme": Geoplateforme,
    "datagouv": DataGouv,
    "openstreetmap": OpenStreetMap,
    "dido": DiDo,
}
"""Providers usable in a download configuration, by name."""

TILE_PROVIDERS: dict[str, type[Provider]] = {
    "lidarhd": LidarHD,
    "bdortho": BDOrtho,
}
"""Providers of tiles by area: their datasets are caches, never synchronised."""

CONFIG_KEYS = {"provider", "search", "options"}
# Columns of the empty table returned for a cache of tiles
_CACHE_COLUMNS = ["resource_id", "title", "format", "url", "edition", "size"]

# Arguments of download set by sync itself
_RESERVED = {"self", "folder", "resources", "by_edition", "strict", "criteria"}


def _parameters(function) -> set[str]:
    return {
        name
        for name, p in inspect.signature(function).parameters.items()
        if p.kind not in (p.VAR_KEYWORD, p.VAR_POSITIONAL)
    }


def validate_download(config) -> list[str]:
    """Problems of a download configuration (an empty list if it is valid)."""
    if not isinstance(config, Mapping):
        return ["'download' must be a mapping"]
    problems = []
    unknown = set(config) - CONFIG_KEYS
    if unknown:
        problems.append(f"unknown keys: {', '.join(sorted(unknown))}")
    name = config.get("provider")
    providers = PROVIDERS | TILE_PROVIDERS
    if name not in providers:
        problems.append(f"'provider' must be one of {', '.join(sorted(providers))}")
        return problems
    cls = providers[name]
    tiles = name in TILE_PROVIDERS  # the area is given at each download
    search, options = (
        config.get("search", {} if tiles else None),
        config.get("options", {}),
    )
    if not isinstance(search, dict) or not (search or tiles):
        problems.append("'search' must be a mapping of search arguments")
    else:
        bad = set(search) - _parameters(cls.search)
        if bad:
            problems.append(
                f"unknown search arguments of {name}: {', '.join(sorted(bad))}"
            )
    if not isinstance(options, dict):
        problems.append("'options' must be a mapping of download arguments")
    else:
        bad = set(options) - (_parameters(cls.download_async) - _RESERVED)
        if bad:
            problems.append(
                f"unknown download options of {name}: {', '.join(sorted(bad))}"
            )
    return problems


def _check(config) -> None:
    if not config:
        raise ValueError("No download configuration was given")
    problems = validate_download(config)
    if problems:
        raise ValueError(f"Invalid download configuration: {'; '.join(problems)}")


def _local_editions(folder: Path) -> list[str]:
    """Sorted names of the edition folders of a dataset (none if it is absent)."""
    if not folder.is_dir():
        return []
    return sorted(
        p.name for p in folder.iterdir() if p.is_dir() and EDITION.fullmatch(p.name)
    )


def pending(
    folder: str | os.PathLike,
    config: Mapping,
    since: str | None = None,
    provider: Provider | None = None,
) -> pd.DataFrame:
    """Files of the published editions that sync would download.

    Nothing for a cache of tiles (providers of ``TILE_PROVIDERS``). Else, the
    editions more recent than the latest edition of the folder (the
    latest published one if it has none); with ``since``, all the
    published editions from ``since`` on that the folder lacks.

    Parameters
    ----------
    folder : path
        The folder of the dataset, with one sub-folder per edition.
    config : mapping
        The download configuration: ``provider``, ``search`` and, optionally,
        ``options``.
    since : str, optional
        First edition to consider, e.g. "2024": completes the history.
    provider : Provider, optional
        The provider to use (e.g. with another timeout); by default one of
        the class given by the configuration.
    """
    _check(config)
    folder = Path(folder)
    if config["provider"] in TILE_PROVIDERS:
        log.info("%s is a cache of tiles: nothing to synchronise", folder)
        return pd.DataFrame(columns=_CACHE_COLUMNS)
    provider = provider or PROVIDERS[config["provider"]]()
    found = provider.search(**config["search"])
    missing = found["edition"].isna()
    if missing.any():
        log.warning("%d files without edition are left out", int(missing.sum()))
    found = found[~missing]
    published = sorted(found["edition"].unique())
    local = _local_editions(folder)
    if since is not None:
        wanted = [e for e in published if e >= since and e not in local]
    elif local:
        wanted = [e for e in published if e > local[-1]]
    else:
        wanted = published[-1:]
    return found[found["edition"].isin(wanted)].sort_values("edition", kind="stable")


def sync(
    folder: str | os.PathLike,
    config: Mapping,
    apply: bool = False,
    since: str | None = None,
    provider: Provider | None = None,
) -> pd.DataFrame:
    """Downloads the new editions of a dataset, with ``apply=True``.

    Without ``apply``, only returns the files that would be downloaded (see
    ``pending``), with their edition and size. With ``apply``, each edition
    is downloaded in a hidden folder ``_<edition>.download`` of the dataset
    folder, renamed ``<edition>`` once all its files are there: an interrupted
    download resumes at the next call and never looks like an edition.

    Parameters
    ----------
    folder : path
        The folder of the dataset; ``apply=True`` creates it if needed.
    config : mapping
        The download configuration: ``provider``, ``search`` and, optionally,
        ``options``.
    apply : bool
        Download; otherwise only list.
    since : str, optional
        Also download the editions from ``since`` on that the folder lacks.
    provider : Provider, optional
        The provider to use instead of a new one of the configured class.

    Returns
    -------
    DataFrame
        The files of the editions to download (or downloaded), as returned
        by the provider's search.

    Raises
    ------
    ValueError
        If the download configuration is missing or invalid.
    OSError
        If a download failed (the editions already renamed stay).
    """
    _check(config)
    if config["provider"] in TILE_PROVIDERS:
        return pending(folder, config)
    provider = provider or PROVIDERS[config["provider"]]()
    files = pending(folder, config, since=since, provider=provider)
    if not apply:
        return files
    root = Path(folder)
    for edition, rows in files.groupby("edition", sort=True):
        if not EDITION.fullmatch(str(edition)):
            raise ValueError(f"Edition {edition!r} is not an ISO date")
        target = root / str(edition)
        if target.exists():
            raise FileExistsError(f"{target} already exists")
        tmp = root / f"_{edition}.download"
        log.info("Downloading edition %s (%d files) in %s", edition, len(rows), root)
        provider.download(tmp, resources=rows, strict=True, **config.get("options", {}))
        leftovers = list(tmp.glob("*.part"))
        if leftovers:
            raise OSError(f"Edition {edition}: incomplete files {leftovers}")
        os.rename(tmp, target)
    return files


def clean(folder: str | os.PathLike) -> list[Path]:
    """Deletes the folders of interrupted syncs (``_<edition>.download``)."""
    leftovers = sorted(Path(folder).glob("_*.download"))
    for leftover in leftovers:
        shutil.rmtree(leftover)
    return leftovers
