"""catalog.parquet (`opendata catalog`) and opendata_search() over it, from a small services snapshot."""

from __future__ import annotations

import datetime
import json
from pathlib import Path

import duckdb
import pytest
import yaml

from opendata import catalog, portolan
from opendata.cli import recipe_paths
from tests.conftest import EXTENSION

RALEIGH = "https://services.arcgis.com/v400IkDOw1ad7Yad/arcgis/rest/services"
SERVICES = [
    # url, title, tags, extent, description
    (f"{RALEIGH}/Parcels/FeatureServer", "Parcels", ["property"], [-78.9, 35.6, -78.4, 36.0], "Tax parcels"),
    (f"{RALEIGH}/Fire_Hydrants/FeatureServer", "Fire Hydrants", ["water"], [-78.8, 35.7, -78.5, 35.9], None),
    ("https://maps.wake.gov/arcgis/rest/services/Property/Parcels/MapServer", "Wake Parcels", ["parcels"],
     [-79.0, 35.5, -78.2, 36.1], "Parcels of Wake County"),
    ("https://gis.example.gov/arcgis/rest/services/World/Parcels/MapServer", "Parcels of the world", [],
     [-180.0, -90.0, 180.0, 90.0], None),
    ("https://gis.example.gov/arcgis/rest/services/Test/Copy/MapServer", "Parcels copy", [], None, None),
    ("https://junk.example.com/arcgis/rest/services/Parcels/MapServer", "Parcels", [], [-79, 35, -78, 36], None),
]


# a Portolan catalog: a collection with a GeoParquet, one reached twice (from the root and from a sub-catalog), one
# with rasters only; a second catalog the list leaves out, and a third that can't be read
STATE = "https://data.example.org/state"
PORTOLAN_DOCS = {
    f"{STATE}/catalog.json": {"type": "Catalog", "id": "state", "title": "Example State Open Data", "links": [
        {"rel": "child", "href": "./schools/collection.json"}, {"rel": "child", "href": "./sub/catalog.json"},
        {"rel": "child", "href": "./rasters/collection.json"}]},
    f"{STATE}/sub/catalog.json": {"type": "Catalog", "id": "sub", "links": [
        {"rel": "child", "href": "../schools/collection.json"}, {"rel": "child", "href": "./wells/collection.json"},
        {"rel": "child", "href": "./visits/collection.json"}]},
    f"{STATE}/schools/collection.json": {
        "type": "Collection", "id": "schools", "title": "Public schools", "description": "Every public school",
        "keywords": ["Education", "GeoParquet", "PMTiles"], "license": "CC-BY-4.0",
        "providers": [{"name": "Example host", "roles": ["host"]},
                      {"name": "State Department of Education", "roles": ["producer"]}],
        "extent": {"spatial": {"bbox": [[-79.0, 35.5, -78.2, 36.1]]}},
        "links": [], "assets": {
            "data": {"href": "./schools.parquet", "type": "application/vnd.apache.parquet", "roles": ["data"],
                     "proj:code": "EPSG:2264", "file:size": 12345},
            "pmtiles": {"href": "./schools.pmtiles", "type": "application/vnd.pmtiles"},
            "thumbnail": {"href": "thumb.png", "type": "image/png", "roles": ["thumbnail"]}}},
    f"{STATE}/sub/wells/collection.json": {
        "type": "Collection", "id": "wells", "title": "Water wells", "license": "other",
        "extent": {"spatial": {"bbox": [[-80.0, 35.0, -77.0, 36.5]]}},
        "links": [{"rel": "license", "href": "https://data.example.org/terms"}],
        "assets": {"wells": {"href": "wells.parquet", "type": "application/vnd.apache.parquet"}}},
    # a table: its columns listed, none a geometry, and the whole world for an extent
    f"{STATE}/sub/visits/collection.json": {
        "type": "Collection", "id": "visits", "title": "Park visitors", "license": "CC0-1.0",
        "extent": {"spatial": {"bbox": [[-180, -90, 180, 90]]}}, "links": [],
        "table:columns": [{"name": "year", "type": "int32"}, {"name": "visitors", "type": "int64"}],
        "assets": {"data": {"href": "visits.parquet", "type": "application/vnd.apache.parquet"}}},
    f"{STATE}/rasters/collection.json": {
        "type": "Collection", "id": "rasters", "title": "Elevation", "extent": {},
        "links": [{"rel": "child", "href": "./2018/catalog.json"}],  # its partitions: not followed
        "assets": {"dem": {"href": "dem.tif", "type": "image/tiff; application=geotiff"}}},
    f"{STATE}/rasters/2018/catalog.json": {"type": "Catalog", "id": "2018", "links": [
        {"rel": "child", "href": "./tile/collection.json"}]},
    f"{STATE}/rasters/2018/tile/collection.json": {
        "type": "Collection", "id": "tile", "extent": {}, "links": [],
        "assets": {"data": {"href": "tile.parquet", "type": "application/vnd.apache.parquet"}}},
    "https://left.example.org/catalog.json": {"type": "Catalog", "id": "left", "links": [
        {"rel": "child", "href": "./x/collection.json"}]},
}


def fake_get(url, timeout):
    if url not in PORTOLAN_DOCS:
        raise portolan.urllib.error.URLError("no such document")
    return PORTOLAN_DOCS[url]


def test_publisher_key():
    assert catalog.publisher_key(f"{RALEIGH}/Parcels/FeatureServer") == "services.arcgis.com/v400IkDOw1ad7Yad"
    assert catalog.publisher_key("HTTPS://Maps.Wake.gov:6443/arcgis/rest/services/X/MapServer") == "maps.wake.gov"


@pytest.fixture(scope="module")
def built(tmp_path_factory) -> Path:
    tmp = tmp_path_factory.mktemp("catalog")
    harvest, services, publishers = tmp / "harvest.parquet", tmp / "services.parquet", tmp / "publishers.yaml"
    con = duckdb.connect()
    con.execute("CREATE TABLE h (id VARCHAR, title VARCHAR, owner VARCHAR, type VARCHAR, service_url VARCHAR, "
                "tags VARCHAR[], extent DOUBLE[], license VARCHAR, credits VARCHAR, snippet VARCHAR, "
                "modified TIMESTAMP, open_data BOOLEAN, tiles BOOLEAN)")
    for i, (url, title, tags, extent, description) in enumerate(SERVICES):
        con.execute("INSERT INTO h VALUES (?, ?, 'someone', 'Feature Service', ?, ?, ?, '', 'Credit', ?, ?, true, false)",
                    [f"item{i}", title, url, tags, extent, description, datetime.datetime(2026, 1, 1 + i)])
    # an older item for the same service (the newer one wins), and one that is not open data
    con.execute("INSERT INTO h VALUES ('old', 'Old title', 'x', 'Feature Service', ?, [], NULL, '', '', '', "
                "'2020-01-01', true, false)", [SERVICES[0][0]])
    con.execute("INSERT INTO h VALUES ('closed', 'Closed', 'x', 'Map Service', 'https://closed.example.com/arcgis/"
                "rest/services/A/MapServer', [], NULL, '', '', '', '2026-01-01', false, false)")
    con.execute(f"COPY h TO '{harvest}'")
    assert catalog.snapshot(harvest, services) == len(SERVICES)

    publishers.write_text(yaml.safe_dump({"publishers": {
        "junk.example.com": {"exclude": True},
        "gis.example.gov": {"name": "Example GIS", "license": "CC0",
                            "skip": ["https://gis.example.gov/arcgis/rest/services/Test/Copy/MapServer"]},
    }}))
    # a new publisher is added with a name; an entry already there is kept as it is (no network: no org names)
    catalog._org_names = lambda keys, log=print: {"services.arcgis.com/v400IkDOw1ad7Yad": "City of Raleigh"}
    assert catalog.update_publishers(publishers, services) == ["maps.wake.gov", "services.arcgis.com/v400IkDOw1ad7Yad"]
    listed = catalog.load_publishers(publishers)
    assert listed["junk.example.com"] == {"exclude": True}
    assert listed["services.arcgis.com/v400IkDOw1ad7Yad"] == {"name": "City of Raleigh"}
    assert listed["maps.wake.gov"] == {"name": "Credit"}
    assert catalog.update_publishers(publishers, services) == []  # nothing new the second time

    catalogs, collections = tmp / "portolan_catalogs.yaml", tmp / "portolan.parquet"
    catalogs.write_text(yaml.safe_dump({"catalogs": {
        "state": {"url": f"{STATE}/catalog.json", "name": "Example State"},
        "left": {"url": "https://left.example.org/catalog.json", "exclude": True},
        "down": {"url": "https://down.example.org/catalog.json"},
    }}))
    logged: list[str] = []
    assert portolan.snapshot(collections, catalogs, registry=None, get=fake_get, log=logged.append) == 3
    assert any("down: https://down.example.org/catalog.json can't be read" in line for line in logged)

    out = tmp / "catalog.parquet"
    counts = catalog.build_catalog(recipe_paths(), out, services, publishers, collections, catalogs)
    assert counts["arcgis"] == 4 and counts["publishers"] == 3 and counts["function"] > 20
    assert counts["portolan"] == 3 and counts["portolan_publishers"] == 1
    return out


def test_the_portolan_snapshot(built):
    cur = duckdb.connect().execute("SELECT * FROM read_parquet(?)", [str(built.parent / "portolan.parquet")])
    names = [d[0] for d in cur.description]
    rows = {r["collection_url"]: r for r in (dict(zip(names, v)) for v in cur.fetchall())}
    schools = rows[f"{STATE}/schools/collection.json"]
    assert schools["data_url"] == f"{STATE}/schools/schools.parquet"  # resolved against the collection
    assert schools["pmtiles_url"] == f"{STATE}/schools/schools.pmtiles"
    assert list(schools["keywords"]) == ["Education"]  # format names are not what the data is
    assert (schools["producer"], schools["publisher"], schools["crs"], schools["size"]) == (
        "State Department of Education", "Example State", "EPSG:2264", 12345)
    assert list(schools["extent"]) == [-79.0, 35.5, -78.2, 36.1]
    wells = rows[f"{STATE}/sub/wells/collection.json"]
    assert wells["data_url"] == f"{STATE}/sub/wells/wells.parquet"  # the one GeoParquet, not called `data`
    assert wells["license_url"] == "https://data.example.org/terms"
    assert f"{STATE}/rasters/2018/tile/collection.json" not in rows  # a collection's children are not walked


def test_the_portolan_rows(built):
    rows = {r[0]: r[1:] for r in duckdb.connect().execute(
        "SELECT url, title, publisher, license, attribution, usage, example, docs, service_type "
        "FROM read_parquet(?) WHERE kind = 'portolan'", [str(built)]).fetchall()}
    url = f"{STATE}/schools/collection.json"
    assert rows[url] == (
        "Public schools", "Example State", "CC-BY-4.0", "State Department of Education",
        f"opendata_portolan('{url}')", f"FROM opendata_portolan('{url}', max_features := 100);",
        "https://browser.portolan-sdi.org/#/external/data.example.org/state/schools/collection.json", "GeoParquet")
    # a table: no area, so a search by bbox doesn't find it everywhere
    assert rows[f"{STATE}/sub/visits/collection.json"][-1] == "Table"
    assert duckdb.connect().execute("SELECT xmin FROM read_parquet(?) WHERE url = ?",
                                    [str(built), f"{STATE}/sub/visits/collection.json"]).fetchone()[0] is None
    # a license of `other` gives the license link instead
    assert rows[f"{STATE}/sub/wells/collection.json"][2] == "https://data.example.org/terms"


def test_a_table_is_told_from_geometry():
    world = {"extent": {"spatial": {"bbox": [[-180, -90, 180, 90]]}}}
    columns = {"table:columns": [{"name": "year", "type": "int32"}]}
    assert portolan.has_geometry({**world, **columns}) is False
    assert portolan.has_geometry(world)  # columns not listed: no way to tell
    # its columns listed without the geometry (210maps does), but a real extent: it has one
    assert portolan.has_geometry({**columns, "extent": {"spatial": {"bbox": [[-98.8, 29.1, -98.0, 29.7]]}}})
    assert portolan.has_geometry({**world, "table:columns": [{"name": "geom", "type": "binary"}]})


def test_the_globe_has_the_collections_with_a_place(built, tmp_path):
    out = tmp_path / "collections.json"
    placed = catalog.globe_collections(built.parent / "portolan.parquet", {}, out)
    doc = json.loads(out.read_text())
    # schools and wells, each in its cell; the table has no place
    assert placed == 2 and doc["collections"] == 2 and sum(doc["points"][2::3]) == 2


def test_the_catalog_rows(built):
    con = duckdb.connect()
    rows = {r[0]: r[1:] for r in con.execute(
        "SELECT url, title, publisher, license, usage, docs FROM read_parquet(?) WHERE kind = 'arcgis'",
        [str(built)]).fetchall()}
    assert "https://junk.example.com/arcgis/rest/services/Parcels/MapServer" not in rows  # excluded publisher
    assert "https://gis.example.gov/arcgis/rest/services/Test/Copy/MapServer" not in rows  # skipped service
    title, publisher, license_, usage, docs = rows[f"{RALEIGH}/Parcels/FeatureServer"]
    assert (title, publisher, docs) == ("Parcels", "City of Raleigh", catalog.ITEM_URL + "item0")
    assert usage == f"opendata_arcgis('{RALEIGH}/Parcels/FeatureServer')"
    assert rows["https://gis.example.gov/arcgis/rest/services/World/Parcels/MapServer"][2] == "CC0"  # the default
    fn = con.execute("SELECT usage, docs FROM read_parquet(?) WHERE name = 'bts_bridges'", [str(built)]).fetchone()
    assert fn[0].startswith("bts_bridges(") and fn[1].endswith("/sources/bts_bridges#bts-bridges")


@pytest.fixture(scope="module")
def con(built):
    if not EXTENSION.exists():
        pytest.skip(f"C++ extension not built (GEN=ninja make release) and OPENDATA_EXTENSION not set: {EXTENSION}")
    c = duckdb.connect(config={"allow_unsigned_extensions": True})
    c.execute(f"LOAD '{EXTENSION}'")
    if not c.execute("SELECT count(*) FROM duckdb_functions() WHERE function_name = '_opendata_search_catalog'").fetchone()[0]:
        pytest.skip("this extension build predates the catalog search")
    c.execute("SET opendata_catalog_url = ?", [str(built)])
    return c


def search(con, query, bbox=None, k=10, kind="arcgis"):
    return [r[0] for r in con.execute("SELECT coalesce(macro, url) FROM opendata_search(?, bbox := ?, kind := ?, k := ?)",
                                      [query, bbox, kind, k]).fetchall()]


def test_search_finds_by_title_tags_and_description(con):
    assert search(con, "hydrant") == [f"{RALEIGH}/Fire_Hydrants/FeatureServer"]
    assert set(search(con, "parcels")) == {f"{RALEIGH}/Parcels/FeatureServer", SERVICES[2][0], SERVICES[3][0]}
    assert search(con, "the of") == []  # stop words only


def test_a_bbox_keeps_what_overlaps_and_ranks_local_first(con):
    raleigh = "-78.66,35.77,-78.62,35.80"
    found = search(con, "parcels", raleigh)
    assert found[-1] == SERVICES[3][0]  # the world's layer overlaps too, but comes last
    assert search(con, "parcels", "10,10,11,11") == [SERVICES[3][0]]
    # no words: every service there, the smallest extent first
    assert search(con, "", raleigh) == [f"{RALEIGH}/Fire_Hydrants/FeatureServer", f"{RALEIGH}/Parcels/FeatureServer",
                                        SERVICES[2][0], SERVICES[3][0]]


def test_functions_and_services_in_one_ranking(con):
    rows = con.execute("SELECT kind, macro, url FROM opendata_search('bridges', k := 3)").fetchall()
    assert rows[0][:2] == ("function", "bts_bridges")
    # a function that matches the words as well comes first; then the services
    rows = con.execute("SELECT kind FROM opendata_search('parcels', k := 20)").fetchall()
    assert "arcgis" in {r[0] for r in rows}
    assert search(con, "bridges", kind="function", k=1) == ["bts_bridges"]
    assert search(con, "hydrant", kind=None) == [f"{RALEIGH}/Fire_Hydrants/FeatureServer"]


def test_portolan_collections_are_searched_with_the_services(con):
    schools = f"{STATE}/schools/collection.json"
    assert search(con, "schools", kind="portolan") == [schools]
    assert search(con, "schools", kind="arcgis") == []
    assert schools in search(con, "schools", kind=None)
    # a bbox keeps what overlaps: both collections are around Raleigh; services and collections rank together
    found = search(con, "", "-78.66,35.77,-78.62,35.80", k=20, kind=None)
    assert {schools, f"{STATE}/sub/wells/collection.json", f"{RALEIGH}/Parcels/FeatureServer"} <= set(found)
    row = con.execute("SELECT kind, usage, bbox FROM opendata_search('schools', kind := 'portolan', k := 1)").fetchone()
    assert row == ("portolan", f"opendata_portolan('{schools}')", [-79.0, 35.5, -78.2, 36.1])


def test_a_service_says_how_to_read_it(con):
    row = con.execute("SELECT kind, macro, title, publisher, usage, example, bbox, needs_key "
                      "FROM opendata_search('hydrants', kind := 'arcgis', k := 1)").fetchone()
    assert row[:4] == ("arcgis", None, "Fire Hydrants", "City of Raleigh")
    assert row[4] == f"opendata_arcgis('{RALEIGH}/Fire_Hydrants/FeatureServer')"
    assert row[5] == f"FROM opendata_arcgis('{RALEIGH}/Fire_Hydrants/FeatureServer', max_features := 100);"
    assert row[6] == [-78.8, 35.7, -78.5, 35.9] and row[7] is False


def test_without_the_catalog(con, built):
    con.execute("SET opendata_catalog_url = '__no_such_catalog__.parquet'")
    try:
        assert {r[0] for r in con.execute("SELECT kind FROM opendata_search('parcels bridges')").fetchall()} == {"function"}
        with pytest.raises(duckdb.Error, match="can't be read"):
            con.execute("FROM opendata_search('parcels', kind := 'arcgis')").fetchall()
        with pytest.raises(duckdb.Error, match="kind must be"):
            con.execute("FROM opendata_search('parcels', kind := 'layers')").fetchall()
    finally:
        con.execute("SET opendata_catalog_url = ?", [str(built)])


def test_the_catalog_setting_has_a_default():
    if not EXTENSION.exists():
        pytest.skip("C++ extension not built")
    c = duckdb.connect(config={"allow_unsigned_extensions": True})
    c.execute(f"LOAD '{EXTENSION}'")
    assert c.execute("SELECT current_setting('opendata_catalog_url')").fetchone()[0].endswith("/catalog.parquet")


# ---------------------------------------------------------------- the weekly check


@pytest.mark.parametrize("http, body, expected", [
    (200, {"currentVersion": 11.1, "capabilities": "Query", "layers": [{"id": 0}]}, "ok"),
    (200, {"capabilities": "Map,Query,Data", "layers": [{"id": 0}]}, "ok"),
    (200, {"capabilities": "Map", "layers": [{"id": 0}]}, "no_query"),        # a picture of a map
    (200, {"capabilities": "Query", "layers": [], "tables": []}, "no_layers"),
    (200, {"error": {"code": 499, "message": "Token Required"}}, "auth"),
    (200, {"error": {"code": 400, "message": "Invalid URL"}}, "gone"),        # ArcGIS Online: a deleted service
    (200, {"error": {"code": 500, "message": "Service is starting"}}, "error"),
    (404, None, "gone"),
    (403, None, "forbidden"),                                                  # a login or a firewall: asked again
    (200, {"error": {"code": 500, "message": "Service A/B/MapServer not found"}}, "gone"),
    (502, None, "error"),
    (200, None, "error"),                                                      # a login page, not JSON
])
def test_classify(http, body, expected):
    assert catalog.classify(http, body)[0] == expected


def test_check_keeps_the_result_and_drops_what_fails(tmp_path):
    services = tmp_path / "services.parquet"
    urls = {"https://a.example.gov/arcgis/rest/services/Ok/MapServer": "ok",
            "https://a.example.gov/arcgis/rest/services/Login/MapServer": "auth",
            "https://b.example.gov/arcgis/rest/services/Flaky/MapServer": "error"}
    urls |= {f"https://dead.example.gov/arcgis/rest/services/S{i}/MapServer": "unreachable" for i in range(6)}
    duckdb.connect().execute(f"COPY (SELECT unnest(?) AS service_url) TO '{services}'", [list(urls)])
    asked: list[str] = []

    def describe(url, timeout):
        asked.append(url)
        return urls[url], ""

    counts = catalog.check_services(services, describe=describe, log=lambda *_: None)
    assert counts == {"ok": 1, "auth": 1, "error": 1, "unreachable": 6}
    # a dead server is given up after DOWN_AFTER requests; an error is asked twice
    dead = sum("dead.example" in u for u in asked)
    assert catalog.DOWN_AFTER <= dead < catalog.DOWN_AFTER + 2  # + a request already in flight
    assert sum("Flaky" in u for u in asked) == 2

    def rows():
        return {u: dict(zip(("status", "failures", "last_ok"), rest)) for u, *rest in duckdb.connect().execute(
            "SELECT service_url, status, failures, last_ok FROM read_parquet(?)", [str(services)]).fetchall()}

    first = rows()
    readable = {u for u, r in first.items() if catalog.readable(r)}
    # the login one goes at once; a server that failed once stays, it may be back next week
    assert readable == set(urls) - {"https://a.example.gov/arcgis/rest/services/Login/MapServer"}
    assert first["https://a.example.gov/arcgis/rest/services/Ok/MapServer"]["last_ok"] is not None

    catalog.check_services(services, describe=describe, log=lambda *_: None)
    second = rows()
    assert second["https://b.example.gov/arcgis/rest/services/Flaky/MapServer"]["failures"] == 2
    assert {u for u, r in second.items() if catalog.readable(r)} == {"https://a.example.gov/arcgis/rest/services/Ok/MapServer"}


def test_check_never_gives_up_on_arcgis_online_and_leaves_a_busy_servers_services(tmp_path):
    services = tmp_path / "services.parquet"
    cloud = [f"https://services.arcgis.com/Org{i}/arcgis/rest/services/S/FeatureServer" for i in range(8)]
    busy = [f"https://busy.example.gov/arcgis/rest/services/S{i}/MapServer" for i in range(8)]
    down = [f"https://down.example.gov/arcgis/rest/services/S{i}/MapServer" for i in range(8)]
    duckdb.connect().execute(f"COPY (SELECT unnest(?) AS service_url) TO '{services}'", [cloud + busy + down])
    asked: list[str] = []

    def describe(url, timeout):
        asked.append(url)
        # ArcGIS Online: four organizations' services time out, the others answer; the busy server answers its first
        # request, then stops; the down one never answers
        if url in cloud:
            return ("unreachable", "timed out") if cloud.index(url) < 4 else ("ok", "")
        if url == busy[0]:
            return "ok", ""
        return "unreachable", "timed out"

    counts = catalog.check_services(services, workers=1, describe=describe, log=lambda *_: None)
    assert set(cloud) <= set(asked)  # every ArcGIS Online service is asked, however many timed out before it
    rows = {u: (status, failures, checked) for u, status, failures, checked in duckdb.connect().execute(
        "SELECT service_url, status, failures, checked FROM read_parquet(?)", [str(services)]).fetchall()}
    # the down server's services that weren't asked fail with it
    assert all(rows[u][:2] == ("unreachable", 1) for u in down)
    # the busy one answered: those it didn't ask are left as they were, unchecked, to be asked first next time
    left = [u for u in busy if u not in asked]
    assert left and all(rows[u] == (None, None, None) for u in left)
    assert counts["not asked"] == len(left)
