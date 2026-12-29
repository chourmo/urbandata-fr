"""Tests of urbandata_fr.ortho.

Offline tests use a fake mosaic index and a local HTTP server which returns
GeoTIFF files like those of the image service. The test marked `network`
downloads one real tile.
"""

import io
import json
import logging
import urllib.parse

import numpy as np
import pytest
import shapely
import tifffile

from urbandata_fr import BDOrtho
from urbandata_fr.tiles import query

SIZE = 600  # pixels of the fake tiles


@pytest.fixture
def mosaic(monkeypatch):
    """BDOrtho answering the WFS requests from a list of zones."""
    features = []

    def fake_get(self, url):
        assert "GRAPHE-MOSAIQUAGE" in url
        return json.dumps(
            {"numberMatched": len(features), "features": features}
        ).encode()

    monkeypatch.setattr(BDOrtho, "_get", fake_get)
    return features


def zone(bounds, flight):
    return {
        "type": "Feature",
        "geometry": json.loads(shapely.to_geojson(shapely.box(*bounds))),
        "properties": {"date_vol": f"{flight}Z"},
    }


# ------------------------------------------------------------------ search
def test_search_tiles_and_url(mosaic):
    mosaic.append(zone((800000, 6200000, 900000, 6300000), "2026-04-16"))
    tiles = BDOrtho().search((892000, 6247000, 893000, 6248000))
    assert tiles["resource_id"].tolist() == ["BDORTHO_0892_6248_RGB_0M20_LAMB93"]
    row = tiles.iloc[0]
    assert (row["layer"], row["edition"]) == ("rgb", "2026-04-16")
    assert row["geometry"].bounds == (892000, 6247000, 893000, 6248000)
    params = query(row["url"])
    assert params["LAYERS"] == "HR.ORTHOIMAGERY.ORTHOPHOTOS"
    assert params["BBOX"] == "892000,6247000,893000,6248000"
    assert params["WIDTH"] == params["HEIGHT"] == "5000"


def test_search_areas(mosaic):
    mosaic.append(zone((800000, 6200000, 900000, 6300000), "2026-04-16"))
    ortho = BDOrtho()
    tiles = ortho.search(shapely.box(892900, 6247500, 893100, 6248100), "irc")
    assert [t[8:17] for t in tiles["resource_id"]] == [
        "0892_6248",
        "0892_6249",
        "0893_6248",
        "0893_6249",
    ]
    assert "ORTHOPHOTOS.IRC" in tiles["url"].iloc[0]
    assert ortho.search(shapely.Point(892500, 6247500))["resource_id"].str[
        8:17
    ].tolist() == ["0892_6248"]
    with pytest.raises(ValueError, match="layer"):
        ortho.search((0, 0, 1, 1), layer="nir")


def test_search_dates_and_missing_photos(mosaic, caplog):
    mosaic += [
        zone((892000, 6247000, 893000, 6248000), "2023-06-24"),
        zone((892000, 6247000, 892500, 6248000), "2026-04-16"),
    ]
    with caplog.at_level(logging.WARNING, "urbandata_fr"):
        tiles = BDOrtho().search((892000, 6247000, 894000, 6248000))
    # the neighbor tile only touches the zones: it has no photo
    assert tiles["edition"].tolist() == ["2026-04-16"]
    assert "no orthophoto" in caplog.text


# ---------------------------------------------------------------- download
def service_tiff(data) -> bytes:
    out = io.BytesIO()
    tifffile.imwrite(
        out,
        data,
        photometric="rgb",
        rowsperstrip=4,
        extratags=[
            (33550, "d", 3, (0.2, 0.2, 0.0), True),
            (33922, "d", 6, (0.0, 0.0, 0.0, 892000.0, 6248000.0, 0.0), True),
            (42113, "s", 0, "255", True),
        ],
        metadata=None,
    )
    return out.getvalue()


def test_download_keeps_pixels_and_bands(server, mosaic, tmp_path):
    mosaic.append(zone((800000, 6200000, 900000, 6300000), "2026-04-16"))
    data = np.random.default_rng(0).integers(0, 256, (SIZE, SIZE, 3), dtype="uint8")
    tiles = BDOrtho().search(shapely.Point(892500, 6247500))
    params = query(tiles["url"].iloc[0]) | {"WIDTH": SIZE, "HEIGHT": SIZE}
    url = f"{server.url}/wms-r?{urllib.parse.urlencode(params)}"
    server.files[url.removeprefix(server.url)] = service_tiff(data)
    tiles["url"] = url

    [path] = BDOrtho().download(tmp_path, resources=tiles, strict=True)
    assert path.name == "BDORTHO_0892_6248_RGB_0M20_LAMB93.tif"
    assert list(tmp_path.iterdir()) == [path]
    with tifffile.TiffFile(path) as tif:
        page = tif.pages[0]
        assert page.is_tiled and int(page.predictor) == 2
        assert int(page.planarconfig) == 1 and int(page.photometric) == 2
        np.testing.assert_array_equal(page.asarray(), data)
        assert page.tags[34735].value[-4:] == (3072, 0, 1, 2154)
        assert int(page.tags[42113].value) == 255
        assert ">blue<" in page.tags[42112].value


# ----------------------------------------------------------------- network
@pytest.mark.network
def test_real_tile(tmp_path):
    ortho = BDOrtho()
    tiles = ortho.search(shapely.Point(892500, 6247500))  # Marseille
    [path] = ortho.download(tmp_path, resources=tiles, strict=True)
    with tifffile.TiffFile(path) as tif:
        page = tif.pages[0]
        assert page.shape == (5000, 5000, 3) and page.is_tiled
