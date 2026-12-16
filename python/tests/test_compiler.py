"""Offline: the compiled SQL does what the manifest says, against a local fake API."""

from __future__ import annotations

from pathlib import Path

import duckdb
import pytest
import yaml

from opendata.compiler import (
    CompileError,
    build_bundle,
    compile_recipe,
    load_recipe,
)
from tests.conftest import FakeAPI

MANIFEST = """
version: 7.49.0
type: DeclarativeSource
metadata: {{ opendata: {{ id: fake }} }}
spec:
  type: Spec
  connection_specification:
    type: object
    required: [colour_required]
    properties:
      colour_required: {{ type: string }}
      colour: {{ type: string }}
      page_size: {{ type: integer, default: 10 }}
check: {{ type: CheckStream, stream_names: [items] }}
streams:
  - type: DeclarativeStream
    name: items
    retriever:
      type: SimpleRetriever
      requester:
        type: HttpRequester
        url_base: {base}
        path: {path}
        request_parameters:
          colour: "{{{{ config['colour'] }}}}"
          tag: "{{{{ config['colour_required'] }}}}"
        error_handler:
          type: DefaultErrorHandler
          max_retries: 2
          response_filters:
            - {{ type: HttpResponseFilter, action: FAIL, predicate: "{{{{ 'error' in response }}}}", error_message: API error }}
      paginator:
        type: DefaultPaginator
        pagination_strategy: {{ type: OffsetIncrement, page_size: "{{{{ config['page_size'] }}}}" }}
        page_size_option: {{ type: RequestOption, inject_into: request_parameter, field_name: limit }}
        page_token_option: {{ type: RequestOption, inject_into: request_parameter, field_name: offset }}
      record_selector:
        type: RecordSelector
        extractor: {{ type: DpathExtractor, field_path: [data] }}
    transformations:
      - {{ type: DpathFlattenFields, field_path: [props] }}
    schema_loader:
      type: InlineSchemaLoader
      schema:
        properties:
          id: {{ type: integer }}
          name: {{ type: string }}
          colour: {{ type: string }}
"""


def _load(con, tmp_path: Path, base: str, path: str = "/items", **edits) -> None:
    text = MANIFEST.format(base=base, path=path)
    f = tmp_path / "fake.yaml"
    f.write_text(text)
    compiled = compile_recipe(load_recipe(f))
    for c in compiled:
        con.execute(c.sql)


@pytest.fixture(autouse=True)
def _reset():
    FakeAPI.requests.clear()
    FakeAPI.headers.clear()
    FakeAPI.header_lines.clear()
    FakeAPI.fail_first = 0
    FakeAPI.throttle_first = 0


def test_pages_until_a_short_page(con, tmp_path, fake_api):
    _load(con, tmp_path, fake_api)
    rows = con.execute("SELECT id, name, colour FROM fake_items('x') ORDER BY id").fetchall()
    assert [r[0] for r in rows] == list(range(25))
    assert rows[1] == (1, "item 1", "red")  # props.colour flattened to the top
    # 10 + 10 + 5: the short third page stops paging. The first page is fetched alone, then 2 and 4 at once, so at
    # most 3 pages past the end are asked for
    offsets = [r.get("offset") for r in FakeAPI.requests]
    assert offsets[0] is None and {"10", "20"} <= set(offsets) and len(offsets) == len(set(offsets)) <= 6
    assert {r["limit"] for r in FakeAPI.requests} == {"10"}


def test_rows_come_in_page_order(con, tmp_path, fake_api):
    _load(con, tmp_path, fake_api)
    assert [r[0] for r in con.execute("SELECT id FROM fake_items('x', page_size := 2)").fetchall()] == list(range(25))


@pytest.mark.parametrize("page_size", [5, 25])
def test_a_full_last_page(con, tmp_path, fake_api, page_size):
    _load(con, tmp_path, fake_api)
    assert con.execute(f"SELECT count(*), count(DISTINCT id) FROM fake_items('x', page_size := {page_size})").fetchone() == (25, 25)


def test_a_limit_met_by_the_first_page_is_one_request(con, tmp_path, fake_api):
    _load(con, tmp_path, fake_api)
    assert len(con.execute("SELECT id, name FROM fake_items('x') LIMIT 5").fetchall()) == 5
    assert len(FakeAPI.requests) == 1


def test_a_page_larger_than_asked_for_skips_nothing(con, tmp_path, fake_api):
    _load(con, tmp_path, fake_api, path="/greedy")
    assert con.execute("SELECT id FROM fake_items('x', page_size := 4)").fetchall() == [(i,) for i in range(25)]


def test_page_numbers(con, tmp_path, fake_api):
    m = yaml.safe_load(MANIFEST.format(base=fake_api, path="/pages"))
    paginator = m["streams"][0]["retriever"]["paginator"]
    paginator["pagination_strategy"] = {"type": "PageIncrement", "page_size": "{{ config['page_size'] }}",
                                        "start_from_page": 1, "inject_on_first_request": True}
    paginator["page_token_option"]["field_name"] = "page"
    _load_manifest(con, tmp_path, m)
    assert con.execute("SELECT id FROM fake_items('x')").fetchall() == [(i,) for i in range(25)]
    assert FakeAPI.requests[0]["page"] == "1"


def test_an_error_past_the_last_page_is_ignored(con, tmp_path, fake_api):
    _load(con, tmp_path, fake_api, path="/cliff")
    assert con.execute("SELECT count(*) FROM fake_items('x', page_size := 3)").fetchone()[0] == 25
    assert any(int(r.get("offset", 0)) > 25 for r in FakeAPI.requests)  # it was asked for


def test_an_error_in_a_later_page_is_raised(con, tmp_path, fake_api):
    _load(con, tmp_path, fake_api, path="/gap")
    with pytest.raises(duckdb.Error, match="HTTP 404.*offset=10.*no such page"):
        con.execute("FROM fake_items('x')").fetchall()


def test_an_answer_that_is_not_json_is_an_error(con, tmp_path, fake_api):
    _load(con, tmp_path, fake_api, path="/text")
    with pytest.raises(duckdb.Error, match="did not answer JSON.*maintenance"):
        con.execute("FROM fake_items('x')").fetchall()


def test_arguments_from_a_query(con, tmp_path, fake_api):
    _load(con, tmp_path, fake_api)
    count = "SELECT count(*) FROM fake_items('x', colour := {})"
    assert con.execute(count.format("(SELECT 'red')")).fetchone()[0] == 12
    assert con.execute(count.format("?"), ["blue"]).fetchone()[0] == 13
    rows = con.execute("SELECT c, count(*) FROM (VALUES ('red'), ('blue')) t(c), LATERAL fake_items('x', colour := c, "
                       "page_size := 4) GROUP BY c ORDER BY c").fetchall()
    assert rows == [("blue", 13), ("red", 12)]


def test_a_null_required_argument_is_an_error(con, tmp_path, fake_api):
    m = yaml.safe_load(MANIFEST.format(base=fake_api, path="/{{ config['colour_required'] }}"))
    _load_manifest(con, tmp_path, m)
    with pytest.raises(duckdb.Error, match="required argument is NULL"):
        con.execute("FROM fake_items(NULL)").fetchall()
    assert not FakeAPI.requests


def test_null_optional_config_drops_the_parameter(con, tmp_path, fake_api):
    _load(con, tmp_path, fake_api)
    con.execute("FROM fake_items('x')").fetchall()
    assert "colour" not in FakeAPI.requests[0] and FakeAPI.requests[0]["tag"] == "x"
    FakeAPI.requests.clear()
    rows = con.execute("SELECT DISTINCT colour FROM fake_items('x', colour := 'red', page_size := 100)").fetchall()
    assert rows == [("red",)] and FakeAPI.requests[0]["colour"] == "red"


def test_retries_transient_errors(con, tmp_path, fake_api):
    _load(con, tmp_path, fake_api)
    FakeAPI.fail_first = 2  # http_retries 2 -> 3 attempts, done by DuckDB's HTTP layer
    assert con.execute("SELECT count(*) FROM fake_items('x', page_size := 100)").fetchone()[0] == 25


def test_fails_when_retries_run_out(con, tmp_path, fake_api):
    _load(con, tmp_path, fake_api)
    con.execute("SET http_retries = 0")
    FakeAPI.fail_first = 1
    with pytest.raises(duckdb.Error, match="HTTP 503"):
        con.execute("FROM fake_items('x', page_size := 100)").fetchall()


def test_throttling_error_document(con, tmp_path, fake_api):
    # ArcGIS Online answers HTTP 200 with {"error": {"code": 429}} when its quota runs out: retried like a 429
    _load(con, tmp_path, fake_api)
    FakeAPI.throttle_first = 2
    assert con.execute("SELECT count(*) FROM fake_items('x', page_size := 100)").fetchone()[0] == 25
    assert len(FakeAPI.requests) == 3


def test_error_body_fails_loudly(con, tmp_path, fake_api):
    _load(con, tmp_path, fake_api, path="/broken")
    with pytest.raises(duckdb.Error, match="API error.*bad where"):
        con.execute("FROM fake_items('x')").fetchall()


def test_http_404_is_not_retried(con, tmp_path, fake_api):
    _load(con, tmp_path, fake_api, path="/nope")
    with pytest.raises(duckdb.Error, match="HTTP 404"):
        con.execute("FROM fake_items('x')").fetchall()
    assert len(FakeAPI.requests) == 1


@pytest.mark.parametrize(
    "patch, message",
    [
        ({"type": "CursorPagination", "cursor_value": "{{ response.next }}"}, "CursorPagination"),
        ({"type": "OffsetIncrement"}, "needs page_size"),
    ],
)
def test_unsupported_components_are_refused(tmp_path, patch, message):
    m = yaml.safe_load(MANIFEST.format(base="http://x", path="/items"))
    m["streams"][0]["retriever"]["paginator"]["pagination_strategy"] = patch
    f = tmp_path / "r.yaml"
    f.write_text(yaml.safe_dump(m))
    with pytest.raises(CompileError, match=message):
        compile_recipe(load_recipe(f))


def test_unknown_jinja_is_refused(tmp_path):
    m = yaml.safe_load(MANIFEST.format(base="http://x", path="/items"))
    m["streams"][0]["retriever"]["requester"]["request_parameters"]["since"] = "{{ now_utc() }}"
    f = tmp_path / "r.yaml"
    f.write_text(yaml.safe_dump(m))
    with pytest.raises(CompileError, match="now_utc"):
        compile_recipe(load_recipe(f))


# ---------------------------------------------------------------- authentication

API_KEY_HEADER = {"type": "ApiKeyAuthenticator", "api_token": "{{ config['api_key'] }}",
                  "inject_into": {"type": "RequestOption", "inject_into": "header", "field_name": "X-API-Key"}}
API_KEY_QUERY = {**API_KEY_HEADER, "inject_into": {"type": "RequestOption", "inject_into": "request_parameter", "field_name": "key"}}
BEARER = {"type": "BearerAuthenticator", "api_token": "{{ config['api_key'] }}"}
BASIC = {"type": "BasicHttpAuthenticator", "username": "{{ config['username'] }}", "password": "{{ config['api_key'] }}"}


def _auth_manifest(base: str, authenticator: dict, secret: dict | None = None, headers: dict | None = None) -> dict:
    m = yaml.safe_load(MANIFEST.format(base=base, path="/private"))
    m["spec"]["connection_specification"]["properties"]["api_key"] = secret or {"type": "string", "airbyte_secret": True}
    m["spec"]["connection_specification"]["properties"]["username"] = {"type": "string"}
    m["streams"][0]["retriever"]["requester"]["authenticator"] = authenticator
    if headers:
        m["streams"][0]["retriever"]["requester"]["request_headers"] = headers
    return m


def _load_manifest(con, tmp_path: Path, m: dict) -> None:
    f = tmp_path / "fake.yaml"
    f.write_text(yaml.safe_dump(m))
    for c in compile_recipe(load_recipe(f)):
        con.execute(c.sql)


@pytest.mark.parametrize("auth", [API_KEY_HEADER, API_KEY_QUERY, BEARER, BASIC], ids=["header", "query", "bearer", "basic"])
def test_credential_is_sent_on_every_page(con, tmp_path, fake_api, auth):
    _load_manifest(con, tmp_path, _auth_manifest(fake_api, auth))
    login = ", username := 'u'" if auth is BASIC else ""
    assert con.execute(f"SELECT count(*) FROM fake_items('x', api_key := 'k'{login})").fetchone()[0] == 25
    assert len(FakeAPI.requests) == 3  # three pages of 10, each one authenticated


def test_left_out_credential_is_not_sent(con, tmp_path, fake_api):
    _load_manifest(con, tmp_path, _auth_manifest(fake_api, API_KEY_HEADER))
    with pytest.raises(duckdb.Error, match="HTTP 401"):
        con.execute("FROM fake_items('x')").fetchall()
    assert "X-API-Key" not in FakeAPI.headers[0]


def test_credential_in_the_query_is_masked_in_errors(con, tmp_path, fake_api):
    _load_manifest(con, tmp_path, _auth_manifest(fake_api, API_KEY_QUERY))
    with pytest.raises(duckdb.Error) as e:
        con.execute("FROM fake_items('x', api_key := 'wrong-secret')").fetchall()
    assert "HTTP 401" in str(e.value) and "key=***" in str(e.value) and "wrong-secret" not in str(e.value)


def test_request_headers(con, tmp_path, fake_api):
    _load_manifest(con, tmp_path, _auth_manifest(fake_api, BEARER, headers={"X-Client": "opendata", "X-Tag": "{{ config['colour'] }}"}))
    con.execute("FROM fake_items('x', api_key := 'k', colour := 'red')").fetchall()
    assert FakeAPI.headers[0]["X-Client"] == "opendata" and FakeAPI.headers[0]["X-Tag"] == "red"


def test_credential_from_a_duckdb_secret(con, tmp_path, fake_api):
    # requests go through DuckDB's HTTP layer, which applies http secrets once httpfs is loaded
    try:
        con.execute("LOAD httpfs")  # the http secret type is httpfs's
    except duckdb.Error:
        pytest.skip("httpfs is not installed")
    _load_manifest(con, tmp_path, _auth_manifest(fake_api, API_KEY_HEADER))
    con.execute(f"CREATE SECRET fake (TYPE http, EXTRA_HTTP_HEADERS MAP {{'X-API-Key': 'k'}}, SCOPE '{fake_api}')")
    assert con.execute("SELECT count(*) FROM fake_items('x')").fetchone()[0] == 25
    assert all(h.get("X-API-Key") == "k" for h in FakeAPI.headers)


def test_credential_from_a_bound_parameter_or_variable(con, tmp_path, fake_api):
    _load_manifest(con, tmp_path, _auth_manifest(fake_api, API_KEY_HEADER))
    assert con.execute("SELECT count(*) FROM fake_items('x', api_key := ?)", ["k"]).fetchone()[0] == 25
    con.execute("SET VARIABLE fake_key = 'k'")
    assert con.execute("SELECT count(*) FROM fake_items('x', api_key := getvariable('fake_key'))").fetchone()[0] == 25


@pytest.mark.parametrize(
    "auth, secret, message",
    [
        ({**API_KEY_HEADER, "api_token": "abc123"}, None, "never written in a recipe"),
        (API_KEY_HEADER, {"type": "string"}, "airbyte_secret"),
        (API_KEY_HEADER, {"type": "string", "airbyte_secret": True, "default": "abc"}, "must be optional"),
        ({**API_KEY_HEADER, "inject_into": {"type": "RequestOption", "inject_into": "body_json", "field_name": "k"}}, None, "body_json"),
        ({"type": "OAuthAuthenticator"}, None, "OAuthAuthenticator"),
        ({**BASIC, "password": "hunter2"}, None, "never written in a recipe"),
    ],
)
def test_unsafe_or_unsupported_authentication_is_refused(tmp_path, auth, secret, message):
    m = _auth_manifest("http://x", auth, secret)
    f = tmp_path / "r.yaml"
    f.write_text(yaml.safe_dump(m))
    with pytest.raises(CompileError, match=message):
        compile_recipe(load_recipe(f))


def test_required_credential_is_refused(tmp_path):
    m = _auth_manifest("http://x", API_KEY_HEADER)
    m["spec"]["connection_specification"]["required"].append("api_key")
    f = tmp_path / "r.yaml"
    f.write_text(yaml.safe_dump(m))
    with pytest.raises(CompileError, match="must be optional"):
        compile_recipe(load_recipe(f))


def test_basic_auth_without_a_username_sends_nothing(con, tmp_path, fake_api):
    _load_manifest(con, tmp_path, _auth_manifest(fake_api, BASIC))
    with pytest.raises(duckdb.Error, match="HTTP 401"):
        con.execute("FROM fake_items('x', api_key := 'k')").fetchall()
    assert "Authorization" not in FakeAPI.headers[0]


def test_basic_auth_from_a_duckdb_secret(con, tmp_path, fake_api):
    try:
        con.execute("LOAD httpfs")
    except duckdb.Error:
        pytest.skip("httpfs is not installed")
    _load_manifest(con, tmp_path, _auth_manifest(fake_api, BASIC))
    con.execute("CREATE SECRET fake (TYPE http, EXTRA_HTTP_HEADERS MAP {'Authorization': 'Basic ' || to_base64(encode('u:k'))}, "
                f"SCOPE '{fake_api}')")
    assert con.execute("SELECT count(*) FROM fake_items('x')").fetchone()[0] == 25


def test_a_secret_header_is_sent_once(con, tmp_path, fake_api):
    # DuckDB 2.0.1 sends a secret's headers twice on the request path extensions use ("Basic x,Basic x" breaks
    # Basic auth); the extension sends them once
    try:
        con.execute("LOAD httpfs")
    except duckdb.Error:
        pytest.skip("httpfs is not installed")
    _load_manifest(con, tmp_path, _auth_manifest(fake_api, API_KEY_HEADER))
    con.execute(f"CREATE SECRET fake (TYPE http, EXTRA_HTTP_HEADERS MAP {{'X-API-Key': 'k'}}, SCOPE '{fake_api}')")
    con.execute("FROM fake_items('x', page_size := 100)").fetchall()
    sent = [v for k, v in FakeAPI.header_lines[0] if k.lower() == "x-api-key"]
    assert sent == ["k"], sent


# ---------------------------------------------------------------- function names


def test_a_stream_can_name_its_function(tmp_path):
    m = yaml.safe_load(MANIFEST.format(base="http://x", path="/items"))
    m["metadata"]["opendata"]["streams"] = {"items": {"function": "fake_things"}}
    f = tmp_path / "r.yaml"
    f.write_text(yaml.safe_dump(m))
    [c] = compile_recipe(load_recipe(f))
    assert c.macro == "fake_things"
    assert "MACRO fake_things(" in c.sql


@pytest.mark.parametrize("name", ["Things", "1things", "read_parquet", "opendata_catalog"])
def test_a_bad_function_name_is_refused(tmp_path, name):
    m = yaml.safe_load(MANIFEST.format(base="http://x", path="/items"))
    m["metadata"]["opendata"]["streams"] = {"items": {"function": name}}
    f = tmp_path / "r.yaml"
    f.write_text(yaml.safe_dump(m))
    with pytest.raises(CompileError, match="function"):
        compile_recipe(load_recipe(f))


def test_two_recipes_defining_one_function_are_refused(tmp_path):
    for rid, streams in (("fake", {"items": {"function": "fake_x_items"}}), ("fake_x", {})):
        m = yaml.safe_load(MANIFEST.format(base="http://x", path="/items"))
        m["metadata"]["opendata"] = {"id": rid, "streams": streams}  # fake_x_items is fake_x's own name too
        (tmp_path / f"{rid}.yaml").write_text(yaml.safe_dump(m))
    with pytest.raises(CompileError, match="fake_x_items"):
        build_bundle(sorted(tmp_path.glob("*.yaml")))


def test_a_null_geometry_is_null(con, tmp_path, fake_api):
    """GeoJSON features may have no geometry (a zone-based alert): that row's geometry is NULL, not an error."""
    con.execute("INSTALL spatial; LOAD spatial")
    m = yaml.safe_load(MANIFEST.format(base=fake_api, path="/items"))
    m["streams"][0]["schema_loader"]["schema"]["properties"]["shape"] = {"type": "object", "format": "geojson"}
    _load_manifest(con, tmp_path, m)
    rows = con.execute("SELECT id, ST_AsText(shape) FROM fake_items('x') ORDER BY id LIMIT 3").fetchall()
    assert rows == [(0, None), (1, "POINT (1 0)"), (2, "POINT (2 0)")]


# ---------------------------------------------------------------- column descriptions


def test_a_recipe_describes_its_columns(tmp_path):
    m = yaml.safe_load(MANIFEST.format(base="http://x", path="/items"))
    m["metadata"]["opendata"]["streams"] = {"items": {"columns": {"colour": "Paint colour of the item"}}}
    f = tmp_path / "r.yaml"
    f.write_text(yaml.safe_dump(m))
    [c] = compile_recipe(load_recipe(f))
    assert {col.name: col.description for col in c.columns}["colour"] == "Paint colour of the item"


def test_describing_a_column_that_does_not_exist_is_refused(tmp_path):
    m = yaml.safe_load(MANIFEST.format(base="http://x", path="/items"))
    m["metadata"]["opendata"]["streams"] = {"items": {"columns": {"color": "typo"}}}
    f = tmp_path / "r.yaml"
    f.write_text(yaml.safe_dump(m))
    with pytest.raises(CompileError, match="color"):
        compile_recipe(load_recipe(f))


@pytest.mark.parametrize("body", ["null", '{"data": null}', '{"data": []}'])
def test_null_records_are_no_rows(con, tmp_path, fake_api, body):
    # an API may answer null instead of [] when nothing matches (Climate TRACE): no rows, not one row of NULLs
    FakeAPI.files["nothing.json"] = body
    m = yaml.safe_load(MANIFEST.format(base=fake_api, path="/files/nothing.json"))
    if body == "null":  # the records are the whole body
        m["streams"][0]["retriever"]["record_selector"]["extractor"]["field_path"] = []
    p = tmp_path / "fake.yaml"
    p.write_text(yaml.safe_dump(m, sort_keys=False))
    con.execute(compile_recipe(load_recipe(p))[0].sql)
    assert con.execute("FROM fake_items('red')").fetchall() == []
