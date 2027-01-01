"""Tests of urbandata_fr.sync, with a dataset folder and a fake provider."""

import hashlib
from pathlib import Path

import pandas as pd
import pytest

from urbandata_fr import DataGouv, sync, validate_download
from urbandata_fr.sync import clean, pending

PUBLISHED = {"2024": b"a" * 10, "2025": b"b" * 20, "2026": b"c" * 30}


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


def editions(folder: Path) -> list[str]:
    return sorted(p.name for p in folder.iterdir() if not p.name.startswith("_"))


@pytest.fixture
def folder(tmp_path):
    path = tmp_path / "baac"
    path.mkdir()
    return path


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


def test_pending_empty_folder_takes_the_latest(folder, server):
    files = pending(folder, CONFIG, provider=FakeDataGouv(server))
    assert files["edition"].tolist() == ["2026"]


def test_pending_newer_than_local_only(folder, server):
    (folder / "2025").mkdir()
    found = pending(folder, CONFIG, provider=FakeDataGouv(server))
    assert found["edition"].tolist() == ["2026"]
    (folder / "2026").mkdir()
    assert pending(folder, CONFIG, provider=FakeDataGouv(server)).empty


def test_only_edition_folders_count(folder, server):
    (folder / "2025").mkdir()
    (folder / "_docs").mkdir()
    (folder / "notes").mkdir()
    (folder / "2027").write_bytes(b"a file, not an edition")
    found = pending(folder, CONFIG, provider=FakeDataGouv(server))
    assert found["edition"].tolist() == ["2026"]


def test_pending_since_completes_history(folder, server):
    (folder / "2026").mkdir()
    files = pending(folder, CONFIG, since="2024", provider=FakeDataGouv(server))
    assert files["edition"].tolist() == ["2024", "2025"]


def test_sync_is_a_dry_run_by_default(folder, server):
    files = sync(folder, CONFIG, provider=FakeDataGouv(server))
    assert len(files) == 1 and list(folder.iterdir()) == []
    assert not server.requests


def test_sync_apply(folder, server):
    (folder / "2024").mkdir()
    sync(str(folder), CONFIG, apply=True, provider=FakeDataGouv(server))
    assert editions(folder) == ["2024", "2025", "2026"]
    assert (folder / "2026" / "f_2026.csv").read_bytes() == PUBLISHED["2026"]
    assert not list(folder.glob("_*"))
    assert sync(folder, CONFIG, provider=FakeDataGouv(server)).empty  # nothing left


def test_sync_creates_the_folder(tmp_path, server):
    folder = tmp_path / "new" / "baac"
    assert len(sync(folder, CONFIG, provider=FakeDataGouv(server))) == 1
    assert not folder.exists()
    sync(folder, CONFIG, apply=True, provider=FakeDataGouv(server))
    assert editions(folder) == ["2026"]


def test_sync_failure_keeps_no_edition(folder, server):
    with pytest.raises(OSError, match="downloads failed"):
        sync(folder, CONFIG, apply=True, provider=FakeDataGouv(server, broken={"2026"}))
    assert editions(folder) == []
    assert [p.name for p in folder.iterdir()] == ["_2026.download"]
    assert [p.name for p in clean(folder)] == ["_2026.download"]
    assert list(folder.iterdir()) == []


def test_sync_resumes_an_interrupted_edition(folder, server):
    tmp = folder / "_2026.download"
    tmp.mkdir()
    (tmp / "f_2026.csv.part").write_bytes(PUBLISHED["2026"][:5])
    sync(folder, CONFIG, apply=True, provider=FakeDataGouv(server))
    assert (folder / "2026" / "f_2026.csv").read_bytes() == PUBLISHED["2026"]
    assert ("/f_2026.csv", "bytes=5-") in server.requests


def test_sync_passes_the_search_arguments(folder, server):
    provider = FakeDataGouv(server)
    sync(folder, CONFIG, provider=provider)
    assert provider.searches == [("baac", "f_")]


@pytest.mark.parametrize("config", [None, {}, {"provider": "nope", "search": {}}])
def test_sync_needs_a_configuration(folder, config):
    with pytest.raises(ValueError, match="download configuration"):
        sync(folder, config)


@pytest.mark.parametrize("provider", ["lidarhd", "bdortho"])
def test_sync_leaves_a_cache_of_tiles(folder, provider):
    config = {"provider": provider}
    (folder / "tile.tif").write_bytes(b"x")
    assert validate_download(config) == []
    for files in (
        sync(folder, config),
        sync(folder, config, apply=True),
        pending(folder, config, since="2020"),
    ):
        assert files.empty
        assert {"edition", "size", "url"} <= set(files.columns)
    assert [p.name for p in folder.iterdir()] == ["tile.tif"]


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
