"""`opendata` command line: validate recipes and build the extension's macros."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import jsonschema
import yaml

from opendata import docs, files
from opendata.compiler import (
    AIRBYTE_SCHEMA,
    CompileError,
    _resolve_refs,
    compile_recipe,
    load_recipe,
    macros_header,
)

ROOT = Path(__file__).resolve().parents[2]
RECIPES = ROOT / "recipes"
HEADER = ROOT / "src" / "include" / "opendata_macros.hpp"
DOCS = ROOT / "docs"
PUBLISHERS = ROOT / "catalog" / "arcgis_publishers.yaml"
SERVICES = ROOT / ".cache" / "arcgis-services.parquet"  # the snapshot, downloaded or built (not committed)
COLLECTIONS = ROOT / ".cache" / "portolan-collections.parquet"  # the Portolan snapshot, the same way
PORTOLAN_CATALOGS = ROOT / "catalog" / "portolan_catalogs.yaml"


def _rel(p: Path) -> Path:
    return p.relative_to(ROOT) if p.is_relative_to(ROOT) else p


def recipe_paths() -> list[Path]:
    return sorted(RECIPES.rglob("*.yaml"))


def airbyte_validator() -> jsonschema.Draft7Validator:
    return jsonschema.Draft7Validator(yaml.safe_load(AIRBYTE_SCHEMA.read_text()))


def validate(paths: list[Path]) -> list[str]:
    """Every problem with every recipe: Airbyte schema errors, then compile errors."""
    validators = {"airbyte": airbyte_validator(), "datapackage": jsonschema.Draft7Validator(files.schema())}
    problems = []
    for p in paths:
        manifest = yaml.safe_load(p.read_text())
        if files.is_datapackage(p):
            kind, label, doc = "datapackage", "Data Package schema", manifest
        else:  # Airbyte resolves $ref before validating, so we do too
            kind, label, doc = "airbyte", "Airbyte schema", _resolve_refs(manifest, manifest)
        for err in validators[kind].iter_errors(doc):
            loc = "/".join(str(x) for x in err.absolute_path) or "(root)"
            problems.append(f"{_rel(p)}: {label}: {loc}: {err.message[:300]}")
        try:
            compile_recipe(load_recipe(p))
        except CompileError as e:
            problems.append(f"{_rel(p)}: {e}")
    return problems


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="opendata", description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("validate", help="check recipes against the Airbyte schema and the compiler subset")
    b = sub.add_parser("build", help=f"write the extension's macros, {HEADER.relative_to(ROOT)}")
    b.add_argument("--check", action="store_true", help="fail if the committed header is out of date")
    sub.add_parser("docs", help="write the docs site's reference pages and catalog (not committed)")
    cat = sub.add_parser("catalog", help="write catalog.parquet: every function, and the open data ArcGIS services of "
                         f"the publishers in {PUBLISHERS.relative_to(ROOT)}")
    cat.add_argument("--services", default=str(SERVICES), help="the services snapshot (`opendata arcgis snapshot`, or "
                     f"the release asset); without it, functions only (default: {SERVICES.relative_to(ROOT)})")
    cat.add_argument("--collections", default=str(COLLECTIONS), help="the Portolan collections snapshot (`opendata "
                     "portolan snapshot`, or the release asset); without it, no Portolan collections (default: "
                     f"{COLLECTIONS.relative_to(ROOT)})")
    cat.add_argument("-o", "--out", default=str(DOCS / "public" / "catalog.parquet"),
                     help="where to write it (default: docs/public/catalog.parquet)")
    pt = sub.add_parser("portolan", help="the Portolan catalogs' GeoParquet collections, for the catalog")
    ptsub = pt.add_subparsers(dest="portolan_cmd", required=True)
    ps = ptsub.add_parser("snapshot", help="walk the Portolan registry's catalogs and those in "
                          f"{PORTOLAN_CATALOGS.relative_to(ROOT)} to their collections, and write one row per "
                          "collection with a GeoParquet")
    ps.add_argument("-o", "--out", default=str(COLLECTIONS), help=f"default: {COLLECTIONS.relative_to(ROOT)}")
    ps.add_argument("--no-registry", action="store_true", help=f"only the catalogs in {PORTOLAN_CATALOGS.name}")
    ps.add_argument("--workers", type=int, default=32, help="requests at a time, at most 8 to one server (default 32)")
    g = sub.add_parser("arcgis", help="generate recipes from ArcGIS REST services")
    gsub = g.add_subparsers(dest="arcgis_cmd", required=True)
    add = gsub.add_parser("add", help="write a recipe with one function per feature layer of a service")
    add.add_argument("url", help="a MapServer/FeatureServer URL (or one of its layers)")
    add.add_argument("--id", required=True, help="recipe id: functions are named <id>_<layer>")
    add.add_argument("--test-bbox", required=True, help="w,s,e,n: where the live tests query")
    add.add_argument("--layers", help="comma-separated layer ids (default: every feature layer)")
    add.add_argument("--out", help="recipe path (default: recipes/<id>.yaml)")
    add.add_argument("--function", help="the function's name, for a service with one layer (default: <id>_<layer>); "
                     "it must start with the id")
    add.add_argument("--volatile", action="store_true",
                     help="the layers' features come and go (current warnings, active fires): tests check the query "
                          "runs, not a row count")
    add.add_argument("--tags", help="comma-separated tags; the first is the recipe's category, e.g. environment,wildlife")
    se = gsub.add_parser("search", help="find public Feature and Map Services on ArcGIS Online (cities, counties, "
                         "states and agencies list theirs there) and print the `arcgis add` line for each",
                         description="Searches ArcGIS Online's public items. A service on an agency's own server that "
                                     "is not listed there won't be found: browse its /arcgis/rest/services instead.")
    se.add_argument("query", help='words to match, ArcGIS search syntax: parcels, "fire hydrants", zoning AND tags:city')
    se.add_argument("--bbox", help="w,s,e,n: only services whose extent overlaps it; write --bbox=-79,35.7,-78.5,36")
    se.add_argument("--owner", help="only this ArcGIS Online account, e.g. nconemap")
    se.add_argument("--type", choices=["all", "feature", "map"], default="all", help="service type (default: all)")
    se.add_argument("--limit", type=int, default=20, help="services to list (default: 20)")
    se.add_argument("--popular", action="store_true", help="most viewed first, instead of best match")
    se.add_argument("--check", action="store_true", help="fetch each service: keep only those that answer and can be "
                    "queried (one request per result)")
    se.add_argument("--json", action="store_true", help="print JSON lines instead of text")
    hv = gsub.add_parser("harvest", help="list every public Feature and Map Service on ArcGIS Online: one JSON "
                         "lines file per month created, then one Parquet file",
                         description="The search returns at most 10,000 results per query, so each month is split "
                                     "by creation time until every part fits. A month already written is skipped: "
                                     "run it again to resume or to refresh the current month.")
    hv.add_argument("out", help="directory for the <YYYY-MM>.jsonl files")
    hv.add_argument("--from", dest="first", default="2012-01", help="first month, YYYY-MM (default: 2012-01)")
    hv.add_argument("--to", dest="last", help="last month, YYYY-MM (default: this month)")
    hv.add_argument("--bbox", help="w,s,e,n: only services whose extent overlaps it; write --bbox=-125,24,-66,50")
    hv.add_argument("--type", choices=["all", "feature", "map"], default="all", help="service type (default: all)")
    hv.add_argument("--pause", type=float, default=0.5, help="seconds between requests (default: 0.5)")
    hv.add_argument("--parquet", help="then merge every month into this Parquet file, one row per item")
    hv.add_argument("--no-hub", action="store_true", help="skip the ArcGIS Hub pass that sets open_data (items "
                    "organizations publish on their open data sites)")
    sn = gsub.add_parser("snapshot", help="the catalog's services snapshot from a harvest Parquet file "
                         "(`arcgis harvest --parquet`), and any new publishers added to "
                         f"{PUBLISHERS.relative_to(ROOT)}")
    sn.add_argument("harvest", help="the harvest's Parquet file, one row per item, with open_data")
    sn.add_argument("-o", "--out", default=str(SERVICES), help=f"default: {SERVICES.relative_to(ROOT)}")
    ck = gsub.add_parser("check", help="ask each service of the snapshot whether it still answers, and keep the result "
                         "in the snapshot: the catalog leaves out the ones that can't be read",
                         description="One request per service (<url>?f=json), at most --per-host at a time to one "
                                     "server. A service is left out of the catalog when its server says it needs a "
                                     "login or can't be queried, or when it failed two checks in a row.")
    ck.add_argument("services", nargs="?", default=str(SERVICES), help=f"default: {SERVICES.relative_to(ROOT)}")
    ck.add_argument("--workers", type=int, default=48, help="requests at once, across servers (default: 48)")
    ck.add_argument("--per-host", type=int, default=2, help="requests at once to a publisher's server (default: 2)")
    ck.add_argument("--cloud-per-host", type=int, default=8,
                    help="requests at once to one of ArcGIS Online's servers, *.arcgis.com (default: 8)")
    ck.add_argument("--timeout", type=float, default=15, help="seconds to wait for an answer (default: 15)")
    ck.add_argument("--limit", type=int, help="check only this many, the least recently checked first")
    sy = gsub.add_parser("sync", help="re-read the services of generated recipes and rewrite them")
    sy.add_argument("paths", nargs="*", help="recipes to sync (default: every generated recipe)")
    args = ap.parse_args(argv)

    if args.cmd == "arcgis":
        return arcgis_main(args)
    if args.cmd == "portolan":
        from opendata import portolan

        out = Path(args.out)
        n = portolan.snapshot(out, PORTOLAN_CATALOGS, registry=None if args.no_registry else portolan.REGISTRY,
                              workers=args.workers)
        print(f"wrote {_rel(out)}: {n:,} collections")
        return 0 if n else 1
    if args.cmd == "catalog":
        from opendata import catalog

        services = Path(args.services)
        if not services.exists():
            print(f"no services snapshot at {_rel(services)}: the catalog has the functions only", file=sys.stderr)
        collections = Path(args.collections)
        if not collections.exists():
            print(f"no Portolan snapshot at {_rel(collections)}: the catalog has no Portolan collections",
                  file=sys.stderr)
        counts = catalog.build_catalog(recipe_paths(), Path(args.out), services, PUBLISHERS, collections,
                                       PORTOLAN_CATALOGS)
        print(f"wrote {_rel(Path(args.out))}: " + ", ".join(f"{n} {kind}" for kind, n in sorted(counts.items())))
        if collections.exists():
            from opendata.portolan import load_catalogs

            globe = DOCS / "public" / "globe" / "collections.json"
            placed = catalog.globe_collections(collections, load_catalogs(PORTOLAN_CATALOGS), globe)
            print(f"wrote {_rel(globe)}: {placed} collections on the globe")
        # what the catalog page says before it opens catalog.parquet
        summary = DOCS / ".vitepress" / "catalog-arcgis.json"
        summary.write_text(json.dumps({"services": counts.get("arcgis", 0), "publishers": counts.get("publishers", 0),
                                       "collections": counts.get("portolan", 0),
                                       "collection_publishers": counts.get("portolan_publishers", 0)}) + "\n")
        return 0

    problems = validate(recipe_paths())
    if problems:
        print("\n".join(problems), file=sys.stderr)
        return 1
    if args.cmd == "validate":
        print(f"{len(recipe_paths())} recipes OK")
        return 0
    if args.cmd == "docs":
        outputs = {DOCS / rel: text for rel, text in docs.build_pages(recipe_paths(), ROOT).items()}
        # a page of a recipe that no longer exists
        orphans = sorted(set((DOCS / "sources").glob("*.md")) - set(outputs))
    else:
        outputs = {HEADER: macros_header(recipe_paths())}
        orphans = []
    if getattr(args, "check", False):
        stale = [p for p, text in outputs.items() if not p.exists() or p.read_text() != text]
        if stale:
            print(f"out of date: {', '.join(str(p.relative_to(ROOT)) for p in stale)}: run `uv run opendata build`", file=sys.stderr)
            return 1
        print("generated files up to date")
        return 0
    written = 0
    for path, text in outputs.items():
        if path.exists() and path.read_text() == text:
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        written += 1
        print(f"wrote {path.relative_to(ROOT)}")
    for path in orphans:
        path.unlink()
        print(f"removed {path.relative_to(ROOT)}")
    if not written and not orphans:
        print("generated files up to date")
    return 0


def _bbox(text: str) -> list[float]:
    parts = [float(x) for x in text.split(",")]
    if len(parts) != 4:
        raise SystemExit("a bbox needs w,s,e,n, e.g. --bbox=-79.0,35.7,-78.5,36.0 (with = when it starts with -)")
    return parts


def arcgis_main(args: argparse.Namespace) -> int:
    from opendata import arcgis

    if args.arcgis_cmd == "search":
        return arcgis_search(args)
    if args.arcgis_cmd == "harvest":
        return arcgis_harvest(args)
    if args.arcgis_cmd == "snapshot":
        from opendata import catalog

        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        print(f"wrote {_rel(out)}: {catalog.snapshot(Path(args.harvest), out)} services")
        added = catalog.update_publishers(PUBLISHERS, out)
        print(f"{_rel(PUBLISHERS)}: {len(added)} new publishers")
        return 0
    if args.arcgis_cmd == "check":
        from opendata import catalog

        counts = catalog.check_services(Path(args.services), workers=args.workers, per_host=args.per_host,
                                        cloud_per_host=args.cloud_per_host, timeout=args.timeout, limit=args.limit)
        return 0 if counts.get("ok") else 1  # nothing answered: the runner's network, not the services
    if args.arcgis_cmd == "add":
        service = arcgis.service_url(args.url)
        only = [int(x) for x in args.layers.split(",")] if args.layers else None
        path = Path(args.out) if args.out else RECIPES / f"{args.id}.yaml"
        keep = yaml.safe_load(path.read_text())["metadata"]["opendata"] if path.exists() else {}
        if args.tags:
            keep["tags"] = [t.strip() for t in args.tags.split(",") if t.strip()]
        if args.volatile:
            keep["generator"] = {**(keep.get("generator") or {}), "volatile": True}
        recipe = arcgis.build_recipe(service, args.id, _bbox(args.test_bbox), only, keep)
        if args.function:
            streams = recipe["metadata"]["opendata"]["streams"]
            if len(streams) != 1:
                sys.exit(f"opendata arcgis add: --function names one function, but the service has {len(streams)} layers: pick one with --layers")
            next(iter(streams.values()))["function"] = args.function
        print(f"{path}: {arcgis.write(path, recipe)}")
        return 0

    paths = [Path(p) for p in args.paths] or recipe_paths()
    failed = 0
    for path in paths:
        old = yaml.safe_load(path.read_text())
        meta = (old.get("metadata") or {}).get("opendata") or {}  # a Data Package has no metadata.opendata
        gen = meta.get("generator") or {}
        if gen.get("type") != "arcgis":
            continue
        only = None if gen.get("layers") in (None, "all") else list(gen["layers"])
        try:
            recipe = arcgis.build_recipe(gen["url"], meta["id"], list(gen["test_bbox"]), only, meta)
        except arcgis.ArcGISError as e:  # one service down must not stop the others
            print(f"{path}: FAILED: {e}", file=sys.stderr)
            failed += 1
            continue
        print(f"{path}: {arcgis.write(path, recipe)}")
    return 1 if failed else 0


def arcgis_harvest(args: argparse.Namespace) -> int:
    import datetime as dt

    import duckdb

    from opendata import arcgis

    out = Path(args.out)
    last = args.last or dt.date.today().strftime("%Y-%m")
    bbox = _bbox(args.bbox) if args.bbox else None
    n = arcgis.harvest(out, args.first, last, bbox, args.type, args.pause)
    print(f"{n} services written to {out}", file=sys.stderr)
    if not args.no_hub:
        n = arcgis.harvest_hub(out, args.first, last, bbox, args.type, args.pause)
        print(f"{n} open data services listed in {out / 'hub'}", file=sys.stderr)
    if args.parquet:
        files = str(out / "*.jsonl").replace("'", "''")
        hub_files = sorted((out / "hub").glob("*.txt")) if (out / "hub").is_dir() else []
        hub_ids = "[" + ", ".join("'" + str(p).replace("'", "''") + "'" for p in hub_files) + "]"
        open_data = (f"id IN (SELECT column0 FROM read_csv({hub_ids}, header = false, columns = {{'column0': 'VARCHAR'}}))"
                     if hub_files else "NULL::BOOLEAN")
        target = args.parquet.replace("'", "''")
        con = duckdb.connect()
        con.execute(f"""
            COPY (
                SELECT * REPLACE (make_timestamp(created * 1000) AS created, make_timestamp(modified * 1000) AS modified),
                       {open_data} AS open_data
                FROM read_json('{files}', format = 'newline_delimited', union_by_name = true, columns = {{
                    id: 'VARCHAR', title: 'VARCHAR', owner: 'VARCHAR', orgId: 'VARCHAR', type: 'VARCHAR',
                    url: 'VARCHAR', created: 'BIGINT', modified: 'BIGINT', numViews: 'BIGINT', tags: 'VARCHAR[]',
                    service_url: 'VARCHAR', tiles: 'BOOLEAN', extent: 'DOUBLE[]', credits: 'VARCHAR',
                    license: 'VARCHAR', snippet: 'VARCHAR'}})
                QUALIFY row_number() OVER (PARTITION BY id ORDER BY modified DESC) = 1
                ORDER BY created
            ) TO '{target}' (FORMAT parquet, COMPRESSION zstd)""")
        rows, services, opened = con.execute(
            f"SELECT count(*), count(DISTINCT lower(service_url)), count(*) FILTER (open_data) FROM '{target}'").fetchone()
        print(f"{args.parquet}: {rows} items, {services} distinct services, {opened} open data", file=sys.stderr)
    return 0


def arcgis_search(args: argparse.Namespace) -> int:
    import json
    from dataclasses import asdict

    from opendata import arcgis

    total, hits = arcgis.search(args.query, _bbox(args.bbox) if args.bbox else None, args.owner, args.type,
                                args.limit, "numViews" if args.popular else None)
    known = arcgis.known_services(recipe_paths())
    shown = 0
    for hit in hits:
        if args.check:
            hit.status = arcgis.check(hit)
            if hit.status != "ok":
                print(f"skipped {hit.url}: {hit.status}", file=sys.stderr)
                continue
        recipe = known.get(arcgis.service_url(hit.url).lower())
        shown += 1
        if args.json:
            print(json.dumps({**asdict(hit), "recipe": str(recipe.relative_to(ROOT)) if recipe else None,
                              "add": arcgis.add_command(hit)}))
            continue
        print(f"{hit.title}\n  {hit.type}, {hit.owner}, {hit.views:,} views")
        for label, text in (("credits", hit.credits), ("license", hit.license), ("about", hit.snippet)):
            if text:
                print(f"  {label}: {text}")
        print(f"  {hit.url}")
        print(f"  already a recipe: {recipe.relative_to(ROOT)}" if recipe else f"  {arcgis.add_command(hit)}")
        print()
    if not args.json:
        print(f"{shown} of {total:,} matching items", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
