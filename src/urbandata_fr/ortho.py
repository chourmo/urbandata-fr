"""Search and download the orthophoto of the IGN (BD ORTHO, 20 cm) by area."""

from __future__ import annotations

import math
import urllib.parse

import geopandas as gpd
import shapely

from .provider import log
from .tiles import CRS, RESOURCE_COLUMNS, TileProvider, as_area, covering, date

WMS_URL = "https://data.geopf.fr/wms-r"
MOSAIC = (
    "ORTHOIMAGERY.ORTHOPHOTOS.GRAPHE-MOSAIQUAGE:graphe_bdortho"  # dates of the flights
)

# layer of the image service and names of its bands
LAYERS = {
    "rgb": ("HR.ORTHOIMAGERY.ORTHOPHOTOS", ("red", "green", "blue")),
    "irc": ("ORTHOIMAGERY.ORTHOPHOTOS.IRC", ("infrared", "red", "green")),
}

TILE = 1000  # side of a tile, meters
RESOLUTION = 0.2
PIXELS = round(TILE / RESOLUTION)


def tile_name(col: int, row: int, layer: str) -> str:
    """Name of the tile whose north-west corner is (col, row) km, as for LiDAR HD."""
    return f"BDORTHO_{col:04d}_{row:04d}_{layer.upper()}_0M20_LAMB93"


def tile_url(col: int, row: int, layer: str) -> str:
    """Request of the image service for a tile."""
    x, y = col * TILE, row * TILE
    params = {
        "SERVICE": "WMS",
        "VERSION": "1.3.0",
        "EXCEPTIONS": "text/xml",
        "REQUEST": "GetMap",
        "LAYERS": LAYERS[layer][0],
        "FORMAT": "image/geotiff",
        "STYLES": "",
        "CRS": CRS,
        "BBOX": f"{x},{y - TILE},{x + TILE},{y}",
        "WIDTH": PIXELS,
        "HEIGHT": PIXELS,
        "FILENAME": tile_name(col, row, layer) + ".tif",
    }
    return f"{WMS_URL}?{urllib.parse.urlencode(params, safe=',:/')}"


class BDOrtho(TileProvider):
    """Search and download the orthophoto of the IGN, 20 cm, by area.

    Two layers, in tiles of 1 km (5000 x 5000 pixels) in Lambert 93
    (EPSG:2154): "rgb" (colors) and "irc" (infrared, red and green). Each
    tile is one request of the image service of the Géoplateforme, which
    gives the most recent orthophoto.

    The image service computes these images from tiles stored in Web
    Mercator and compressed in JPEG: they are slightly less sharp than the
    BD ORTHO of the download service. The original files, by departement
    (JPEG 2000, several GB), are a product of `Geoplateforme` ("BDORTHO").

    `download` writes each tile as a GeoTIFF with internal tiles and zlib
    compression, without changing the pixels received, which rasterhelpers
    can read. White pixels (255, 255, 255), which fill the places without
    photo, are declared as no data.

    Parameters
    ----------
    timeout : float
        Network timeout in seconds, for each network operation.

    Examples
    --------
    >>> ortho = BDOrtho()
    >>> tiles = ortho.search((892000, 6247000, 894000, 6248000))
    >>> ortho.download("ortho/rgb", resources=tiles)
    """

    def _bands(self, layer: str | None) -> tuple[str, ...]:
        return LAYERS[layer or "rgb"][1]

    def _flights(self, bounds) -> gpd.GeoDataFrame:
        """Zones of the mosaic and the date of their photos."""
        features = self._features(MOSAIC, bounds)
        return gpd.GeoDataFrame(
            {"edition": [date(f["properties"].get("date_vol")) for f in features]},
            geometry=[shapely.geometry.shape(f["geometry"]) for f in features],
            crs=CRS,
        )

    def search(self, area, layer: str = "rgb") -> gpd.GeoDataFrame:
        """Tiles of a layer which cover an area, one row per tile.

        Parameters
        ----------
        area : GeoDataFrame, GeoSeries, geometry or bounds
            A GeoDataFrame or GeoSeries with a CRS; a shapely geometry or
            (xmin, ymin, xmax, ymax) are in Lambert 93 (EPSG:2154).
        layer : {"rgb", "irc"}
            Colors, or infrared, red and green.

        Returns
        -------
        GeoDataFrame
            One row per tile, with the columns resource_id, title, layer,
            format, edition (most recent flight date of the mosaic on the
            tile, ISO date), updated (empty), url and geometry (the tile, in
            EPSG:2154).

        Notes
        -----
        Tiles without any photo in the mosaic index are left out, with a
        warning.
        """
        if layer not in LAYERS:
            raise ValueError(f"layer must be one of {', '.join(LAYERS)}, not {layer!r}")
        geom = as_area(area)
        xmin, ymin, xmax, ymax = geom.bounds
        cells = [
            (col, row)
            for col in range(math.floor(xmin / TILE), math.floor(xmax / TILE) + 1)
            for row in range(math.floor(ymin / TILE) + 1, math.floor(ymax / TILE) + 2)
        ]
        grid = gpd.GeoDataFrame(
            {"col": [c for c, _ in cells], "row": [r for _, r in cells]},
            geometry=[
                shapely.box(c * TILE, (r - 1) * TILE, (c + 1) * TILE, r * TILE)
                for c, r in cells
            ],
            crs=CRS,
        )
        grid = covering(geom, grid).reset_index(drop=True)
        # a tile which only touches a zone of the mosaic has no photo there
        inner = grid.set_geometry(grid.geometry.buffer(-1, join_style="mitre"))
        flights = self._flights(tuple(grid.total_bounds))
        found = inner.sjoin(flights, predicate="intersects")
        dates = found["edition"].fillna("").groupby(level=0).max()
        if len(dates) < len(grid):
            log.warning("Parts of the area have no orthophoto")
        rows = [
            {
                "resource_id": tile_name(t.col, t.row, layer),
                "title": tile_name(t.col, t.row, layer),
                "layer": layer,
                "format": "GeoTIFF",
                "edition": dates[t.Index] or None,
                "updated": None,
                "url": tile_url(t.col, t.row, layer),
                "geometry": t.geometry,
            }
            for t in grid.itertuples()
            if t.Index in dates.index
        ]
        tiles = gpd.GeoDataFrame(
            rows, columns=RESOURCE_COLUMNS, geometry="geometry", crs=CRS
        )
        return tiles.sort_values("resource_id", ignore_index=True)
