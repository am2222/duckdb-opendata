"""catalog.parquet: every function the recipes define, every open data ArcGIS service of the listed publishers, and
every GeoParquet collection of the Portolan catalogs (opendata.portolan).

The recipes are the functions' source of truth. The ArcGIS part has two inputs: catalog/arcgis_publishers.yaml
(committed: which publishers are in the catalog, and any overrides) and a snapshot of their open data services
(arcgis-services.parquet: published as a release asset, not committed, rebuilt from ArcGIS Online). The docs site
serves the result, which opendata_search() and the docs' catalog page read.
"""

from __future__ import annotations

import collections
import json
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


# ---------------------------------------------------------------- the weekly check
#
# Each service of the snapshot is asked for its description (`<url>?f=json`, one request), and the answer is kept in
# the snapshot: `status`, `checked`, `failures` (checks in a row that were not ok) and `last_ok`. The catalog leaves
# out a service the server says can't be read (DROP_NOW), and one that failed two checks in a row: a server that is
# down for a day comes back the next week.

STATUSES = ("ok", "auth", "forbidden", "gone", "no_query", "no_layers", "error", "unreachable")
DROP_NOW = ("auth", "no_query", "no_layers")  # the server answered: this service is not open data that can be queried
CHECK_COLUMNS = {"status": "VARCHAR", "message": "VARCHAR", "checked": "TIMESTAMP", "failures": "INTEGER",
                 "last_ok": "TIMESTAMP"}


def classify(http_status: int | None, body: Any) -> tuple[str, str]:
    """A service's status from its description request: the HTTP status (None when the request didn't complete) and
    the parsed JSON body (None when it isn't JSON). Returns (status, why)."""
    if isinstance(body, dict) and isinstance(body.get("error"), dict):
        code, message = body["error"].get("code"), str(body["error"].get("message") or "")
        if code in (498, 499, 401, 403) or re.search(r"token|not authorized|permission", message, re.I):
            return "auth", f"{code} {message}".strip()
        # "Service X not found" comes with a 400, 404 or 500, as does a server object extension that isn't there
        if re.search(r"not found|does not exist|invalid url", message, re.I):
            return "gone", f"{code} {message}".strip()
        return "error", f"{code} {message}".strip()
    if http_status in (401, 403):  # no ArcGIS answer: a login, or a firewall that may let us in next week
        return "forbidden", f"HTTP {http_status}"
    if http_status in (404, 410):
        return "gone", f"HTTP {http_status}"
    if not isinstance(body, dict):
        return "error", f"HTTP {http_status}" if http_status and http_status >= 400 else "not a JSON answer"
    capabilities = body.get("capabilities")
    if capabilities is not None and "query" not in str(capabilities).lower():
        return "no_query", f"capabilities: {capabilities}"
    if not body.get("layers") and not body.get("tables") and "layers" in body:
        return "no_layers", "no layers"
    return "ok", ""


def _describe(url: str, timeout: float) -> tuple[str, str]:
    import json
    import urllib.error
    import urllib.request

    from opendata.arcgis import USER_AGENT

    import urllib.parse

    # a name with a space or an accent, as some services have, is sent percent-encoded
    quoted = urllib.parse.quote(url, safe=":/%?#[]@!$&'()*+,;=~")
    req = urllib.request.Request(f"{quoted}?f=json", headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status, raw = resp.status, resp.read(2_000_000)
    except urllib.error.HTTPError as e:
        status, raw = e.code, e.read(200_000) if e.fp else b""
    except Exception as e:  # DNS, refused, timeout, TLS: the server didn't answer
        return "unreachable", f"{type(e).__name__}: {e}"[:200]
    try:
        body = json.loads(raw)
    except ValueError:
        body = None
    return classify(status, body)


# A publisher's own server that didn't answer this many requests in a row is given up: its other services aren't
# asked. Never ArcGIS Online's servers: each holds thousands of organizations, and one's slow service says nothing
# about another's.
DOWN_AFTER = 3


NOT_ASKED = "not_asked"  # a service of a given-up server, until the end of the run decides what it means


def _host(url: str) -> str:
    return publisher_key(url).split("/")[0]  # a server: services<N>.arcgis.com is one, whatever the organization


def check_services(services: Path, workers: int = 48, per_host: int = 2, cloud_per_host: int = 8,
                   timeout: float = 15, limit: int | None = None, describe=_describe, log=print) -> collections.Counter:
    """Check every service of the snapshot (or the `limit` least recently checked), and write the results back into
    it. At most `per_host` requests at a time to a publisher's own server, `cloud_per_host` to one of ArcGIS
    Online's (*.arcgis.com, built for many more). A publisher's server that stops answering is given up after
    DOWN_AFTER requests, so a dead one costs a minute, not its every service's timeout. The services it then
    didn't ask fail the check only when their server answered none of this run's requests; when it answered some,
    it was busy, not down, and they are left as they were (and asked first next time)."""
    import concurrent.futures
    import datetime
    import json
    import tempfile
    import threading
    import time

    import duckdb

    con = duckdb.connect()
    con.execute("CREATE TABLE s AS FROM read_parquet(?)", [str(services)])
    for col, typ in CHECK_COLUMNS.items():
        con.execute(f"ALTER TABLE s ADD COLUMN IF NOT EXISTS {col} {typ}")
    urls = [r[0] for r in con.execute(
        f"SELECT service_url FROM s ORDER BY checked NULLS FIRST, service_url {f'LIMIT {int(limit)}' if limit else ''}"
    ).fetchall()]

    gates: dict[str, threading.Semaphore] = {}
    silent: collections.Counter = collections.Counter()  # requests in a row a server didn't answer
    answered: collections.Counter = collections.Counter()  # requests a server answered, whatever the answer
    lock = threading.Lock()

    def one(url: str) -> tuple[str, str, str]:
        host = _host(url)
        cloud = host.endswith(".arcgis.com")
        with lock:
            gate = gates.setdefault(host, threading.Semaphore(cloud_per_host if cloud else per_host))
        with gate:
            if not cloud and silent[host] >= DOWN_AFTER:
                return url, NOT_ASKED, ""
            status, why = describe(url, timeout)
            if status == "error":  # an answer, but a 5xx or a broken one: often gone a few seconds later
                time.sleep(2)
                status, why = describe(url, timeout)
            with lock:
                silent[host] = silent[host] + 1 if status == "unreachable" else 0
                answered[host] += status != "unreachable"
        return url, status, why

    # round-robin by server, so the workers spread over many servers instead of queueing on one
    by_host: dict[str, list[str]] = collections.defaultdict(list)
    for u in urls:
        by_host[_host(u)].append(u)
    queues = list(by_host.values())
    ordered = [q[i] for i in range(max(map(len, queues), default=0)) for q in queues if i < len(q)]

    now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None, microsecond=0)
    counts: collections.Counter = collections.Counter()
    results = []
    started = time.monotonic()
    with concurrent.futures.ThreadPoolExecutor(workers) as pool:
        for i, (url, status, why) in enumerate(pool.map(one, ordered), 1):
            results.append({"service_url": url, "status": status, "message": why or None})
            counts[status] += 1
            if i % 2000 == 0:
                log(f"{i:,} of {len(ordered):,} checked ({time.monotonic() - started:.0f} s): "
                    + ", ".join(f"{n:,} {k}" for k, n in counts.most_common()))

    # the services a given-up server didn't ask: down if it answered nothing at all, else left for next time
    kept = []
    for r in results:
        if r["status"] != NOT_ASKED:
            kept.append(r)
        elif not answered[_host(r["service_url"])]:
            kept.append(r | {"status": "unreachable",
                             "message": f"not asked: the server answered none of the first {DOWN_AFTER} requests"})
    counts = collections.Counter(r["status"] for r in kept)
    if len(kept) < len(results):
        counts["not asked"] = len(results) - len(kept)
    results = kept

    with tempfile.TemporaryDirectory() as tmp:
        lines = Path(tmp) / "checks.jsonl"
        lines.write_text("".join(json.dumps(r) + "\n" for r in results))
        con.execute("CREATE TABLE c AS FROM read_json(?, format = 'newline_delimited', "
                    "columns = {service_url: 'VARCHAR', status: 'VARCHAR', message: 'VARCHAR'})", [str(lines)])
    con.execute("""
        UPDATE s SET status = c.status, message = c.message, checked = ?,
                     failures = CASE WHEN c.status = 'ok' THEN 0 ELSE coalesce(s.failures, 0) + 1 END,
                     last_ok = CASE WHEN c.status = 'ok' THEN ? ELSE s.last_ok END
        FROM c WHERE s.service_url = c.service_url
    """, [now, now])
    tmp_out = services.with_suffix(".tmp.parquet")
    con.execute(f"COPY s TO '{tmp_out}' (FORMAT parquet, COMPRESSION zstd)")
    tmp_out.replace(services)
    log(f"checked {len(ordered):,} services in {time.monotonic() - started:.0f} s: "
        + ", ".join(f"{n:,} {k}" for k, n in counts.most_common()))
    return counts


def readable(service: dict[str, Any]) -> bool:
    """Whether the catalog lists a snapshot row: not checked yet, ok, or failed only once for a reason that can pass."""
    status = service.get("status")
    if status is None or status == "ok":
        return True
    if status in DROP_NOW:
        return False
    return (service.get("failures") or 0) < 2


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
        if p is None or p.get("exclude") or s["service_url"] in (p.get("skip") or []) or not readable(s):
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


def portolan_rows(collections_file: Path, catalogs: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """The Portolan snapshot's collections, less those of excluded catalogs and skipped collections."""
    import duckdb

    from opendata.portolan import browser_link

    cur = duckdb.connect().execute("SELECT * FROM read_parquet(?) ORDER BY publisher, title, collection_url",
                                   [str(collections_file)])
    cols = [d[0] for d in cur.description]
    rows = []
    for values in cur.fetchall():
        c = dict(zip(cols, values))
        entry = catalogs.get(c["catalog_id"]) or {}
        if entry.get("exclude") or c["collection_url"] in (entry.get("skip") or []):
            continue
        url = c["collection_url"]
        tags = [t for t in (c["keywords"] or []) if t]
        extent = c["extent"]
        bbox = extent if extent and len(extent) == 4 else None
        publisher = entry.get("name") or c["publisher"]
        license_ = c["license"] if c["license"] not in (None, "", "other", "proprietary") else None
        rows.append({
            "kind": "portolan", "name": None, "title": c["title"], "description": c["description"],
            "publisher": publisher, "url": url, "usage": f"opendata_portolan({_sql_text(url)})",
            "example": f"FROM opendata_portolan({_sql_text(url)}, max_features := 100);", "tags": tags, "bbox": bbox,
            "license": license_ or entry.get("license") or c["license_url"] or c["license"],
            "attribution": c["producer"] if c["producer"] and c["producer"] != publisher else None,
            # a table (no geometry: statistics, registers) or geometry; snapshots before the flag hold geometry
            "docs": browser_link(url), "item": None,
            "service_type": "GeoParquet" if c.get("geometry", True) is not False else "Table", "modified": c["updated"],
            "terms": search_terms("", c["title"] or "", tags,
                                  " ".join(x for x in (c["description"], publisher, c["catalog_title"]) if x), []),
        })
    return rows


GLOBE_CELL = 0.2  # degrees, as docs/scripts/globe_points.py grids the ArcGIS services
GLOBE_MAX_SPAN = 5  # degrees: a wider extent is a state or a country, with no place to put a dot


def globe_collections(collections_file: Path, catalogs: dict[str, dict[str, Any]], out: Path) -> int:
    """The home page globe's Portolan dots: each cell (GLOBE_CELL degrees) holding the centre of a collection's extent,
    weighted by how many. Tables, and collections as wide as a state or a country, have no place on it."""
    cells: dict[tuple[int, int], int] = {}
    placed = 0
    for row in portolan_rows(collections_file, catalogs):
        b = row["bbox"]
        if row["service_type"] == "Table" or not b or b[2] - b[0] >= GLOBE_MAX_SPAN or b[3] - b[1] >= GLOBE_MAX_SPAN:
            continue
        key = (round((b[0] + b[2]) / 2 / GLOBE_CELL), round((b[1] + b[3]) / 2 / GLOBE_CELL))
        cells[key] = cells.get(key, 0) + 1
        placed += 1
    flat = [v for (x, y), n in sorted(cells.items(), key=lambda c: -c[1]) for v in (x, y, n)]
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"cell": GLOBE_CELL, "collections": placed, "points": flat}, separators=(",", ":")))
    return placed


def build_catalog(recipe_paths: list[Path], out: Path, services: Path | None = None,
                  publishers: Path | None = None, collections_file: Path | None = None,
                  portolan_catalogs: Path | None = None) -> dict[str, int]:
    """Write catalog.parquet; returns its row count by kind. Without the snapshots, the functions only."""
    import json
    import tempfile

    import duckdb

    from opendata.portolan import load_catalogs

    rows = function_rows(recipe_paths)
    if services is not None and services.exists():
        rows += arcgis_rows(services, load_publishers(publishers) if publishers else {})
    if collections_file is not None and collections_file.exists():
        rows += portolan_rows(collections_file, load_catalogs(portolan_catalogs) if portolan_catalogs else {})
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
    counts["portolan_publishers"] = len({r["publisher"] for r in rows if r["kind"] == "portolan"})
    return dict(counts)
