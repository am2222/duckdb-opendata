"""opendata_search(): BM25 over each function's name, title, tags, description and columns, in SQL. Without a catalog
(test_catalog.py has one), the functions only."""

from __future__ import annotations

import duckdb
import pytest

from opendata.cli import recipe_paths
from opendata.compiler import build_bundle, search_stem, search_terms
from tests.conftest import EXTENSION


@pytest.fixture(scope="module")
def con():
    """This checkout's recipes on the extension: the search ranks what the recipes say now."""
    if not EXTENSION.exists():
        pytest.skip(f"C++ extension not built (GEN=ninja make release) and OPENDATA_EXTENSION not set: {EXTENSION}")
    c = duckdb.connect(config={"allow_unsigned_extensions": True})
    c.execute(f"LOAD '{EXTENSION}'")
    c.execute(build_bundle(recipe_paths()))
    c.execute("SET opendata_catalog_url = '__no_such_catalog__.parquet'")
    return c


def top(con, query: str, k: int = 3) -> list[str]:
    return [r[0] for r in con.execute("SELECT macro FROM opendata_search(?, k := ?)", [query, k]).fetchall()]


@pytest.mark.parametrize(
    "query, expected",
    [
        ("bridges", "bts_bridges"),
        ("bridge", "bts_bridges"),
        ("wildfire", "nifc_fire_perimeters"),
        ("flood zones", "fema_flood_zones"),
        ("hospital", "hifld_hospitals"),
        ("earthquake magnitude", "usgs_earthquakes"),
        ("railroad crossing", "bts_grade_crossings"),
        ("dams", "usace_dams"),
        ("public housing", "hud_public_housing"),
    ],
)
def test_finds_the_obvious_function(con, query, expected):
    assert expected in top(con, query), top(con, query, 10)


def test_ranks_and_explains(con):
    rows = con.execute("SELECT macro, score, matched, kind FROM opendata_search('bridges', k := 5)").fetchall()
    assert rows[0][0] == "bts_bridges" and "bridge" in rows[0][2]
    assert {r[3] for r in rows} == {"function"}
    # more of the words first: both words of "flood zones" beat a function that matches one
    rows = con.execute("SELECT macro, matched FROM opendata_search('flood zones', k := 3)").fetchall()
    assert rows[0] == ("fema_flood_zones", ["flood", "zone"])


def test_a_result_is_enough_to_call_the_function(con):
    """An agent searches, then runs the example: no second lookup for arguments or credentials."""
    row = con.execute("SELECT usage, example, needs_key, docs FROM opendata_search('bridges', k := 1)").fetchone()
    usage, example, needs_key, docs = row
    assert usage.startswith("bts_bridges(bbox")
    assert example.startswith("FROM bts_bridges(") and "-95.6,29.6,-95.2,29.9" in example
    assert needs_key is False
    assert docs.startswith("https://am2222.github.io/duckdb-opendata/sources/bts_bridges")
    road = con.execute("SELECT needs_key, auth_secret FROM opendata_search('road511 traffic events', k := 1)").fetchone()
    assert road[0] is True and "CREATE SECRET" in road[1]


def test_columns_are_searched(con):
    # FLD_ZONE is a column of fema_flood_zones, not a word of its title
    assert "fema_flood_zones" in top(con, "FLD_ZONE")


def test_nothing_matches(con):
    assert top(con, "zzzz qqqq") == []
    assert top(con, "") == []
    assert top(con, "the of and") == []  # only stopwords


def test_k_limits_the_rows(con):
    assert len(top(con, "transportation", 2)) == 2


@pytest.mark.parametrize("word", ["bridges", "bridge", "facilities", "classes", "status", "analysis", "dams", "us",
                                  "gas", "series", "buses", "address", "zones"])
def test_sql_stemming_matches_the_compiler(con, word):
    sql = con.execute("SELECT _opendata_search_stem(?)", [word]).fetchone()[0]
    assert sql == search_stem(word)


def test_terms_are_weighted_by_field():
    terms = dict(search_terms(name="bts_bridges", title="National Bridge Inventory", tags=["transportation"],
                              description="bridges of the US", columns=[("YEAR_BUILT", "year the bridge was built")]))
    assert terms["bridge"] > terms["year"]
    assert "the" not in terms and "of" not in terms
