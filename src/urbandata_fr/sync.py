"""Download the new editions of a catalog dataset, from its download configuration.

The configuration is the ``download`` key of the ``metadata.yaml`` of a
Sources dataset of cataloghelpers::

    download:
      provider: geoplateforme          # geoplateforme or datagouv
      search: {product: BDTOPO, zone: R93, format: GPKG, title: TOUSTHEMES}
      options: {extract: true}         # optional, arguments of download

urbandata-fr does not import cataloghelpers: ``sync`` only uses the
``path``, ``metadata()`` and ``editions()`` of the dataset it is given.
"""

from __future__ import annotations

import inspect
import os
import shutil
from pathlib import Path

import pandas as pd

from .datagouv import DataGouv
from .geoplateforme import Geoplateforme
from .provider import EDITION, Provider, log

PROVIDERS: dict[str, type[Provider]] = {
    "geoplateforme": Geoplateforme,
    "datagouv": DataGouv,
}
"""Providers usable in a download configuration, by name."""

CONFIG_KEYS = {"provider", "search", "options"}

# Arguments of download set by sync itself
_RESERVED = {"self", "folder", "resources", "by_edition", "strict", "criteria"}


def _parameters(function) -> set[str]:
    return {
        name
        for name, p in inspect.signature(function).parameters.items()
        if p.kind not in (p.VAR_KEYWORD, p.VAR_POSITIONAL)
    }


def validate_download(config) -> list[str]:
    """Problems of a download configuration (the ``download`` key)."""
    if not isinstance(config, dict):
        return ["'download' must be a mapping"]
    problems = []
    unknown = set(config) - CONFIG_KEYS
    if unknown:
        problems.append(f"unknown keys: {', '.join(sorted(unknown))}")
    name = config.get("provider")
    if name not in PROVIDERS:
        problems.append(f"'provider' must be one of {', '.join(sorted(PROVIDERS))}")
        return problems
    cls = PROVIDERS[name]
    search, options = config.get("search"), config.get("options", {})
    if not isinstance(search, dict) or not search:
        problems.append("'search' must be a mapping of search arguments")
    else:
        bad = set(search) - _parameters(cls.search)
        if bad:
            problems.append(f"unknown search arguments of {name}: {', '.join(sorted(bad))}")
    if not isinstance(options, dict):
        problems.append("'options' must be a mapping of download arguments")
    else:
        bad = set(options) - (_parameters(cls.download_async) - _RESERVED)
        if bad:
            problems.append(f"unknown download options of {name}: {', '.join(sorted(bad))}")
    return problems


def _config(dataset) -> dict:
    config = (dataset.metadata() or {}).get("download")
    if not config:
        raise ValueError(f"{dataset!r} has no download configuration in its metadata.yaml")
    problems = validate_download(config)
    if problems:
        raise ValueError(f"Invalid download configuration of {dataset!r}: {'; '.join(problems)}")
    return config


def pending(dataset, since: str | None = None, provider: Provider | None = None) -> pd.DataFrame:
    """Files of the published editions that sync would download.

    The editions more recent than the latest edition of the dataset (the
    latest published one if the dataset has none); with ``since``, all the
    published editions from ``since`` on that the dataset lacks.

    Parameters
    ----------
    dataset : cataloghelpers.Dataset
        A Sources dataset with a download configuration.
    since : str, optional
        First edition to consider, e.g. "2024": completes the history.
    provider : Provider, optional
        The provider to use (e.g. with another timeout); by default one of
        the class given by the configuration.
    """
    config = _config(dataset)
    provider = provider or PROVIDERS[config["provider"]]()
    found = provider.search(**config["search"])
    missing = found["edition"].isna()
    if missing.any():
        log.warning("%d files without edition are left out", int(missing.sum()))
    found = found[~missing]
    published = sorted(found["edition"].unique())
    local = dataset.editions()
    if since is not None:
        wanted = [e for e in published if e >= since and e not in local]
    elif local:
        wanted = [e for e in published if e > local[-1]]
    else:
        wanted = published[-1:]
    return found[found["edition"].isin(wanted)].sort_values("edition", kind="stable")


def sync(
    dataset,
    apply: bool = False,
    since: str | None = None,
    provider: Provider | None = None,
) -> pd.DataFrame:
    """Downloads the new editions of a catalog dataset, with ``apply=True``.

    Without ``apply``, only returns the files that would be downloaded (see
    ``pending``), with their edition and size. With ``apply``, each edition
    is downloaded in a hidden folder ``_<edition>.download`` of the dataset,
    renamed ``<edition>`` once all its files are there: an interrupted
    download resumes at the next call and never looks like an edition.

    Parameters
    ----------
    dataset : cataloghelpers.Dataset
        A Sources dataset whose metadata.yaml has a ``download`` key.
    apply : bool
        Download; otherwise only list.
    since : str, optional
        Also download the editions from ``since`` on that the dataset lacks.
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
        If the dataset has no valid download configuration.
    OSError
        If a download failed (the editions already renamed stay).
    """
    config = _config(dataset)
    provider = provider or PROVIDERS[config["provider"]]()
    files = pending(dataset, since=since, provider=provider)
    if not apply:
        return files
    root = Path(dataset.path)
    for edition, rows in files.groupby("edition", sort=True):
        if not EDITION.fullmatch(str(edition)):
            raise ValueError(f"Edition {edition!r} is not an ISO date")
        target = root / str(edition)
        if target.exists():
            raise FileExistsError(f"{target} already exists")
        tmp = root / f"_{edition}.download"
        log.info("Downloading edition %s (%d files) of %r", edition, len(rows), dataset)
        provider.download(tmp, resources=rows, strict=True, **config.get("options", {}))
        leftovers = list(tmp.glob("*.part"))
        if leftovers:
            raise OSError(f"Edition {edition}: incomplete files {leftovers}")
        os.rename(tmp, target)
    return files


def clean(dataset) -> list[Path]:
    """Deletes the folders of interrupted syncs (``_<edition>.download``)."""
    folders = sorted(Path(dataset.path).glob("_*.download"))
    for folder in folders:
        shutil.rmtree(folder)
    return folders
