"""Every recipe: valid Airbyte manifest, compiles, bundle current. Live checks run with `-m live`."""

from __future__ import annotations

import os
import re

import duckdb
import pytest

from opendata.cli import BUNDLE, recipe_paths, validate
from opendata.compiler import build_bundle, compile_recipe, load_recipe

RECIPES = recipe_paths()


@pytest.mark.parametrize("path", RECIPES, ids=lambda p: p.stem)
def test_recipe_is_valid(path):
    assert validate([path]) == []


@pytest.mark.parametrize("path", RECIPES, ids=lambda p: p.stem)
def test_recipe_has_metadata_and_tests(path):
    meta = load_recipe(path).meta
    for key in ("homepage", "license", "attribution", "maintainers", "tags"):
        assert meta.get(key), f"metadata.opendata.{key} is required (a Data Package's tags are its keywords)"
    tags = list(meta["tags"]) + [t for s in (meta.get("streams") or {}).values() for t in (s or {}).get("tags") or []]
    bad = [t for t in tags if not re.fullmatch(r"[a-z][a-z0-9]*(-[a-z0-9]+)*", str(t))]
    assert not bad, f"tags must be lower-kebab-case: {bad}"
    streams = {c.stream for c in compile_recipe(load_recipe(path))}
    tested = {t["stream"] for t in meta.get("tests") or []}
    assert streams <= tested, f"streams without a test: {sorted(streams - tested)}"
    # a credential's live test reads it from an environment variable, never from the recipe
    secrets = {p.name for c in compile_recipe(load_recipe(path)) for p in c.params if p.schema.get("airbyte_secret")}
    named = set((meta.get("credentials") or {}))
    assert secrets <= named, f"credentials without an environment variable in metadata.opendata.credentials: {sorted(secrets - named)}"


def test_bundle_is_up_to_date():
    assert BUNDLE.read_text() == build_bundle(RECIPES), "run `uv run opendata build`"


@pytest.mark.parametrize("path", RECIPES, ids=lambda p: p.stem)
def test_columns_parse_each_record_once(path):
    """A column that reads its value with its own `_r->>` or `_r->` parses the record again: 120 columns took the
    bridge inventory to 3 GB, past what the docs catalog has in the browser. Every value comes from the one parse in
    `_values` (see compiler._one_parse); the live tests check the memory itself, under MEMORY_LIMIT."""
    for c in compile_recipe(load_recipe(path)):
        if "\nSELECT\n" not in c.sql:
            continue  # a file recipe reads Parquet or CSV, not JSON records
        select = c.sql.rsplit("\nSELECT\n", 1)[1]
        assert "_r->" not in select, f"{c.macro}: a column parses the record again"  # also matches _r->>


def test_bundle_loads(con):
    con.execute(BUNDLE.read_text())
    macros = {r[0] for r in con.execute("SELECT macro FROM opendata_catalog()").fetchall()}
    defined = {r[0] for r in con.execute("SELECT function_name FROM duckdb_functions() WHERE function_type = 'table_macro'").fetchall()}
    assert macros and macros <= defined


# ------------------------------------------------------------------ live


def _literal(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return repr(v)
    return "'" + str(v).replace("'", "''") + "'"


def _call(compiled, config: dict) -> str:
    args = []
    for p in compiled.params:
        if p.required:
            args.append(_literal(config[p.name]))
        elif p.name in config:
            args.append(f'"{p.name}" := {_literal(config[p.name])}')
    return f"{compiled.macro}({', '.join(args)})"


LIVE_CASES = []
for path in RECIPES:
    recipe = load_recipe(path)
    by_stream = {c.stream: c for c in compile_recipe(recipe)}
    for i, t in enumerate(recipe.meta.get("tests") or []):
        case = {**t, "credentials": recipe.meta.get("credentials") or {}}
        LIVE_CASES.append(pytest.param(by_stream[t["stream"]], case, id=f"{recipe.id}_{t['stream']}_{i}"))


# A source that is down for a moment, or over a per-minute quota (ArcGIS Online: {"code":429 ...}, "Retry after
# 60 sec"), gets two more tries a minute apart. Only these errors: anything else fails at once, and a source still
# failing after the retries fails the run. CI runners share IPs, so they meet quotas a laptop does not.
TRANSIENT = [
    r"HTTP -1 ",  # no response: connection, TLS or DNS failure
    r"HTTP 5(02|03|04) ",
    r"HTTP 429 ",
    r'"code": ?(429|503)',  # an error document behind HTTP 200
]


# The docs catalog runs each recipe's test call in the browser (DuckDB-WASM), which has about 3 GB in all: a recipe
# must answer its test call in 2 GB, leaving the rest to the page, the map and WASM itself. (Before each record was
# parsed once, the bridge inventory took 3 GB and the weather warnings over 2 GB; they now pass with room to spare.)
MEMORY_LIMIT = "2GB"


@pytest.mark.live
@pytest.mark.flaky(reruns=2, reruns_delay=65, only_rerun=TRANSIENT)
@pytest.mark.parametrize("compiled, case", LIVE_CASES)
def test_live(con, compiled, case):
    if not con.execute("SELECT count(*) FROM duckdb_functions() WHERE function_name = 'opendata_http_get'").fetchone()[0]:
        con.execute(BUNDLE.read_text())  # the extension embeds the same macros
    else:
        con.execute("LOAD spatial")
    con.execute(f"SET memory_limit = '{MEMORY_LIMIT}'")
    config = dict(case.get("config") or {})
    for name, env in case["credentials"].items():
        if any(p.name == name for p in compiled.params):
            if not os.environ.get(env):
                pytest.skip(f"{env} is not set")
            config[name] = os.environ[env]
    call = _call(compiled, config)
    shown = _call(compiled, {**config, **{k: "***" for k in case["credentials"] if k in config}})  # for messages
    if "expect_error" in case:
        try:
            con.execute(f"FROM {call}").fetchall()
        except duckdb.Error as e:
            if not re.search(case["expect_error"], str(e)):
                raise  # a different error: a transient one is retried, anything else fails
            return
        pytest.fail(f"{shown} did not fail with {case['expect_error']!r}")
    con.execute(f"CREATE TEMP TABLE result AS FROM {call}")
    n = con.execute("SELECT count(*) FROM result").fetchone()[0]
    assert n >= case.get("min_rows", 1), f"{shown} returned {n} rows"
    types = dict(con.execute("SELECT column_name, data_type FROM information_schema.columns WHERE table_name = 'result'").fetchall())
    for col, typ in (case.get("columns") or {}).items():
        got = types.get(col) or ""
        # GEOMETRY matches GEOMETRY('OGC:CRS84'): a recipe may leave the type's parameters out
        assert got == typ or ("(" not in typ and got.split("(")[0] == typ), f"{col}: expected {typ}, got {got}"
        assert con.execute(f'SELECT count("{col}") FROM result').fetchone()[0] > 0, f"{col} is always NULL: field renamed?"
    if "expect_sql" in case:
        assert con.execute(case["expect_sql"]).fetchone()[0] is True, case["expect_sql"]


def test_compiler_and_extension_agree_on_the_runtime():
    # recipe files are built per runtime; the extension asks for the one matching its OPENDATA_RUNTIME
    from opendata.compiler import RUNTIME
    from opendata.cli import ROOT

    source = (ROOT / "src" / "opendata_extension.cpp").read_text()
    assert f"OPENDATA_RUNTIME = {RUNTIME};" in source, "raise RUNTIME in compiler.py and OPENDATA_RUNTIME together"


# the same box as text and as a GEOMETRY: an ArcGIS layer (the bbox is sent) and a GeoParquet file (it filters)
BOX = (-95.6, 29.6, -95.2, 29.9)
POLYGON = "POLYGON(({0} {1}, {2} {1}, {2} {3}, {0} {3}, {0} {1}))".format(*BOX)


@pytest.mark.live
@pytest.mark.flaky(reruns=2, reruns_delay=65, only_rerun=TRANSIENT)
@pytest.mark.parametrize("fn, arg", [("usace_dams", ""), ("hifld_hospitals", "bbox := ")])  # required, optional
def test_live_bbox_geometry(con, fn, arg):
    if not con.execute("SELECT count(*) FROM duckdb_functions() WHERE function_name = 'opendata_http_get'").fetchone()[0]:
        con.execute(BUNDLE.read_text())
    else:
        con.execute("LOAD spatial")
    text = ",".join(map(str, BOX))
    as_text = con.execute(f"SELECT count(*) FROM {fn}({arg}'{text}')").fetchone()[0]
    as_geometry = con.execute(f"SELECT count(*) FROM {fn}({arg}ST_SetCRS('{POLYGON}'::GEOMETRY, 'OGC:CRS84'))").fetchone()[0]
    assert as_text > 0 and as_geometry == as_text


def test_older_runtimes_take_bbox_as_text_only():
    # opendata_bbox(geometry) is runtime 3: an older extension's recipe file must not call it, so its bbox
    # functions keep working with text; the runtime-3 file says it needs runtime 3
    for runtime in (1, 2):
        bundle = build_bundle(RECIPES, backend="extension", runtime=runtime)
        assert " opendata_bbox(" not in bundle and "Update it to pass a GEOMETRY" in bundle
    assert build_bundle(RECIPES, backend="extension", runtime=3).startswith("-- opendata-runtime: 3\n")


# opendata_arcgis reads any layer without a recipe: it must return what the recipe for the same layer returns
# (the same box, the same features), and every page of a layer larger than one page
WETLANDS = "https://fwspublicservices.wim.usgs.gov/wetlandsmapservice/rest/services/Wetlands/MapServer/0"
AIRPORTS = "https://services.arcgis.com/xOi1kZaI0eWDREZv/arcgis/rest/services/NTAD_Aviation_Facilities/FeatureServer/0"


@pytest.mark.live
@pytest.mark.flaky(reruns=2, reruns_delay=65, only_rerun=TRANSIENT)
def test_live_arcgis_matches_the_recipe(con):
    if not con.execute("SELECT count(*) FROM duckdb_functions() WHERE function_name = 'opendata_arcgis'").fetchone()[0]:
        pytest.skip("opendata_arcgis is in the extension only")
    con.execute("LOAD spatial")
    box = "-90.35,32.20,-90.05,32.45"
    recipe = con.execute(f"SELECT count(*) FROM usfws_wetlands('{box}')").fetchone()[0]
    generic = con.execute(f"SELECT count(*) FROM opendata_arcgis('{WETLANDS}', bbox := '{box}')").fetchone()[0]
    assert recipe > 0 and generic == recipe


@pytest.mark.live
@pytest.mark.flaky(reruns=2, reruns_delay=65, only_rerun=TRANSIENT)
def test_live_arcgis_reads_every_page(con):
    if not con.execute("SELECT count(*) FROM duckdb_functions() WHERE function_name = 'opendata_arcgis'").fetchone()[0]:
        pytest.skip("opendata_arcgis is in the extension only")
    con.execute("LOAD spatial")
    import json
    import urllib.request

    url = AIRPORTS + "/query?where=1%3D1&returnCountOnly=true&f=json"
    expected = json.load(urllib.request.urlopen(url, timeout=60))["count"]
    got, distinct = con.execute(f"SELECT count(*), count(DISTINCT OBJECTID) FROM opendata_arcgis('{AIRPORTS}')").fetchone()
    assert expected > 2000 and got == distinct == expected  # more than one page, each feature once


@pytest.mark.live
@pytest.mark.flaky(reruns=2, reruns_delay=65, only_rerun=TRANSIENT)
def test_live_arcgis_max_features(con):
    if not con.execute("SELECT count(*) FROM duckdb_functions() WHERE function_name = 'opendata_arcgis'").fetchone()[0]:
        pytest.skip("opendata_arcgis is in the extension only")
    con.execute("LOAD spatial")
    # more than one page (2,000) of a larger layer: exactly that many, each once, and the first ones by id
    got, distinct, last = con.execute(
        f"SELECT count(*), count(DISTINCT OBJECTID), max(OBJECTID) FROM opendata_arcgis('{AIRPORTS}', max_features := 2500)"
    ).fetchone()
    assert got == distinct == 2500
    assert last == con.execute(
        f"SELECT max(OBJECTID) FROM (SELECT OBJECTID FROM opendata_arcgis('{AIRPORTS}') ORDER BY OBJECTID LIMIT 2500)"
    ).fetchone()[0]
    assert con.execute(f"SELECT count(*) FROM opendata_arcgis('{AIRPORTS}', max_features := 0)").fetchone()[0] == 0
