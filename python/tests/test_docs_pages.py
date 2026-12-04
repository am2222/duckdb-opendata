"""The docs site's generated catalog: a list for the catalog page, and one detail file per function."""

from __future__ import annotations

import json

import duckdb

from opendata.cli import ROOT, recipe_paths
from opendata.docs import build_pages


def test_every_function_has_a_detail_file_the_catalog_page_can_show():
    pages = build_pages(recipe_paths(), ROOT)
    rows = json.loads(pages[".vitepress/catalog.json"])
    assert rows and all(r["category"] for r in rows)
    for r in rows:
        detail = json.loads(pages[f"public/catalog/{r['function']}.json"])
        assert detail["function"] == r["function"]
        assert detail["columns"] and all({"name", "type", "description"} <= set(c) for c in detail["columns"])
        assert all({"name", "type", "required", "default", "description", "limits"} <= set(p) for p in detail["params"])
        parsed = json.loads(duckdb.sql("SELECT json_serialize_sql(?::VARCHAR)", params=[detail["example"]]).fetchall()[0][0])
        assert not parsed["error"], (r["function"], detail["example"])
    bridges = json.loads(pages["public/catalog/bts_bridges.json"])
    assert bridges["field_guide"].startswith("https://")
    assert any(c["name"] == "YEAR_BUILT_027" and c["description"] for c in bridges["columns"])
