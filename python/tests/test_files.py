"""File recipes (Frictionless Data Packages), on a local Parquet file instead of the URL (no network)."""

from __future__ import annotations

from pathlib import Path

import duckdb
import pytest
import yaml

from opendata.cli import validate
from opendata.compiler import CompileError, compile_recipe, load_recipe

URL = "https://example.test/places.parquet"

PACKAGE = {
    "name": "demo",
    "title": "Demo",
    "homepage": "https://example.test",
    "licenses": [{"name": "CC0-1.0", "title": "CC0 1.0"}],
    "sources": [{"title": "Demo Agency"}],
    "opendata": {"maintainers": ["someone"], "tests": [{"stream": "places", "config": {"bbox": "0,0,1,1"}, "min_rows": 1}]},
    "resources": [
        {
            "name": "places",
            "title": "Places",
            "path": URL,
            "format": "parquet",
            "schema": {
                "fields": [
                    {"name": "name", "type": "string", "description": "place name"},
                    {"name": "beds", "type": "number", "missingValues": ["-999"]},
                    {"name": "geometry", "type": "geojson"},
                ]
            },
            "opendata": {"bbox_column": "bbox"},
        }
    ],
}


def write(tmp_path: Path, pkg: dict) -> Path:
    d = tmp_path / "demo"
    d.mkdir(exist_ok=True)
    p = d / "datapackage.yaml"
    p.write_text(yaml.safe_dump(pkg, sort_keys=False))
    return p


@pytest.fixture
def db(con, tmp_path):
    """The compiled macros, reading a local Parquet file with a GeoParquet-style bbox column."""
    con.execute("INSTALL spatial; LOAD spatial")
    parquet = tmp_path / "places.parquet"
    con.execute(f"""
        COPY (
            SELECT name, beds, ST_Point(x, y) AS geometry, {{'xmin': x, 'ymin': y, 'xmax': x, 'ymax': y}} AS bbox
            FROM (VALUES
                ('a', '10', 0.5, 0.5), ('b', '-999', 0.2, 0.8), ('c', '3', 5.0, 5.0), ('d', 'x', -2.0, 0.5)
            ) v(name, beds, x, y)
        ) TO '{parquet}' (FORMAT parquet)
    """)
    for c in compile_recipe(load_recipe(write(tmp_path, PACKAGE))):
        con.execute(c.sql.replace(URL, str(parquet)))
    return con


def test_valid_package(tmp_path):
    assert validate([write(tmp_path, PACKAGE)]) == []
    recipe = load_recipe(write(tmp_path, PACKAGE))
    assert recipe.id == "demo" and recipe.meta["license"] == "CC0 1.0" and recipe.meta["attribution"] == "Demo Agency"


def test_columns_types_and_missing_values(db):
    rows = db.execute("SELECT name, beds, typeof(beds), typeof(geometry) FROM demo_places() ORDER BY name").fetchall()
    assert rows == [
        ("a", 10.0, "DOUBLE", "GEOMETRY('OGC:CRS84')"),
        ("b", None, "DOUBLE", "GEOMETRY('OGC:CRS84')"),  # -999 is a declared missing value
        ("c", 3.0, "DOUBLE", "GEOMETRY('OGC:CRS84')"),
        ("d", None, "DOUBLE", "GEOMETRY('OGC:CRS84')"),  # not a number: NULL, not an error
    ]
    assert [r[0] for r in db.execute("DESCRIBE SELECT * FROM demo_places()").fetchall()] == ["name", "beds", "geometry"]


def test_bbox_filters_on_the_bbox_column(db):
    assert db.execute("SELECT name FROM demo_places('0,0,1,1') ORDER BY 1").fetchall() == [("a",), ("b",)]
    assert db.execute("SELECT name FROM demo_places(bbox := ' -3, 0, 0 ,1') ORDER BY 1").fetchall() == [("d",)]
    assert db.execute("SELECT count(*) FROM demo_places(NULL)").fetchone()[0] == 4


def test_bbox_filter_reaches_the_parquet_scan(db):
    plan = "\n".join(r[1] for r in db.execute("EXPLAIN SELECT * FROM demo_places('0,0,1,1')").fetchall())
    assert "Filters" in plan and "bbox" in plan  # pushed into the reader: row groups outside are skipped


def test_bad_bbox_fails(db):
    with pytest.raises(duckdb.Error, match="bbox must be west,south,east,north"):
        db.execute("SELECT * FROM demo_places('0,0,1')").fetchall()


@pytest.mark.parametrize(
    "bbox, names",
    [
        ("ST_GeomFromText('POLYGON((-3 0, 0 0, 0 1, -3 1, -3 0))')", [("d",)]),  # its bounding box
        ("ST_GeomFromText('LINESTRING(0 0, 1 1)')", [("a",), ("b",)]),
        ("ST_GeomFromText('POINT Z(5 5 7)')", [("c",)]),  # Z is ignored
        ("ST_SetCRS(ST_GeomFromText('POINT(5 5)'), 'EPSG:4326')", [("c",)]),
        ("ST_SetCRS(ST_GeomFromText('POINT(5 5)'), 'OGC:CRS84')", [("c",)]),
    ],
)
def test_bbox_can_be_a_geometry(db, bbox, names):
    assert db.execute(f"SELECT name FROM demo_places(bbox := {bbox}) ORDER BY 1").fetchall() == names


@pytest.mark.parametrize(
    "bbox, message",
    [
        ("ST_SetCRS(ST_GeomFromText('POINT(5 5)'), 'EPSG:3857')", "must be in EPSG:4326"),
        ("ST_GeomFromText('POLYGON EMPTY')", "bbox geometry is empty"),
    ],
)
def test_bad_bbox_geometry_fails(db, bbox, message):
    with pytest.raises(duckdb.Error, match=message):
        db.execute(f"SELECT * FROM demo_places(bbox := {bbox})").fetchall()


def test_without_bbox_column_uses_geometry(tmp_path):
    pkg = yaml.safe_load(yaml.safe_dump(PACKAGE))
    del pkg["resources"][0]["opendata"]
    [c] = compile_recipe(load_recipe(write(tmp_path, pkg)))
    assert "ST_Intersects" in c.sql and c.needs_spatial


@pytest.mark.parametrize(
    "patch, message",
    [
        ({"path": "s3://bucket/places.parquet"}, "must be an http"),
        ({"format": "xlsx"}, "not supported"),
        ({"schema": {"fields": []}}, "schema.fields is required"),
        ({"name": "Places"}, "lower_snake_case"),
    ],
)
def test_refused(tmp_path, patch, message):
    pkg = yaml.safe_load(yaml.safe_dump(PACKAGE))
    pkg["resources"][0].update(patch)
    with pytest.raises(CompileError, match=message):
        compile_recipe(load_recipe(write(tmp_path, pkg)))


def test_schema_errors_are_reported(tmp_path):
    pkg = yaml.safe_load(yaml.safe_dump(PACKAGE))
    del pkg["resources"][0]["path"]
    assert any("Data Package schema" in p for p in validate([write(tmp_path, pkg)]))


def test_csv_without_a_header(con, tmp_path):
    """`dialect` (Data Package's own field): no header row, so the fields name the columns in file order; a comment
    character skips lines, like the end-of-file byte (0x1A) that ends OFAC's lists."""
    url = "https://example.test/list.csv"
    res = {"name": "list", "path": url, "format": "csv", "dialect": {"header": False, "commentChar": "\x1a"},
           "schema": {"missingValues": ["-0-"], "fields": [{"name": "id", "type": "integer"}, {"name": "name", "type": "string"}]}}
    pkg = {**PACKAGE, "resources": [res], "opendata": {"maintainers": ["someone"], "tests": [{"stream": "list"}]}}
    path = write(tmp_path, pkg)
    assert validate([path]) == []
    csv = tmp_path / "list.csv"
    csv.write_bytes(b'36,"A, LTD."\r\n173,-0-\r\n\x1a')
    con.execute(compile_recipe(load_recipe(path))[0].sql.replace(url, str(csv)))
    assert con.execute("FROM demo_list()").fetchall() == [(36, "A, LTD."), (173, None)]


@pytest.mark.parametrize("dialect, fmt, message", [
    ({"delimiter": ";"}, "csv", "dialect.delimiter is not supported"),
    ({"header": False}, "parquet", "dialect applies to csv"),
])
def test_unsupported_dialect_is_refused(tmp_path, dialect, fmt, message):
    res = {**PACKAGE["resources"][0], "format": fmt, "dialect": dialect}
    with pytest.raises(CompileError, match=message):
        compile_recipe(load_recipe(write(tmp_path, {**PACKAGE, "resources": [res]})))
