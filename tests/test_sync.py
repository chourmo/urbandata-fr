"""Tests of urbandata_fr.sync, with a fake catalog dataset and provider."""

import hashlib
from pathlib import Path

import pandas as pd
import pytest

from urbandata_fr import DataGouv, sync, validate_download
from urbandata_fr.sync import clean, pending

PUBLISHED = {"2024": b"a" * 10, "2025": b"b" * 20, "2026": b"c" * 30}


class FakeDataset:
    """The part of a cataloghelpers Dataset that sync uses."""

    def __init__(self, path: Path, download):
        self.path = path
        self.download = download
        path.mkdir(parents=True, exist_ok=True)

    def metadata(self):
        return {"title": "t", "download": self.download}

    def editions(self):
        return sorted(
            p.name
            for p in self.path.iterdir()
            if p.is_dir() and not p.name.startswith("_")
        )

    def __repr__(self):
        return "FakeDataset"


class FakeDataGouv(DataGouv):
    """DataGouv whose search lists files served by the local server."""

    def __init__(self, server, broken=()):
        super().__init__(timeout=5)
        self.server, self.broken, self.searches = server, broken, []

    def search(self, dataset, title=None, **kw):
        self.searches.append((dataset, title))
        rows = []
        for edition, data in PUBLISHED.items():
            name = f"f_{edition}.csv"
            self.server.files[f"/{name}"] = data
            rows.append(
                {
                    "resource_id": name,
                    "title": name,
                    "format": "csv",
                    "edition": edition,
                    "url": f"{self.server.url}/{name}",
                    "size": len(data),
                    "checksum": "sha1:"
                    + hashlib.sha1(
                        b"x" if edition in self.broken else data
                    ).hexdigest(),
                }
            )
        rows.append(
            {**rows[0], "resource_id": "doc", "title": "doc.pdf", "edition": None}
        )
        return pd.DataFrame(rows)


CONFIG = {"provider": "datagouv", "search": {"dataset": "baac", "title": "f_"}}


@pytest.fixture
def dataset(tmp_path):
    return FakeDataset(tmp_path / "baac", CONFIG)


@pytest.mark.parametrize(
    "config, problem",
    [
        (CONFIG, None),
        ({**CONFIG, "options": {}}, None),
        (
            {
                "provider": "geoplateforme",
                "search": {"product": "BDTOPO"},
                "options": {"extract": True},
            },
            None,
        ),
        ([], "mapping"),
        ({**CONFIG, "extra": 1}, "unknown keys"),
        ({**CONFIG, "provider": "transport"}, "'provider'"),
        ({"provider": "datagouv"}, "'search'"),
        ({**CONFIG, "search": {"zone": "R93"}}, "unknown search arguments"),
        ({**CONFIG, "options": {"extract": True}}, "unknown download options"),
        ({**CONFIG, "options": {"by_edition": True}}, "unknown download options"),
        ({**CONFIG, "options": []}, "'options'"),
    ],
)
def test_validate_download(config, problem):
    problems = validate_download(config)
    if problem is None:
        assert problems == []
    else:
        assert any(problem in p for p in problems), problems


def test_pending_empty_dataset_takes_the_latest(dataset, server):
    files = pending(dataset, provider=FakeDataGouv(server))
    assert files["edition"].tolist() == ["2026"]


def test_pending_newer_than_local_only(dataset, server):
    (dataset.path / "2025").mkdir()
    assert pending(dataset, provider=FakeDataGouv(server))["edition"].tolist() == [
        "2026"
    ]
    (dataset.path / "2026").mkdir()
    assert pending(dataset, provider=FakeDataGouv(server)).empty


def test_pending_since_completes_history(dataset, server):
    (dataset.path / "2026").mkdir()
    files = pending(dataset, since="2024", provider=FakeDataGouv(server))
    assert files["edition"].tolist() == ["2024", "2025"]


def test_sync_is_a_dry_run_by_default(dataset, server):
    files = sync(dataset, provider=FakeDataGouv(server))
    assert len(files) == 1 and list(dataset.path.iterdir()) == []
    assert not server.requests


def test_sync_apply(dataset, server):
    (dataset.path / "2024").mkdir()
    sync(dataset, apply=True, provider=FakeDataGouv(server))
    assert dataset.editions() == ["2024", "2025", "2026"]
    assert (dataset.path / "2026" / "f_2026.csv").read_bytes() == PUBLISHED["2026"]
    assert not list(dataset.path.glob("_*"))
    assert sync(dataset, provider=FakeDataGouv(server)).empty  # nothing left


def test_sync_failure_keeps_no_edition(dataset, server):
    with pytest.raises(OSError, match="downloads failed"):
        sync(dataset, apply=True, provider=FakeDataGouv(server, broken={"2026"}))
    assert dataset.editions() == []
    assert [p.name for p in dataset.path.iterdir()] == ["_2026.download"]
    assert [p.name for p in clean(dataset)] == ["_2026.download"]
    assert list(dataset.path.iterdir()) == []


def test_sync_resumes_an_interrupted_edition(dataset, server):
    tmp = dataset.path / "_2026.download"
    tmp.mkdir()
    (tmp / "f_2026.csv.part").write_bytes(PUBLISHED["2026"][:5])
    sync(dataset, apply=True, provider=FakeDataGouv(server))
    assert (dataset.path / "2026" / "f_2026.csv").read_bytes() == PUBLISHED["2026"]
    assert ("/f_2026.csv", "bytes=5-") in server.requests


def test_sync_passes_the_search_arguments(dataset, server):
    provider = FakeDataGouv(server)
    sync(dataset, provider=provider)
    assert provider.searches == [("baac", "f_")]


def test_sync_needs_a_configuration(tmp_path):
    for download in [None, {}, {"provider": "nope", "search": {}}]:
        with pytest.raises(ValueError, match="download configuration"):
            sync(FakeDataset(tmp_path / "x", download))


@pytest.mark.parametrize("provider", ["lidarhd", "bdortho"])
def test_sync_leaves_a_cache_of_tiles(tmp_path, provider):
    dataset = FakeDataset(tmp_path / "tiles", {"provider": provider})
    (dataset.path / "tile.tif").write_bytes(b"x")
    assert validate_download(dataset.download) == []
    for files in (
        sync(dataset),
        sync(dataset, apply=True),
        pending(dataset, since="2020"),
    ):
        assert files.empty
        assert {"edition", "size", "url"} <= set(files.columns)
    assert [p.name for p in dataset.path.iterdir()] == ["tile.tif"]


@pytest.mark.parametrize(
    "config, problem",
    [
        ({"provider": "lidarhd", "search": {"layer": "mnt"}}, None),
        ({"provider": "bdortho", "options": {"max_concurrent": 2}}, None),
        ({"provider": "lidarhd", "search": {"zone": "R93"}}, "unknown search"),
        ({"provider": "lidarhd", "search": "mnt"}, "'search' must be"),
        ({"provider": "bdortho", "options": {"extract": True}}, "unknown download"),
        ({"provider": "lidar"}, "'provider' must be one of"),
        ({"provider": "datagouv"}, "'search' must be"),
    ],
)
def test_validate_download_of_tiles(config, problem):
    problems = validate_download(config)
    if problem is None:
        assert problems == []
    else:
        assert len(problems) == 1 and problem in problems[0]
