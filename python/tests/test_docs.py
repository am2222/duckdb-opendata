"""The docs site's generated files: llms.txt, the page agents read to learn the functions."""

from __future__ import annotations

import json
import re

import duckdb

from opendata.cli import ROOT, recipe_paths
from opendata.docs import build_pages


def test_llms_txt_lists_every_function_with_a_query_that_parses():
    pages = build_pages(recipe_paths(), ROOT)
    text = pages["public/llms.txt"]
    catalog = json.loads(pages[".vitepress/catalog.json"])
    for row in catalog:
        assert f"`{row['function']}(" in text, row["function"]
    assert "opendata_search(" in text and "opendata_describe(" in text
    examples = re.findall(r"^  Example: `(.+)`$", text, re.M)
    assert len(examples) == len(catalog)
    for sql in examples:
        parsed = json.loads(duckdb.sql("SELECT json_serialize_sql(?::VARCHAR)", params=[sql]).fetchall()[0][0])
        assert not parsed["error"], (sql, parsed)
