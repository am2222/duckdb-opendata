"""catalog.parquet: every function the recipes define, and every open data ArcGIS service of the listed publishers.

The recipes are the functions' source of truth. The ArcGIS part has two inputs: catalog/arcgis_publishers.yaml
(committed: which publishers are in the catalog, and any overrides) and a snapshot of their open data services
(arcgis-services.parquet: published as a release asset, not committed, rebuilt from ArcGIS Online). The docs site
serves the result, which opendata_search() and the docs' catalog page read.
"""

from __future__ import annotations

import collections
import re
from pathlib import Path
from typing import Any

import yaml

from opendata.compiler import (
    _param_sql,
    compile_recipe,
    docs_link,
    example_call,
    load_recipe,
    search_terms,
    stream_tags,
)

# the services snapshot: a release asset, so the catalog can be rebuilt without harvesting ArcGIS Online again
SNAPSHOT_RELEASE = "arcgis-catalog"
SNAPSHOT_NAME = "arcgis-services.parquet"
ITEM_URL = "https://www.arcgis.com/home/item.html?id="

_PUBLISHERS_HEADER = """\
# The ArcGIS publishers whose open data services are in the catalog (catalog.parquet, opendata_search).
#
# A publisher is a server (its host name) or, for services ArcGIS Online hosts, an organization
# (services<N>.arcgis.com/<org key>). Its services come from a snapshot of ArcGIS Online's open data items
# (`opendata arcgis snapshot`), not from this file. Each entry may set:
#   name:         who publishes, as the catalog shows it
#   exclude:      true leaves the publisher out of the catalog
#   license:      the license of every service, where an item doesn't say
#   attribution:  the credit line of every service, where an item doesn't say
#   skip:         service URLs (as the snapshot has them) to leave out
#
# `opendata arcgis publishers` adds the publishers a new snapshot finds; it never changes or removes an entry.
"""


def publisher_key(service_url: str) -> str:
    """Who publishes a service: services<N>.arcgis.com/<org key> for ArcGIS Online (the org key keeps its case:
    it is an id), else the server's host."""
    m = re.match(r"^https?://([^/]*\.arcgis\.com)/([^/]+)/arcgis/", service_url, re.I)
    if m:
        return m.group(1).lower() + "/" + m.group(2)
    m = re.match(r"^https?://([^/:]+)", service_url, re.I)
    return m.group(1).lower() if m else ""


# publisher_key in SQL, for the snapshot
PUBLISHER_KEY_SQL = (r"CASE WHEN regexp_matches(u, '^https?://[^/]*\.arcgis\.com/[^/]+/arcgis/', 'i') "
                     r"THEN lower(regexp_extract(u, '^https?://([^/]*\.arcgis\.com)/', 1, 'i')) || '/' || "
                     r"regexp_extract(u, '^https?://[^/]*\.arcgis\.com/([^/]+)/arcgis/', 1, 'i') "
                     r"ELSE lower(regexp_extract(u, '^https?://([^/:]+)', 1)) END")


# ---------------------------------------------------------------- the snapshot


def snapshot(harvest: Path, out: Path) -> int:
    """arcgis-services.parquet from a harvest (`opendata arcgis harvest` joined with Hub's open data ids, as
    services.parquet: one row per item, with open_data): the open data Feature and Map Services that can be
    queried, one row per service URL (the most recently modified item wins)."""
    import duckdb

    con = duckdb.connect()
    con.execute(f"CREATE MACRO publisher_key(u) AS {PUBLISHER_KEY_SQL}")
    con.execute(f"""
        COPY (
            SELECT DISTINCT ON (lower(service_url))
                   id AS item, title, service_url, publisher_key(service_url) AS publisher, type AS service_type,
                   owner, tags, extent, nullif(license, '') AS license, nullif(credits, '') AS attribution,
                   nullif(snippet, '') AS description, modified
            FROM read_parquet(?)
            WHERE open_data AND NOT coalesce(tiles, false) AND service_url IS NOT NULL
            ORDER BY lower(service_url), modified DESC
        ) TO '{out}' (FORMAT parquet, COMPRESSION zstd)
    """, [str(harvest)])
    return con.execute("SELECT count(*) FROM read_parquet(?)", [str(out)]).fetchall()[0][0]


# ---------------------------------------------------------------- the publishers


def load_publishers(path: Path) -> dict[str, dict[str, Any]]:
    if not path.exists():
        return {}
    doc = yaml.safe_load(path.read_text()) or {}
    return {str(k): (v or {}) for k, v in (doc.get("publishers") or {}).items()}


def _publisher_name(credits: collections.Counter) -> str:
    """A first guess at who publishes, for a new entry: the most common short credit line. Never an account name
    or an address: those name a person, not the publisher."""
    for credit, _ in credits.most_common():
        if credit and len(credit) <= 60 and not re.search(r"https?://|©|copyright|@|_", credit, re.I):
            return credit
    return ""


def _org_names(keys: list[str], log=print) -> dict[str, str]:
    """The names ArcGIS Online gives the organizations behind services<N>.arcgis.com/<org key> publishers."""
    import concurrent.futures

    from opendata.arcgis import ArcGISError, _get_json

    def one(key: str) -> tuple[str, str]:
        try:
            return key, (_get_json(f"https://www.arcgis.com/sharing/rest/portals/{key.split('/', 1)[1]}",
                                   {"f": "json"}, attempts=2).get("name") or "").strip()
        except ArcGISError:
            return key, ""

    with concurrent.futures.ThreadPoolExecutor(8) as pool:
        names = dict(pool.map(one, keys))
    log(f"organization names: {sum(1 for v in names.values() if v)} of {len(keys)}")
    return names


def update_publishers(path: Path, services: Path) -> list[str]:
    """Add the publishers the snapshot has and the file doesn't; returns their keys. Existing entries are kept as
    they are, and the file stays sorted by key."""
    import duckdb

    known = load_publishers(path)
    rows = duckdb.connect().execute(
        "SELECT publisher, attribution FROM read_parquet(?)", [str(services)]).fetchall()
    credits: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
    for publisher, attribution in rows:
        credits[publisher][(attribution or "").strip()] += 1
    added = sorted(set(credits) - set(known) - {""})
    # an ArcGIS Online organization has a name of record; a server has only its services' credit lines
    orgs = _org_names([k for k in added if ".arcgis.com/" in k])
    for key in added:
        name = orgs.get(key) or _publisher_name(credits[key])
        known[key] = {"name": name} if name else {}
    lines = [_PUBLISHERS_HEADER, "publishers:"]
    for key in sorted(known):
        entry = known[key]
        if not entry:
            lines.append(f"  {key}: {{}}")
            continue
        body = yaml.safe_dump({key: entry}, sort_keys=False, allow_unicode=True, width=1000).rstrip("\n")
        lines += ["  " + line for line in body.splitlines()]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n")
    return added


# ---------------------------------------------------------------- the catalog


def _sql_text(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


def function_rows(recipe_paths: list[Path]) -> list[dict[str, Any]]:
    from opendata.docs import _title

    rows = []
    for path in sorted(recipe_paths):
        recipe = load_recipe(path)
        description = (recipe.manifest or {}).get("description") if isinstance(recipe.manifest, dict) else None
        for c in compile_recipe(recipe):
            tags = stream_tags(recipe, c.stream)
            rows.append({
                "kind": "function", "name": c.macro, "title": c.title, "description": description,
                "publisher": _title(recipe), "url": recipe.meta.get("homepage") or None,
                "usage": f"{c.macro}({', '.join(_param_sql(p).replace(chr(34), '') for p in c.params)})",
                "example": example_call(recipe, c), "tags": tags, "bbox": None,
                "license": recipe.meta.get("license") or None, "attribution": recipe.meta.get("attribution") or None,
                "docs": docs_link(recipe, c), "item": None, "service_type": None, "modified": None,
                "terms": search_terms(c.macro, c.title, tags, description,
                                      [(col.name, col.description) for col in c.columns]),
            })
    return rows


def arcgis_rows(services: Path, publishers: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """The snapshot's services whose publisher is listed and not excluded."""
    import duckdb

    con = duckdb.connect()
    cur = con.execute("SELECT * FROM read_parquet(?) ORDER BY publisher, title, service_url", [str(services)])
    cols = [d[0] for d in cur.description]
    rows = []
    for values in cur.fetchall():
        s = dict(zip(cols, values))
        p = publishers.get(s["publisher"])
        if p is None or p.get("exclude") or s["service_url"] in (p.get("skip") or []):
            continue
        name = p.get("name") or s["publisher"]
        tags = [t for t in (s["tags"] or []) if t]
        url = s["service_url"]
        extent = s["extent"]
        bbox = extent if extent and len(extent) == 4 and extent[0] <= extent[2] and extent[1] <= extent[3] else None
        rows.append({
            "kind": "arcgis", "name": None, "title": s["title"], "description": s["description"],
            "publisher": name, "url": url, "usage": f"opendata_arcgis({_sql_text(url)})",
            "example": f"FROM opendata_arcgis({_sql_text(url)}, max_features := 100);", "tags": tags, "bbox": bbox,
            "license": s["license"] or p.get("license"), "attribution": s["attribution"] or p.get("attribution"),
            "docs": ITEM_URL + s["item"] if s["item"] else None, "item": s["item"],
            "service_type": s["service_type"], "modified": s["modified"],
            # a service's words: its title and tags say what it is, its description and publisher a little more
            "terms": search_terms("", s["title"] or "", tags, " ".join(x for x in (s["description"], name) if x), []),
        })
    return rows


def build_catalog(recipe_paths: list[Path], out: Path, services: Path | None = None,
                  publishers: Path | None = None) -> dict[str, int]:
    """Write catalog.parquet; returns its row count by kind. Without a services snapshot, the functions only."""
    import json
    import tempfile

    import duckdb

    rows = function_rows(recipe_paths)
    if services is not None and services.exists():
        rows += arcgis_rows(services, load_publishers(publishers) if publishers else {})
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        lines = Path(tmp) / "rows.jsonl"
        with lines.open("w") as f:
            for r in rows:
                bbox = r.pop("bbox") or (None, None, None, None)
                r["xmin"], r["ymin"], r["xmax"], r["ymax"] = bbox
                r["length"] = round(sum(w for _, w in r["terms"]), 2)
                r["terms"] = [{"term": t, "weight": w} for t, w in r["terms"]]
                r["modified"] = r["modified"].isoformat() if r["modified"] else None
                f.write(json.dumps(r) + "\n")
        columns = {
            **{c: "VARCHAR" for c in ("kind", "name", "title", "description", "publisher", "url", "usage", "example")},
            "tags": "VARCHAR[]", **{c: "VARCHAR" for c in ("license", "attribution", "docs", "item", "service_type")},
            "modified": "TIMESTAMP", "terms": "STRUCT(term VARCHAR, weight FLOAT)[]", "length": "FLOAT",
            **{c: "DOUBLE" for c in ("xmin", "ymin", "xmax", "ymax")},
        }
        # row groups of 10,000: a search reads the terms of every one, the docs page a few columns of each
        duckdb.connect().execute(
            f"COPY (SELECT * FROM read_json(?, format = 'newline_delimited', columns = {columns!r})) "
            f"TO '{out}' (FORMAT parquet, COMPRESSION zstd, ROW_GROUP_SIZE 10000)", [str(lines)])
    counts = collections.Counter(r["kind"] for r in rows)
    counts["publishers"] = len({r["publisher"] for r in rows if r["kind"] == "arcgis"})
    return dict(counts)
