"""The docs site's generated pages: the catalog (a list, and one detail file per function) and the reference pages,
whose text from recipes is escaped so VitePress (Markdown plus Vue templates) shows it as written."""

from __future__ import annotations

import json

import duckdb

from opendata.cli import ROOT, recipe_paths
from opendata.docs import _cell, build_pages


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


def test_the_catalog_runs_samples_on_the_duckdb_ci_builds_for():
    """A WASM extension loads only into the DuckDB it was built for: the DuckDB-WASM release the catalog loads
    (docs/.vitepress/theme/duckdb.ts) must bundle the duckdb_version MainDistributionPipeline.yml builds against."""
    import re

    pipeline = (ROOT / ".github/workflows/MainDistributionPipeline.yml").read_text()
    built = set(re.findall(r"duckdb_version: (v[\d.]+)", pipeline))
    loader = (ROOT / "docs/.vitepress/theme/duckdb.ts").read_text()
    bundled = re.search(r"export const DUCKDB_WASM = '[^']+' // bundles DuckDB (v[\d.]+)", loader)
    assert bundled, "duckdb.ts must say which DuckDB its DUCKDB_WASM release bundles"
    assert built == {bundled.group(1)}, f"CI builds the extension for {built}; the catalog loads DuckDB {bundled.group(1)}"


def test_cells_escape_html_and_vue():
    assert _cell("<volume>FR<first page> | x") == "&lt;volume&gt;FR&lt;first page&gt; \\| x"
    assert "{{" not in _cell("a {{ config['x'] }} b")
