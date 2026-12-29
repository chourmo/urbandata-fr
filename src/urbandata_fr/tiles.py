"""Common base of the providers of raster tiles by area (LiDAR HD, BD ORTHO)."""

from __future__ import annotations

import json
import re
import urllib.parse
from pathlib import Path

import geopandas as gpd
import pandas as pd
import shapely
import tifffile
from shapely.geometry.base import BaseGeometry

from .provider import EDITION, Provider, log

WFS_URL = "https://data.geopf.fr/wfs/ows"
CRS = "EPSG:2154"  # Lambert 93, the projection of the tiles of metropolitan France
PAGE = 1000

RESOURCE_COLUMNS = [
    "resource_id",
    "title",
    "layer",
    "format",
    "edition",
    "updated",
    "url",
    "geometry",
]

BLOCK = 512

# GeoTIFF tags
PIXEL_SCALE, TIEPOINT, GEO_KEYS, GDAL_METADATA, NODATA = (
    33550,
    33922,
    34735,
    42112,
    42113,
)


def date(text) -> str | None:
    """ "2021-10-17Z" -> "2021-10-17", None if it is not a date."""
    text = str(text or "")[:10]
    return text if EDITION.fullmatch(text) else None


def as_area(area) -> BaseGeometry:
    """The area as one geometry in Lambert 93."""
    if isinstance(area, gpd.GeoDataFrame):
        area = area.geometry
    if isinstance(area, gpd.GeoSeries):
        if area.crs is None:
            raise ValueError("The area has no CRS")
        geom = area.to_crs(CRS).union_all()
    elif isinstance(area, BaseGeometry):
        geom = area
    else:
        geom = shapely.box(*area)
    if geom.is_empty:
        raise ValueError("The area is empty")
    return geom


def covering(geom: BaseGeometry, tiles: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    """The tiles needed for the area."""
    shapely.prepare(geom)
    boxes = tiles.geometry.array
    keep = shapely.intersects(geom, boxes)
    if geom.area > 0:  # a neighbor which only shares a border is not needed
        keep &= ~shapely.touches(geom, boxes)
    return tiles[keep]


def query(url: str) -> dict[str, str]:
    return dict(urllib.parse.parse_qsl(urllib.parse.urlparse(url).query))


def retile(source: Path, path: Path, url: str, bands: tuple[str, ...]) -> None:
    """Writes the GeoTIFF received from the image service with tiles and compression.

    The pixels are unchanged. The service answers with uncompressed strips,
    and a projection which may be described by its parameters: the file
    written has internal tiles, zlib compression and the EPSG code of the
    projection.
    """
    params = query(url)
    crs = params.get("CRS", "")
    if not crs.startswith("EPSG:"):
        raise ValueError(f"{path.name}: no EPSG code in the URL")
    try:
        tif = tifffile.TiffFile(source)
    except tifffile.TiffFileError as e:  # not a ValueError in older versions
        raise ValueError(f"{path.name}: the answer is not a TIFF file ({e})") from e
    with tif:
        page = tif.pages[0]
        end = max(
            o + n for o, n in zip(page.dataoffsets, page.databytecounts, strict=True)
        )
        if end > source.stat().st_size:
            raise ValueError(f"{path.name}: the file received is truncated")
        shape = (int(params["HEIGHT"]), int(params["WIDTH"]))
        if len(bands) > 1:
            shape += (len(bands),)
        if page.shape != shape:
            raise ValueError(
                f"{path.name}: image of {page.shape} pixels, {shape} expected"
            )
        tags = page.tags
        if PIXEL_SCALE not in tags or TIEPOINT not in tags:
            raise ValueError(f"{path.name}: the image has no geographic position")
        scale, tiepoint = tags[PIXEL_SCALE].value, tags[TIEPOINT].value
        nodata = tags[NODATA].value if NODATA in tags else None
        data = page.asarray()
    # projected CRS, pixels are areas, EPSG code
    keys = (1, 1, 0, 3, 1024, 0, 1, 1, 1025, 0, 1, 1, 3072, 0, 1, int(crs[5:]))
    item = '<Item name="DESCRIPTION" sample="{}" role="description">{}</Item>'
    names = "".join(item.format(i, name) for i, name in enumerate(bands))
    extratags = [
        (PIXEL_SCALE, "d", 3, scale, True),
        (TIEPOINT, "d", 6, tiepoint, True),
        (GEO_KEYS, "H", len(keys), keys, True),
        (GDAL_METADATA, "s", 0, f"<GDALMetadata>{names}</GDALMetadata>", True),
    ]
    if nodata is not None:
        extratags.append((NODATA, "s", 0, nodata, True))
    options = {"planarconfig": "contig"} if len(bands) > 1 else {}
    tmp = path.with_name(path.name + ".part")
    try:
        tifffile.imwrite(
            tmp,
            data,
            photometric="rgb" if len(bands) == 3 else "minisblack",
            tile=(BLOCK, BLOCK),
            compression="zlib",
            predictor=2 if data.dtype.kind in "iu" else None,
            extratags=extratags,
            metadata=None,
            **options,
        )
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


class TileProvider(Provider):
    """Base of the providers of raster tiles requested by area.

    A subclass has a `search(area, layer)` method returning a GeoDataFrame
    with the columns of `RESOURCE_COLUMNS`, whose url is one request of the
    image service of the Géoplateforme.
    """

    def _features(
        self, typename: str, bounds, sort_by: str | None = None
    ) -> list[dict]:
        """Features of a WFS layer intersecting bounds, all pages."""
        features: list[dict] = []
        while True:
            params = {
                "SERVICE": "WFS",
                "VERSION": "2.0.0",
                "REQUEST": "GetFeature",
                "TYPENAMES": typename,
                "outputFormat": "application/json",
                "SRSNAME": CRS,
                "BBOX": ",".join(f"{v:.2f}" for v in bounds) + f",{CRS}",
                "count": PAGE,
                "startIndex": len(features),
            }
            if sort_by:  # stable pages
                params["sortBy"] = sort_by
            found = json.loads(self._get(f"{WFS_URL}?{urllib.parse.urlencode(params)}"))
            page = found["features"]
            features += page
            if not page or len(features) >= int(found.get("numberMatched", 0)):
                return features

    def _bands(self, layer: str | None) -> tuple[str, ...]:
        """Names of the bands of a layer."""
        raise NotImplementedError

    @staticmethod
    def _filename(row) -> str:
        name = Path(query(str(row["url"])).get("FILENAME", "")).name
        return re.sub(r"[^\w.-]+", "_", name) or f"{row['resource_id']}.tif"

    def _get_one(self, row, folder: Path, overwrite: bool, options: dict) -> list[Path]:
        path = folder / self._filename(row)
        if not overwrite and path.exists():
            log.info("Skipping %s: already downloaded", row["resource_id"])
            return [path]
        raw = path.with_name(path.name + ".raw")
        log.info("Downloading %s", row["url"])
        try:
            self._fetch_to(row["url"], raw)
            retile(raw, path, row["url"], self._bands(row.get("layer")))
        finally:
            raw.unlink(missing_ok=True)
        return [path]

    async def download_async(
        self,
        folder,
        resources: pd.DataFrame | None = None,
        overwrite: bool = False,
        max_concurrent: int = 2,
        by_edition: bool = False,
        strict: bool = False,
        **criteria,
    ) -> list[Path]:
        """Download tiles of `search` and return their paths.

        A tile already in the folder is not downloaded again. A folder is
        meant to hold the tiles of one layer, which then form one raster.

        Parameters
        ----------
        folder : Path or string
            Destination folder, created if needed.
        resources : DataFrame, optional
            Result of `search`, of one layer. If None, `search` is called with
            `criteria`.
        overwrite : bool
            Download again tiles already present.
        max_concurrent : int
            Maximum number of simultaneous downloads.
        by_edition : bool
            Put each tile in a subfolder named by its edition (date).
        strict : bool
            Raise OSError at the end if a download failed.
        **criteria
            Arguments of `search` (area, layer).
        """
        if (
            resources is not None
            and "layer" in resources
            and resources["layer"].nunique() > 1
        ):
            raise ValueError("Download each layer into its own folder")
        return await self._download(
            folder,
            resources,
            overwrite,
            max_concurrent,
            criteria,
            {},
            by_edition,
            strict,
        )
