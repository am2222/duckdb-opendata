"""`opendata` command line: validate recipes and build the SQL bundle."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import jsonschema
import yaml

from opendata import docs, files
from opendata.compiler import (
    AIRBYTE_SCHEMA,
    CompileError,
    _resolve_refs,
    build_bundle,
    compile_recipe,
    load_recipe,
    macros_header,
)

ROOT = Path(__file__).resolve().parents[2]
RECIPES = ROOT / "recipes"
BUNDLE = ROOT / "dist" / "opendata.sql"
HEADER = ROOT / "src" / "include" / "opendata_macros.hpp"
DOCS = ROOT / "docs"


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
    b = sub.add_parser("build", help=f"write {BUNDLE.relative_to(ROOT)} and the extension header")
    b.add_argument("--check", action="store_true", help="fail if the committed bundle is out of date")
    sub.add_parser("docs", help="write the docs site's reference pages and catalog (not committed)")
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
    sy = gsub.add_parser("sync", help="re-read the services of generated recipes and rewrite them")
    sy.add_argument("paths", nargs="*", help="recipes to sync (default: every generated recipe)")
    args = ap.parse_args(argv)

    if args.cmd == "arcgis":
        return arcgis_main(args)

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
        outputs = {BUNDLE: build_bundle(recipe_paths()), HEADER: macros_header(recipe_paths())}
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
        raise SystemExit("--test-bbox needs w,s,e,n")
    return parts


def arcgis_main(args: argparse.Namespace) -> int:
    from opendata import arcgis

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


if __name__ == "__main__":
    sys.exit(main())
