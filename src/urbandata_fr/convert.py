"""Convert simple files (CSV, Shapefile, GeoJSON) to (Geo)Parquet.

The conversion stays as close as possible to the source: same columns, same
names, same values. Only the storage is optimized: column types chosen from
the values (integers of the smallest width, decimals, ISO dates and
timestamps), ZSTD compression and row groups. Corrections and harmonizations
belong to the domain libraries.

Large geographic files are often read by small areas. Two options prepare them for
it, without changing the values: ``spatial_sort`` writes the features that are close
to each other together, and ``split_size`` cuts the widest polygons.

A file inside a zip archive is read without extracting the archive. The
Parquet file has the provenance block of provenancehelpers (source file name,
never its folder).
"""

from __future__ import annotations

import csv as pycsv
import io
import os
import zipfile
from contextlib import contextmanager
from pathlib import Path, PurePosixPath

import provenancehelpers as ph
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.csv as csv
import pyarrow.parquet as pq

from .provider import log

CSV_SUFFIXES = frozenset({".csv", ".txt"})
GEO_SUFFIXES = frozenset({".shp", ".geojson", ".json"})
DELIMITERS = ";,\t|"
"""Delimiters tried when sniffing a CSV file."""

ROW_GROUP_SIZE = 100_000
COMPRESSION_LEVEL = 9
"""ZSTD level: on real sources, 15 to 25 % smaller than the default level for
a few seconds more; higher levels are much slower."""
SPLIT_POINTS = 1000
"""Polygons with fewer points are not cut by ``split_size``."""
FEATURE = "feature"
"""Column added by ``split_size``: number of the feature in the source, from 0."""
BLOCK_SIZE = 1 << 24
"""Bytes read at once from a CSV file (16 MiB)."""

# Candidate types of a text column, by family: a value valid for a type is
# valid for the next types of its family (an integer is a decimal, a date a
# timestamp), never for another family.
_FAMILIES = (
    (pa.int64(), pa.float64()),
    (pa.date32(), pa.timestamp("s"), pa.timestamp("us")),
    (pa.timestamp("s", tz="UTC"), pa.timestamp("us", tz="UTC")),
)
_LEADING_ZERO = r"^[+-]?0[0-9]"
_DIGITS = r"^[+-]?[0-9]+$"
_INT_TYPES = (pa.int8(), pa.int16(), pa.int32(), pa.int64())


def convert(
    source: str | os.PathLike,
    dest: str | os.PathLike,
    *,
    member: str | None = None,
    types: dict | None = None,
    delimiter: str | None = None,
    encoding: str | None = None,
    spatial_sort: bool = False,
    split_size: float | None = None,
    row_group_size: int = ROW_GROUP_SIZE,
    compression_level: int = COMPRESSION_LEVEL,
    edition: str | None = None,
    dataset: str | None = None,
    overwrite: bool = False,
) -> Path:
    """Converts a CSV, Shapefile or GeoJSON file to a (Geo)Parquet file.

    Parameters
    ----------
    source : path
        A ``.csv``/``.txt``, ``.shp``, ``.geojson``/``.json`` file, or a
        ``.zip`` archive containing one.
    dest : path
        The Parquet file to write; its folder is created if missing.
    member : str, optional
        The file to convert inside a zip archive, when it holds several.
    types : dict, optional
        CSV only: types imposed on columns, ``{"code": "string"}`` (a pyarrow
        type or its name), to keep the same schema across editions; the
        other columns are inferred (see ``infer_types``).
    delimiter, encoding : str, optional
        CSV only: detected when not given (delimiter among ``; , tab |``,
        encoding UTF-8 or else cp1252).
    spatial_sort : bool
        Shapefile and GeoJSON only: sorts the features along a Hilbert curve and
        adds their bounding box in a ``bbox`` column (covering of GeoParquet 1.1).
        A row group then covers a small area, and
        ``geopandas.read_parquet(dest, bbox=...)`` skips the others. Features
        without geometry are the last ones.
    split_size : float, optional
        Shapefile and GeoJSON of polygons only: cuts those wider than this size,
        in the units of the CRS, along a grid (``split_polygons`` of
        geometryhelpers), if they have at least ``SPLIT_POINTS`` points. One
        polygon spread over a whole area is read with any part of it, and its
        row group too. The rows are not the features of the source any more: the
        pieces of a feature have the same number in the column ``feature`` and
        repeat its attributes. Group by it before counting, or summing an
        attribute. The polygons must be valid. Use it with ``spatial_sort``.
    row_group_size : int
        Rows per row group. A few tens of thousands read small areas faster with
        ``spatial_sort``.
    compression_level : int
        ZSTD compression level (1 to 22).
    edition, dataset : str, optional
        Recorded in the provenance of the source (``dataset`` as
        ``theme/category/dataset`` of cataloghelpers).
    overwrite : bool
        Replaces an existing ``dest``.

    Returns
    -------
    Path
        ``dest``. The file is written under a hidden name (``_`` prefix),
        then renamed when complete.

    Raises
    ------
    FileExistsError
        If ``dest`` exists and ``overwrite`` is False.
    ValueError
        If the format is not supported, the zip member is ambiguous or
        missing, a column of ``types`` is unknown, or an option does not apply
        to the file.
    """
    source, dest = Path(source), Path(dest)
    if dest.exists() and not overwrite:
        raise FileExistsError(f"{dest} exists; use overwrite=True to replace it.")
    member = _member(source, member)
    suffix = PurePosixPath(member or source.name).suffix.lower()
    if suffix not in CSV_SUFFIXES | GEO_SUFFIXES:
        raise ValueError(f"Format '{suffix}' not supported: CSV, Shapefile, GeoJSON.")
    if suffix in GEO_SUFFIXES and (types or delimiter or encoding):
        raise ValueError("types, delimiter and encoding apply to CSV files only.")
    if suffix in CSV_SUFFIXES and (spatial_sort or split_size is not None):
        raise ValueError("spatial_sort and split_size apply to geographic files only.")

    parameters = {"member": member} if member else {}
    sources = [ph.source(source, edition=edition, dataset=dataset)]
    dest.parent.mkdir(parents=True, exist_ok=True)
    hidden = dest.with_name(f"_{dest.name}.part")
    try:
        if suffix in GEO_SUFFIXES:
            _convert_geo(
                source, member, hidden, spatial_sort, split_size, row_group_size,
                compression_level, parameters, sources,
            )  # fmt: skip
        else:
            _convert_csv(
                source, member, hidden, types, delimiter, encoding,
                row_group_size, compression_level, parameters, sources,
            )  # fmt: skip
        os.replace(hidden, dest)
    finally:
        hidden.unlink(missing_ok=True)
    log.info("Converted %s to %s", member or source.name, dest.name)
    return dest


def infer_types(
    source: str | os.PathLike,
    *,
    member: str | None = None,
    delimiter: str | None = None,
    encoding: str | None = None,
) -> dict[str, pa.DataType]:
    """Returns the types ``convert`` would give to the columns of a CSV file.

    Each column is text unless all its values are integers (smallest width
    holding them), decimals, ISO dates or ISO timestamps (with a time zone
    when every value has an offset; then stored in UTC). Values with a
    leading zero (``01``, ``0123``) keep the column as text, as codes do.
    Empty fields are nulls.
    """
    source = Path(source)
    member = _member(source, member)
    delimiter, encoding = _dialect(source, member, delimiter, encoding)
    return _infer(source, member, delimiter, encoding)


# --- files -----------------------------------------------------------------


def _member(source: Path, member: str | None) -> str | None:
    """The member of a zip archive to convert (None if not an archive)."""
    if source.suffix.lower() != ".zip":
        if member is not None:
            raise ValueError(f"{source.name} is not a zip archive.")
        return None
    with zipfile.ZipFile(source) as archive:
        names = [
            n
            for n in archive.namelist()
            if not n.endswith("/")
            and not any(p.startswith((".", "__MACOSX")) for p in n.split("/"))
        ]
    if member is not None:
        if member not in names:
            raise ValueError(f"'{member}' is not in {source.name}.")
        return member
    found = [
        n
        for n in names
        if PurePosixPath(n).suffix.lower() in CSV_SUFFIXES | GEO_SUFFIXES
    ]
    if len(found) != 1:
        raise ValueError(
            f"{source.name} holds {len(found)} convertible files"
            f" ({', '.join(found) or 'none'}): choose one with member."
        )
    return found[0]


@contextmanager
def _open(source: Path, member: str | None):
    """A binary stream on the file, or on the member of the zip archive."""
    if member is None:
        with open(source, "rb") as f:
            yield f
    else:
        with zipfile.ZipFile(source) as archive, archive.open(member) as f:
            yield f


# --- CSV -------------------------------------------------------------------


def _dialect(
    source: Path, member: str | None, delimiter: str | None, encoding: str | None
) -> tuple[str, str]:
    """Delimiter and encoding of a CSV file, detected when not given."""
    with _open(source, member) as f:
        sample = f.read(1 << 16)
    if encoding is None:
        encoding = "utf-8"
        try:
            sample.decode("utf-8")
        except UnicodeDecodeError as e:
            if e.start < len(sample) - 3:  # not a character cut by the sample
                encoding = "cp1252"
    if delimiter is None:
        text = sample.decode(encoding, errors="replace").lstrip("\ufeff")
        lines = text.splitlines()[:-1] or text.splitlines()
        try:
            delimiter = pycsv.Sniffer().sniff("\n".join(lines), DELIMITERS).delimiter
        except pycsv.Error:
            header = lines[0] if lines else ""
            delimiter = max(DELIMITERS, key=header.count)
    return delimiter, encoding


def _header(source: Path, member: str | None, delimiter: str, encoding: str) -> list:
    with _open(source, member) as f:
        text = io.TextIOWrapper(f, encoding=encoding, newline="")
        names = next(pycsv.reader(text, delimiter=delimiter), [])
    names = [n.lstrip("\ufeff") if i == 0 else n for i, n in enumerate(names)]
    duplicated = sorted({n for n in names if names.count(n) > 1})
    if duplicated:
        raise ValueError(f"Duplicated column names: {duplicated}.")
    return names


@contextmanager
def _batches(source: Path, member: str | None, delimiter: str, encoding: str):
    """Record batches of the CSV file, every column as text."""
    names = _header(source, member, delimiter, encoding)
    with _open(source, member) as f:
        reader = csv.open_csv(
            f,
            read_options=csv.ReadOptions(encoding=encoding, block_size=BLOCK_SIZE),
            parse_options=csv.ParseOptions(delimiter=delimiter),
            convert_options=csv.ConvertOptions(
                column_types={n: pa.string() for n in names},
                null_values=[""],
                strings_can_be_null=True,
                quoted_strings_can_be_null=True,
            ),
        )
        yield reader


class _Column:
    """Inference of the type of a text column, batch after batch."""

    def __init__(self) -> None:
        self.family: tuple | None = None  # None: no value yet
        self.position = 0
        self.text = False
        self.low = self.high = None

    def update(self, values: pa.Array) -> None:
        if self.text:
            return
        values = values.drop_null()
        if len(values) == 0:
            return
        families = _FAMILIES if self.family is None else (self.family,)
        leading = None
        for family in families:
            if family[0] == pa.int64():
                if leading is None:
                    found = pc.match_substring_regex(values, _LEADING_ZERO)
                    leading = pc.any(found).as_py()
                if leading:
                    continue  # codes with leading zeros stay text
                if self._too_big(values):
                    continue  # identifiers beyond int64 would lose digits
            start = self.position if family is self.family else 0
            for position in range(start, len(family)):
                try:
                    cast = pc.cast(values, family[position])
                except (pa.ArrowInvalid, pa.ArrowNotImplementedError):
                    continue
                self.family, self.position = family, position
                if family[position] == pa.int64():
                    bounds = pc.min_max(cast)
                    low, high = bounds["min"].as_py(), bounds["max"].as_py()
                    self.low = low if self.low is None else min(self.low, low)
                    self.high = high if self.high is None else max(self.high, high)
                return
        self.text = True

    @staticmethod
    def _too_big(values: pa.Array) -> bool:
        """True if an integer value does not fit in int64."""
        digits = pc.match_substring_regex(values, _DIGITS)
        if not pc.any(digits).as_py():
            return False
        try:
            pc.cast(values.filter(digits), pa.int64())
        except pa.ArrowInvalid:
            return True
        return False

    @property
    def type(self) -> pa.DataType:
        if self.text or self.family is None:
            return pa.string()
        chosen = self.family[self.position]
        if chosen == pa.int64():
            for t in _INT_TYPES:
                info = _int_bounds(t)
                if info[0] <= self.low and self.high <= info[1]:
                    return t
        return chosen


def _int_bounds(t: pa.DataType) -> tuple[int, int]:
    bits = t.bit_width
    return -(2 ** (bits - 1)), 2 ** (bits - 1) - 1


def _infer(
    source: Path, member: str | None, delimiter: str, encoding: str
) -> dict[str, pa.DataType]:
    with _batches(source, member, delimiter, encoding) as reader:
        columns = {name: _Column() for name in reader.schema.names}
        for batch in reader:
            for name, values in zip(batch.schema.names, batch.columns, strict=True):
                columns[name].update(values)
    return {name: c.type for name, c in columns.items()}


def _parse_types(types: dict | None, names: list[str]) -> dict[str, pa.DataType]:
    result = {}
    for name, t in (types or {}).items():
        if name not in names:
            raise ValueError(f"Column '{name}' of types is not in the file.")
        result[name] = t if isinstance(t, pa.DataType) else pa.type_for_alias(t)
    return result


def _convert_csv(
    source, member, path, types, delimiter, encoding, row_group_size,
    compression_level, parameters, sources,
) -> None:  # fmt: skip
    detected = encoding is None
    delimiter, encoding = _dialect(source, member, delimiter, encoding)
    try:
        inferred = _infer(source, member, delimiter, encoding)
    except pa.ArrowInvalid as e:
        if not (detected and encoding == "utf-8" and "UTF8" in str(e)):
            raise
        encoding = "cp1252"  # invalid UTF-8 beyond the sample
        inferred = _infer(source, member, delimiter, encoding)
    imposed = _parse_types(types, list(inferred))
    schema = pa.schema([(n, imposed.get(n, t)) for n, t in inferred.items()])

    parameters = {**parameters, "delimiter": delimiter, "encoding": encoding}
    if imposed:
        parameters["types"] = {n: str(t) for n, t in imposed.items()}
    provenance = ph.make_provenance(
        "urbandata-fr", software=["pyarrow"], sources=sources, parameters=parameters
    )
    schema = schema.with_metadata(ph.to_metadata(provenance))

    with (
        _batches(source, member, delimiter, encoding) as reader,
        pq.ParquetWriter(
            path, schema, compression="zstd", compression_level=compression_level
        ) as writer,
    ):
        pending: list[pa.RecordBatch] = []
        rows = 0
        for batch in reader:
            arrays = []
            for field, values in zip(schema, batch.columns, strict=True):
                try:
                    arrays.append(pc.cast(values, field.type))
                except pa.ArrowInvalid as e:
                    raise ValueError(f"Column '{field.name}': {e}") from None
            pending.append(pa.RecordBatch.from_arrays(arrays, schema=schema))
            rows += batch.num_rows
            while rows >= row_group_size:
                table = pa.Table.from_batches(pending, schema=schema)
                writer.write_table(table.slice(0, row_group_size))
                rest = table.slice(row_group_size)
                pending, rows = rest.to_batches(), rest.num_rows
        if rows:
            writer.write_table(pa.Table.from_batches(pending, schema=schema))


# --- Shapefile, GeoJSON ----------------------------------------------------


def _split(frame, size: float):
    """The wide polygons cut, with the number of their feature"""
    if FEATURE in frame:
        raise ValueError(f"split_size adds a column '{FEATURE}': the file has one.")

    import geometryhelpers as gh
    import pandas as pd

    pieces = gh.split_polygons(
        frame.geometry.reset_index(drop=True), size, min_points=SPLIT_POINTS, threads=0
    )
    feature = pieces.index
    frame = frame.iloc[feature].set_geometry(pieces.array)
    frame.insert(0, FEATURE, pd.array(feature, dtype="int64[pyarrow]"))
    return frame


def _sort(frame):
    """Features in the order of a Hilbert curve, those without geometry at the end"""
    import pandas as pd

    empty = frame.geometry.isna() | frame.geometry.is_empty
    filled = frame[~empty]
    order = filled.hilbert_distance().to_numpy().argsort(kind="stable")
    return pd.concat([filled.iloc[order], frame[empty]])


def _convert_geo(
    source, member, path, spatial_sort, split_size, row_group_size,
    compression_level, parameters, sources,
) -> None:  # fmt: skip
    import geopandas as gpd

    location = f"/vsizip/{source}/{member}" if member else str(source)
    frame = gpd.read_file(location)
    software = ["geopandas", "pyogrio", "pyarrow"]
    if split_size is not None:
        frame = _split(frame, split_size)
        parameters = {**parameters, "split_size": split_size}
        software.append("geometryhelpers")
    if spatial_sort:
        if "bbox" in frame:
            raise ValueError("spatial_sort adds a column 'bbox': the file has one.")
        frame = _sort(frame)
        parameters = {**parameters, "spatial_sort": "hilbert"}
    buffer = pa.BufferOutputStream()
    frame.to_parquet(
        buffer, compression=None, index=False, write_covering_bbox=spatial_sort
    )
    table = pq.read_table(pa.BufferReader(buffer.getvalue()))
    provenance = ph.make_provenance(
        "urbandata-fr", software=software, sources=sources, parameters=parameters
    )
    pq.write_table(
        ph.attach(table, provenance),
        path,
        compression="zstd",
        compression_level=compression_level,
        row_group_size=row_group_size,
    )
