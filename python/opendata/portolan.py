"""Portolan catalogs: the GeoParquet collections the catalog (catalog.parquet, opendata_search) lists, and that
opendata_portolan reads.

A Portolan catalog is a static STAC catalog of cloud-native files (https://spec.portolan-sdi.org/): a catalog.json
links to sub-catalogs and collections, and a collection.json to its GeoParquet (and PMTiles, COG...). The catalogs come
from two places: the Portolan registry (https://registry.portolan-sdi.org/), and catalog/portolan_catalogs.yaml, the
ones we add ourselves and our overrides of the registry's. `opendata portolan snapshot` walks every catalog to its
collections and keeps those with a GeoParquet: one row each, published as a release asset like the ArcGIS services'.
"""

from __future__ import annotations

import collections
import concurrent.futures
import json
import threading
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

import yaml

REGISTRY = "https://registry.portolan-sdi.org/v0.1/catalogs.parquet"
SNAPSHOT_RELEASE = "portolan-catalog"
SNAPSHOT_NAME = "portolan-collections.parquet"
BROWSER = "https://browser.portolan-sdi.org/"
SKIP_STATUSES = ("removed", "deprecated")  # the registry's: a catalog that is gone, or replaced by another
MAX_DEPTH = 8  # catalog.json -> ... -> collection.json: no catalog seen nests deeper than 4
# keywords that name a format or a place in the tree, not what the data is
FORMAT_WORDS = {"geoparquet", "parquet", "pmtiles", "cog", "stac", "portolan", "geojson", "vector", "raster"}

COLUMNS = {
    "collection_url": "VARCHAR", "data_url": "VARCHAR", "title": "VARCHAR", "description": "VARCHAR",
    "keywords": "VARCHAR[]", "license": "VARCHAR", "license_url": "VARCHAR", "producer": "VARCHAR",
    "publisher": "VARCHAR", "catalog_id": "VARCHAR", "catalog_title": "VARCHAR", "catalog_url": "VARCHAR",
    "catalog_kind": "VARCHAR", "extent": "DOUBLE[]", "crs": "VARCHAR", "size": "BIGINT", "pmtiles_url": "VARCHAR",
    "thumbnail_url": "VARCHAR", "updated": "TIMESTAMP", "geometry": "BOOLEAN",
}

_HEADER = """\
# Portolan catalogs (https://spec.portolan-sdi.org/) whose GeoParquet collections are in the catalog
# (catalog.parquet, opendata_search) beside the Portolan registry's (https://registry.portolan-sdi.org/).
#
# An entry is a catalog we add (it has a `url`: its root catalog.json), or the registry id of one of the registry's
# catalogs, to change how it is listed. Each entry may set:
#   url:          the root catalog.json, for a catalog the registry doesn't list
#   name:         who publishes, as the catalog shows it (else the collections' producer, or the catalog's title)
#   exclude:      true leaves the catalog out
#   license:      the license of every collection, where a collection doesn't say
#   skip:         collection URLs (collection.json) to leave out
"""


def resolve(base: str, href: str) -> str:
    """An href, relative to the JSON document it is in."""
    return urllib.parse.urljoin(base, href)


def is_parquet(asset: dict[str, Any]) -> bool:
    href = str(asset.get("href") or "").split("?")[0].lower()
    return "parquet" in str(asset.get("type") or "").lower() or href.endswith(".parquet")


def data_asset(collection: dict[str, Any]) -> tuple[str, dict[str, Any]] | None:
    """The collection's GeoParquet, as opendata_portolan picks it: the asset called `data`, else the one GeoParquet with
    the data role, else the one GeoParquet. None when there is none, or several to choose from."""
    assets = {k: a for k, a in (collection.get("assets") or {}).items() if isinstance(a, dict) and is_parquet(a)}
    if "data" in assets:
        return "data", assets["data"]
    with_role = {k: a for k, a in assets.items() if "data" in (a.get("roles") or [])}
    candidates = with_role or assets
    return next(iter(candidates.items())) if len(candidates) == 1 else None


def _lonlat_bbox(collection: dict[str, Any]) -> list[float] | None:
    try:
        b = [float(v) for v in collection["extent"]["spatial"]["bbox"][0][:4]]
    except (KeyError, IndexError, TypeError, ValueError):
        return None
    ok = -180 <= b[0] <= b[2] <= 180 and -90 <= b[1] <= b[3] <= 90
    return b if ok else None


def _producer(collection: dict[str, Any]) -> str | None:
    # a template's placeholder ("TODO: Add value") names no one
    providers = [p for p in collection.get("providers") or [] if isinstance(p, dict) and p.get("name")
                 and not str(p["name"]).upper().startswith(("TODO", "TBD", "FIXME"))]
    for role in ("producer", "licensor"):
        for p in providers:
            if role in (p.get("roles") or []):
                return str(p["name"])
    return str(providers[0]["name"]) if providers else None


WORLD = [-180.0, -90.0, 180.0, 90.0]


def has_geometry(collection: dict[str, Any]) -> bool:
    """False for a table: its columns listed (the table extension), none of them a geometry, and the whole world for
    an extent. A collection that lists its columns but has a real extent keeps its geometry: some leave it out."""
    columns = collection.get("table:columns")
    if not isinstance(columns, list) or not columns:
        return True
    for c in columns:
        if isinstance(c, dict) and any("geom" in str(c.get(k) or "").lower() for k in ("name", "type")):
            return True
    try:
        return [float(v) for v in collection["extent"]["spatial"]["bbox"][0][:4]] != WORLD
    except (KeyError, IndexError, TypeError, ValueError):
        return True


def collection_row(url: str, collection: dict[str, Any]) -> dict[str, Any] | None:
    """A snapshot row for a collection with a GeoParquet, or None."""
    found = data_asset(collection)
    if not found:
        return None
    _, data = found
    assets = [a for a in (collection.get("assets") or {}).values() if isinstance(a, dict)]
    pmtiles = next((a for a in assets if "pmtiles" in str(a.get("type") or "").lower()), None)
    thumbnail = next((a for a in assets if "thumbnail" in (a.get("roles") or [])), None)
    license_link = next((x for x in collection.get("links") or [] if isinstance(x, dict) and x.get("rel") == "license"),
                        None)
    keywords = [str(k) for k in collection.get("keywords") or [] if isinstance(k, str)]
    keywords = list(dict.fromkeys(k for k in keywords if k.lower() not in FORMAT_WORDS))
    size = data.get("file:size")
    geometry = has_geometry(collection)
    return {
        "collection_url": url, "data_url": resolve(url, str(data["href"])),
        "title": str(collection.get("title") or collection.get("id") or ""),
        "description": (str(collection.get("description") or "")[:2000] or None),
        "keywords": keywords, "license": collection.get("license") or None,
        "license_url": resolve(url, license_link["href"]) if license_link and license_link.get("href") else None,
        # a table has no area: the whole world it gives would put it in every search by bbox
        "producer": _producer(collection), "extent": _lonlat_bbox(collection) if geometry else None,
        "crs": data.get("proj:code") or collection.get("proj:code") or None,
        "size": int(size) if isinstance(size, (int, float)) else None,
        "pmtiles_url": resolve(url, pmtiles["href"]) if pmtiles and pmtiles.get("href") else None,
        "thumbnail_url": resolve(url, thumbnail["href"]) if thumbnail and thumbnail.get("href") else None,
        "updated": data.get("updated") or collection.get("updated") or None,
        "geometry": geometry,
    }


def _get_json(url: str, timeout: float) -> Any:
    from opendata.arcgis import USER_AGENT

    req = urllib.request.Request(urllib.parse.quote(url, safe=":/%?#[]@!$&'()*+,;=~"),
                                 headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read(20_000_000))


def load_catalogs(path: Path) -> dict[str, dict[str, Any]]:
    if not path.exists():
        return {}
    doc = yaml.safe_load(path.read_text()) or {}
    return {str(k): (v or {}) for k, v in (doc.get("catalogs") or {}).items()}


def registry_catalogs(registry: str = REGISTRY) -> list[dict[str, Any]]:
    """The registry's catalogs that are still there: id, url, title, kind (official or mirror), producer."""
    import duckdb

    con = duckdb.connect()
    con.execute("INSTALL httpfs; LOAD httpfs")
    rows = con.execute(f"""
        SELECT "portolan_registry:id", href, title, "portolan_registry:kind", "portolan_registry:status",
               "portolan_registry:producers"
        FROM read_parquet(?)""", [registry]).fetchall()
    out = []
    for cid, href, title, kind, status, producers in rows:
        if status in SKIP_STATUSES or not href:
            continue
        names = [p["name"] for p in producers or [] if p and p.get("name")]
        out.append({"id": cid, "url": href, "title": title, "kind": kind, "producer": names[0] if names else None})
    return out


def crawl(roots: list[dict[str, Any]], workers: int = 32, per_host: int = 8, timeout: float = 20,
          get=_get_json, log=print) -> tuple[list[dict[str, Any]], collections.Counter]:
    """Walk each root catalog's tree to its collections; one row per collection with a GeoParquet. A document that
    can't be read is left out with what is under it: the next snapshot tries again."""
    gates: dict[str, threading.Semaphore] = {}
    lock = threading.Lock()
    seen: set[str] = set()
    rows: list[dict[str, Any]] = []
    counts: collections.Counter = collections.Counter()

    def fetch(url: str) -> Any:
        host = urllib.parse.urlsplit(url).netloc
        with lock:
            gate = gates.setdefault(host, threading.Semaphore(per_host))
        with gate:
            return get(url, timeout)

    def visit(root: dict[str, Any], url: str, depth: int) -> list[tuple[dict[str, Any], str, int]]:
        try:
            doc = fetch(url)
        except (urllib.error.URLError, TimeoutError, ValueError, OSError) as e:
            with lock:
                counts["unreadable"] += 1
                if depth == 0:
                    log(f"{root['id']}: {url} can't be read ({type(e).__name__}: {str(e)[:120]})")
            return []
        if not isinstance(doc, dict):
            return []
        if doc.get("type") == "Collection" or isinstance(doc.get("assets"), dict) and doc.get("extent"):
            row = collection_row(url, doc)
            with lock:
                counts["collections"] += 1
                if row:
                    rows.append({**row, "catalog_id": root["id"], "catalog_title": root.get("title"),
                                 "catalog_url": root["url"], "catalog_kind": root.get("kind"),
                                 # who publishes: ours, else the registry's (curated), else the collection's
                                 "publisher": root.get("name") or root.get("producer") or row["producer"]
                                 or root.get("title") or root["id"]})
                    counts["geoparquet"] += 1
            # A collection is a leaf: what it links to as children are its partitions (catalogs of raster items, one
            # per tile or year), thousands of documents with no collection under them
            return []
        if depth == 0 and doc.get("title") and not root.get("title"):
            root["title"] = doc["title"]
        children = []
        for link in doc.get("links") or []:
            if isinstance(link, dict) and link.get("rel") == "child" and link.get("href"):
                child = resolve(url, link["href"])
                with lock:
                    if child in seen or depth + 1 > MAX_DEPTH:
                        continue
                    seen.add(child)
                children.append((root, child, depth + 1))
        return children

    with concurrent.futures.ThreadPoolExecutor(workers) as pool:
        pending = set()
        for root in roots:
            seen.add(root["url"])
            pending.add(pool.submit(visit, root, root["url"], 0))
        done_count = 0
        while pending:
            done, pending = concurrent.futures.wait(pending, return_when=concurrent.futures.FIRST_COMPLETED)
            for f in done:
                done_count += 1
                for job in f.result():
                    pending.add(pool.submit(visit, *job))
                if done_count % 2000 == 0:
                    log(f"{done_count:,} documents read: {counts['geoparquet']:,} collections with a GeoParquet")
    return rows, counts


def snapshot(out: Path, catalogs_file: Path, registry: str | None = REGISTRY, log=print, **crawl_args) -> int:
    """Write the snapshot: every collection with a GeoParquet of the registry's catalogs and ours."""
    import datetime
    import tempfile

    import duckdb

    ours = load_catalogs(catalogs_file)
    roots: dict[str, dict[str, Any]] = {}
    if registry:
        for r in registry_catalogs(registry):
            roots[r["id"]] = r
    for cid, entry in ours.items():
        if entry.get("url"):
            roots[cid] = {"id": cid, "url": entry["url"], "title": entry.get("title"), "kind": "listed",
                          "producer": None}
        if cid in roots and entry.get("name"):
            roots[cid]["name"] = entry["name"]
    roots = {cid: r for cid, r in roots.items() if not ours.get(cid, {}).get("exclude")}
    log(f"{len(roots)} catalogs: {sum(1 for c in ours if ours[c].get('url'))} from {catalogs_file.name}, "
        "the others from the registry")
    rows, counts = crawl(list(roots.values()), log=log, **crawl_args)
    # one row per collection: a catalog listed twice (or two catalogs sharing a collection) keeps the first
    rows = list({r["collection_url"]: r for r in sorted(rows, key=lambda r: (r["catalog_id"], r["collection_url"]))}
                .values())
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        lines = Path(tmp) / "rows.jsonl"
        lines.write_text("".join(json.dumps(r, default=str) + "\n" for r in rows))
        checked = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None, microsecond=0)
        duckdb.connect().execute(
            f"COPY (SELECT *, ?::TIMESTAMP AS checked FROM read_json(?, format = 'newline_delimited', "
            f"columns = {COLUMNS!r}) ORDER BY catalog_id, collection_url) "
            f"TO '{out}' (FORMAT parquet, COMPRESSION zstd)", [checked, str(lines)])
    log(f"{counts['collections']:,} collections read, {len(rows):,} with a GeoParquet; "
        f"{counts['unreadable']:,} documents couldn't be read")
    return len(rows)


def browser_link(url: str) -> str | None:
    """A catalog or collection in the Portolan data browser, which links them without their https://."""
    if not url.startswith("https://"):
        return None
    return BROWSER + "#/external/" + url.removeprefix("https://")
