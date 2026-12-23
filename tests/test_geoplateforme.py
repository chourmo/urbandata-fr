"""Tests of urbandata_fr.provider and urbandata_fr.geoplateforme.

Offline tests use small Atom feeds shaped like the real ones and a local
HTTP server that accepts Range requests. Tests marked `network` call the
real download service of the Géoplateforme.
"""

import hashlib
import http.server
import threading
import urllib.parse

import pandas as pd
import py7zr
import pytest

from urbandata_fr import Geoplateforme
from urbandata_fr.geoplateforme import DOWNLOAD_URL, _series
from urbandata_fr.provider import Provider, check_checksum

# ------------------------------------------------------------------ feeds
HEAD = (
    '<feed xmlns="http://www.w3.org/2005/Atom" '
    'xmlns:gpf_dl="https://data.geopf.fr/annexes/ressources/xsd/gpf_dl.xsd" '
    'gpf_dl:page="{page}" gpf_dl:pagecount="{count}">'
)


def feed(body: str, page: int = 1, count: int = 1) -> bytes:
    return (HEAD.format(page=page, count=count) + body + "</feed>").encode()


def listing_entry(title, zone="R93", fmt="GPKG"):
    edition = title[-10:]
    return (
        f"<entry><title>{title}</title><updated>2026-04-02T14:59:00+01:00</updated>"
        f'<gpf_dl:zone term="{zone}" label="{zone} Zone"/>'
        f'<gpf_dl:format term="{fmt}" label="{fmt}"/>'
        f"<gpf_dl:editionDate>{edition}</gpf_dl:editionDate></entry>"
    )


def file_entry(url, size, md5):
    return (
        f'<entry><link href="{url}" rel="alternate" gpf_dl:length="{size}"/>'
        f"<content>{md5}</content></entry>"
    )


TITLES = [
    "BDTOPO_3-4_TOUSTHEMES_GPKG_LAMB93_R93_2025-03-15",
    "BDTOPO_3-5_TOUSTHEMES_GPKG_LAMB93_R93_2026-03-15",
    "BDTOPO_3-5_TOUSTHEMES_GPKG_LAMB93_R93_2026-09-15",
    "BDTOPO_3-5_TRANSPORT_GPKG_LAMB93_R93_2026-06-15",
]
MD5 = "0123456789abcdef0123456789abcdef"


@pytest.fixture
def ign(monkeypatch):
    """Geoplateforme answering from fake feeds; records the URLs asked."""
    asked = []

    def fake_get(self, url):
        asked.append(url)
        parsed = urllib.parse.urlparse(url)
        path = parsed.path.removeprefix(urllib.parse.urlparse(DOWNLOAD_URL).path)
        query = dict(urllib.parse.parse_qsl(parsed.query))
        page = int(query.get("page", 1))
        if path == "/capabilities":
            products = [["BDTOPO", "ADMIN-EXPRESS-COG"], ["RGEALTI"]][page - 1]
            body = "".join(
                f"<entry><title>{p}</title><content>{p} desc</content></entry>" for p in products
            )
            return feed(body, page, 2)
        if path == "/resource/BDTOPO":
            titles = [t for t in TITLES if query.get("zone", "R93") == "R93"]
            if "limit" in query:  # zones()
                zones = '<gpf_dl:zone term="R93" label="R93 PACA"/>'
                zones += '<gpf_dl:zone term="D013" label="D013 BdR"/>'
                return feed(zones)
            return feed(
                "".join(listing_entry(t) for t in titles[2 * (page - 1) : 2 * page]), page, 2
            )
        if path.startswith("/resource/BDTOPO/"):
            title = path.rsplit("/", 1)[1]
            url = f"{DOWNLOAD_URL}/download/BDTOPO/{title}/{title}.7z"
            return feed(file_entry(url, 1000, MD5))
        raise AssertionError(f"unexpected URL {url}")

    monkeypatch.setattr(Geoplateforme, "_get", fake_get)
    api = Geoplateforme()
    api.asked = asked
    return api


def test_products_reads_all_pages(ign):
    assert ign.products()["product"].tolist() == ["BDTOPO", "ADMIN-EXPRESS-COG", "RGEALTI"]


def test_zones(ign):
    assert ign.zones("BDTOPO")["zone"].tolist() == ["D013", "R93"]


def test_search(ign):
    df = ign.search("BDTOPO", zone="R93", format="GPKG")
    assert df["resource_id"].tolist() == TITLES
    assert df["edition"].tolist() == ["2025-03-15", "2026-03-15", "2026-09-15", "2026-06-15"]
    assert df["size"].tolist() == [1000] * 4
    assert df["checksum"].iloc[0] == f"md5:{MD5}"
    assert df["url"].iloc[0].endswith(f"/{TITLES[0]}.7z")
    assert any("zone=R93" in u and "format=GPKG" in u for u in ign.asked)


def test_search_title_and_edition(ign):
    df = ign.search("BDTOPO", title="tousthemes", edition="2026")
    assert df["edition"].tolist() == ["2026-03-15", "2026-09-15"]


def test_search_latest_groups_versions(ign):
    # 3-4 and 3-5 belong to the same series; TRANSPORT is another series
    df = ign.search("BDTOPO", latest=True)
    assert sorted(df["resource_id"]) == [TITLES[2], TITLES[3]]


def test_search_reads_files_of_kept_entries_only(ign):
    ign.search("BDTOPO", edition="2026-09-15")
    assert sum("/resource/BDTOPO/" in u for u in ign.asked) == 1


def test_search_empty_has_columns(ign):
    df = ign.search("BDTOPO", zone="D013")
    assert df.empty and "checksum" in df.columns


def test_series():
    assert _series(TITLES[0]) == _series(TITLES[1]) == "BDTOPO_TOUSTHEMES_GPKG_LAMB93_R93"


# ------------------------------------------------------------ HTTP server
class RangeHandler(http.server.BaseHTTPRequestHandler):
    """Serves self.server.files, with Range requests when ranges is True."""

    def do_GET(self):
        self.server.requests.append((self.path, self.headers.get("Range")))
        data = self.server.files.get(self.path)
        if data is None:
            self.send_error(404)
            return
        start, end = 0, len(data) - 1
        rng = self.headers.get("Range")
        if rng and self.server.ranges:
            first, _, last = rng.removeprefix("bytes=").partition("-")
            start, end = int(first), int(last) if last else len(data) - 1
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{end}/{len(data)}")
        else:
            self.send_response(200)
        body = data[start : end + 1]
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


@pytest.fixture
def server():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), RangeHandler)
    srv.files, srv.requests, srv.ranges = {}, [], True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    srv.url = f"http://127.0.0.1:{srv.server_port}"
    yield srv
    srv.shutdown()


def make_archive(path, files: dict[str, bytes]) -> bytes:
    with py7zr.SevenZipFile(path, "w") as z:
        for name, data in files.items():
            z.writestr(data, name)
    return path.read_bytes()


ARCHIVE_FILES = {
    "X/BDTOPO/1_DONNEES/BDT_R93/BDT_R93.gpkg": b"g" * 5000,
    "X/BDTOPO/2_METADONNEES/BDT_R93/IGNF_R93.xml": b"<xml/>",
    "X/BDTOPO/3_SUPPLEMENTS/EMPRISE/EMPRISE.shp": b"shp",
    "X/BDTOPO/LISEZ-MOI.pdf": b"%PDF",
}


def resource_row(url, data, checksum=None):
    return pd.DataFrame(
        [
            {
                "product": "BDTOPO",
                "resource_id": "X",
                "title": "X",
                "format": "GPKG",
                "edition": "2026-03-15",
                "url": url,
                "size": len(data),
                "checksum": checksum or f"md5:{hashlib.md5(data).hexdigest()}",
            }
        ]
    )


@pytest.fixture
def archive(server, tmp_path):
    data = make_archive(tmp_path / "src.7z", ARCHIVE_FILES)
    server.files["/X.7z"] = data
    return resource_row(f"{server.url}/X.7z", data), data


def test_download_extracts_data_and_docs(archive, tmp_path):
    res, _ = archive
    out = tmp_path / "out"
    paths = Geoplateforme().download(out, resources=res)
    names = sorted(str(p.relative_to(out)) for p in paths)
    assert names == ["BDT_R93.gpkg", "_docs/IGNF_R93.xml", "_docs/LISEZ-MOI.pdf"]
    assert (out / "BDT_R93.gpkg").read_bytes() == b"g" * 5000
    files = sorted(str(p.relative_to(out)) for p in out.rglob("*") if p.is_file())
    assert files == names  # no archive, no temporary folder, no shapefile
    assert sorted(p.name for p in out.iterdir()) == ["BDT_R93.gpkg", "_docs"]


def test_download_again_reads_only_the_header(archive, server, tmp_path):
    res, data = archive
    out = tmp_path / "out"
    first = Geoplateforme().download(out, resources=res)
    server.requests.clear()
    again = Geoplateforme().download(out, resources=res)
    assert again == first
    assert server.requests and all(r is not None for _, r in server.requests)
    assert not (out / "X.7z").exists()


def test_download_again_after_a_change(archive, server, tmp_path):
    res, _ = archive
    out = tmp_path / "out"
    Geoplateforme().download(out, resources=res)
    (out / "BDT_R93.gpkg").write_bytes(b"short")
    Geoplateforme().download(out, resources=res)
    assert (out / "BDT_R93.gpkg").read_bytes() == b"g" * 5000


def test_download_without_extraction(archive, tmp_path):
    res, data = archive
    paths = Geoplateforme().download(tmp_path, resources=res, extract=False)
    assert [p.name for p in paths] == ["X.7z"] and paths[0].read_bytes() == data


def test_download_extracts_an_archive_already_there(archive, server, tmp_path):
    res, data = archive
    (tmp_path / "X.7z").write_bytes(data)
    server.requests.clear()
    paths = Geoplateforme().download(tmp_path, resources=res)
    assert len(paths) == 3 and not server.requests


def test_download_custom_patterns(archive, tmp_path):
    res, _ = archive
    paths = Geoplateforme().download(tmp_path, resources=res, data=("*.shp",), docs=())
    assert [p.name for p in paths] == ["EMPRISE.shp"]


def test_download_bad_checksum(archive, tmp_path):
    res, _ = archive
    res["checksum"] = f"md5:{MD5}"
    out = tmp_path / "out"
    assert Geoplateforme().download(out, resources=res) == []
    assert list(out.iterdir()) == []  # the bad file is not kept


def test_download_resumes(archive, server, tmp_path):
    res, data = archive
    (tmp_path / "X.7z.part").write_bytes(data[:100])
    paths = Geoplateforme().download(tmp_path, resources=res, extract=False)
    assert paths[0].read_bytes() == data
    assert ("/X.7z", "bytes=100-") in server.requests


def test_download_restarts_when_range_is_ignored(archive, server, tmp_path):
    res, data = archive
    server.ranges = False
    (tmp_path / "X.7z.part").write_bytes(b"z" * 100)
    paths = Geoplateforme().download(tmp_path, resources=res, extract=False)
    assert paths[0].read_bytes() == data


def test_download_complete_part_is_not_fetched(archive, server, tmp_path):
    res, data = archive
    (tmp_path / "X.7z.part").write_bytes(data)
    server.requests.clear()
    paths = Geoplateforme().download(tmp_path, resources=res, extract=False)
    assert paths[0].read_bytes() == data and not server.requests


def test_two_files_with_the_same_name(server, tmp_path):
    data = make_archive(tmp_path / "src.7z", {"a/x.gpkg": b"1", "b/x.gpkg": b"2"})
    with pytest.raises(ValueError, match="Two files"):
        Geoplateforme().extract(tmp_path / "src.7z", tmp_path / "out")
    assert data and (tmp_path / "src.7z").exists()


def test_archive_members(archive):
    res, _ = archive
    members = dict(Geoplateforme().archive_members(res.iloc[0]))
    assert members["X/BDTOPO/LISEZ-MOI.pdf"] == 4


# ---------------------------------------------------------------- provider
def test_check_checksum(tmp_path):
    f = tmp_path / "f"
    f.write_bytes(b"abc")
    assert check_checksum(f, "md5:900150983cd24fb0d6963f7d28e17f72")
    assert check_checksum(f, "SHA1:A9993E364706816ABA3E25717850C26C9CD0D89D")
    assert not check_checksum(f, "md5:" + "0" * 32)
    with pytest.raises(ValueError):
        check_checksum(f, "900150983cd24fb0d6963f7d28e17f72")


def test_provider_filename():
    row = pd.Series({"resource_id": "r", "url": "https://x/a/b%20c.7z?x=1"})
    assert Provider._filename(row) == "b_c.7z"
    assert Provider._filename(pd.Series({"resource_id": "r", "url": "https://x/"})) == "r.bin"


def test_provider_search_is_abstract():
    with pytest.raises(NotImplementedError):
        Provider().search()


def test_size_mismatch_without_checksum(server, tmp_path):
    server.files["/f"] = b"abc"
    with pytest.raises(OSError, match="3 bytes received"):
        Provider()._fetch_to(f"{server.url}/f", tmp_path / "f", size=5)
    assert list(tmp_path.iterdir()) == []


# ------------------------------------------------------------- real service
@pytest.mark.network
def test_real_search_and_download(tmp_path):
    ign = Geoplateforme()
    assert "R93" in ign.zones("BDTOPO")["zone"].tolist()
    df = ign.search("BDTOPO", zone="SPM", format="GPKG", title="TRANSPORT", latest=True)
    assert len(df) == 1 and df["checksum"].iloc[0].startswith("md5:")
    paths = ign.download(tmp_path, resources=df)
    assert any(p.name == "troncon_de_route.gpkg" for p in paths)
    assert not list(tmp_path.glob("*.7z"))
