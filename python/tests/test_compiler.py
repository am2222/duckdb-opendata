"""Offline: the compiled SQL does what the manifest says, against a local fake API."""

from __future__ import annotations

from pathlib import Path

import duckdb
import pytest
import yaml

from opendata.compiler import (
    CompileError,
    compile_recipe,
    load_recipe,
    runtime_sql,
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
    if not con.execute("SELECT count(*) FROM duckdb_functions() WHERE function_name = 'opendata_http_get'").fetchone()[0]:
        con.execute(runtime_sql())  # the extension embeds the runtime macros
    for c in compiled:
        con.execute(c.sql)


@pytest.fixture(autouse=True)
def _reset():
    FakeAPI.requests.clear()
    FakeAPI.fail_first = 0
    FakeAPI.throttle_first = 0


def test_pages_until_a_short_page(con, tmp_path, fake_api):
    _load(con, tmp_path, fake_api)
    rows = con.execute("SELECT id, name, colour FROM fake_items('x') ORDER BY id").fetchall()
    assert [r[0] for r in rows] == list(range(25))
    assert rows[1] == (1, "item 1", "red")  # props.colour flattened to the top
    # 10 + 10 + 5: the short third page stops paging
    assert [(r.get("offset"), r["limit"]) for r in FakeAPI.requests] == [(None, "10"), ("10", "10"), ("20", "10")]


def test_null_optional_config_drops_the_parameter(con, tmp_path, fake_api):
    _load(con, tmp_path, fake_api)
    con.execute("FROM fake_items('x')").fetchall()
    assert "colour" not in FakeAPI.requests[0] and FakeAPI.requests[0]["tag"] == "x"
    FakeAPI.requests.clear()
    rows = con.execute("SELECT DISTINCT colour FROM fake_items('x', colour := 'red', page_size := 100)").fetchall()
    assert rows == [("red",)] and FakeAPI.requests[0]["colour"] == "red"


def test_retries_transient_errors(con, tmp_path, fake_api):
    _load(con, tmp_path, fake_api)
    FakeAPI.fail_first = 2  # http_retries 2 -> 3 attempts, done by http_client
    assert con.execute("SELECT count(*) FROM fake_items('x', page_size := 100)").fetchone()[0] == 25


def test_fails_when_http_client_gives_up(con, tmp_path, fake_api):
    _load(con, tmp_path, fake_api)
    con.execute("SET http_retries = 0")  # http_client retries 503s beyond http_retries (throttling quota)
    FakeAPI.fail_first = 1
    with pytest.raises(duckdb.Error, match="HTTP 503"):
        con.execute("FROM fake_items('x', page_size := 100)").fetchall()


def test_throttling_error_document(con, tmp_path, fake_api, request):
    # ArcGIS Online answers HTTP 200 with {"error": {"code": 429}} when its quota runs out
    _load(con, tmp_path, fake_api)
    FakeAPI.throttle_first = 2
    if "extension" in request.node.callspec.id:  # the extension retries it like a 429
        assert con.execute("SELECT count(*) FROM fake_items('x', page_size := 100)").fetchone()[0] == 25
        assert len(FakeAPI.requests) == 3
    else:  # http_client sees only the 200: the error body fails the query, never an empty result
        with pytest.raises(duckdb.Error, match="API error.*Too many requests"):
            con.execute("FROM fake_items('x', page_size := 100)").fetchall()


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
