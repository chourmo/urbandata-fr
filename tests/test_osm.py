"""Tests of urbandata_fr.osm.

Offline tests use a small OpenStreetMap file written here, and a local HTTP server
which answers as Geofabrik. The test marked `network` reads the real list of extracts.
"""

import hashlib
import json

import geopandas as gpd
import osmium
import pandas as pd
import provenancehelpers as ph
import pyarrow.parquet as pq
import pytest
import shapely

from urbandata_fr import OpenStreetMap, convert_osm, read_osm, sync, validate_download

PARKING = {"amenity": ["parking", "parking_space"]}


def square(first, x, y, size=0.001):
    """Nodes of a square and their coordinates"""
    corners = [(x, y), (x + size, y), (x + size, y + size), (x, y + size)]
    return {first + i: xy for i, xy in enumerate(corners)}


@pytest.fixture(scope="session")
def pbf(tmp_path_factory):
    """Car parks, a walled pitch, walls and a bus route around Marseille"""
    path = tmp_path_factory.mktemp("osm") / "town-261229.osm.pbf"
    nodes = {
        **square(1, 5.38, 43.30),
        **square(11, 5.39, 43.30, 0.002),
        **square(21, 5.3905, 43.3005, 0.0005),
        **square(31, 5.40, 43.30),
    }
    mutable = osmium.osm.mutable
    with osmium.SimpleWriter(str(path)) as out:
        for i, xy in nodes.items():
            tags = {"amenity": "parking", "name": "Près du port"} if i == 1 else {}
            out.add_node(mutable.Node(id=i, location=xy, tags=tags, version=1))

        def way(i, refs, **tags):
            out.add_way(mutable.Way(id=i, nodes=refs, tags=tags, version=1))

        closed = [1, 2, 3, 4, 1]
        way(100, closed, amenity="parking", access="private", capacity="012")
        way(101, closed, barrier="wall")
        way(102, [1, 2, 3], barrier="fence")
        way(103, [11, 12, 13, 14, 11])
        way(104, [21, 22, 23, 24, 21])
        way(105, [31, 32, 33, 34, 31], barrier="fence", leisure="pitch")
        way(106, [31, 32, 33, 34, 31], barrier="hedge", area="yes")
        way(107, [31, 32, 33, 34, 31], leisure="track")
        # a node out of the extract
        way(108, [1, 999], barrier="wall")
        way(109, closed, amenity="school")
        out.add_relation(
            mutable.Relation(
                id=200,
                version=1,
                members=[("w", 103, "outer"), ("w", 104, "inner")],
                tags={"type": "multipolygon", "amenity": "parking", "fee": "yes"},
            )
        )
        out.add_relation(
            mutable.Relation(
                id=201,
                version=1,
                members=[("w", 102, "")],
                tags={"type": "route", "amenity": "parking"},
            )
        )
    return path


def test_objects_with_a_tag(pbf):
    res = read_osm(pbf, PARKING)

    assert list(res.columns) == ["osm_type", "osm_id", "amenity", "tags", "geometry"]
    keys = list(zip(res["osm_type"], res["osm_id"], strict=True))
    assert keys == [("node", 1), ("relation", 200), ("way", 100)]
    assert res.crs == "EPSG:4326"
    assert res.geom_type.tolist() == ["Point", "Polygon", "Polygon"]
    # the hole of the multipolygon
    assert len(res.geometry[1].interiors) == 1
    assert json.loads(res["tags"][0])["name"] == "Près du port"
    # as in the source: text
    assert json.loads(res["tags"][2])["capacity"] == "012"


def test_columns(pbf):
    res = read_osm(pbf, {"amenity": "parking"}, columns=["access", "fee"])

    assert res["access"].isna().tolist() == [True, True, False]
    assert res["fee"].dropna().tolist() == ["yes"]
    assert str(res["access"].dtype) == "string[pyarrow]"
    with pytest.raises(ValueError, match="Reserved"):
        read_osm(pbf, PARKING, columns=["tags"])


def test_closed_ways_are_lines_or_areas(pbf, caplog):
    res = read_osm(pbf, {"barrier": True, "leisure": ["pitch", "track"]})

    kinds = res.set_index("osm_id").geom_type.to_dict()
    assert kinds == {
        101: "LineString",
        102: "LineString",
        105: "Polygon",
        106: "Polygon",
        107: "LineString",
    }
    assert "1 objects have no valid geometry" in caplog.text


def test_area(pbf):
    town = gpd.GeoSeries([shapely.box(5.395, 43.29, 5.41, 43.31)], crs=4326)
    res = read_osm(pbf, {"barrier": True}, area=town)
    assert res["osm_id"].tolist() == [105, 106]
    bounds = town.to_crs(2154).total_bounds
    assert read_osm(pbf, {"barrier": True}, area=bounds)["osm_id"].tolist() == [
        105,
        106,
    ]


def test_nothing_found(pbf, tmp_path):
    res = read_osm(pbf, {"amenity": "cinema"})
    assert res.empty and res.crs == "EPSG:4326"
    path = convert_osm(pbf, tmp_path / "none.parquet", {"amenity": "cinema"})
    assert gpd.read_parquet(path).empty


@pytest.mark.parametrize(
    "tags", [None, {}, "amenity", {"amenity": None}, {"amenity": []}, {"fee": [False]}]
)
def test_wrong_tags(pbf, tags):
    with pytest.raises(ValueError):
        read_osm(pbf, tags)


def test_convert(pbf, tmp_path):
    dest = tmp_path / "new" / "parking.parquet"
    assert convert_osm(pbf, dest, PARKING, edition="2026-12-29") == dest

    expected = read_osm(pbf, PARKING)
    res = gpd.read_parquet(dest).sort_values(["osm_type", "osm_id"])
    assert res["osm_id"].tolist() == expected["osm_id"].tolist()
    assert shapely.equals(res.geometry.to_numpy(), expected.geometry.to_numpy()).all()
    # an area is read alone
    assert len(gpd.read_parquet(dest, bbox=(5.389, 43.2, 5.395, 43.4))) == 1
    prov = ph.from_metadata(pq.read_schema(dest).metadata)
    assert not ph.validate(prov)
    assert prov["parameters"]["tags"] == {"amenity": ["parking", "parking_space"]}
    assert "OpenStreetMap" in prov["parameters"]["attribution"]
    assert prov["sources"][0]["edition"] == "2026-12-29"
    with pytest.raises(FileExistsError):
        convert_osm(pbf, dest, PARKING)
    convert_osm(pbf, dest, PARKING, overwrite=True)
    assert [p.name for p in dest.parent.iterdir()] == ["parking.parquet"]


# --- Geofabrik -------------------------------------------------------------


@pytest.fixture
def geofabrik(server, pbf):
    data = pbf.read_bytes()
    folder = "/europe/france/provence-alpes-cote-d-azur"
    stem = "provence-alpes-cote-d-azur"
    index = {
        "features": [
            {
                "properties": {
                    "id": stem,
                    "name": "Provence Alpes-Cote-d'Azur",
                    "parent": "france",
                    "urls": {"pbf": f"{server.url}{folder}/{stem}-latest.osm.pbf"},
                }
            },
            {"properties": {"id": "corse", "name": "Corse", "urls": {"pbf": "x/c"}}},
            {"properties": {"id": "us", "name": "USA", "urls": {}}},
        ]
    }
    dates = ["140101", "260101", "261228", "261229"]
    links = [f'<a href="{stem}-{d}.osm.pbf">x</a>' for d in dates]
    links += [f'<a href="{stem}-261229.osm.pbf.md5">x</a>']
    server.files["/index.json"] = json.dumps(index).encode()
    server.files[f"{folder}/"] = " ".join(links).encode()
    for d in dates:
        server.files[f"{folder}/{stem}-{d}.osm.pbf"] = data
    md5 = hashlib.md5(data).hexdigest()
    server.files[f"{folder}/{stem}-261229.osm.pbf.md5"] = f"{md5}  {stem}".encode()
    osm = OpenStreetMap()
    osm.INDEX = f"{server.url}/index.json"
    osm.folder = folder
    return osm


def test_search(geofabrik):
    assert geofabrik.zones()["zone"].tolist() == ["provence-alpes-cote-d-azur", "corse"]
    assert geofabrik.zones("côte d'azur")["parent"].tolist() == ["france"]

    res = geofabrik.search("Provence-Alpes-Côte d'Azur")
    assert res["edition"].tolist() == [
        "2014-01-01",
        "2026-01-01",
        "2026-12-28",
        "2026-12-29",
    ]
    last = geofabrik.search("provence-alpes-cote-d-azur", latest=True)
    assert last["edition"].tolist() == ["2026-12-29"]
    assert len(geofabrik.search("provence-alpes-cote-d-azur", edition="2026-12")) == 2
    with pytest.raises(ValueError, match="provence-alpes-cote-d-azur"):
        geofabrik.search("provence")


def test_download(geofabrik, server, pbf, tmp_path):
    found = geofabrik.search("provence-alpes-cote-d-azur", latest=True)
    [path] = geofabrik.download(tmp_path, resources=found)
    assert path.read_bytes() == pbf.read_bytes()

    # the objects asked instead of the extract
    [path] = geofabrik.download(tmp_path / "tags", resources=found, tags=PARKING)
    assert path.name == "provence-alpes-cote-d-azur-261229.parquet"
    assert len(gpd.read_parquet(path)) == 3
    assert [p.name for p in path.parent.iterdir()] == [path.name]
    before = len(server.requests)
    geofabrik.download(tmp_path / "tags", resources=found, tags=PARKING)
    assert len(server.requests) == before


def test_checksum(geofabrik, server, tmp_path):
    name = f"{geofabrik.folder}/provence-alpes-cote-d-azur-261229.osm.pbf"
    server.files[name] += b"cut"
    found = geofabrik.search("provence-alpes-cote-d-azur")
    # the old extracts have none
    assert len(geofabrik.download(tmp_path, resources=found.head(1))) == 1
    with pytest.raises(OSError):
        geofabrik.download(tmp_path, resources=found.tail(1), strict=True)


class Dataset:
    def __init__(self, path, config):
        self.path, self.config = path, config

    def metadata(self):
        return {"download": self.config}

    def editions(self):
        return sorted(p.name for p in self.path.iterdir() if p.name[0] != "_")


def test_sync(geofabrik, tmp_path):
    config = {
        "provider": "openstreetmap",
        "search": {"zone": "provence-alpes-cote-d-azur"},
        "options": {"tags": PARKING, "columns": ["amenity", "access"]},
    }
    assert validate_download(config) == []
    dataset = Dataset(tmp_path, config)
    assert sync(dataset, provider=geofabrik)["edition"].tolist() == ["2026-12-29"]
    sync(dataset, apply=True, provider=geofabrik)
    [path] = tmp_path.glob("2026-12-29/*")
    assert "access" in gpd.read_parquet(path)
    assert sync(dataset, provider=geofabrik).empty


@pytest.mark.network
def test_real_extracts():
    res = OpenStreetMap().search("provence-alpes-cote-d-azur")
    assert res["edition"].is_monotonic_increasing
    assert res["edition"].iloc[0] == "2014-01-01"
    assert pd.Timestamp(res["edition"].iloc[-1]) > pd.Timestamp("2026-12-01")
