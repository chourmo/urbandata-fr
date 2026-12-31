"""Conversion of simple files to (Geo)Parquet."""

import datetime as dt
import json
import zipfile

import provenancehelpers as ph
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from urbandata_fr import convert, infer_types

convert_module = __import__("urbandata_fr.convert", fromlist=["convert"])

CSV = """\
code;n;big;ratio;day;at;at_tz;label;empty
01004;1;300;1.5;2024-01-31;2024-01-31T10:20:30;2024-09-01T00:20:00+0200;OUI;
13055;-2;70000;2;2024-02-29;2024-02-01 08:00;2024-09-01T00:20:00+02:00;NON;
2A004;;5000000000;;;;2024-09-01T00:20:00Z;;
"""


def write(path, text, encoding="utf-8"):
    path.write_bytes(text.encode(encoding))
    return path


def zip_files(path, files):
    with zipfile.ZipFile(path, "w") as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return path


# --- types ------------------------------------------------------------------


def test_infer_types(tmp_path):
    types = infer_types(write(tmp_path / "a.csv", CSV))
    assert types == {
        "code": pa.string(),
        "n": pa.int8(),
        "big": pa.int64(),
        "ratio": pa.float64(),
        "day": pa.date32(),
        "at": pa.timestamp("s"),
        "at_tz": pa.timestamp("s", tz="UTC"),
        "label": pa.string(),
        "empty": pa.string(),
    }


@pytest.mark.parametrize(
    "values, expected",
    [
        (["1", "127"], pa.int8()),
        (["-129", "1"], pa.int16()),
        (["40000"], pa.int32()),
        (["0", "10"], pa.int8()),
        (["007", "12"], pa.string()),
        (["-01"], pa.string()),
        (["0.5", "12"], pa.float64()),
        (["1", "x"], pa.string()),
        (["1,5"], pa.string()),
        (["2024-02-30"], pa.string()),
        (["2024-01-01", "2024-01-01T10:00:00"], pa.timestamp("s")),
        (["2024-01-01T10:00:00.250"], pa.timestamp("us")),
        (["2024-01-01T10:00:00+01:00", "2024-01-01T10:00:00"], pa.string()),
        (["99999999999999999999"], pa.string()),
        (["9223372036854775807", "1.5"], pa.float64()),
    ],
)
def test_infer_one_column(tmp_path, values, expected):
    path = write(tmp_path / "a.csv", "x\n" + "\n".join(values) + "\n")
    assert infer_types(path) == {"x": expected}


@pytest.mark.parametrize(
    "values, expected",
    [
        (["1", "2", "3.5"], pa.float64()),  # int, then decimal in a later block
        (["1", "2", "x"], pa.string()),
        (["2024-01-01", "2024-01-02", "2024-01-02T10:00:00"], pa.timestamp("s")),
        (["1", "2", "2024-01-01"], pa.string()),
        (["1", "2", "0123"], pa.string()),
        (["", "", "12"], pa.int8()),
    ],
)
def test_infer_across_blocks(tmp_path, monkeypatch, values, expected):
    monkeypatch.setattr(convert_module, "BLOCK_SIZE", 32)
    rows = "".join(f"{v};k\n" for v in values for _ in range(20))
    path = write(tmp_path / "a.csv", "x;y\n" + rows)
    with convert_module._batches(path, None, ";", "utf-8") as reader:
        assert sum(1 for _ in reader) >= 3  # several blocks are read
    assert infer_types(path) == {"x": expected, "y": pa.string()}


# --- CSV --------------------------------------------------------------------


def test_convert_csv(tmp_path):
    source = write(tmp_path / "a.csv", CSV)
    dest = convert(source, tmp_path / "out" / "a.parquet", edition="2024")
    table = pq.read_table(dest)
    assert table.column_names == [
        "code", "n", "big", "ratio", "day", "at", "at_tz", "label", "empty",
    ]  # fmt: skip
    assert table["code"].to_pylist() == ["01004", "13055", "2A004"]
    assert table["n"].to_pylist() == [1, -2, None]
    assert table["day"].to_pylist() == [
        dt.date(2024, 1, 31),
        dt.date(2024, 2, 29),
        None,
    ]
    assert table["at_tz"][0].as_py() == dt.datetime(2024, 8, 31, 22, 20, tzinfo=dt.UTC)
    assert table["label"].to_pylist() == ["OUI", "NON", None]
    assert table["empty"].to_pylist() == [None, None, None]

    metadata = pq.ParquetFile(dest).metadata
    assert metadata.row_group(0).column(0).compression == "ZSTD"
    provenance = ph.read_provenance(dest)
    assert ph.validate(provenance) == []
    assert provenance["sources"] == [{"file": "a.csv", "edition": "2024"}]
    assert provenance["parameters"] == {"delimiter": ";", "encoding": "utf-8"}
    assert not list((tmp_path / "out").glob("_*"))


@pytest.mark.parametrize("delimiter", [",", ";", "\t", "|"])
def test_detect_delimiter(tmp_path, delimiter):
    text = f"a{delimiter}b\n1{delimiter}x y\n2{delimiter}z\n"
    dest = convert(write(tmp_path / "a.csv", text), tmp_path / "a.parquet")
    assert pq.read_table(dest).to_pylist() == [
        {"a": 1, "b": "x y"},
        {"a": 2, "b": "z"},
    ]


def test_detect_cp1252(tmp_path):
    source = write(tmp_path / "a.csv", "nom;n\nCôte d'Azur;1\n", encoding="cp1252")
    dest = convert(source, tmp_path / "a.parquet")
    assert pq.read_table(dest)["nom"].to_pylist() == ["Côte d'Azur"]
    assert ph.read_provenance(dest)["parameters"]["encoding"] == "cp1252"


def test_cp1252_beyond_the_sample(tmp_path):
    rows = "".join(f"ligne {i};{i}\n" for i in range(10_000))  # > 64 KiB
    source = write(tmp_path / "a.csv", "nom;n\n" + rows + "été;1\n", encoding="cp1252")
    dest = convert(source, tmp_path / "a.parquet")
    assert pq.read_table(dest)["nom"].to_pylist()[-1] == "été"


def test_bom(tmp_path):
    source = tmp_path / "a.csv"
    source.write_bytes("\ufeffa;b\n1;2\n".encode())
    assert infer_types(source) == {"a": pa.int8(), "b": pa.int8()}


def test_quoted_values_and_header_only(tmp_path):
    source = write(tmp_path / "a.csv", '"a";"b"\n"01";"x;y"\n')
    assert pq.read_table(convert(source, tmp_path / "a.parquet")).to_pylist() == [
        {"a": "01", "b": "x;y"}
    ]
    empty = write(tmp_path / "e.csv", "a;b\n")
    table = pq.read_table(convert(empty, tmp_path / "e.parquet"))
    assert table.num_rows == 0
    assert table.schema.types == [pa.string(), pa.string()]


def test_row_groups(tmp_path, monkeypatch):
    monkeypatch.setattr(convert_module, "BLOCK_SIZE", 64)
    source = write(tmp_path / "a.csv", "n\n" + "".join(f"{i}\n" for i in range(250)))
    dest = convert(source, tmp_path / "a.parquet", row_group_size=100)
    metadata = pq.ParquetFile(dest).metadata
    assert [metadata.row_group(i).num_rows for i in range(metadata.num_row_groups)] == [
        100, 100, 50,
    ]  # fmt: skip
    assert pq.read_table(dest)["n"].to_pylist() == list(range(250))


def test_types_imposed(tmp_path):
    source = write(tmp_path / "a.csv", "code;n\n13055;1\n13001;2\n")
    dest = convert(
        source, tmp_path / "a.parquet", types={"code": "string", "n": pa.int32()}
    )
    table = pq.read_table(dest)
    assert table.schema.types == [pa.string(), pa.int32()]
    assert ph.read_provenance(dest)["parameters"]["types"] == {
        "code": "string",
        "n": "int32",
    }
    with pytest.raises(ValueError, match="not in the file"):
        convert(source, tmp_path / "b.parquet", types={"other": "string"})
    with pytest.raises(ValueError, match="Column 'code'"):
        convert(
            write(tmp_path / "c.csv", "code\nx\n"),
            tmp_path / "c.parquet",
            types={"code": "int32"},
        )
    assert not (tmp_path / "c.parquet").exists()
    assert not list(tmp_path.glob("_*"))


# --- zip archives ---------------------------------------------------------


def test_zip_member(tmp_path):
    archive = zip_files(
        tmp_path / "a.zip", {"dir/data.csv": "a;b\n1;2\n", "dir/readme.pdf": "x"}
    )
    dest = convert(archive, tmp_path / "a.parquet", edition="2019")
    assert pq.read_table(dest).to_pylist() == [{"a": 1, "b": 2}]
    provenance = ph.read_provenance(dest)
    assert provenance["sources"] == [{"file": "a.zip", "edition": "2019"}]
    assert provenance["parameters"]["member"] == "dir/data.csv"


def test_zip_several_members(tmp_path):
    archive = zip_files(tmp_path / "a.zip", {"a.csv": "a\n1\n", "b.csv": "b\n2\n"})
    with pytest.raises(ValueError, match="2 convertible files"):
        convert(archive, tmp_path / "x.parquet")
    dest = convert(archive, tmp_path / "x.parquet", member="b.csv")
    assert pq.read_table(dest).column_names == ["b"]
    with pytest.raises(ValueError, match="not in a.zip"):
        convert(archive, tmp_path / "y.parquet", member="c.csv")


def test_errors(tmp_path):
    source = write(tmp_path / "a.csv", "a\n1\n")
    dest = convert(source, tmp_path / "a.parquet")
    with pytest.raises(FileExistsError):
        convert(source, dest)
    convert(write(tmp_path / "a.csv", "a\n2\n"), dest, overwrite=True)
    assert pq.read_table(dest)["a"].to_pylist() == [2]
    with pytest.raises(ValueError, match="not supported"):
        convert(write(tmp_path / "a.xlsx", "x"), tmp_path / "b.parquet")
    with pytest.raises(ValueError, match="not a zip"):
        convert(source, tmp_path / "b.parquet", member="a.csv")
    with pytest.raises(ValueError, match="Duplicated"):
        convert(write(tmp_path / "d.csv", "a;a\n1;2\n"), tmp_path / "d.parquet")


# --- Shapefile, GeoJSON -----------------------------------------------------


@pytest.fixture
def frame():
    gpd = pytest.importorskip("geopandas")
    from shapely.geometry import Point

    return gpd.GeoDataFrame(
        {"code": ["01004", "13055"], "n": [1, 2]},
        geometry=[Point(892000, 6247000), Point(893000, 6248000)],
        crs="EPSG:2154",
    )


def check_geoparquet(dest, expected_crs="2154"):
    schema = pq.read_schema(dest)
    geo = json.loads(schema.metadata[b"geo"])
    assert geo["primary_column"] == "geometry"
    assert expected_crs in json.dumps(geo["columns"]["geometry"]["crs"])
    provenance = ph.read_provenance(dest)
    assert ph.validate(provenance) == []
    table = pq.read_table(dest)
    assert table["code"].to_pylist() == ["01004", "13055"]
    return provenance


def test_zipped_shapefile(tmp_path, frame):
    folder = tmp_path / "shp"
    folder.mkdir()
    frame.to_file(folder / "points.shp")
    with zipfile.ZipFile(tmp_path / "points.zip", "w") as archive:
        for f in folder.iterdir():
            archive.write(f, f"Points 2019/{f.name}")
    dest = convert(tmp_path / "points.zip", tmp_path / "points.parquet", edition="2019")
    provenance = check_geoparquet(dest)
    assert provenance["sources"] == [{"file": "points.zip", "edition": "2019"}]
    assert provenance["parameters"] == {"member": "Points 2019/points.shp"}
    assert pq.ParquetFile(dest).metadata.row_group(0).column(0).compression == "ZSTD"


def test_geojson(tmp_path, frame):
    frame.to_crs("EPSG:4326").to_file(tmp_path / "points.geojson", driver="GeoJSON")
    dest = convert(tmp_path / "points.geojson", tmp_path / "points.parquet")
    check_geoparquet(dest, expected_crs="4326")
    with pytest.raises(ValueError, match="CSV files only"):
        convert(
            tmp_path / "points.geojson", tmp_path / "x.parquet", types={"n": "int8"}
        )


# --- reading by area --------------------------------------------------------


def shapes_file(path):
    """A wide polygon with many points, small ones far from each other in the
    file but close on the ground, and a feature without geometry"""
    import geopandas as gpd
    from shapely.geometry import Point, box

    wide = Point(500, 500).buffer(400, 1000)
    places = [(x, y) for shift in (0, 1) for x in (0, 900) for y in (0, 900)]
    small = [box(x + i, y, x + i + 1, y + 1) for i, (x, y) in enumerate(places)]
    frame = gpd.GeoDataFrame(
        {"name": [f"s{i}" for i in range(8)] + ["wide", "none"]},
        geometry=[*small, wide, None],
        crs=2154,
    )
    frame.to_file(path)
    return frame


def test_spatial_sort(tmp_path):
    gpd = pytest.importorskip("geopandas")
    frame = shapes_file(tmp_path / "a.geojson")

    dest = convert(tmp_path / "a.geojson", tmp_path / "a.parquet", spatial_sort=True)

    result = gpd.read_parquet(dest)
    assert sorted(result["name"]) == sorted(frame["name"])
    assert result["name"].iloc[-1] == "none"
    order = result["name"].tolist()
    # the two polygons of each corner follow each other
    for i in (0, 3):
        assert abs(order.index(f"s{i}") - order.index(f"s{i + 4}")) == 1
    corner = gpd.read_parquet(dest, bbox=(0, 0, 20, 20))
    assert sorted(corner["name"]) == ["s0", "s4"]
    assert ph.read_provenance(dest)["parameters"] == {"spatial_sort": "hilbert"}


def test_split_size(tmp_path):
    gpd = pytest.importorskip("geopandas")
    frame = shapes_file(tmp_path / "a.geojson")

    options = {"split_size": 100, "spatial_sort": True}
    dest = convert(tmp_path / "a.geojson", tmp_path / "a.parquet", **options)

    result = gpd.read_parquet(dest)
    wide = result[result["name"] == "wide"]
    assert len(wide) > 20 and set(wide["feature"]) == {8}
    assert len(result) - len(wide) == 9
    assert wide.area.sum() == pytest.approx(frame.area[8])
    assert pq.read_schema(dest).field("feature").type == pa.int64()
    parameters = ph.read_provenance(dest)["parameters"]
    assert parameters == {"split_size": 100, "spatial_sort": "hilbert"}


def test_reading_by_area_errors(tmp_path):
    pytest.importorskip("geopandas")
    source = write(tmp_path / "a.csv", CSV)
    for options in ({"spatial_sort": True}, {"split_size": 10}):
        with pytest.raises(ValueError, match="geographic"):
            convert(source, tmp_path / "a.parquet", **options)
    frame = shapes_file(tmp_path / "b.geojson").assign(feature=1, bbox=2)
    frame.to_file(tmp_path / "b.geojson")
    for options in ({"spatial_sort": True}, {"split_size": 10}):
        with pytest.raises(ValueError, match="adds a column"):
            convert(tmp_path / "b.geojson", tmp_path / "b.parquet", **options)
