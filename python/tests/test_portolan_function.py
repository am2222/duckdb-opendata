"""Offline: opendata_portolan against a fake Portolan catalog served from a temporary folder.

The catalog has one collection per GeoParquet: points in longitude/latitude with a GeoParquet 1.1 bbox column, and the
same points in Web Mercator (EPSG:3857) without one. Hrefs are relative, as Portolan catalogs write them.
"""

from __future__ import annotations

import functools
import json
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

import duckdb
import pytest

POINTS = 10  # at x = -98.00, -97.99, ... -97.91 and y = 29.4


def _collection(cid, href, **extra):
    return {"type": "Collection", "stac_version": "1.1.0", "id": cid, "title": cid, "description": cid,
            "license": "CC-BY-4.0", "extent": {"spatial": {"bbox": [[-98, 29.4, -97.91, 29.4]]},
                                               "temporal": {"interval": [[None, None]]}},
            "links": [{"rel": "root", "href": "../catalog.json"}],
            "assets": {"data": {"href": href, "type": "application/vnd.apache.parquet", "roles": ["data"]},
                       "pmtiles": {"href": f"./{cid}.pmtiles", "type": "application/vnd.pmtiles"}}, **extra}


@pytest.fixture(scope="module")
def site(tmp_path_factory):
    root = tmp_path_factory.mktemp("portolan")
    c = duckdb.connect()
    c.execute("INSTALL spatial; LOAD spatial")
    (root / "points").mkdir()
    (root / "mercator").mkdir()
    (root / "two").mkdir()
    (root / "tiles").mkdir()
    c.execute(f"""COPY (SELECT i AS id, 'point ' || i AS name, ST_Point(-98 + i * 0.01, 29.4) AS geometry,
                          {{'xmin': -98 + i * 0.01, 'ymin': 29.4, 'xmax': -98 + i * 0.01, 'ymax': 29.4}} AS bbox
                   FROM range({POINTS}) t(i)) TO '{root / "points" / "points.parquet"}' (FORMAT parquet)""")
    c.execute(f"""COPY (SELECT i AS id, ST_SetCRS(ST_Transform(ST_Point(-98 + i * 0.01, 29.4), 'OGC:CRS84', 'EPSG:3857',
                                                         always_xy := true), 'EPSG:3857') AS geometry
                   FROM range({POINTS}) t(i)) TO '{root / "mercator" / "data.parquet"}' (FORMAT parquet)""")
    docs = {
        "catalog.json": {"type": "Catalog", "id": "fake", "links": [
            {"rel": "child", "href": "./points/collection.json", "title": "Points"},
            {"rel": "child", "href": "./mercator/collection.json", "title": "Mercator"}]},
        "one/catalog.json": {"type": "Catalog", "id": "one", "links": [
            {"rel": "child", "href": "../points/collection.json"}]},
        "points/collection.json": _collection("points", "./points.parquet"),
        "mercator/collection.json": _collection("mercator", "data.parquet"),
        # two GeoParquets, neither called `data`, both with the data role
        "two/collection.json": {**_collection("two", "a.parquet"), "assets": {
            "a": {"href": "a.parquet", "type": "application/vnd.apache.parquet", "roles": ["data"]},
            "b": {"href": "b.parquet", "type": "application/vnd.apache.parquet", "roles": ["data"]}}},
        "tiles/collection.json": {**_collection("tiles", "x"), "assets": {
            "visual": {"href": "tiles.pmtiles", "type": "application/vnd.pmtiles"}}},
    }
    for path, doc in docs.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(json.dumps(doc))

    class Quiet(SimpleHTTPRequestHandler):
        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=str(root)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


@pytest.fixture
def db(con):
    if not con.execute("SELECT count(*) FROM duckdb_functions() WHERE function_name = 'opendata_portolan'").fetchone()[0]:
        pytest.skip("this extension build predates opendata_portolan")
    con.execute("INSTALL spatial; LOAD spatial")
    return con


def test_reads_a_collection(db, site):
    rows = db.execute(f"SELECT id, name, ST_X(geometry) FROM opendata_portolan('{site}/points/collection.json') "
                      "ORDER BY id").fetchall()
    assert len(rows) == POINTS and rows[0] == (0, "point 0", -98.0)


def test_a_catalog_with_one_collection_and_a_parquet_url(db, site):
    for url in (f"{site}/one/catalog.json", f"{site}/points/points.parquet"):
        assert db.execute(f"SELECT count(*) FROM opendata_portolan('{url}')").fetchone()[0] == POINTS


def test_bbox_where_and_max_features(db, site):
    url = f"{site}/points/collection.json"
    box = "-97.975,29,-97.945,30"  # points 3, 4 and 5
    assert db.execute(f"SELECT list(id ORDER BY id) FROM opendata_portolan('{url}', bbox := '{box}')").fetchone()[0] == [3, 4, 5]
    assert db.execute(f"SELECT list(id ORDER BY id) FROM opendata_portolan('{url}', bbox := '{box}', "
                      "\"where\" := 'id <> 4')").fetchone()[0] == [3, 5]
    assert db.execute(f"SELECT count(*) FROM opendata_portolan('{url}', max_features := 4)").fetchone()[0] == 4


def test_a_projected_file_is_read_by_a_lonlat_bbox_and_comes_back_in_lonlat(db, site):
    url = f"{site}/mercator/collection.json"
    rows = db.execute(f"SELECT id, round(ST_X(geometry), 6), round(ST_Y(geometry), 6) "
                      f"FROM opendata_portolan('{url}', bbox := '-97.975,29,-97.945,30') ORDER BY id").fetchall()
    assert rows == [(3, -97.97, 29.4), (4, -97.96, 29.4), (5, -97.95, 29.4)]


def test_what_it_cannot_read_says_why(db, site):
    cases = {
        f"{site}/catalog.json": "is a catalog with 2 children: pass one of them",
        f"{site}/two/collection.json": "has 2 GeoParquet assets: pass the URL of one of them",
        f"{site}/tiles/collection.json": "has no GeoParquet asset",
        f"{site}/missing/collection.json": "HTTP 404",
    }
    for url, message in cases.items():
        with pytest.raises(duckdb.Error, match=message):
            db.execute(f"FROM opendata_portolan('{url}')")
    with pytest.raises(duckdb.InvalidInputException, match="bbox must be"):
        db.execute(f"FROM opendata_portolan('{site}/points/collection.json', bbox := '1,2')")
    # the catalog's error lists its children
    with pytest.raises(duckdb.InvalidInputException) as e:
        db.execute(f"FROM opendata_portolan('{site}/catalog.json')")
    assert f"{site}/points/collection.json  (Points)" in str(e.value)
