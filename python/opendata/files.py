"""File recipes: a Frictionless Data Package (`datapackage.yaml`) whose resources are files DuckDB reads in place.

Each resource becomes one table macro `<package name>_<resource name>(bbox := NULL)`. Files are read over
https (no credentials, works in DuckDB-Wasm); Parquet reads only the row groups and columns a query needs.

Standard Data Package fields are used as they are: `name` (recipe id), `title`, `homepage`, `licenses`,
`sources`, and per resource `name`, `title`, `description`, `path` (a URL or a list of URLs), `format`,
`dialect` (CSV: `header`, `commentChar`) and `schema.fields`. Ours sit under `opendata:` keys, which the spec allows:

    opendata:                      # on the package
      maintainers: [github-user]
      tests: [{stream: <resource>, config: {bbox: "w,s,e,n"}, min_rows: 5, columns: {geometry: GEOMETRY}}]
    resources:
      - name: hospitals
        opendata:
          bbox_column: bbox        # a GeoParquet bbox covering column: the bbox argument filters on it,
                                   # and Parquet skips row groups outside it. Without one, the bbox
                                   # argument tests the geometry with ST_Intersects (needs spatial, reads all)
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import yaml

from opendata.compiler import Column, CompiledStream, CompileError, Param, Recipe, _ident, _param_sql, _sql_str

SCHEMA = Path(__file__).resolve().parents[2] / "spec" / "frictionless_datapackage_v2.json"
FILENAMES = ("datapackage.yaml", "datapackage.yml", "datapackage.json")

# Table Schema field type -> DuckDB type
_TYPES = {
    "string": "VARCHAR",
    "integer": "BIGINT",
    "number": "DOUBLE",
    "boolean": "BOOLEAN",
    "date": "DATE",
    "datetime": "TIMESTAMP",
    "time": "TIME",
    "year": "INTEGER",
    "object": "JSON",
    "array": "JSON",
    "geojson": "GEOMETRY",
    "any": "VARCHAR",
}
_READERS = {"parquet": "read_parquet", "csv": "read_csv"}


def is_datapackage(path: Path) -> bool:
    return path.name in FILENAMES


def schema() -> dict[str, Any]:
    return json.loads(SCHEMA.read_text())


def load_package(path: Path) -> Recipe:
    pkg = yaml.safe_load(path.read_text())
    name = pkg.get("name")
    if not name or not re.fullmatch(r"[a-z][a-z0-9_]*", name):
        raise CompileError(f"{path}: name must be lower_snake_case (it is the recipe id), got {name!r}")
    ours = pkg.get("opendata") or {}
    licenses = pkg.get("licenses") or []
    sources = pkg.get("sources") or []
    meta = {
        "id": name,
        "homepage": pkg.get("homepage", ""),
        "license": ", ".join(l.get("title") or l.get("name") or l.get("path", "") for l in licenses),
        "attribution": "; ".join(s.get("title", "") for s in sources),
        "maintainers": ours.get("maintainers") or [],
        **({"field_guide": ours["field_guide"]} if ours.get("field_guide") else {}),
        "tags": pkg.get("keywords") or [],  # Data Package keywords are the recipe's tags
        "streams": {r["name"]: {"title": r.get("title", r["name"]), "tags": (r.get("opendata") or {}).get("tags") or []}
                    for r in pkg.get("resources") or []},
        "tests": ours.get("tests") or [],
    }
    return Recipe(path, pkg, meta, kind="datapackage")


def _bbox_coord(macro: str, i: int) -> str:
    """Coordinate i (1-based) of the bbox argument. Constant-folded at plan time, so a bad bbox fails
    before anything is read and a good one is a plain constant the Parquet reader can push down."""
    return (
        f"CAST(CASE WHEN len(string_split(_opendata_bbox(bbox), ',')) = 4 THEN trim(string_split(_opendata_bbox(bbox), ',')[{i}]) "
        f"ELSE error({_sql_str(f'{macro}: bbox must be west,south,east,north')}) END AS DOUBLE)"
    )


def _csv_options(res: dict[str, Any], fmt: str, where: str) -> str:
    """The resource's `dialect` as read_csv options. DuckDB detects the delimiter and quotes itself; what it can't
    is a file without a header row, whose columns are the schema's fields in file order."""
    dialect = res.get("dialect")
    if not dialect:
        return ""
    if fmt != "csv":
        raise CompileError(f"{where}: dialect applies to csv files only")
    unsupported = sorted(set(dialect) - {"header", "commentChar"})
    if unsupported:
        raise CompileError(f"{where}: dialect.{unsupported[0]} is not supported (use header, commentChar)")
    options = ""
    if dialect.get("header") is False:
        names = ", ".join(_sql_str(f["name"]) for f in res["schema"]["fields"])
        options += f", header = false, names = [{names}]"
    if dialect.get("commentChar"):  # chr(): it may be a control character, which SQL text should not hold
        options += f", comment = chr({ord(dialect['commentChar'])})"
    return options


def compile_resource(recipe: Recipe, res: dict[str, Any]) -> CompiledStream:
    rname = res["name"]
    if not re.fullmatch(r"[a-z][a-z0-9_]*", rname):
        raise CompileError(f"{recipe.path}: resource name must be lower_snake_case, got {rname!r}")
    macro = f"{recipe.id}_{rname}"
    fmt = res.get("format") or Path(str(res.get("path", ""))).suffix.lstrip(".")
    if fmt not in _READERS:
        raise CompileError(f"{recipe.path}: {rname}: format {fmt!r} is not supported (use one of {sorted(_READERS)})")
    paths = res.get("path")
    paths = paths if isinstance(paths, list) else [paths]
    for p in paths:
        if not str(p).startswith(("https://", "http://")):
            raise CompileError(f"{recipe.path}: {rname}: path must be an http(s) URL, got {p!r}")
    fields = (res.get("schema") or {}).get("fields") or []
    if not fields:
        raise CompileError(f"{recipe.path}: {rname}: schema.fields is required (it defines the output columns)")

    columns: list[Column] = []
    geometry: str | None = None
    for f in fields:
        ftype = f.get("type", "string")
        if ftype not in _TYPES:
            raise CompileError(f"{recipe.path}: {rname}.{f['name']}: field type {ftype!r} is not supported")
        dtype = _TYPES[ftype]
        if dtype == "GEOMETRY":
            geometry = geometry or f["name"]
            sql = f"_t.{_ident(f['name'])}"  # GeoParquet geometry is read as GEOMETRY already
        else:
            sql = f"_t.{_ident(f['name'])}"
            # Table Schema missingValues: sentinels such as -999 become NULL (only when declared)
            missing = f.get("missingValues", (res.get("schema") or {}).get("missingValues"))
            if missing:
                sql = f"CASE WHEN {sql}::VARCHAR IN ({', '.join(_sql_str(str(m)) for m in missing)}) THEN NULL ELSE {sql} END"
            sql = f"TRY_CAST({sql} AS {dtype})"
        columns.append(Column(f["name"], sql, dtype, f.get("description", "")))

    bbox_column = (res.get("opendata") or {}).get("bbox_column")
    params: list[Param] = []
    where = ""
    needs_spatial = False
    if bbox_column or geometry:
        params.append(Param("bbox", False, None, "west,south,east,north in EPSG:4326, or a GEOMETRY whose bounding box is used; NULL reads everything",
                            {"type": "string", "examples": [t["config"]["bbox"] for t in recipe.meta["tests"]
                                                            if t.get("stream") == rname and "bbox" in (t.get("config") or {})][:1]}))
        w, s, e, n = (_bbox_coord(macro, i) for i in (1, 2, 3, 4))
        if bbox_column:
            b = f"_t.{_ident(bbox_column)}"
            test = f"{b}.xmin <= {e} AND {b}.xmax >= {w} AND {b}.ymin <= {n} AND {b}.ymax >= {s}"
        else:
            test = f"ST_Intersects(_t.{_ident(geometry)}, ST_MakeEnvelope({w}, {s}, {e}, {n}))"
            needs_spatial = True
        where = f"\nWHERE bbox IS NULL OR ({test})"

    reader = _READERS[fmt]
    files = "[" + ", ".join(_sql_str(str(p)) for p in paths) + "]" + _csv_options(res, fmt, f"{recipe.path}: {rname}")
    select = ",\n  ".join(f"{c.sql} AS {_ident(c.name)}" for c in columns)
    signature = ", ".join(_param_sql(p) for p in params)
    sql = (
        f"CREATE OR REPLACE MACRO {_ident(macro)}({signature}) AS TABLE\n"
        f"SELECT\n  {select}\nFROM {reader}({files}) AS _t{where};\n"
    )
    return CompiledStream(
        macro=macro,
        recipe_id=recipe.id,
        stream=rname,
        title=res.get("title", rname),
        params=params,
        columns=columns,
        sql=sql,
        needs_spatial=needs_spatial,
    )


def compile_package(recipe: Recipe) -> list[CompiledStream]:
    resources = recipe.manifest.get("resources") or []
    if not resources:
        raise CompileError(f"{recipe.path}: no resources")
    return [compile_resource(recipe, r) for r in resources]
