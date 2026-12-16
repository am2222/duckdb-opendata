"""The extension's recipe updates: opendata_load / opendata_update replace the recipe macros from a downloaded file,
and opendata_http makes GET and POST requests. Extension only."""

from __future__ import annotations

import json

import duckdb
import pytest

from opendata.cli import recipe_paths
from opendata.compiler import MIN_RUNTIME, RUNTIME, build_bundle, frozen_bundle
from tests.conftest import EXTENSION, FakeAPI

pytestmark = pytest.mark.skipif(not EXTENSION.exists(), reason="C++ extension not built (GEN=ninja make release)")


@pytest.fixture
def ext():
    c = duckdb.connect(config={"allow_unsigned_extensions": True})
    c.execute(f"LOAD '{EXTENSION}'")
    c.execute("LOAD httpfs")  # POST is httpfs's; plain-http GETs do not need it
    yield c
    c.close()


@pytest.fixture(autouse=True)
def _reset():
    FakeAPI.files.clear()
    FakeAPI.requests.clear()


def _bundle(runtime: int = RUNTIME) -> str:
    return build_bundle(recipe_paths(), runtime=runtime)


def test_runtime_matches_the_compiler(ext):
    assert ext.execute("SELECT opendata_runtime()").fetchone()[0] == RUNTIME


def test_load_replaces_recipe_macros_and_adds_new_ones(ext, fake_api):
    text = _bundle().replace("'USGS earthquake catalog'", "'USGS earthquakes, updated'")
    text += "\nCREATE OR REPLACE MACRO opendata_brand_new() AS TABLE SELECT 42 AS answer;\n"
    FakeAPI.files["recipes.sql"] = text
    url, runtime, n = ext.execute(f"FROM opendata_load('{fake_api}/files/recipes.sql')").fetchone()
    assert runtime == RUNTIME and n > 20
    assert ext.execute("SELECT title FROM opendata_catalog() WHERE macro = 'usgs_earthquakes'").fetchone()[0] == "USGS earthquakes, updated"
    assert ext.execute("FROM opendata_brand_new()").fetchone()[0] == 42
    # the system catalog: every connection to the database sees the update
    assert ext.cursor().execute("FROM opendata_brand_new()").fetchone()[0] == 42


def test_update_downloads_the_file_for_this_runtime(ext, fake_api):
    FakeAPI.files[f"recipes-r{RUNTIME}.sql"] = _bundle() + "\nCREATE OR REPLACE MACRO opendata_from_update() AS TABLE SELECT 1 AS x;\n"
    ext.execute(f"SET opendata_recipes_url = '{fake_api}/files/'")
    assert ext.execute("FROM opendata_update()").fetchone()[0] == f"{fake_api}/files/recipes-r{RUNTIME}.sql"
    assert ext.execute("FROM opendata_from_update()").fetchone()[0] == 1


def test_a_file_for_a_newer_runtime_is_refused(ext, fake_api):
    FakeAPI.files["new.sql"] = _bundle().replace(f"-- opendata-runtime: {RUNTIME}", f"-- opendata-runtime: {RUNTIME + 1}")
    with pytest.raises(duckdb.Error, match=f"needs opendata runtime {RUNTIME + 1}.*UPDATE EXTENSIONS"):
        ext.execute(f"FROM opendata_load('{fake_api}/files/new.sql')")


@pytest.mark.parametrize(
    "text, message",
    [
        ("CREATE OR REPLACE MACRO x() AS 1;", "not an opendata recipe file"),
        ("-- opendata-runtime: 1\nCREATE TABLE stolen AS SELECT 1;", "not CREATE MACRO"),
        ("-- opendata-runtime: 1\nCREATE OR REPLACE MACRO x() AS 1; DROP TABLE t;", "not CREATE MACRO"),
        # a file may never replace a function that is not opendata's
        ("-- opendata-runtime: 1\nCREATE OR REPLACE MACRO read_parquet(f) AS TABLE SELECT 1;", "read_parquet, which is not an opendata function"),
        ("-- opendata-runtime: 1\nCREATE OR REPLACE MACRO opendata_http_get(u) AS 1;", "not an opendata function"),
    ],
    ids=["no-runtime-line", "create-table", "drop", "shadows-read-parquet", "shadows-http-get"],
)
def test_unsafe_files_are_refused_whole(ext, fake_api, text, message):
    FakeAPI.files["bad.sql"] = "-- opendata-runtime: 1\nCREATE OR REPLACE MACRO opendata_partial() AS TABLE SELECT 1;\n" + text
    if not text.startswith("-- opendata-runtime"):
        FakeAPI.files["bad.sql"] = text
    with pytest.raises(duckdb.Error, match=message):
        ext.execute(f"FROM opendata_load('{fake_api}/files/bad.sql')")
    # nothing from a refused file is created
    assert not ext.execute("SELECT count(*) FROM duckdb_functions() WHERE function_name = 'opendata_partial'").fetchone()[0]
    assert ext.execute("SELECT count(*) FROM duckdb_functions() WHERE function_name = 'read_parquet' AND function_type = 'table'").fetchone()[0]


def test_a_missing_file_is_an_error(ext, fake_api):
    with pytest.raises(duckdb.Error, match="could not download .*404"):
        ext.execute(f"FROM opendata_load('{fake_api}/files/nope.sql')")


def test_the_published_files_load(ext, fake_api):
    for runtime in range(MIN_RUNTIME, RUNTIME + 1):
        FakeAPI.files[f"r{runtime}.sql"] = _bundle(runtime)
        assert ext.execute(f"FROM opendata_load('{fake_api}/files/r{runtime}.sql')").fetchone()[1] <= runtime
    macros = {r[0] for r in ext.execute("SELECT macro FROM opendata_catalog()").fetchall()}
    assert "road511_events" in macros and "usgs_earthquakes" in macros


def test_the_file_of_a_frozen_runtime_only_says_to_update(ext, fake_api):
    # what an extension older than MIN_RUNTIME downloads. It refuses a file for a newer runtime (the test above) and
    # keeps its functions; its check reads this one line
    text = frozen_bundle()
    assert text.startswith(f"-- opendata-runtime: {MIN_RUNTIME}\n") and "UPDATE EXTENSIONS" in text
    assert all(line.startswith("--") for line in text.splitlines())


def test_http_post_and_get(ext, fake_api):
    status, _, body = ext.execute(
        f"SELECT r.status, r.reason, r.body FROM (SELECT opendata_http('POST', '{fake_api}/echo', "
        "MAP {'Content-Type': 'application/json'}, '{\"q\": 1}') r)").fetchone()
    assert status == 200 and json.loads(body) == {"method": "POST", "body": '{"q": 1}', "content_type": "application/json"}
    status, _, body = ext.execute(
        f"SELECT r.status, r.reason, r.body FROM (SELECT opendata_http('get', '{fake_api}/items', NULL, NULL) r)").fetchone()
    assert status == 200 and len(json.loads(body)["data"]) == 25


@pytest.mark.parametrize("call, message", [
    ("opendata_http('DELETE', '{u}/items', NULL, NULL)", "method must be GET or POST"),
    ("opendata_http('GET', '{u}/items', NULL, 'x')", "GET request has no body"),
])
def test_http_refuses(ext, fake_api, call, message):
    with pytest.raises(duckdb.Error, match=message):
        ext.execute("SELECT " + call.format(u=fake_api)).fetchall()
