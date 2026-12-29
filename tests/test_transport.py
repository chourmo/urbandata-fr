"""Tests of urbandata_fr.transport and of the command line.

Offline tests use small fake API answers shaped like the real ones.
Tests marked `network` call the real APIs: run them with `pytest -m network`.
"""

import asyncio
import functools
import http.server
import threading
import time
import urllib.error
import urllib.request

import pandas as pd
import pytest

from urbandata_fr import cli
from urbandata_fr.transport import GEO_API_URL, TransportDataGouv

# ----------------------------------------------------------------- fake data
AOMS = {
    "features": [
        {
            "properties": {
                "nom": "Rennes Métropole",
                "siren": "243500139",
                "insee_commune_principale": "35238",
                "departement": "35",
            }
        },
        {
            "properties": {
                "nom": "Île-de-France Mobilités",
                "siren": "287500078",
                "insee_commune_principale": "75056",
                "departement": "75",
            }
        },
        # A region acting as AOM appears once per CC, with the same SIREN
        {
            "properties": {
                "nom": "Région Bretagne (CC de Belle Ile en Mer)",
                "siren": "233500016",
                "insee_commune_principale": "56241",
                "departement": "56",
            }
        },
        {
            "properties": {
                "nom": "Région Bretagne (CC Leff Armor Communauté)",
                "siren": "233500016",
                "insee_commune_principale": "22158",
                "departement": "22",
            }
        },
    ]
}


def resource(id, format="GTFS", title="Réseau", url=None, **kw):
    return {
        "id": id,
        "format": format,
        "title": title,
        "type": "main",
        "is_available": True,
        "updated": "2026-11-01",
        "url": url or f"https://example.org/{id}.zip",
        **kw,
    }


DATASETS = [
    {  # owned by Rennes Métropole, covers its EPCI
        "id": "d1",
        "slug": "star-rennes",
        "title": "Réseau STAR",
        "type": "public-transit",
        "legal_owners": [{"type": "aom", "siren": "243500139"}],
        "covered_area": [
            {"type": "epci", "insee": "243500139", "nom": "Rennes Métropole"}
        ],
        "resources": [
            resource(11, "GTFS", "STAR GTFS"),
            resource(12, "gtfs-rt", "STAR temps réel"),
            resource(13, "NeTEx", "STAR NeTEx", is_available=False),
        ],
    },
    {  # owned by region Bretagne (insee, no siren), covers the region
        "id": "d2",
        "slug": "breizhgo",
        "title": "BreizhGo",
        "type": "public-transit",
        "legal_owners": [{"type": "region", "insee": "53", "name": "Bretagne"}],
        "covered_area": [{"type": "region", "insee": "53", "nom": "Bretagne"}],
        "resources": [resource(21, "GTFS", "BreizhGo cars")],
    },
    {  # a commune of Bretagne, known only through its departement
        "id": "d3",
        "slug": "vannes",
        "title": "Kicéo Vannes",
        "type": "public-transit",
        "legal_owners": [],
        "covered_area": [{"type": "commune", "insee": "56260", "nom": "Vannes"}],
        "resources": [resource(31, "GTFS", "Kicéo")],
    },
    {  # PACA, named with a typographic apostrophe
        "id": "d4",
        "slug": "zou",
        "title": "ZOU",
        "type": "public-transit",
        "legal_owners": [],
        "covered_area": [
            {"type": "departement", "insee": "13", "nom": "Bouches-du-Rhône"}
        ],
        "resources": [resource(41, "GTFS", "ZOU")],
    },
    {  # national dataset
        "id": "d5",
        "slug": "sncf",
        "title": "SNCF",
        "type": "public-transit",
        "legal_owners": [],
        "covered_area": [{"type": "pays", "insee": "FR", "nom": "France"}],
        "resources": [resource(51, "GTFS", "TER")],
    },
    {  # other dataset type
        "id": "d6",
        "slug": "velos-rennes",
        "title": "Vélos Rennes",
        "type": "bike-data",
        "legal_owners": [{"type": "aom", "siren": "243500139"}],
        "covered_area": [
            {"type": "epci", "insee": "243500139", "nom": "Rennes Métropole"}
        ],
        "resources": [resource(61, "gbfs", "Vélos GBFS")],
    },
]

GEO = {
    "regions": [
        {"code": "53", "nom": "Bretagne"},
        {"code": "93", "nom": "Provence-Alpes-Côte d'Azur"},
        {"code": "11", "nom": "Île-de-France"},
        {"code": "94", "nom": "Corse"},
    ],
    "departements": [
        {"code": "35", "codeRegion": "53"},
        {"code": "56", "codeRegion": "53"},
        {"code": "13", "codeRegion": "93"},
        {"code": "75", "codeRegion": "11"},
    ],
    "epcis": [{"code": "243500139", "codesRegions": ["53"]}],
}


@pytest.fixture
def api(monkeypatch):
    """TransportDataGouv answering with the fake data, no network.

    Patched on the class, so that instances made by the CLI use it too.
    """

    def fake_get_json(self, path, base=None, **params):
        if base == GEO_API_URL:
            return GEO[path]
        return {"datasets": DATASETS, "aoms/geojson": AOMS}[path]

    monkeypatch.setattr(TransportDataGouv, "_get_json", fake_get_json)
    return TransportDataGouv()


# ------------------------------------------------------------------ find_aom
@pytest.mark.parametrize(
    "key", ["243500139", "35238", "Rennes Métropole", "rennes metropole", "Rennes"]
)
def test_find_aom(api, key):
    assert api.find_aom(key)["siren"] == "243500139"


def test_find_aom_unknown(api):
    with pytest.raises(ValueError, match="No AOM"):
        api.find_aom("Lyon")


def test_find_aom_shared_siren(api):
    with pytest.raises(ValueError, match="matches 2 AOMs"):
        api.find_aom("233500016")


def test_find_aom_ambiguous_name(api):
    with pytest.raises(ValueError, match="Several AOMs"):
        api.find_aom("Région Bretagne")


# ------------------------------------------------------------------- regions
@pytest.mark.parametrize(
    "key, code",
    [
        ("53", "53"),
        ("Bretagne", "53"),
        ("bretagne", "53"),
        ("Provence", "93"),
        ("Provence-Alpes-Côte d’Azur", "93"),
        ("ile-de-france", "11"),
    ],
)
def test_find_region(api, key, code):
    assert api.find_region(key) == code


def test_find_region_unknown(api):
    with pytest.raises(ValueError, match="No region"):
        api.find_region("Atlantis")


def test_dataset_regions(api):
    regions = {d["id"]: api._dataset_regions(d) for d in DATASETS}
    assert regions == {
        "d1": {"53"},
        "d2": {"53"},
        "d3": {"53"},
        "d4": {"93"},
        "d5": set(),
        "d6": {"53"},
    }


# -------------------------------------------------------------------- search
def ids(df):
    return sorted(df["resource_id"])


def test_search_defaults(api):
    # public transit only, no real-time feed, available only
    assert ids(api.search()) == [11, 21, 31, 41, 51]


def test_search_aom(api):
    assert ids(api.search(aom="Rennes")) == [11]


def test_search_region(api):
    assert ids(api.search(region="Bretagne")) == [11, 21, 31]


def test_search_format_keeps_realtime(api):
    assert ids(api.search(format="GTFS-RT")) == [12]


def test_search_realtime(api):
    assert ids(api.search(aom="Rennes", realtime=True)) == [11, 12]


def test_search_unavailable(api):
    assert ids(api.search(aom="Rennes", available_only=False)) == [11, 13]


def test_search_type_none(api):
    assert ids(api.search(type=None, aom="Rennes", realtime=True)) == [11, 12, 61]


@pytest.mark.parametrize("dataset", ["d3", "vannes", "kiceo"])
def test_search_dataset(api, dataset):
    assert ids(api.search(dataset=dataset)) == [31]


def test_search_title(api):
    assert ids(api.search(title="cars")) == [21]


def test_search_empty_has_columns(api):
    df = api.search(title="nothing like this")
    assert df.empty and "url" in df.columns


# ----------------------------------------------------------------- filenames
def row(**kw):
    base = {
        "dataset_slug": "star-rennes",
        "dataset_id": "d1",
        "resource_id": 11,
        "format": "GTFS",
        "url": "https://example.org/feed",
    }
    return pd.Series({**base, **kw})


@pytest.mark.parametrize(
    "kw, expected",
    [
        ({}, "star-rennes_11.zip"),  # archive format, URL without suffix
        ({"format": "NeTEx", "url": "https://x/a.xml"}, "star-rennes_11.zip"),
        ({"format": "csv", "url": "https://x/a.CSV"}, "star-rennes_11.csv"),
        ({"format": "csv"}, "star-rennes_11.csv"),  # suffix from format
        ({"format": "csv lonlat/xy"}, "star-rennes_11.csv_lonlat_xy"),
        ({"format": None}, "star-rennes_11.bin"),
        ({"dataset_slug": float("nan")}, "d1_11.zip"),
        ({"dataset_slug": "a b/c"}, "a_b_c_11.zip"),
    ],
)
def test_filename(kw, expected):
    assert TransportDataGouv._filename(row(**kw)) == expected


# ------------------------------------------------------------------ download
@pytest.fixture
def server(tmp_path):
    """Local HTTP server serving tmp_path/srv, yields its base URL."""
    root = tmp_path / "srv"
    root.mkdir()
    (root / "ok.zip").write_bytes(b"x" * 1_000_000)
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=root)
    handler.log_message = lambda *a: None
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()


def resources(*urls):
    return pd.DataFrame(
        [
            {
                "dataset_slug": "ds",
                "dataset_id": "d",
                "resource_id": i,
                "format": "GTFS",
                "url": u,
            }
            for i, u in enumerate(urls)
        ]
    )


def test_download(server, tmp_path):
    out = tmp_path / "out"
    paths = TransportDataGouv().download(out, resources=resources(f"{server}/ok.zip"))
    assert [p.name for p in paths] == ["ds_0.zip"]
    assert paths[0].stat().st_size == 1_000_000


def test_download_failures_do_not_stop_batch(server, tmp_path):
    out = tmp_path / "out"
    res = resources(
        f"{server}/ok.zip", f"{server}/missing.zip", "http://127.0.0.1:1/x.zip"
    )
    paths = TransportDataGouv(timeout=5).download(out, resources=res)
    assert [p.name for p in paths] == ["ds_0.zip"]
    assert sorted(p.name for p in out.iterdir()) == ["ds_0.zip"]  # no .part left


def test_download_skips_existing(server, tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    (out / "ds_0.zip").write_bytes(b"old")
    paths = TransportDataGouv().download(out, resources=resources(f"{server}/ok.zip"))
    assert paths[0].read_bytes() == b"old"
    paths = TransportDataGouv().download(
        out, resources=resources(f"{server}/ok.zip"), overwrite=True
    )
    assert paths[0].stat().st_size == 1_000_000


def test_download_duplicates(server, tmp_path):
    res = pd.concat([resources(f"{server}/ok.zip")] * 2)
    paths = TransportDataGouv().download(tmp_path / "out", resources=res)
    assert len(paths) == 1


def test_download_empty(tmp_path):
    assert TransportDataGouv().download(tmp_path, resources=resources()) == []


def test_download_resources_and_criteria(tmp_path):
    with pytest.raises(ValueError, match="not both"):
        TransportDataGouv().download(tmp_path, resources=resources(), aom="x")


def test_download_inside_running_loop(server, tmp_path):
    async def main():  # as in Jupyter: a loop is already running
        return TransportDataGouv().download(
            tmp_path, resources=resources(f"{server}/ok.zip")
        )

    assert len(asyncio.run(main())) == 1


# ------------------------------------------------------- several AOMs, latest
def test_search_several_aoms(api):
    assert ids(api.search(aom=["Rennes", "287500078"])) == [11]


def test_search_departement(api):
    assert ids(api.search(departement="35")) == [11]
    assert ids(api.search(departement=["35", "75"])) == [11]


def test_search_departement_without_aom(api):
    assert api.search(departement="99").empty


def test_aoms_in_departement(api):
    assert list(api.aoms_in_departement(["35", "22"])["siren"]) == [
        "243500139",
        "233500016",
    ]


def test_search_latest(api):
    older = resource(14, "GTFS", "STAR GTFS ancien", updated="2026-10-01")
    newer = resource(15, "GTFS", "STAR GTFS futur", updated="2026-12-01")
    undated = resource(16, "GTFS", "STAR GTFS sans date", updated=None)
    star = {
        **DATASETS[0],
        "resources": [older, *DATASETS[0]["resources"], newer, undated],
    }
    api._datasets = [star, *DATASETS[1:]]
    assert ids(api.search(aom="Rennes")) == [11, 14, 15, 16]
    # one GTFS per dataset: the most recent one
    assert ids(api.search(aom="Rennes", latest=True)) == [15]
    assert ids(api.search(latest=True)) == [15, 21, 31, 41, 51]


def test_latest_keeps_types_and_formats_apart():
    df = pd.DataFrame(
        {
            "dataset_id": ["d", "d", "d", "d"],
            "type": ["main", "main", "main", "documentation"],
            "format": ["GTFS", "GTFS", "NeTEx", "GTFS"],
            "updated": ["2026-01-01", "2026-02-01", "2026-01-01", "2026-01-01"],
            "resource_id": [1, 2, 3, 4],
        }
    )
    assert list(TransportDataGouv._latest(df)["resource_id"]) == [2, 3, 4]


# ------------------------------------------------------------------ filters
def test_filters(api):
    assert api.filters() == {
        "types": ["bike-data", "public-transit"],
        "resource_types": ["main"],
        "formats": ["gbfs", "GTFS", "gtfs-rt", "NeTEx"],
    }
    assert api.filters(type="bike-data")["formats"] == ["gbfs"]


# ------------------------------------------------------- AOM lookups, token
def http_error(code):
    return urllib.error.HTTPError("https://x", code, "error", None, None)


def test_aom_of_commune(monkeypatch):
    calls = []

    def fake_get_json(self, path, base=None, **params):
        calls.append((path, params))
        if path == "aoms/00000":
            raise http_error(404)
        return {"nom": "Rennes Métropole", "siren": "243500139"}

    monkeypatch.setattr(TransportDataGouv, "_get_json", fake_get_json)
    api = TransportDataGouv()
    assert api.aom_of_commune("35238")["siren"] == "243500139"
    assert api.aom_of_commune("00000") is None
    assert api.aom_at(-1.68, 48.11)["siren"] == "243500139"
    assert calls[-1] == ("aoms", {"lon": -1.68, "lat": 48.11})


def test_aom_lookup_other_errors_raise(monkeypatch):
    def fake_get_json(self, path, base=None, **params):
        raise http_error(500)

    monkeypatch.setattr(TransportDataGouv, "_get_json", fake_get_json)
    with pytest.raises(urllib.error.HTTPError):
        TransportDataGouv().aom_of_commune("35238")


@pytest.mark.parametrize("token, expected", [(None, None), ("abc", "abc")])
def test_token_header(monkeypatch, token, expected):
    sent = []

    def fake_urlopen(req, timeout):
        sent.append(req)
        raise OSError("no network in tests")

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(OSError):
        TransportDataGouv(token=token).datasets()
    assert sent[0].get_header("Authorization") == expected
    assert sent[0].get_header("User-agent") == "urbandata-fr"


# ------------------------------------------------------- slow download
@pytest.fixture
def slow_server():
    """Serves 4 chunks, 0.3 s apart: 1.2 s in all, never 0.5 s without data."""

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", "4000")
            self.end_headers()
            for _ in range(4):
                time.sleep(0.3)
                self.wfile.write(b"x" * 1000)
                self.wfile.flush()

        def log_message(self, *a):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()


def test_timeout_is_per_operation(slow_server, tmp_path):
    # the whole download takes longer than the timeout, and must not fail
    paths = TransportDataGouv(timeout=0.5).download(
        tmp_path, resources=resources(f"{slow_server}/slow.zip")
    )
    assert len(paths) == 1 and paths[0].stat().st_size == 4000


# ---------------------------------------------------------------------- CLI
def test_cli_type_filters_datasets(api, capsys):
    # --type is the dataset type: bike-data keeps only the bike dataset
    with pytest.raises(SystemExit) as e:
        cli.main(["--type", "bike-data", "--realtime", "--dry-run"])
    assert e.value.code == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines == [
        "Vélos Rennes | main | gbfs | 2026-11-01 | https://example.org/61.zip"
    ]


def test_cli_all_types(api, capsys):
    with pytest.raises(SystemExit):
        cli.main(["--type", "all", "--aom", "Rennes", "--realtime", "--dry-run"])
    assert len(capsys.readouterr().out.splitlines()) == 3


def test_cli_departement_and_last(api, capsys):
    with pytest.raises(SystemExit):
        cli.main(["--aom-departement", "35", "--last", "--dry-run"])
    assert capsys.readouterr().out.startswith("Réseau STAR | main | GTFS |")


def test_cli_lists(api, capsys):
    with pytest.raises(SystemExit):
        cli.main(["--list-filters"])
    out = capsys.readouterr().out
    assert "Dataset types (2):" in out and "Formats (3):" in out
    with pytest.raises(SystemExit):
        cli.main(["--list-aoms"])
    assert "- Rennes Métropole (243500139)" in capsys.readouterr().out


def test_cli_unknown_aom(api):
    with pytest.raises(SystemExit) as e:
        cli.main(["--aom", "Atlantis", "--dry-run"])
    assert e.value.code == 2


def test_cli_download(api, server, tmp_path, monkeypatch):
    star = {
        **DATASETS[0],
        "resources": [resource(11, "GTFS", "STAR GTFS", url=f"{server}/ok.zip")],
    }
    monkeypatch.setattr(
        TransportDataGouv, "datasets", lambda self, refresh=False: [star]
    )
    out = tmp_path / "out"
    with pytest.raises(SystemExit) as e:
        cli.main(["--aom", "Rennes", "--output-dir", str(out)])
    assert e.value.code == 0
    assert [p.name for p in out.iterdir()] == ["star-rennes_11.zip"]


# ------------------------------------------------------------- real API
@pytest.fixture(scope="module")
def real_api():
    return TransportDataGouv()


@pytest.mark.network
def test_real_find_aom(real_api):
    assert real_api.find_aom("287500078")["nom"] == "Île-de-France Mobilités"
    assert real_api.find_aom("Rennes Métropole")["siren"] == "243500139"


@pytest.mark.network
def test_real_search_aom(real_api):
    df = real_api.search(aom="Rennes Métropole", format="GTFS")
    assert not df.empty


@pytest.mark.network
def test_real_search_region(real_api):
    df = real_api.search(region="Bretagne", format="GTFS")
    # many local networks, not only the few region-wide datasets
    assert df["dataset_id"].nunique() > 10


@pytest.mark.network
def test_real_download(real_api, tmp_path):
    df = real_api.search(aom="Rennes Métropole", format="GTFS").head(1)
    paths = real_api.download(tmp_path, resources=df)
    assert len(paths) == 1 and paths[0].stat().st_size > 0


@pytest.mark.network
def test_real_aom_lookups(real_api):
    assert real_api.aom_of_commune("13055")["siren"] == "200054807"
    assert real_api.aom_at(5.37, 43.30)["siren"] == "200054807"  # Marseille
    assert real_api.aom_at(0, 0) is None  # in the sea, far from France
