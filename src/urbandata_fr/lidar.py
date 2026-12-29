"""Search and download the LiDAR HD elevation tiles of the IGN (MNS, MNT, MNH)."""

from __future__ import annotations

from pathlib import Path

import geopandas as gpd
import shapely

from .provider import _value, log
from .tiles import CRS, RESOURCE_COLUMNS, TileProvider, as_area, covering, date, query

INDEX = "IGNF_LIDAR-HD_METADONNEE:metadata"

# Surface (ground, buildings, trees), ground, height above the ground
LAYERS = {"mns": "altitude", "mnt": "altitude", "mnh": "height"}


class LidarHD(TileProvider):
    """Search and download the LiDAR HD elevation models of the IGN.

    Three layers, in tiles of 1 km with pixels of 50 cm, in Lambert 93
    (EPSG:2154): "mns" (surface, with buildings and trees), "mnt" (ground)
    and "mnh" (height above the ground). The tiles and their acquisition
    dates come from the index published as a WFS layer of the Géoplateforme;
    each tile is one request of its image service. The LiDAR HD coverage is
    not complete.

    `download` writes each tile as a GeoTIFF with internal tiles and zlib
    compression, without changing the pixels, which rasterhelpers can read.

    Parameters
    ----------
    timeout : float
        Network timeout in seconds, for each network operation.

    Examples
    --------
    >>> lidar = LidarHD()
    >>> tiles = lidar.search((892000, 6247000, 894000, 6248000), layer="mnt")
    >>> lidar.download("lidar/mnt", resources=tiles)
    """

    def _bands(self, layer: str | None) -> tuple[str, ...]:
        return (LAYERS.get(layer, "altitude"),)

    def search(self, area, layer: str = "mns") -> gpd.GeoDataFrame:
        """Tiles of a layer which cover an area, one row per tile.

        Parameters
        ----------
        area : GeoDataFrame, GeoSeries, geometry or bounds
            A GeoDataFrame or GeoSeries with a CRS; a shapely geometry or
            (xmin, ymin, xmax, ymax) are in Lambert 93 (EPSG:2154). Buffer
            the area to also get the tiles around it, e.g. for shade.
        layer : {"mns", "mnt", "mnh"}
            Surface, ground or height above the ground.

        Returns
        -------
        GeoDataFrame
            One row per tile, with the columns resource_id, title, layer,
            format, edition (end of the acquisition, ISO date), updated (date
            of the product), url and geometry (the tile, in EPSG:2154).

        Notes
        -----
        A warning is logged when parts of the area have no tile.
        """
        if layer not in LAYERS:
            raise ValueError(f"layer must be one of {', '.join(LAYERS)}, not {layer!r}")
        geom = as_area(area)
        xmin, ymin, xmax, ymax = geom.bounds
        rows = []
        bounds = (xmin - 1, ymin - 1, xmax + 1, ymax + 1)
        for feature in self._features(INDEX, bounds, sort_by="coordonnees_nw"):
            p = feature["properties"]
            url = _value(p.get(f"url_{layer}"))
            if url is None:
                continue
            name = Path(query(url).get("FILENAME", "")).stem
            if not name:
                log.warning(
                    "Tile %s has no file name, left out", p.get("coordonnees_nw")
                )
                continue
            rows.append(
                {
                    "resource_id": name,
                    "title": name,
                    "layer": layer,
                    "format": "GeoTIFF",
                    "edition": date(p.get("date_fin_acquisition")),
                    "updated": date(p.get("date_edition")),
                    "url": url,
                    # the footprints are 1 km squares, up to a rounding error
                    "geometry": shapely.box(
                        *(
                            round(v)
                            for v in shapely.geometry.shape(feature["geometry"]).bounds
                        )
                    ),
                }
            )
        tiles = gpd.GeoDataFrame(
            rows, columns=RESOURCE_COLUMNS, geometry="geometry", crs=CRS
        )
        tiles = covering(geom, tiles).sort_values(
            "updated", kind="stable", na_position="first"
        )
        tiles = tiles.drop_duplicates("resource_id", keep="last")
        tiles = tiles.sort_values("resource_id", ignore_index=True)
        if tiles.empty:
            log.warning("No LiDAR HD tile covers the area")
        elif not tiles.geometry.union_all().covers(geom):
            log.warning("Parts of the area have no LiDAR HD tile")
        return tiles
