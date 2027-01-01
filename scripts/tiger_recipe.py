"""Writes recipes/tiger/datapackage.yaml from the metadata published with the files:

    uv run python scripts/tiger_recipe.py 2026

Every layer with one file for the country or one per state. The layers with a file per county have 3,200 files each,
too many to embed in the extension: query those with the dataset's own tiger.ddb.
"""

from __future__ import annotations

import json
import sys
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import duckdb
import yaml

OUT = Path(__file__).resolve().parents[1] / "recipes/tiger/datapackage.yaml"
TYPES = {"VARCHAR": "string", "BIGINT": "integer", "INTEGER": "integer", "DOUBLE": "number", "DATE": "date"}
TEST_AREA = (-90.35, 32.20, -90.05, 32.45)  # Jackson, Mississippi
STATE = {"name": "state", "type": "string", "description": "State FIPS code, from the folder name. Filter on it to read only that state's file."}


def get(url: str):
    with urllib.request.urlopen(url, timeout=60) as r:
        return json.load(r)


def resource(meta: dict, base: str) -> dict:
    files = [f"{base}/{f['path']}" for f in meta["files"]]
    by_state = meta["files"][0]["area"] != "us"
    fields = [STATE] if by_state else []
    for c in meta["columns"]:
        if c["name"] == "bbox":
            continue
        kind = "geojson" if c["type"].startswith("GEOMETRY") else TYPES[c["type"]]
        fields.append({"name": c["name"], "type": kind, "description": c["description"]})
    shapes = any(f["type"] == "geojson" for f in fields)
    return {
        "name": meta["layer"].lower(),
        "title": f"{meta['title']} (TIGER/Line {meta['year']})",
        "description": meta["description"] + (" One file per state: filter on state." if by_state else ""),
        "path": files if by_state else files[0],
        "format": "parquet",
        **({"opendata": {"bbox_column": "bbox"}} if shapes else {}),
        "schema": {"fields": fields},
    }


def live_test(res: dict) -> dict:
    """Jackson, or for a layer with nothing there, the place of its first feature. Sized from one file: reading all 56
    for every layer goes over what Hugging Face allows without a token, 3,000 requests in five minutes."""
    if "opendata" not in res:  # a table without shapes
        return {"stream": res["name"], "min_rows": 1000}
    con = duckdb.connect()
    con.execute("INSTALL spatial; LOAD spatial")
    files = res["path"] if isinstance(res["path"], list) else [res["path"]]
    file = next((f for f in files if "state=28" in f), files[0])
    boxes = con.execute(f"SELECT bbox.xmin, bbox.ymin, bbox.xmax, bbox.ymax FROM read_parquet('{file}')").fetchall()

    def rows(w, s, e, n) -> int:
        return sum(b[0] <= e and b[2] >= w and b[1] <= n and b[3] >= s for b in boxes)

    box = TEST_AREA
    if not rows(*box):
        x, y = (boxes[0][0] + boxes[0][2]) / 2, (boxes[0][1] + boxes[0][3]) / 2
        box = tuple(round(v, 2) for v in (x - 0.1, y - 0.1, x + 0.1, y + 0.1))
    test = {"stream": res["name"], "config": {"bbox": ",".join(map(str, box))}, "min_rows": max(1, rows(*box) // 2), "columns": {"geometry": "GEOMETRY"}}
    if res["name"] == "tract":
        test["expect_sql"] = "SELECT bool_and(state = '28' AND length(GEOID) = 11) FROM result"
    return test


def main(year: int) -> None:
    repo = f"hoja4090/TIGER{year}"
    base = f"https://huggingface.co/datasets/{repo}/resolve/main"
    listed = get(f"https://huggingface.co/api/datasets/{repo}/tree/main/metadata")
    with ThreadPoolExecutor(8) as pool:
        metas = [m for m in pool.map(lambda f: get(f"{base}/{f['path']}"), listed) if len(m["files"][0]["area"]) < 5]
        if missing := [m["layer"] for m in metas if len(m["files"]) != m["expected_files"]]:
            sys.exit(f"not completely published yet: {', '.join(missing)}")
        resources = [resource(m, base) for m in metas]
        tests = list(pool.map(live_test, resources))
    package = {
        "$schema": "https://datapackage.org/profiles/2.0/datapackage.json",
        "name": "tiger",
        "title": f"US Census TIGER/Line {year}",
        "description": f"Census TIGER/Line {year} as GeoParquet, with the Census Bureau's own columns: boundaries, districts, tribal areas, blocks, roads, rails and landmarks. "
        "Shapes are in NAD83 (EPSG:4269): use ST_Transform to join them with other sources. Not an official Census Bureau product.",
        "homepage": f"https://huggingface.co/datasets/{repo}",
        "keywords": ["boundaries", "census"],
        "licenses": [{"name": "other-pd", "title": "Public Domain (U.S. Government work)"}],
        "sources": [{"title": f"U.S. Census Bureau, TIGER/Line Shapefiles {year}", "path": f"https://www2.census.gov/geo/tiger/TIGER{year}/"}],
        "opendata": {"field_guide": "https://am2222.github.io/tiger-parquet/schema/", "maintainers": ["am2222"], "tests": tests},
        "resources": resources,
    }
    text = yaml.safe_dump(package, sort_keys=False, allow_unicode=True, width=120)
    OUT.write_text(f"# Generated by scripts/tiger_recipe.py {year}. Do not edit.\n{text}")
    print(f"{len(resources)} layers")


if __name__ == "__main__":
    main(int(sys.argv[1]))
