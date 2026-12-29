"""Tests of urbandata_fr.lidar.

Offline tests use a fake index shaped like the WFS answer and a local HTTP
server which returns GeoTIFF files like those of the image service
(uncompressed strips). The test marked `network` downloads one real tile.
"""

import io
import json
import logging
import urllib.parse

import geopandas as gpd
import numpy as np
import pandas as pd
import pytest
import shapely
import tifffile

from urbandata_fr import LidarHD

SIZE = 600  # pixels of the fake tiles, more than one block of 512


def pixels():
    data = np.random.default_rng(0).random((SIZE, SIZE), dtype="float32") * 100
    data[:10, :10] = -9999
    return data


def service_tiff(data, x=892000, y=6248000) -> bytes:
    """A GeoTIFF as the image service writes it: strips, no compression."""
    keys = (1, 1, 0, 2, 1024, 0, 1, 1, 1025, 0, 1, 1)
    out = io.BytesIO()
    tifffile.imwrite(
        out,
        data,
        photometric="minisblack",
        rowsperstrip=4,
        extratags=[
            (33550, "d", 3, (0.5, 0.5, 0.0), True),
            (33922, "d", 6, (0.0, 0.0, 0.0, x - 0.25, y + 0.25, 0.0), True),
            (34735, "H", len(keys), keys, True),
            (42113, "s", 0, "-9999", True),
        ],
        metadata=None,
    )
    return out.getvalue()


def plain_tiff(data) -> bytes:
    """A TIFF without any GeoTIFF tag."""
    out = io.BytesIO()
    tifffile.imwrite(out, data, photometric="minisblack", metadata=None)
    return out.getvalue()


def stem(col, row, layer="mns"):
    return f"LHD_FXX_{col:04d}_{row:04d}_{layer.upper()}_O_0M50_LAMB93_IGN69"


def tile_url(base, col, row, layer="mns"):
    query = {
        "LAYERS": layer,
        "CRS": "EPSG:2154",
        "WIDTH": SIZE,
        "HEIGHT": SIZE,
        "FILENAME": stem(col, row, layer) + ".tif",
    }
    return f"{base}/wms-r?{urllib.parse.urlencode(query)}"


def feature(col, row, base="http://tiles", updated="2025-03-14Z"):
    """The index feature of the tile whose north-west corner is (col, row) km."""
    x, y = col * 1000, row * 1000
    ring = shapely.box(x - 0.0001, y - 1000 + 0.005, x + 999.9999, y + 0.005)
    return {
        "type": "Feature",
        "geometry": json.loads(shapely.to_geojson(ring)),
        "properties": {
            "coordonnees_nw": f"{col:04d}-{row:04d}",
            "date_fin_acquisition": "2021-10-17Z",
            "date_edition": updated,
            **{f"url_{k}": tile_url(base, col, row, k) for k in ("mns", "mnt", "mnh")},
        },
    }


@pytest.fixture
def index(monkeypatch):
    """LidarHD answering the WFS requests from a list of features."""
    features, asked = [], []

    def fake_get(self, url):
        query = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(url).query))
        asked.append(query)
        start, count = int(query["startIndex"]), int(query["count"])
        return json.dumps(
            {
                "numberMatched": len(features),
                "features": features[start : start + count],
            }
        ).encode()

    monkeypatch.setattr(LidarHD, "_get", fake_get)
    return features, asked


def ids(tiles):
    return [t[8:17] for t in tiles["resource_id"]]


# ------------------------------------------------------------------ search
def test_search_columns_and_one_tile(index):
    features, asked = index
    features += [feature(c, r) for c in (891, 892, 893) for r in (6247, 6248, 6249)]
    tiles = LidarHD().search((892000, 6247000, 893000, 6248000))
    # an area which is exactly one tile does not select its neighbors
    assert ids(tiles) == ["0892_6248"]
    row = tiles.iloc[0]
    assert (row["layer"], row["format"], row["edition"], row["updated"]) == (
        "mns",
        "GeoTIFF",
        "2021-10-17",
        "2025-03-14",
    )
    assert row["geometry"].bounds == (892000, 6247000, 893000, 6248000)
    assert tiles.crs.to_epsg() == 2154
    assert asked[0]["BBOX"] == "891999.00,6246999.00,893001.00,6248001.00,EPSG:2154"


def test_search_areas(index):
    features, _ = index
    features += [feature(c, r) for c in (891, 892, 893) for r in (6247, 6248, 6249)]
    lidar = LidarHD()
    point = shapely.Point(892500, 6247500)
    assert ids(lidar.search(point)) == ["0892_6248"]
    over = shapely.box(892900, 6247500, 893100, 6247600)
    assert ids(lidar.search(over, "mnt")) == ["0892_6248", "0893_6248"]
    other_crs = gpd.GeoDataFrame(geometry=[point], crs=2154).to_crs(4326)
    assert ids(lidar.search(other_crs)) == ["0892_6248"]
    assert ids(lidar.search(other_crs.geometry)) == ["0892_6248"]


def test_search_pages(index, monkeypatch):
    features, asked = index
    features += [feature(c, 6248) for c in range(890, 895)]
    monkeypatch.setattr("urbandata_fr.tiles.PAGE", 2)
    tiles = LidarHD().search((890000, 6247000, 895000, 6248000))
    assert len(tiles) == 5
    assert [q["startIndex"] for q in asked] == ["0", "2", "4"]


def test_search_keeps_the_latest_product(index):
    features, _ = index
    old = feature(892, 6248, base="http://old", updated="2023-01-01Z")
    new = feature(892, 6248, base="http://new", updated="2025-01-01Z")
    features += [new, old]
    tiles = LidarHD().search(shapely.Point(892500, 6247500))
    assert len(tiles) == 1
    assert tiles["url"].iloc[0].startswith("http://new")


def test_search_warns_about_missing_tiles(index, caplog):
    features, _ = index
    lidar = LidarHD()
    with caplog.at_level(logging.WARNING, "urbandata_fr"):
        assert lidar.search((892000, 6247000, 894000, 6248000)).empty
    assert "No LiDAR HD tile" in caplog.text
    features.append(feature(892, 6248))
    caplog.clear()
    with caplog.at_level(logging.WARNING, "urbandata_fr"):
        assert len(lidar.search((892000, 6247000, 894000, 6248000))) == 1
        assert "Parts of the area" in caplog.text
        caplog.clear()
        lidar.search((892100, 6247100, 892200, 6247200))
        assert not caplog.text


def test_search_bad_arguments():
    lidar = LidarHD()
    with pytest.raises(ValueError, match="layer"):
        lidar.search((0, 0, 1, 1), layer="mne")
    with pytest.raises(ValueError, match="CRS"):
        lidar.search(gpd.GeoSeries([shapely.Point(0, 0)]))
    with pytest.raises(ValueError, match="empty"):
        lidar.search(gpd.GeoSeries([], crs=2154))


# ---------------------------------------------------------------- download
def tiles_of(server, index, cols=(892,), layer="mns"):
    features, _ = index
    data = pixels()
    for col in cols:
        url = tile_url(server.url, col, 6248, layer)
        server.files[url.removeprefix(server.url)] = service_tiff(data, col * 1000)
        features.append(feature(col, 6248, base=server.url))
    area = (min(cols) * 1000, 6247000, (max(cols) + 1) * 1000, 6248000)
    return data, LidarHD().search(area, layer)


@pytest.mark.parametrize("layer, band", [("mns", "altitude"), ("mnh", "height")])
def test_download_retiles_without_changing_pixels(server, index, tmp_path, layer, band):
    data, tiles = tiles_of(server, index, layer=layer)
    [path] = LidarHD().download(tmp_path, resources=tiles, strict=True)
    assert path == tmp_path / (stem(892, 6248, layer) + ".tif")
    assert list(tmp_path.iterdir()) == [path]
    with tifffile.TiffFile(path) as tif:
        page = tif.pages[0]
        assert page.is_tiled and page.tilewidth == page.tilelength == 512
        assert page.compression.name in ("ADOBE_DEFLATE", "DEFLATE")
        np.testing.assert_array_equal(page.asarray(), data)
        assert page.tags[33550].value == (0.5, 0.5, 0.0)
        assert page.tags[33922].value == (0.0, 0.0, 0.0, 891999.75, 6248000.25, 0.0)
        assert page.tags[34735].value[-4:] == (3072, 0, 1, 2154)
        assert float(page.tags[42113].value) == -9999
        assert f">{band}<" in page.tags[42112].value


def test_download_twice(server, index, tmp_path):
    _, tiles = tiles_of(server, index, cols=(892, 893))
    lidar = LidarHD()
    first = lidar.download(tmp_path, resources=tiles)
    assert len(first) == len(server.requests) == 2
    assert lidar.download(tmp_path, resources=tiles) == first
    assert len(server.requests) == 2
    assert lidar.download(tmp_path, resources=tiles, overwrite=True) == first
    assert len(server.requests) == 4


@pytest.mark.parametrize(
    "answer",
    [
        b"<ServiceExceptionReport>no</ServiceExceptionReport>",  # XML with status 200
        service_tiff(pixels())[: SIZE * SIZE],  # truncated
        service_tiff(pixels()[:100, :100]),  # not the size asked
        plain_tiff(pixels()),  # no geographic position
    ],
)
def test_download_bad_answer(server, index, tmp_path, answer):
    _, tiles = tiles_of(server, index)
    server.files[tiles["url"].iloc[0].removeprefix(server.url)] = answer
    assert LidarHD().download(tmp_path, resources=tiles) == []
    assert list(tmp_path.iterdir()) == []
    with pytest.raises(OSError, match="1 of 1"):
        LidarHD().download(tmp_path, resources=tiles, strict=True)


def test_download_from_criteria(server, index, tmp_path):
    data, tiles = tiles_of(server, index)
    paths = LidarHD().download(
        tmp_path, area=shapely.Point(892500, 6247500), layer="mns"
    )
    assert [p.name for p in paths] == [stem(892, 6248) + ".tif"]


def test_download_one_layer_per_folder(server, index, tmp_path):
    _, mns = tiles_of(server, index)
    mnt = LidarHD().search((892000, 6247000, 893000, 6248000), "mnt")
    both = pd.concat([mns, mnt])
    with pytest.raises(ValueError, match="its own folder"):
        LidarHD().download(tmp_path, resources=both)
    assert not server.requests


# ----------------------------------------------------------------- network
@pytest.mark.network
def test_real_tile(tmp_path):
    lidar = LidarHD()
    tiles = lidar.search(shapely.Point(892500, 6247500), layer="mnt")  # Marseille
    assert ids(tiles) == ["0892_6248"]
    [path] = lidar.download(tmp_path, resources=tiles, strict=True)
    with tifffile.TiffFile(path) as tif:
        page = tif.pages[0]
        assert page.shape == (2000, 2000) and page.is_tiled
        assert page.dtype == "float32"
