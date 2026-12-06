"""Offline: opendata_arcgis against a fake ArcGIS layer, page by page.

The layer has 45 points and a page size (maxRecordCount) of 10. Its ids are dense (1..45) or sparse, and it can
page by offset, answer id statistics, both or neither: each combination takes a different way through the
function, and every one must return each feature exactly once.
"""

from __future__ import annotations

import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import duckdb
import pytest

LAYER = "/arcgis/rest/services/Fake/FeatureServer/0"
PAGE = 10
# two services: Fake's one layer with features (0) beside a raster and a group layer, and Two's two layers with features
SERVICES = {
    "/arcgis/rest/services/Fake/FeatureServer": {"layers": [
        {"id": 0, "name": "Fake", "type": "Feature Layer"},
        {"id": 3, "name": "Elevation", "type": "Raster Layer"},
        {"id": 4, "name": "Group", "type": "Group Layer", "subLayerIds": [0]}]},
    "/arcgis/rest/services/Two/MapServer": {"layers": [
        {"id": 0, "name": "Wells", "type": "Feature Layer"},
        {"id": 2, "name": "Thickness", "type": "Raster Layer"}],
        "tables": [{"id": 1, "name": "Readings", "type": "Table"}]},
}


class FakeLayer(BaseHTTPRequestHandler):
    ids: list[int] = list(range(1, 46))
    pagination = True
    statistics = True
    fail_from: int | None = None  # a page holding this id (or past this offset) answers an error document
    requests: list[dict] = []

    def do_GET(self):
        url = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        FakeLayer.requests.append(q)
        if url.path in SERVICES:
            return self._send(SERVICES[url.path])
        if url.path == LAYER:
            return self._send({
                "name": "Fake", "geometryType": "esriGeometryPoint", "objectIdField": "OBJECTID",
                "maxRecordCount": PAGE, "capabilities": "Query", "supportsStatistics": FakeLayer.statistics,
                "advancedQueryCapabilities": {"supportsPagination": FakeLayer.pagination,
                                              "supportsStatistics": FakeLayer.statistics},
                "fields": [{"name": "OBJECTID", "type": "esriFieldTypeOID"},
                           {"name": "NAME", "type": "esriFieldTypeString"},
                           {"name": "SEEN", "type": "esriFieldTypeDate"}],
            })
        if url.path != LAYER + "/query":
            return self._send({"error": {"code": 404, "message": "no such layer"}})
        where = q.get("where", "1=1")
        ids = [] if "1=0" in where else list(FakeLayer.ids)
        m = re.search(r"OBJECTID >= (\d+) AND OBJECTID <= (\d+)", where)
        if m:
            ids = [i for i in ids if int(m.group(1)) <= i <= int(m.group(2))]
        if "outStatistics" in q:
            if not FakeLayer.statistics:
                return self._send({"error": {"code": 400, "message": "statistics are not supported"}})
            # upper-case names, as some servers answer
            return self._send({"features": [{"attributes": {
                "OPENDATA_MIN": min(ids, default=None), "OPENDATA_MAX": max(ids, default=None), "OPENDATA_COUNT": len(ids)}}]})
        if q.get("returnIdsOnly") == "true":
            return self._send({"objectIdFieldName": "OBJECTID", "objectIds": ids})
        offset = int(q.get("resultOffset", 0))
        if "resultOffset" in q and not FakeLayer.pagination:
            return self._send({"error": {"code": 400, "message": "pagination is not supported"}})
        count = min(int(q.get("resultRecordCount", PAGE)), PAGE)
        page = ids[offset : offset + count]
        if FakeLayer.fail_from is not None and any(i >= FakeLayer.fail_from for i in page):
            return self._send({"error": {"code": 500, "message": "the page failed"}})
        body = {"type": "FeatureCollection", "features": [
            {"type": "Feature", "id": i, "geometry": {"type": "Point", "coordinates": [i / 10, 1.0]},
             "properties": {"OBJECTID": i, "NAME": f"feature {i}", "SEEN": 1700000000000 + i * 1000}} for i in page]}
        if len(ids) > offset + count:
            body["properties"] = {"exceededTransferLimit": True}
        return self._send(body)

    def _send(self, body):
        raw = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *args):
        pass


@pytest.fixture(scope="module")
def layer_url():
    server = ThreadingHTTPServer(("127.0.0.1", 0), FakeLayer)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}{LAYER}"
    server.shutdown()


@pytest.fixture
def db(con):
    if not con.execute("SELECT count(*) FROM duckdb_functions() WHERE function_name = 'opendata_arcgis'").fetchone()[0]:
        pytest.skip("this extension build predates opendata_arcgis")
    con.execute("INSTALL spatial; LOAD spatial")
    FakeLayer.ids, FakeLayer.pagination, FakeLayer.statistics, FakeLayer.fail_from = list(range(1, 46)), True, True, None
    FakeLayer.requests.clear()
    return con


def pages() -> list[dict]:
    """The page requests made (not the layer, statistics or id requests)."""
    return [q for q in FakeLayer.requests if q.get("f") == "geojson"]


@pytest.mark.parametrize(
    "ids, pagination, statistics, how",
    [
        (list(range(1, 46)), True, True, "id ranges"),
        (list(range(1, 46)), False, True, "id ranges, no offsets needed"),
        ([i * 7 for i in range(1, 46)], True, True, "the list of ids: too sparse to cut by value"),
        ([i * 7 for i in range(1, 46)], True, False, "offsets: no statistics"),
        ([i * 7 for i in range(1, 46)], False, False, "the list of ids: neither"),
    ],
)
def test_reads_every_feature_once(db, layer_url, ids, pagination, statistics, how):
    FakeLayer.ids, FakeLayer.pagination, FakeLayer.statistics = ids, pagination, statistics
    rows = db.execute(f"SELECT OBJECTID FROM opendata_arcgis('{layer_url}') ORDER BY OBJECTID").fetchall()
    assert [r[0] for r in rows] == ids, how


def test_limit_reads_one_page(db, layer_url):
    assert db.execute(f"SELECT count(*) FROM (FROM opendata_arcgis('{layer_url}') LIMIT 3)").fetchone()[0] == 3
    assert len(pages()) == 1


def test_max_features_asks_only_for_those(db, layer_url):
    rows = db.execute(f"SELECT OBJECTID FROM opendata_arcgis('{layer_url}', max_features := 15) ORDER BY 1").fetchall()
    assert [r[0] for r in rows] == list(range(1, 16))  # the first ones by id
    assert [p["resultRecordCount"] for p in pages()] == ["10", "5"]
    assert "outStatistics" not in str(FakeLayer.requests) and "returnIdsOnly" not in str(FakeLayer.requests)


def test_max_features_without_offsets(db, layer_url):
    FakeLayer.pagination, FakeLayer.statistics = False, False
    rows = db.execute(f"SELECT OBJECTID FROM opendata_arcgis('{layer_url}', max_features := 15) ORDER BY 1").fetchall()
    assert [r[0] for r in rows] == list(range(1, 16))
    assert len(pages()) == 2  # the pages of the first 15 ids only


def test_gaps_in_the_ids_cost_no_extra_pages(db, layer_url):
    # what a bbox or a where does: 45 matching ids spread over 1..1000
    FakeLayer.ids = [1, 2, 3] + [i * 23 for i in range(1, 43)]
    rows = db.execute(f"SELECT OBJECTID FROM opendata_arcgis('{layer_url}') ORDER BY 1").fetchall()
    assert [r[0] for r in rows] == FakeLayer.ids
    assert len(pages()) == 5  # full pages of 10, as few as 45 features take


def test_a_failing_page_is_an_error(db, layer_url):
    FakeLayer.fail_from = 30
    with pytest.raises(duckdb.Error, match="the page failed"):
        db.execute(f"SELECT count(*) FROM opendata_arcgis('{layer_url}')").fetchall()


def test_no_match_keeps_the_columns(db, layer_url):
    for extra in ("\"where\" := '1=0'", "max_features := 0"):
        result = db.execute(f"SELECT * FROM opendata_arcgis('{layer_url}', {extra})")
        assert result.fetchall() == []
        assert [d[0] for d in result.description] == ["OBJECTID", "NAME", "SEEN", "geometry"]


def test_types(db, layer_url):
    row = db.execute(f"SELECT OBJECTID, NAME, SEEN, ST_X(geometry) FROM opendata_arcgis('{layer_url}') WHERE OBJECTID = 5").fetchone()
    assert row[0] == 5 and row[1] == "feature 5" and str(row[2]) == "2023-11-14 22:13:25" and row[3] == 0.5


def test_a_service_with_one_layer_of_features_reads_it(db, layer_url):
    service = layer_url.removesuffix("/0")  # its raster and group layer hold no features
    assert db.execute(f"SELECT count(*) FROM opendata_arcgis('{service}')").fetchone()[0] == 45


def test_a_service_with_several_layers_lists_those_with_features(db, layer_url):
    service = layer_url.replace("Fake/FeatureServer/0", "Two/MapServer")
    with pytest.raises(duckdb.InvalidInputException, match="has 2 layers") as e:
        db.execute(f"FROM opendata_arcgis('{service}')")
    assert f"{service}/0  (Wells)" in str(e.value) and f"{service}/1  (Readings)" in str(e.value)
    assert "Thickness" not in str(e.value)
