"""Tests of urbandata_fr.datagouv and of the by_edition option of the downloads.

Offline tests use small API answers shaped like the real ones; tests marked
`network` call the real API of data.gouv.fr.
"""

import hashlib
import urllib.parse

import pandas as pd
import pytest

from urbandata_fr import DataGouv
from urbandata_fr.datagouv import API_URL, edition_of


def res(id, title, url=None, type="main", format="csv", size=10, checksum="sha1:ab"):
    algo, _, value = checksum.partition(":") if checksum else ("", "", "")
    return {
        "id": id,
        "title": title,
        "type": type,
        "format": format,
        "url": url or f"https://static.data.gouv.fr/resources/baac/20261030-1/{id}.csv",
        "filesize": size,
        "checksum": {"type": algo, "value": value} if checksum else None,
        "last_modified": "2026-10-30T14:15:00+00:00",
    }


BAAC = {
    "id": "d1",
    "slug": "baac",
    "resources": [
        res("r1", "Usagers_2025.csv"),
        res("r2", "Caract_2025.csv"),
        res("r3", "Usagers_2024.csv"),
        res("r4", "vehicules-immatricule-baac-2024.csv", checksum=None, size=None),
        res("r5", "Base agrégée de 2005 à 2010"),
        res("r6", "Description des bases 2025", type="documentation", format="pdf"),
    ],
}

SEARCH = {
    1: {
        "data": [
            {
                "id": "d1",
                "slug": "baac",
                "title": "BAAC",
                "organization": {"name": "Ministère de l'intérieur"},
                "license": "fr-lo",
                "frequency": "annual",
                "last_update": "2026-12-01",
                "resources": BAAC["resources"],
            }
        ],
        "next_page": "page2",
    },
    2: {
        "data": [{"id": "d2", "slug": "rennes", "organization": {"name": "Rennes"}}],
        "next_page": None,
    },
}


@pytest.fixture
def dg(monkeypatch):
    asked = []

    def fake_get_json(self, path, **params):
        asked.append((path, params))
        if path == "datasets/baac/":
            return BAAC
        if path == "datasets/":
            return SEARCH[params["page"]]
        raise AssertionError(path)

    monkeypatch.setattr(DataGouv, "_get_json", fake_get_json)
    api = DataGouv()
    api.asked = asked
    return api


@pytest.mark.parametrize(
    "text, edition",
    [
        ("Usagers_2025.csv", "2025"),
        ("vehicules-immatricule-baac-2025.csv", "2025"),
        ("2026-11.csv", "2026-11"),
        ("export_2026_03_15.zip", "2026-03-15"),
        ("Bilan 2024, mise à jour 2025-02", "2025-02"),  # the most precise date
        ("Base agrégée de 2005 à 2010", None),  # two years: no edition
        ("20261201-155531", None),  # timestamps are not editions
        ("id-1234567.csv", None),
        (None, None),
    ],
)
def test_edition_of(text, edition):
    assert edition_of(text) == edition


def test_search(dg):
    df = dg.search("baac")
    assert df["resource_id"].tolist() == ["r1", "r2", "r3", "r4", "r5"]  # main only
    assert df["edition"].tolist()[:4] == ["2025", "2025", "2024", "2024"]
    assert pd.isna(df["edition"].iloc[4])
    assert df["checksum"].iloc[0] == "sha1:ab" and pd.isna(df["checksum"].iloc[3])
    assert df["size"].iloc[0] == 10 and pd.isna(df["size"].iloc[3])


def test_search_criteria(dg):
    assert dg.search("baac", title="usagers")["resource_id"].tolist() == ["r1", "r3"]
    assert dg.search("baac", edition="2024")["resource_id"].tolist() == ["r3", "r4"]
    assert dg.search("baac", type=None, format="PDF")["resource_id"].tolist() == ["r6"]
    assert dg.search("baac", format="zip").empty
    assert dg.search("baac", exclude_title="USAGERS")["resource_id"].tolist() == [
        "r2",
        "r4",
        "r5",
    ]
    assert dg.search("baac", title="2025", exclude_title="caract")[
        "resource_id"
    ].tolist() == ["r1"]


def test_search_latest(dg):
    assert dg.search("baac", latest=True)["resource_id"].tolist() == ["r1", "r2"]


def test_dataset_is_cached(dg):
    dg.search("baac")
    dg.search("baac", latest=True)
    assert len(dg.asked) == 1


def test_search_datasets(dg):
    df = dg.search_datasets("accidents")
    assert df["slug"].tolist() == ["baac", "rennes"] and df["resources"].iloc[0] == 6
    assert dg.search_datasets("accidents", organization="intérieur")[
        "slug"
    ].tolist() == ["baac"]
    assert len(dg.search_datasets("accidents", max_results=1)) == 1


@pytest.mark.parametrize(
    "title, url, expected",
    [
        ("Usagers_2025.csv", "https://x/r/usagers-2025.csv", "Usagers_2025.csv"),
        ("Base de 2005 à 2010", "https://x/r/donnees.csv", "donnees.csv"),
        ("a/b.csv", "https://x/r/c.csv", "c.csv"),
    ],
)
def test_filename(title, url, expected):
    row = pd.Series({"resource_id": "r", "title": title, "format": "csv", "url": url})
    assert DataGouv._filename(row) == expected


def test_real_api_url():
    assert urllib.parse.urlparse(API_URL).netloc == "www.data.gouv.fr"


# ---------------------------------------------------------------- download
def rows(server, files: dict[str, bytes], editions):
    out = []
    for (name, data), edition in zip(files.items(), editions, strict=True):
        server.files[f"/{name}"] = data
        out.append(
            {
                "resource_id": name,
                "title": name,
                "format": "csv",
                "edition": edition,
                "url": f"{server.url}/{name}",
                "size": len(data),
                "checksum": "sha1:" + hashlib.sha1(data).hexdigest(),
            }
        )
    return pd.DataFrame(out)


def test_download_by_edition(server, tmp_path):
    df = rows(server, {"a_2024.csv": b"a", "a_2025.csv": b"bb"}, ["2024", "2025"])
    paths = DataGouv().download(tmp_path, resources=df, by_edition=True)
    assert sorted(p.relative_to(tmp_path).as_posix() for p in paths) == [
        "2024/a_2024.csv",
        "2025/a_2025.csv",
    ]


def test_download_by_edition_needs_an_edition(server, tmp_path):
    df = rows(server, {"a.csv": b"a"}, [None])
    with pytest.raises(ValueError, match="no edition"):
        DataGouv().download(tmp_path, resources=df, by_edition=True)


def test_download_by_edition_refuses_odd_editions(server, tmp_path):
    df = rows(server, {"a.csv": b"a"}, ["../x"])
    with pytest.raises(ValueError, match="not an ISO date"):
        DataGouv().download(tmp_path, resources=df, by_edition=True)


def test_download_refuses_two_files_with_the_same_name(server, tmp_path):
    df = rows(server, {"a.csv": b"a"}, ["2025"])
    df = pd.concat([df, df.assign(resource_id="other")])
    with pytest.raises(ValueError, match="Several resources"):
        DataGouv().download(tmp_path, resources=df)
    assert list(tmp_path.iterdir()) == []


def test_download_checks_sha1(server, tmp_path):
    df = rows(server, {"a.csv": b"a"}, ["2025"]).assign(checksum="sha1:" + "0" * 40)
    assert DataGouv().download(tmp_path, resources=df) == []


# ------------------------------------------------------------ real service
@pytest.mark.network
def test_real_search_and_download(tmp_path):
    dg = DataGouv()
    baac = "53698f4ca3a729239d2036df"
    df = dg.search(baac, title="lieux", latest=True)
    assert len(df) == 1 and df["checksum"].iloc[0].startswith("sha1:")
    paths = dg.download(tmp_path, resources=df, by_edition=True)
    assert paths[0].parent.name == df["edition"].iloc[0]
