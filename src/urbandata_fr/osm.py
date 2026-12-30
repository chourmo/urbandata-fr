"""Download OpenStreetMap extracts, and convert the objects with some tags to Parquet.

The extracts are the PBF files of Geofabrik, by region: every object and every tag of
the region, at a date. `read_osm` and `convert_osm` keep the objects whose tags are
asked, for any theme::

    {"amenity": "parking"}                       # one value
    {"amenity": ["parking", "parking_space"]}    # several values
    {"barrier": True}                            # any value

An object is kept when one of the keys matches.
"""

from __future__ import annotations

import json
import os
import re
import unicodedata
import urllib.error
from collections.abc import Mapping
from pathlib import Path

import geopandas as gpd
import osmium
import pandas as pd
import provenancehelpers as ph
import pyarrow as pa
import pyarrow.parquet as pq
import shapely

from .convert import COMPRESSION_LEVEL, ROW_GROUP_SIZE
from .provider import COMMON_COLUMNS, Provider, _value, log
from .tiles import CRS as LAMBERT
from .tiles import as_area

INDEX = "https://download.geofabrik.de/index-v1-nogeom.json"
CRS = "EPSG:4326"
ATTRIBUTION = "© OpenStreetMap contributors, ODbL 1.0"

RESOURCE_COLUMNS = [*COMMON_COLUMNS, "zone", "edition", "checksum"]

# Closed ways with one of these keys are areas, unless the value is listed.
AREA_KEYS: dict[str, frozenset[str]] = {
    "amenity": frozenset(),
    "building": frozenset(),
    "building:part": frozenset(),
    "historic": frozenset({"citywalls"}),
    "landuse": frozenset(),
    "leisure": frozenset({"track", "slipway"}),
    "man_made": frozenset({"embankment", "cutline", "pipeline", "breakwater"}),
    "natural": frozenset({"coastline", "cliff", "ridge", "arete", "tree_row"}),
    "office": frozenset(),
    "place": frozenset(),
    "shop": frozenset(),
    "tourism": frozenset(),
}
# Closed ways with one of these keys, and none of the others, are lines.
LINE_KEYS = frozenset(
    {"aerialway", "barrier", "highway", "power", "railway", "route", "waterway"}
)


# --- tags ------------------------------------------------------------------


def _wanted(tags) -> dict[str, frozenset[str] | None]:
    """Values asked for each key, None for any."""
    if not isinstance(tags, Mapping) or not tags:
        raise ValueError("tags is a mapping of keys to a value, values or True")
    res = {}
    for key, value in tags.items():
        if value is True:
            res[key] = None
            continue
        values = [value] if isinstance(value, str) else value
        if not isinstance(values, list | tuple | set | frozenset) or not values:
            raise ValueError(f"The values of {key} are text, a list of texts or True")
        wrong = [v for v in values if not isinstance(v, str)]
        if wrong:
            raise ValueError(f"{wrong[0]!r}, for {key}, is not text: quote it in YAML")
        res[key] = frozenset(values)
    return res


def _matches(tags: dict[str, str], wanted: dict[str, frozenset[str] | None]) -> bool:
    return any(k in tags and (v is None or tags[k] in v) for k, v in wanted.items())


def _is_area(tags: dict[str, str]) -> bool:
    """Whether a closed way is an area, else a line."""
    if tags.get("area") in ("yes", "no"):
        return tags["area"] == "yes"
    if any(k in tags and tags[k] not in lines for k, lines in AREA_KEYS.items()):
        return True
    return not any(k in tags for k in (*LINE_KEYS, *AREA_KEYS))


# --- PBF -------------------------------------------------------------------


def _scan(path: Path, wanted: dict[str, frozenset[str] | None]):
    """Type, id, tags and WKB geometry of the objects asked."""
    keys = osmium.filter.KeyFilter(*wanted)
    objects = osmium.FileProcessor(str(path)).with_areas(keys)
    if None in wanted.values():
        objects = objects.with_filter(keys)
    else:  # faster than testing the values in Python
        pairs = [(k, v) for k, values in wanted.items() for v in sorted(values)]
        objects = objects.with_filter(osmium.filter.TagFilter(*pairs))
    wkb = osmium.geom.WKBFactory()
    failed = 0
    for o in objects:
        if o.is_relation():
            continue  # the multipolygons come back as areas
        tags = {t.k: t.v for t in o.tags}
        if not _matches(tags, wanted):
            continue
        kind, number = "way", o.id
        try:
            if o.is_node():
                kind, shape = "node", wkb.create_point(o)
            elif o.is_way():
                if o.is_closed() and _is_area(tags):
                    continue  # comes back as an area
                shape = wkb.create_linestring(o)
            else:
                if o.from_way() and not _is_area(tags):
                    continue
                number = o.orig_id()
                kind = "way" if o.from_way() else "relation"
                shape = wkb.create_multipolygon(o)
        except (RuntimeError, osmium.InvalidLocationError):
            failed += 1  # nodes out of the extract, or a way of one point
            continue
        yield kind, number, tags, shape
    if failed:
        log.warning("%d objects have no valid geometry, left out", failed)


def read_osm(source, tags, *, columns=None, area=None) -> gpd.GeoDataFrame:
    """Reads the objects of an OpenStreetMap file which have some tags.

    Parameters
    ----------
    source : path
        A ``.osm.pbf`` file, or another format of OpenStreetMap (``.osm``...).
    tags : dict
        Values asked by key: one, a list, or True for any value. The objects
        matching one of the keys are kept.
    columns : list of str, optional
        Keys written in their own column, by default those of ``tags``. All the
        tags are in the column ``tags`` anyway.
    area : GeoDataFrame, GeoSeries, geometry or bounds, optional
        Only the objects which intersect it: see `LidarHD.search`, a geometry or
        bounds are in Lambert 93.

    Returns
    -------
    GeoDataFrame
        In EPSG:4326, one row per object: osm_type (node, way or relation),
        osm_id, the columns asked, tags (all the tags, in JSON) and geometry.
        A closed way is a polygon or a line according to its tags, as a car park or
        a wall. The relations without area, as the bus routes, are left out.

    Notes
    -----
    The data is under the ODbL license: mention « © OpenStreetMap contributors »,
    and read its conditions before mixing it with other data in a public database.
    """
    wanted = _wanted(tags)
    columns = list(dict.fromkeys(wanted if columns is None else columns))
    reserved = {"osm_type", "osm_id", "tags", "geometry"} & set(columns)
    if reserved:
        raise ValueError(f"Reserved column names: {', '.join(sorted(reserved))}")
    source = Path(source)
    if not source.exists():
        raise FileNotFoundError(source)
    kinds, numbers, found, shapes = [], [], [], []
    for kind, number, values, shape in _scan(source, wanted):
        kinds.append(kind)
        numbers.append(number)
        found.append(values)
        shapes.append(shape)
    text = pd.ArrowDtype(pa.string())
    data = {
        "osm_type": pd.array(kinds, dtype=text),
        "osm_id": pd.array(numbers, dtype="int64[pyarrow]"),
    }
    for key in columns:
        values = [t.get(key) for t in found]
        data[key] = pd.array(values, dtype=text)
    # a map of Arrow is not read again by geopandas, nor written in a GeoPackage
    values = [json.dumps(t, ensure_ascii=False) for t in found]
    data["tags"] = pd.array(values, dtype=text)
    geometry = shapely.from_wkb(shapes) if shapes else []
    # an area of one part is a polygon
    if len(geometry):
        alone = shapely.get_type_id(geometry) == 6
        alone &= shapely.get_num_geometries(geometry) == 1
        geometry[alone] = shapely.get_geometry(geometry[alone], 0)
    frame = gpd.GeoDataFrame(data, geometry=geometry, crs=CRS)
    if area is not None:
        zone = gpd.GeoSeries([as_area(area)], crs=LAMBERT).to_crs(CRS).iloc[0]
        frame = frame[frame.intersects(zone)]
    return frame.sort_values(["osm_type", "osm_id"], ignore_index=True)


def _timestamp(path: Path) -> str | None:
    """Date of the data, from the header of the file."""
    with osmium.io.Reader(str(path), osmium.osm.osm_entity_bits.NOTHING) as reader:
        return reader.header().get("osmosis_replication_timestamp") or None


def convert_osm(
    source: str | os.PathLike,
    dest: str | os.PathLike,
    tags,
    *,
    columns=None,
    area=None,
    edition: str | None = None,
    dataset: str | None = None,
    overwrite: bool = False,
) -> Path:
    """Writes the objects of an OpenStreetMap file which have some tags to GeoParquet.

    Same rows and columns as `read_osm`, sorted by position, with the provenance
    block of provenancehelpers: source, tags, date of the data, attribution.

    Parameters
    ----------
    source, tags, columns, area
        See `read_osm`.
    dest : path
        The Parquet file to write; its folder is created if missing.
    edition, dataset : str, optional
        Recorded in the provenance of the source, see `convert`.
    overwrite : bool
        Replaces an existing ``dest``.

    Returns
    -------
    Path
        ``dest``, written under a hidden name then renamed when complete.
    """
    source, dest = Path(source), Path(dest)
    if dest.exists() and not overwrite:
        raise FileExistsError(f"{dest} exists; use overwrite=True to replace it.")
    frame = read_osm(source, tags, columns=columns, area=area)
    if len(frame):
        frame = frame.iloc[frame.hilbert_distance().argsort(kind="stable")]
    asked = {k: True if v is None else sorted(v) for k, v in _wanted(tags).items()}
    parameters = {"tags": asked, "attribution": ATTRIBUTION}
    if stamp := _timestamp(source):
        parameters["timestamp"] = stamp
    if area is not None:
        parameters["area"] = [round(x, 1) for x in as_area(area).bounds]
    provenance = ph.make_provenance(
        "urbandata-fr",
        software=["osmium", "geopandas", "pyarrow"],
        sources=[ph.source(source, edition=edition, dataset=dataset)],
        parameters=parameters,
    )
    buffer = pa.BufferOutputStream()
    frame.to_parquet(buffer, compression=None, index=False, write_covering_bbox=True)
    table = pq.read_table(pa.BufferReader(buffer.getvalue()))
    dest.parent.mkdir(parents=True, exist_ok=True)
    hidden = dest.with_name(f"_{dest.name}.part")
    try:
        pq.write_table(
            ph.attach(table, provenance),
            hidden,
            compression="zstd",
            compression_level=COMPRESSION_LEVEL,
            row_group_size=ROW_GROUP_SIZE,
        )
        os.replace(hidden, dest)
    finally:
        hidden.unlink(missing_ok=True)
    log.info("Converted %d objects of %s to %s", len(frame), source.name, dest.name)
    return dest


# --- Geofabrik -------------------------------------------------------------


def _plain(text: str) -> str:
    """Lower case, without accents or punctuation."""
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


class OpenStreetMap(Provider):
    """Search and download the OpenStreetMap extracts of Geofabrik, by region.

    One PBF file by region and edition: the last days, the first day of the last
    months, and the first of January since 2014. The regions of France are the ones
    before 2016, and the whole of France. The extracts have no names or ids of
    contributors.

    With ``tags``, `download` keeps only the objects asked, as a GeoParquet file by
    extract (see `convert_osm`), and deletes the PBF file.

    Parameters
    ----------
    timeout : float
        Network timeout in seconds, for each network operation.

    Examples
    --------
    >>> osm = OpenStreetMap()
    >>> osm.zones("Provence")
    >>> found = osm.search("provence-alpes-cote-d-azur", latest=True)
    >>> osm.download("osm/", resources=found, tags={"amenity": "parking"})
    """

    INDEX = INDEX

    def zones(self, text: str | None = None) -> pd.DataFrame:
        """The zones with an extract: zone, name, parent and url of the last one.

        Parameters
        ----------
        text : str, optional
            Part of the name or of the id, accents and case ignored.
        """
        features = json.loads(self._get(self.INDEX))["features"]
        rows = [
            {
                "zone": p["id"],
                "name": p["name"],
                "parent": p.get("parent"),
                "url": p["urls"]["pbf"],
            }
            for p in (f["properties"] for f in features)
            if "pbf" in p.get("urls", {})
        ]
        zones = pd.DataFrame(rows, columns=["zone", "name", "parent", "url"])
        if text is not None:
            names = zones["zone"] + " " + zones["name"]
            zones = zones[names.map(_plain).str.contains(_plain(text), regex=False)]
        return zones.reset_index(drop=True)

    def search(
        self, zone: str, edition: str | None = None, latest: bool = False
    ) -> pd.DataFrame:
        """Extracts of a zone, one row per edition, from the oldest one.

        Parameters
        ----------
        zone : str
            Id or name of a zone, see `zones`; accents and case are ignored.
        edition : str, optional
            Only the editions which start with it: "2026", "2026-12"...
        latest : bool
            Only the most recent edition.

        Returns
        -------
        DataFrame
            Columns resource_id, title, format, url, zone, edition (ISO date) and
            checksum. The oldest editions have no checksum.
        """
        zones = self.zones()
        wanted = _plain(zone)
        same = zones["zone"].map(_plain).eq(wanted) | zones["name"].map(_plain).eq(
            wanted
        )
        if same.sum() != 1:
            near = ", ".join(self.zones(zone)["zone"].head(10)) or "none"
            raise ValueError(f"{same.sum()} zones for {zone!r}, close names: {near}")
        [row] = zones[same].to_dict("records")
        folder, name = row["url"].rsplit("/", 1)
        stem = name.removesuffix("-latest.osm.pbf")
        page = self._get(f"{folder}/").decode("utf-8")
        dates = set(re.findall(rf"{re.escape(stem)}-(\d{{6}})\.osm\.pbf(?!\.)", page))
        rows = [
            {
                "resource_id": f"{stem}-{d}",
                "title": f"{row['name']} {d}",
                "format": "PBF",
                "url": f"{folder}/{stem}-{d}.osm.pbf",
                "zone": row["zone"],
                "edition": f"20{d[:2]}-{d[2:4]}-{d[4:]}",
                "checksum": None,
            }
            for d in sorted(dates)
        ]
        found = pd.DataFrame(rows, columns=RESOURCE_COLUMNS)
        if edition is not None:
            found = found[found["edition"].str.startswith(str(edition))]
        if latest:
            found = found.tail(1)
        if found.empty:
            log.warning("No extract of %s", zone)
        return found.reset_index(drop=True)

    # ------------------------------------------------------------ download
    async def download_async(
        self,
        folder,
        resources: pd.DataFrame | None = None,
        overwrite: bool = False,
        max_concurrent: int = 1,
        tags=None,
        columns=None,
        by_edition: bool = False,
        strict: bool = False,
        **criteria,
    ) -> list[Path]:
        """Download extracts and return the paths of the files kept.

        Parameters
        ----------
        folder : Path or string
            Destination folder, created if needed.
        resources : DataFrame, optional
            Result of `search`. If None, `search` is called with `criteria`.
        overwrite : bool
            Download again files already present.
        max_concurrent : int
            Maximum number of simultaneous downloads: be kind to a free service.
        tags, columns : optional
            See `read_osm`: writes the objects asked in ``<zone>-<date>.parquet``
            instead of the PBF file. A file already there is kept even when the tags
            are not the same, unless ``overwrite`` is given.
        by_edition : bool
            Put the files of each extract in a subfolder named by its edition.
        strict : bool
            Raise OSError at the end if a download failed.
        **criteria
            Arguments of `search`.
        """
        if tags is not None:
            _wanted(tags)  # before a long download
        return await self._download(
            folder,
            resources,
            overwrite,
            max_concurrent,
            criteria,
            {"tags": tags, "columns": columns},
            by_edition,
            strict,
        )

    @staticmethod
    def _converted(row, folder: Path) -> Path:
        return folder / f"{row['resource_id']}.parquet"

    def _done(self, row, folder: Path, options: dict) -> list[Path] | None:
        if options.get("tags") is None:
            return super()._done(row, folder, options)
        path = self._converted(row, folder)
        return [path] if path.exists() else None

    def _get_one(self, row, folder: Path, overwrite: bool, options: dict) -> list[Path]:
        # one small file by extract: not read by search
        if _value(row.get("checksum")) is None and (
            overwrite or self._done(row, folder, options) is None
        ):
            row = row.copy()
            try:
                answer = self._get(f"{row['url']}.md5").decode().split()
                row["checksum"] = f"md5:{answer[0]}"
            except urllib.error.HTTPError as e:
                if e.code != 404:
                    raise
                log.info("%s has no checksum", row["resource_id"])
        return super()._get_one(row, folder, overwrite, options)

    def _finish(self, path: Path, row, folder: Path, options: dict) -> list[Path]:
        if options.get("tags") is None:
            return [path]
        dest = convert_osm(
            path,
            self._converted(row, folder),
            options["tags"],
            columns=options.get("columns"),
            edition=_value(row.get("edition")),
            overwrite=True,
        )
        path.unlink()
        return [dest]
