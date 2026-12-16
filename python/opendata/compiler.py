"""Compile Airbyte declarative manifests (recipes) into DuckDB table macros.

A recipe is a valid Airbyte low-code manifest. This compiler supports a subset of
its components (see spec/SUBSET.md) and refuses anything else with a clear error,
so a recipe never compiles to SQL that silently does less than the manifest says.

Every stream becomes one table macro, `<recipe id>_<stream name>`:

- each `config[...]` the stream reads becomes a macro parameter: required ones
  are positional, optional ones named with the spec's default (or NULL, which
  drops the request parameter from the URL);
- pages are fetched in a recursive CTE with the extension's `opendata_http_get`, because
  `read_json` only takes constant URLs and so cannot follow pagination;
- columns come from the stream's inline JSON schema.
"""

from __future__ import annotations

import copy
import functools
import math
import re
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any
from urllib.parse import quote

import yaml

AIRBYTE_SCHEMA = Path(__file__).resolve().parents[2] / "spec" / "airbyte_declarative_component_schema.yaml"

# Interpolation forms we can translate: {{ config['x'] }}, {{ config.x }}, {{ parameters['x'] }}, {{ parameters.x }}
_REF = re.compile(r"\{\{\s*(config|parameters)(?:\[\s*['\"]([A-Za-z_][\w]*)['\"]\s*\]|\.([A-Za-z_]\w*))\s*\}\}")
_ANY_JINJA = re.compile(r"\{\{.*?\}\}|\{%.*?%\}")
_IN_RESPONSE = re.compile(r"^\{\{\s*['\"]([\w.-]+)['\"]\s+in\s+response\s*\}\}$")

_JSON_TO_DUCKDB = {"string": "VARCHAR", "integer": "BIGINT", "number": "DOUBLE", "boolean": "BOOLEAN"}


class CompileError(ValueError):
    pass


# What compiled SQL may call in the extension, the extension's OPENDATA_RUNTIME (src/opendata_extension.cpp):
# 1: opendata_http_get(url); 2: opendata_http_get(url, headers) and opendata_http(method, url, headers, body);
# 3: opendata_bbox(geometry), so a bbox argument can be a GEOMETRY (an older extension takes only text).
# A recipe file is published per runtime (recipes-r<N>.sql), holding the streams that runtime can run.
RUNTIME = 3
DOCS_URL = "https://am2222.github.io/duckdb-opendata"


@dataclass
class Param:
    name: str
    required: bool
    default: Any = None
    description: str = ""
    schema: dict[str, Any] = field(default_factory=dict)  # its JSON Schema (type, minimum, enum, examples)


@dataclass
class Column:
    name: str
    sql: str  # expression over the record `_r`
    type: str  # DuckDB type
    description: str = ""


@dataclass
class CompiledStream:
    macro: str
    recipe_id: str
    stream: str
    title: str
    params: list[Param]
    columns: list[Column]
    sql: str
    needs_spatial: bool = False
    # how the credential argument is sent: {"param", "into": header | bearer | query, "name", "scope"}
    auth: dict[str, str] | None = None
    # the extension runtime its SQL needs (see RUNTIME): 2 once it sends headers
    runtime: int = 1


@dataclass
class Recipe:
    path: Path
    manifest: dict[str, Any]
    meta: dict[str, Any] = field(default_factory=dict)
    kind: str = "airbyte"  # or "datapackage": a file recipe (opendata.files)

    @property
    def id(self) -> str:
        return self.meta["id"]


def load_recipe(path: Path) -> Recipe:
    from opendata import files

    if files.is_datapackage(path):
        return files.load_package(path)
    manifest = yaml.safe_load(path.read_text())
    meta = (manifest.get("metadata") or {}).get("opendata")
    if not meta or "id" not in meta:
        raise CompileError(f"{path}: metadata.opendata.id is required")
    if not re.fullmatch(r"[a-z][a-z0-9_]*", meta["id"]):
        raise CompileError(f"{path}: id must be lower_snake_case, got {meta['id']!r}")
    return Recipe(path, manifest, meta)


# ---------------------------------------------------------------- $ref / $parameters


def _resolve_refs(node: Any, root: dict[str, Any], seen: tuple[str, ...] = ()) -> Any:
    """Inline `$ref: "#/definitions/..."`; sibling keys override the referenced ones (as in Airbyte)."""
    if isinstance(node, list):
        return [_resolve_refs(n, root, seen) for n in node]
    if not isinstance(node, dict):
        return node
    if "$ref" in node:
        ref = node["$ref"]
        if not ref.startswith("#/") or ref in seen:
            raise CompileError(f"unsupported or circular $ref {ref!r}")
        target: Any = root
        for part in ref[2:].split("/"):
            target = target[part]
        merged = copy.deepcopy(_resolve_refs(target, root, seen + (ref,)))
        merged.update({k: v for k, v in node.items() if k != "$ref"})
        node = merged
    return {k: _resolve_refs(v, root, seen) for k, v in node.items()}


def _collect_parameters(stream: dict[str, Any]) -> dict[str, Any]:
    """Airbyte propagates `$parameters` down the tree; we only need them on the stream and requester."""
    params = dict(stream.get("$parameters") or {})
    for path in (("retriever",), ("retriever", "requester")):
        node: Any = stream
        for key in path:
            node = (node or {}).get(key)
        params.update((node or {}).get("$parameters") or {})
    return params


# ---------------------------------------------------------------- SQL helpers


def _sql_str(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _json_path(keys: list[str]) -> str:
    return _sql_str("$" + "".join("." + '"' + k.replace('"', '\\"') + '"' for k in keys))


class _Template:
    """An interpolated string translated to a SQL expression, plus the config keys it reads."""

    def __init__(self, raw: Any, parameters: dict[str, Any], where: str):
        raw = str(raw)
        leftover = _ANY_JINJA.search(_REF.sub("", raw))
        if leftover:
            raise CompileError(f"{where}: interpolation {leftover.group(0)!r} is not supported (only config/parameters lookups)")
        # parts: ("lit", text) | ("cfg", key); `parameters` are known now, so they become literals
        parts: list[tuple[str, str]] = []
        pos = 0
        for m in _REF.finditer(raw):
            parts.append(("lit", raw[pos : m.start()]))
            scope, key = m.group(1), m.group(2) or m.group(3)
            if scope == "parameters":
                if key not in parameters:
                    raise CompileError(f"{where}: $parameters has no {key!r}")
                parts.append(("lit", str(parameters[key])))
            else:
                parts.append(("cfg", key))
            pos = m.end()
        parts.append(("lit", raw[pos:]))
        merged: list[tuple[str, str]] = []
        for kind, val in parts:
            if kind == "lit" and not val:
                continue
            if kind == "lit" and merged and merged[-1][0] == "lit":
                merged[-1] = ("lit", merged[-1][1] + val)
            else:
                merged.append((kind, val))
        self.parts = merged
        self.config_keys = [v for k, v in merged if k == "cfg"]
        self.is_literal = not self.config_keys
        self.text = "".join(v for _, v in merged) if self.is_literal else None
        self.sql = " || ".join(_sql_str(v) if k == "lit" else _config_sql(v) for k, v in merged) or "''"


def _config_sql(key: str) -> str:
    """A config value as URL text. A `bbox` may also be a GEOMETRY: it sends the geometry's bounding box."""
    return f"_opendata_bbox({_ident(key)})" if key == "bbox" else f"{_ident(key)}::VARCHAR"


# ---------------------------------------------------------------- stream compilation


def _check_type(node: dict[str, Any], allowed: tuple[str, ...], where: str) -> str:
    t = (node or {}).get("type")
    if t not in allowed:
        raise CompileError(f"{where}: type {t!r} is not supported (supported: {', '.join(allowed)})")
    return t


def _request_option(opt: dict[str, Any] | None, where: str) -> str | None:
    if not opt:
        return None
    _check_type(opt, ("RequestOption",), where)
    if opt.get("inject_into") != "request_parameter":
        raise CompileError(f"{where}: only inject_into: request_parameter is supported")
    return opt["field_name"]


def _columns(stream: dict[str, Any], flatten: list[list[str]]) -> list[Column]:
    """One column per property of the inline schema (or a single JSON `record` without one)."""
    loader = stream.get("schema_loader")
    whole = [Column("record", "_r", "JSON", "the whole record")]
    if not loader:
        return whole
    _check_type(loader, ("InlineSchemaLoader",), f"stream {stream.get('name')} schema_loader")
    props = (loader.get("schema") or {}).get("properties") or {}
    if not props:
        return whole
    out = []
    for name, spec in props.items():
        types = spec.get("type", "string")
        types = [t for t in (types if isinstance(types, list) else [types]) if t != "null"]
        jtype = types[0] if types else "string"
        desc = str(spec.get("description", ""))
        # DpathFlattenFields lifts the keys of each flattened object to the top of the record
        paths = [_json_path(f + [name]) for f in flatten] + [_json_path([name])]
        if jtype in _JSON_TO_DUCKDB:
            texts = [f"(_r->>{p})" for p in paths]
            expr = texts[0] if len(texts) == 1 else f"COALESCE({', '.join(texts)})"
            out.append(Column(name, f"TRY_CAST({expr} AS {_JSON_TO_DUCKDB[jtype]})", _JSON_TO_DUCKDB[jtype], desc))
            continue
        vals = [f"(_r->{p})" for p in paths]
        expr = vals[0] if len(vals) == 1 else f"COALESCE({', '.join(vals)})"
        if spec.get("format") == "geojson":  # a GeoJSON geometry object -> GEOMETRY (needs spatial)
            # a feature without a geometry has "geometry": null, which ST_GeomFromGeoJSON rejects
            geom = f"CASE WHEN json_type({expr}) = 'OBJECT' THEN ST_GeomFromGeoJSON({expr}) END"
            out.append(Column(name, geom, "GEOMETRY", desc))
        else:  # other objects / arrays stay JSON
            out.append(Column(name, expr, "JSON", desc))
    return out


def _described(columns: list[Column], recipe: Recipe, stream: str, where: str) -> list[Column]:
    """Column descriptions written in the recipe (`metadata.opendata.streams.<stream>.columns`), which take the
    place of the schema's: a generated schema is rewritten on each sync, these are people's and stay."""
    written = ((recipe.meta.get("streams") or {}).get(stream) or {}).get("columns") or {}
    unknown = sorted(set(written) - {c.name for c in columns})
    if unknown:
        raise CompileError(f"{where}: metadata.opendata.streams.{stream}.columns describes columns it doesn't have: {unknown}")
    return [replace(c, description=str(written[c.name]).strip()) if c.name in written else c for c in columns]


def _arg_checks(macro: str, params: list[Param]) -> list[tuple[str, str]]:
    """(condition, message) from each argument's JSON Schema: minimum, maximum, enum."""
    out = []
    for p in params:
        col = _ident(p.name)
        sch = p.schema
        if "minimum" in sch:
            out.append((f"{col}::DOUBLE < {sch['minimum']!r}", f"{p.name} must be >= {sch['minimum']}"))
        if "maximum" in sch:
            out.append((f"{col}::DOUBLE > {sch['maximum']!r}", f"{p.name} must be <= {sch['maximum']}"))
        if "enum" in sch:
            values = ", ".join(_sql_str(str(v)) for v in sch["enum"])
            out.append((f"{col}::VARCHAR NOT IN ({values})", f"{p.name} must be one of {', '.join(map(str, sch['enum']))}"))
    return [(c, f"opendata {macro}: {m}") for c, m in out]


def _authenticator(auth: dict[str, Any] | None, parameters: dict[str, Any], where: str,
                   headers: list[tuple[str, str]], query_parts: list) -> tuple[list[str], list[str], dict | None]:
    """Add the authenticator's header or query parameter.

    Returns its config keys, the query parameters that carry a credential, and how it is sent."""
    if not auth:
        return [], [], None
    kind = _check_type(auth, ("ApiKeyAuthenticator", "BearerAuthenticator", "BasicHttpAuthenticator", "NoAuth"), where)
    if kind == "NoAuth":
        return [], [], None

    def credential(field: str) -> _Template:
        t = _Template(auth.get(field, ""), parameters, f"{where} {field}")
        if not t.config_keys:
            raise CompileError(f"{where}: {field} must come from config (a credential is never written in a recipe)")
        if len(t.config_keys) != 1 or len(t.parts) != 1:
            raise CompileError(f"{where}: {field} must be exactly one config value, e.g. \"{{{{ config['api_key'] }}}}\"")
        return t

    if kind == "BasicHttpAuthenticator":  # Authorization: Basic base64(username:password); no username, no header
        user, password = credential("username"), credential("password")
        value = f"'Basic ' || to_base64(encode(({user.sql}) || ':' || coalesce({password.sql}, '')))"
        headers.append(("Authorization", value))
        info = {"param": password.config_keys[0], "username": user.config_keys[0], "into": "basic", "name": "Authorization"}
        return user.config_keys + password.config_keys, [], info
    token = credential("api_token")
    param = token.config_keys[0]
    if kind == "BearerAuthenticator":
        headers.append(("Authorization", f"'Bearer ' || ({token.sql})"))
        return token.config_keys, [], {"param": param, "into": "bearer", "name": "Authorization"}
    opt = auth.get("inject_into")
    if opt:
        _check_type(opt, ("RequestOption",), f"{where} inject_into")
        into, name = opt.get("inject_into"), opt.get("field_name")
    else:  # the older form: `header: X-API-Key`
        into, name = "header", auth.get("header")
    if not name:
        raise CompileError(f"{where}: needs inject_into.field_name (or header)")
    if into == "header":
        headers.append((str(name), token.sql))
        return token.config_keys, [], {"param": param, "into": "header", "name": str(name)}
    if into == "request_parameter":
        query_parts.append(("sql", f"COALESCE('&{quote(str(name), safe='')}=' || url_encode({token.sql}), '')"))
        return token.config_keys, [str(name)], {"param": param, "into": "query", "name": str(name)}
    raise CompileError(f"{where}: inject_into {into!r} is not supported (header or request_parameter)")


def compile_stream(recipe: Recipe, raw_stream: dict[str, Any]) -> CompiledStream:
    stream = _resolve_refs(raw_stream, recipe.manifest)
    name = stream.get("name") or ""
    where = f"{recipe.path.name}: stream {name!r}"
    if not re.fullmatch(r"[a-z][a-z0-9_]*", name):
        raise CompileError(f"{where}: stream name must be lower_snake_case")
    _check_type(stream, ("DeclarativeStream",), where)
    for unsupported in ("incremental_sync", "state_migrations", "file_uploader"):
        if stream.get(unsupported):
            raise CompileError(f"{where}: {unsupported} is not supported")
    parameters = _collect_parameters(stream)
    retriever = stream["retriever"]
    _check_type(retriever, ("SimpleRetriever",), f"{where} retriever")
    for unsupported in ("partition_router", "decoder", "page_size_reduction", "request_window_splitting"):
        if retriever.get(unsupported):
            raise CompileError(f"{where}: retriever.{unsupported} is not supported")

    # --- requester -> URL expression
    req = retriever["requester"]
    _check_type(req, ("HttpRequester",), f"{where} requester")
    if req.get("http_method", "GET") != "GET":
        raise CompileError(f"{where}: only GET is supported")
    for unsupported in ("request_body_json", "request_body_data", "request_body"):
        if req.get(unsupported):
            raise CompileError(f"{where}: requester.{unsupported} is not supported yet")
    if req.get("url"):
        url = _Template(req["url"], parameters, f"{where} url")
    else:
        base = str(req.get("url_base", "")).rstrip("/")
        path = str(req.get("path", ""))
        url = _Template(base + ("/" + path.lstrip("/") if path else ""), parameters, f"{where} url")
    config_keys = list(url.config_keys)

    query_parts: list[str] = []  # SQL expressions, each '&k=v' or NULL (dropped)
    for key, value in (req.get("request_parameters") or {}).items():
        t = _Template(value, parameters, f"{where} request_parameters.{key}")
        config_keys += t.config_keys
        if t.is_literal:  # encoded now, so the generated SQL stays readable
            query_parts.append(("lit", "&" + quote(str(key), safe="") + "=" + quote(t.text, safe=",*")))
        else:  # NULL config -> the whole '&k=v' part is NULL -> COALESCE drops it
            query_parts.append(("sql", f"COALESCE('&{quote(str(key), safe='')}=' || url_encode({t.sql}), '')"))

    # --- headers and authentication. A credential is an optional, secret argument: left out, nothing is sent,
    # and the extension's requests can take it from a DuckDB HTTP secret scoped to the host instead.
    headers: list[tuple[str, str]] = []  # (name, SQL expression; NULL drops the header)
    for key, value in (req.get("request_headers") or {}).items():
        t = _Template(value, parameters, f"{where} request_headers.{key}")
        config_keys += t.config_keys
        headers.append((str(key), t.sql))
    secret_keys, secret_query, auth_info = _authenticator(req.get("authenticator"), parameters, f"{where} authenticator",
                                               headers, query_parts)
    config_keys += secret_keys

    # --- paginator
    paginator = retriever.get("paginator")
    page_size_sql = None
    page_size_param = page_token_param = None
    strategy = None
    if paginator and paginator.get("type") != "NoPagination":
        _check_type(paginator, ("DefaultPaginator",), f"{where} paginator")
        strategy = paginator["pagination_strategy"]
        stype = _check_type(strategy, ("OffsetIncrement", "PageIncrement"), f"{where} pagination_strategy")
        if "page_size" not in strategy:
            raise CompileError(f"{where}: {stype} needs page_size (it is the stop condition: a short page ends paging)")
        ps = _Template(strategy["page_size"], parameters, f"{where} page_size")
        config_keys += ps.config_keys
        page_size_sql = f"({ps.sql})::BIGINT"
        page_size_param = _request_option(paginator.get("page_size_option"), f"{where} page_size_option")
        page_token_param = _request_option(paginator.get("page_token_option"), f"{where} page_token_option")
        if not page_token_param:
            raise CompileError(f"{where}: page_token_option is required")

    # --- record selector, transformations, schema
    selector = retriever["record_selector"]
    _check_type(selector, ("RecordSelector",), f"{where} record_selector")
    if selector.get("record_filter"):
        raise CompileError(f"{where}: record_filter is not supported yet")
    extractor = selector["extractor"]
    _check_type(extractor, ("DpathExtractor",), f"{where} extractor")
    field_path = [str(p) for p in extractor.get("field_path") or []]
    if any("*" in p or "{{" in p for p in field_path):
        raise CompileError(f"{where}: wildcards/interpolation in field_path are not supported")
    records_path = _json_path(field_path)
    flatten = []
    for tr in stream.get("transformations") or []:
        _check_type(tr, ("DpathFlattenFields",), f"{where} transformations")
        flatten.append([str(p) for p in tr["field_path"]])

    # --- error handler -> body predicates that FAIL. Retries are not compiled: opendata_http_get retries
    # transient errors itself, with DuckDB's http_retries / http_retry_wait_ms / http_retry_backoff
    handler = req.get("error_handler") or {}
    fail_keys: list[tuple[str, str]] = []
    if handler:
        _check_type(handler, ("DefaultErrorHandler",), f"{where} error_handler")
        for f in handler.get("response_filters") or []:
            _check_type(f, ("HttpResponseFilter",), f"{where} response_filters")
            m = _IN_RESPONSE.match(str(f.get("predicate", "")))
            if f.get("action") != "FAIL" or not m:
                raise CompileError(f"{where}: only response_filters with action FAIL and predicate \"{{{{ 'key' in response }}}}\" are supported")
            fail_keys.append((m.group(1), str(f.get("error_message") or f"API error ({m.group(1)})")))

    # --- macro parameters from the spec
    conn = ((recipe.manifest.get("spec") or {}).get("connection_specification")) or {}
    props = conn.get("properties") or {}
    required = conn.get("required") or []
    seen: list[str] = []
    for k in config_keys:
        if k not in seen:
            seen.append(k)
    missing = [k for k in seen if k not in props]
    if missing:
        raise CompileError(f"{where}: config keys {missing} are not declared in spec.connection_specification.properties")
    params = [Param(k, k in required, props[k].get("default"), props[k].get("description", ""), props[k]) for k in seen]
    params.sort(key=lambda p: (not p.required, seen.index(p.name)))
    for p in params:
        if p.required and p.default is not None:
            raise CompileError(f"{where}: {p.name} is required and has a default; pick one")
        if p.name not in secret_keys:
            continue
        # a username need not be secret; a password, token or key must be
        must_be_secret = not (auth_info and p.name == auth_info.get("username"))
        if p.required or p.default is not None or (must_be_secret and not p.schema.get("airbyte_secret")):
            raise CompileError(f"{where}: credential {p.name} must be optional, without a default"
                               + (", and airbyte_secret: true" if must_be_secret else "")
                               + " (a DuckDB secret can provide it instead)")

    macro = function_name(recipe, name, where)
    title = stream.get("title") or (recipe.meta.get("streams") or {}).get(name, {}).get("title") or name
    columns = _described(_columns(stream, flatten), recipe, name, where)
    sql = _render_macro(
        macro=macro,
        params=params,
        arg_checks=_arg_checks(macro, params),
        url_sql=url.sql,
        query_parts=query_parts,
        strategy=strategy,
        page_size_sql=page_size_sql,
        page_size_param=page_size_param,
        page_token_param=page_token_param,
        records_path=records_path,
        columns=columns,
        fail_keys=fail_keys,
        headers=headers,
        secret_query=secret_query,
    )
    needs_spatial = any(c.type == "GEOMETRY" for c in columns)
    if auth_info:  # an HTTP secret applies to URLs under its scope: the API's scheme and host
        m = re.match(r"https?://[^/]+/", (url.parts[0][1] if url.parts and url.parts[0][0] == "lit" else "") + "/")
        auth_info["scope"] = m.group(0) if m else ""
    return CompiledStream(macro, recipe.id, name, title, params, columns, sql, needs_spatial, auth_info,
                          runtime=2 if headers else 1)


def _param_sql(p: Param) -> str:
    if p.required:
        return _ident(p.name)
    d = p.default
    if d is None:
        lit = "NULL"
    elif isinstance(d, bool):
        lit = "true" if d else "false"
    elif isinstance(d, (int, float)):
        lit = repr(d)
    else:
        lit = _sql_str(str(d))
    return f"{_ident(p.name)} := {lit}"


def _render_macro(*, macro, params, arg_checks, url_sql, query_parts, strategy, page_size_sql, page_size_param,
                  page_token_param, records_path, columns, fail_keys, headers=(), secret_query=()) -> str:
    merged: list[tuple[str, str]] = []
    for kind, q in query_parts:  # adjacent literals become one string
        if kind == "lit" and merged and merged[-1][0] == "lit":
            merged[-1] = ("lit", merged[-1][1] + q)
        else:
            merged.append((kind, q))
    base_query = [_sql_str(q) if kind == "lit" else q for kind, q in merged]
    if page_size_param:
        base_query.append(f"'&{page_size_param}=' || {page_size_sql}::VARCHAR")

    def url_with(token_sql: str | None) -> str:
        parts = list(base_query)
        if token_sql is not None:
            parts.append(f"'&{page_token_param}=' || ({token_sql})::VARCHAR")
        if not parts:
            return url_sql
        q = " || ".join(parts)
        # first '&' becomes '?' (or stays '&' when the URL already has a query string)
        return f"_opendata_url({url_sql}, {q})"

    n_records = f"json_array_length(_opendata_text(_resp)::JSON, {records_path})"
    checks = "".join(
        f"WHEN json_exists(_body, {_json_path(key.split('.'))}) "
        f"THEN error({_sql_str('opendata ' + macro + ': ' + msg + ': ')} || left((_body->{_json_path(key.split('.'))})::VARCHAR, 300))\n         "
        for key, msg in fail_keys
    )
    cols, values = _one_parse(columns)

    # One row per page. Each row's _resp is materialised by the recursive CTE, so every request is
    # sent exactly once (a macro argument or subquery referenced twice would send it twice).
    if strategy is None:
        first_token, init_token, next_token = None, "0", None
    elif strategy["type"] == "OffsetIncrement":
        first_token = "0" if strategy.get("inject_on_first_request") else None
        init_token, next_token = "0", f"_token + {n_records}"
    else:  # PageIncrement
        start = int(strategy.get("start_from_page", 0))
        first_token = str(start) if strategy.get("inject_on_first_request") else None
        init_token, next_token = str(start), "_token + 1"

    # argument checks (JSON Schema minimum/maximum/enum) run before the first request
    first_url = url_with(first_token)
    if arg_checks:
        whens = " ".join(f"WHEN {c} THEN error({_sql_str(m)})" for c, m in arg_checks)
        first_url = f"CASE {whens} ELSE {first_url} END"
    if headers:  # a header whose value is NULL (an argument left out) is not sent
        entries = ", ".join(f"{{'k': {_sql_str(k)}, 'v': ({v})::VARCHAR}}" for k, v in headers)
        fetch = f"_opendata_fetch_with(_url, map_from_entries(list_filter([{entries}], lambda e: e.v IS NOT NULL)))"
    else:
        fetch = "_opendata_fetch(_url)"
    # errors quote the URL: a credential sent as a query parameter is masked there
    shown_url = "_url"
    for name in secret_query:
        shown_url = f"regexp_replace({shown_url}, {_sql_str('([?&]' + re.escape(quote(name, safe='')) + '=)[^&]*')}, '\\1***', 'g')"
    pages = (
        f"SELECT 0 AS _page, {init_token}::BIGINT AS _token, _url, {fetch} AS _resp\n"
        f"  FROM (SELECT {first_url} AS _url)"
    )
    if next_token is not None:  # a full page asks for the next one; a short page ends paging
        pages += (
            f"\n  UNION ALL\n"
            f"  SELECT _page, _token, _url, {fetch} FROM (\n"
            f"    SELECT _page + 1 AS _page, {next_token} AS _token, {url_with(next_token)} AS _url FROM _pages\n"
            f"    WHERE _opendata_ok(_resp) AND {n_records} >= {page_size_sql} AND {n_records} > 0\n  )"
        )
    unnest_records = (
        f"CASE {checks}WHEN json_type(_body, {records_path}) = 'ARRAY' "
        f"THEN from_json(_body->{records_path}, '[\"JSON\"]') "
        # null for "nothing found" is no records (as in Airbyte's DpathExtractor), not one record of NULLs
        f"WHEN json_type(_body, {records_path}) = 'NULL' THEN [] ELSE [_body->{records_path}] END"
    )
    return (
        f"CREATE OR REPLACE MACRO {macro}({', '.join(_param_sql(p) for p in params)}) AS TABLE\n"
        f"WITH RECURSIVE _pages AS (\n  {pages}\n),\n"
        # each page's body, or an error naming the HTTP failure
        f"_bodies AS MATERIALIZED (SELECT _opendata_body(_resp, {shown_url}) AS _body FROM _pages),\n"
        f"_records AS (SELECT unnest({unnest_records}) AS _r FROM _bodies){values}\n"
        f"SELECT\n  {cols}\nFROM {'_values' if values else '_records'};\n"
    )


_TEXT_AT = re.compile(r"\(_r->>('(?:[^']|'')*')\)")  # a value as text
_JSON_AT = re.compile(r"\(_r->('(?:[^']|'')*')\)")  # a value as JSON: an object or array, like a geometry


def _one_parse(columns: list[Column]) -> tuple[str, str]:
    """The select list, and the `_values` CTE it reads from (or "" when no column reads from the record).

    A column's `(_r->>'<path>')` or `(_r->'<path>')` parses the record's JSON again, each time it appears: for a wide
    layer (the bridge inventory has 120 columns) that took 3 GB for 2,000 rows, and a geometry read four times took
    the weather warnings past 1 GB; DuckDB-WASM has 3 GB in all. So every path is read in one
    `json_extract_string(_r, [paths])` (text) and one `json_extract(_r, [paths])` (JSON), which parse each record once,
    and each column takes its value from those lists. Same values, a fraction of the memory.
    """
    texts: list[str] = []
    jsons: list[str] = []

    def slot(paths: list[str], name: str):
        def sub(m: re.Match) -> str:
            if m.group(1) not in paths:
                paths.append(m.group(1))
            return f"{name}[{paths.index(m.group(1)) + 1}]"
        return sub

    cols = ",\n  ".join(
        f"{_JSON_AT.sub(slot(jsons, '_j'), _TEXT_AT.sub(slot(texts, '_s'), c.sql))} AS {_ident(c.name)}" for c in columns
    )
    lists = ([f"json_extract_string(_r, [{', '.join(texts)}]) AS _s"] if texts else []) + (
        [f"json_extract(_r, [{', '.join(jsons)}]) AS _j"] if jsons else []
    )
    if not lists:
        return cols, ""
    return cols, f",\n_values AS (SELECT _r, {', '.join(lists)} FROM _records)"


# ---------------------------------------------------------------- runtime helpers + bundle


# How the extension fetches a URL and reads the response: DuckDB's own HTTP client (httpfs settings, secrets, proxy,
# allowed_directories). `_opendata_fetch` must be called once per request (in a CTE column); the accessors only read
# the STRUCT(status INTEGER, reason VARCHAR, body VARCHAR) it returned.
HTTP = {
    "fetch": "opendata_http_get(url)",
    "fetch_headers": "opendata_http_get(url, headers)",
    "status": "r.status",
    "reason": "coalesce(r.reason, '')",
    "text": "r.body",
}


# A bbox argument is 'west,south,east,north' text or a GEOMETRY in EPSG:4326 / OGC:CRS84 (or without a CRS),
# whose bounding box is sent. typeof() is known when the macro is bound, so only one branch is ever run.
_BBOX_TYPES = "('GEOMETRY', 'GEOMETRY(''OGC:CRS84'')', 'GEOMETRY(''EPSG:4326'')')"
_BBOX_CRS_ERROR = "error('opendata: a bbox geometry must be in EPSG:4326 (got ' || typeof(b) || '): ST_Transform it first')"


def bbox_sql(runtime: int = RUNTIME) -> str:
    """_opendata_bbox(b): a bbox argument as the 'west,south,east,north' text a source is sent."""
    if runtime >= 3:
        extent = "opendata_bbox(b::GEOMETRY)"
    else:
        extent = "error('opendata: this extension takes bbox as text: west,south,east,north. Update it to pass a GEOMETRY')"
    return ("CREATE OR REPLACE MACRO _opendata_bbox(b) AS\n"
            "  CASE WHEN b IS NULL THEN NULL\n"
            "       WHEN typeof(b) NOT LIKE 'GEOMETRY%' THEN b::VARCHAR\n"
            f"       WHEN typeof(b) NOT IN {_BBOX_TYPES} THEN {_BBOX_CRS_ERROR}\n"
            f"       ELSE {extent} END;")


def runtime_sql(runtime: int = RUNTIME) -> str:
    """Helper macros every recipe macro uses, for an extension of `runtime`."""
    b = HTTP
    out = [
        "-- runtime helpers",
        "CREATE OR REPLACE MACRO _opendata_url(base, query) AS\n"
        "  CASE WHEN query = '' THEN base\n"
        "       WHEN contains(base, '?') THEN base || query\n"
        "       ELSE base || '?' || substr(query, 2) END;",
        f"CREATE OR REPLACE MACRO _opendata_fetch(url) AS {b['fetch']};",
        f"CREATE OR REPLACE MACRO _opendata_fetch_with(url, headers) AS {b['fetch_headers']};",
        f"CREATE OR REPLACE MACRO _opendata_status(r) AS {b['status']};",
        f"CREATE OR REPLACE MACRO _opendata_text(r) AS {b['text']};",
        f"CREATE OR REPLACE MACRO _opendata_reason(r) AS {b['reason']};",
        "CREATE OR REPLACE MACRO _opendata_ok(r) AS _opendata_status(r) BETWEEN 200 AND 299;",
        bbox_sql(runtime),
        "CREATE OR REPLACE MACRO _opendata_body(r, url) AS\n"
        "  CASE WHEN _opendata_ok(r) THEN _opendata_text(r)::JSON\n"
        "       ELSE error('opendata: ' || CASE WHEN _opendata_status(r) < 0 THEN 'no response'\n"
        "                  ELSE 'HTTP ' || _opendata_status(r) END || ' ' || _opendata_reason(r)\n"
        "                  || ' from ' || url || ': ' || left(coalesce(_opendata_text(r), ''), 300)) END;",
    ]
    return "\n".join(out) + "\n"


def function_name(recipe: Recipe, stream: str, where: str = "") -> str:
    """`<id>_<stream>`, or the stream's own `function` in metadata.opendata.streams: the recipe's id, or a name
    that starts with it, so a recipe can't take a name another recipe or DuckDB owns."""
    name = ((recipe.meta.get("streams") or {}).get(stream) or {}).get("function")
    if name is None:
        return f"{recipe.id}_{stream}"
    if not (isinstance(name, str) and re.fullmatch(r"[a-z][a-z0-9_]*", name)
            and (name == recipe.id or name.startswith(recipe.id + "_"))):
        raise CompileError(f"{where or recipe.path}: function {name!r} must be lower_snake_case and start with the "
                           f"recipe id {recipe.id!r}")
    return name


def compile_recipe(recipe: Recipe) -> list[CompiledStream]:
    if recipe.kind == "datapackage":
        from opendata import files

        return files.compile_package(recipe)
    streams = recipe.manifest.get("streams") or []
    if not streams:
        raise CompileError(f"{recipe.path}: no streams")
    return [compile_stream(recipe, s) for s in streams]


def stream_tags(recipe: Recipe, stream: str) -> list[str]:
    """The recipe's tags, then the stream's own. The first is the recipe's category in the docs."""
    own = ((recipe.meta.get("streams") or {}).get(stream) or {}).get("tags") or []
    tags = list(recipe.meta.get("tags") or [])
    return tags + [t for t in own if t not in tags]


def auth_summary(c: CompiledStream) -> str | None:
    """How a function's credential is sent, e.g. `header X-API-Key`; None for a public source."""
    if not c.auth:
        return None
    return {"header": f"header {c.auth['name']}", "bearer": "bearer token", "basic": "username and password",
            "query": f"query parameter {c.auth['name']}"}[c.auth["into"]]


def auth_secret_sql(c: CompiledStream) -> str | None:
    """The CREATE SECRET that gives a function its credential, or None when a secret can't (a query parameter)."""
    a = c.auth
    if not a or a["into"] == "query" or not a.get("scope"):
        return None
    option = {"bearer": "BEARER_TOKEN 'your-token'",
              "basic": "EXTRA_HTTP_HEADERS MAP {'Authorization': 'Basic ' || to_base64(encode('your-user:your-password'))}",
              }.get(a["into"], f"EXTRA_HTTP_HEADERS MAP {{'{a['name']}': 'your-key'}}")
    return f"CREATE SECRET {c.recipe_id} (TYPE http, {option}, SCOPE '{a['scope']}')"


def _catalog_sql(recipes: list[Recipe], compiled: list[CompiledStream]) -> str:
    by_id = {r.id: r for r in recipes}

    def text(v: str | None) -> str:
        return "NULL::VARCHAR" if v is None else _sql_str(str(v))

    rows = []
    for c in compiled:
        recipe = by_id[c.recipe_id]
        meta = recipe.meta
        sig = ", ".join(_param_sql(p).replace('"', "") for p in c.params)
        tags = "[" + ", ".join(_sql_str(t) for t in stream_tags(recipe, c.stream)) + "]::VARCHAR[]"
        rows.append("(" + ", ".join([
            *(text(v) for v in (c.macro, c.recipe_id, c.stream, c.title, f"{c.macro}({sig})",
                                meta.get("license", ""), meta.get("attribution", ""), meta.get("homepage", ""))),
            tags, text(auth_summary(c)), text((c.auth or {}).get("scope")), text(auth_secret_sql(c)),
        ]) + ")")
    return (
        "CREATE OR REPLACE MACRO opendata_catalog() AS TABLE\n"
        "SELECT * FROM (VALUES\n  " + ",\n  ".join(rows) + "\n) AS t(macro, recipe, stream, title, usage, license, "
        "attribution, homepage, tags, auth, auth_scope, auth_secret);\n"
    )


# ---------------------------------------------------------------- calling a function


def sql_literal(v: object) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return repr(v)
    return "'" + str(v).replace("'", "''") + "'"


@functools.cache
def _reserved() -> frozenset[str]:
    import duckdb

    return frozenset(r[0] for r in duckdb.sql("SELECT keyword_name FROM duckdb_keywords() WHERE keyword_category = 'reserved'").fetchall())


def _arg_name(name: str) -> str:
    """An argument name as a call writes it: a reserved word (`limit`, `where`) needs quotes."""
    return f'"{name}"' if name.lower() in _reserved() else name


def call_args(c: CompiledStream, config: dict) -> list[str]:
    """A call's arguments: the required ones (from config, else the schema's example), then config's named ones."""
    args = []
    for p in c.params:
        if p.required:
            args.append(sql_literal(config.get(p.name, (p.schema.get("examples") or ["…"])[0])))
        elif p.name in config:
            args.append(f"{_arg_name(p.name)} := {sql_literal(config[p.name])}")
    return args


def example_call(recipe: Recipe, c: CompiledStream) -> str:
    """A query that runs: the arguments of the stream's first live test, which CI proves every night."""
    test = next((t for t in recipe.meta.get("tests") or [] if t.get("stream") == c.stream and "expect_error" not in t), {})
    return f"FROM {c.macro}({', '.join(call_args(c, test.get('config') or {}))}) LIMIT 10;"


def docs_link(recipe: Recipe, c: CompiledStream) -> str:
    return f"{DOCS_URL}/sources/{recipe.id}#{c.macro.lower().replace('_', '-')}"


# ---------------------------------------------------------------- opendata_search

# words that say nothing about which function to use; stemmed, like every term
_STOPWORDS = frozenset("""
a an and are as at be by for from has have in into is it its of on or that the this to was were which with
data dataset layer feature objectid globalid fid shape geometry
""".split())
# how much a word counts, by where it is: a function's name, title and tags say what it is; columns, what it has
_WEIGHTS = {"name": 3.0, "title": 3.0, "tags": 3.0, "description": 1.0, "column": 1.0, "column_description": 0.5}


def search_stem(word: str) -> str:
    """Plural to singular, the same as _opendata_search_stem in SQL: bridges -> bridge, facilities -> facility."""
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"
    if word.endswith("sses"):
        return word[:-2]
    if len(word) > 3 and word.endswith("s") and not word.endswith(("ss", "us", "is")):
        return word[:-1]
    return word


def _search_words(text: str | None) -> list[str]:
    words = (search_stem(w) for w in re.split(r"[^a-z0-9]+", (text or "").lower()) if len(w) >= 2 and re.search("[a-z]", w))
    return [w for w in words if w not in _STOPWORDS]


def search_terms(name: str, title: str, tags: list[str], description: str | None,
                 columns: list[tuple[str, str]]) -> list[tuple[str, float]]:
    """(term, weight) for one function: each word's weight summed over the fields it appears in."""
    out: dict[str, float] = {}

    def add(text: str | None, field_: str) -> None:
        for w in _search_words(text):
            out[w] = out.get(w, 0.0) + _WEIGHTS[field_]

    add(name, "name")
    add(title, "title")
    add(" ".join(tags), "tags")
    add(description, "description")
    for col, desc in columns:
        add(col, "column")
        add(desc, "column_description")
    return sorted(out.items())


# opendata_search's columns, the same for a function and an ArcGIS service
SEARCH_COLUMNS = ("kind", "macro", "title", "publisher", "score", "matched", "usage", "example", "tags", "needs_key",
                  "auth_secret", "docs", "url", "description", "license", "attribution", "bbox")


def _search_select(**exprs: str) -> str:
    assert set(exprs) == set(SEARCH_COLUMNS)
    return "SELECT " + ", ".join(f"{exprs[c]} AS {c}" for c in SEARCH_COLUMNS)


def _source_title(recipe: Recipe) -> str:
    from opendata.docs import _title

    return _title(recipe)


def _search_sql(recipes: list[Recipe], compiled: list[CompiledStream]) -> str:
    by_id = {r.id: r for r in recipes}
    terms, info = [], []
    for c in compiled:
        recipe = by_id[c.recipe_id]
        description = (recipe.manifest or {}).get("description") if isinstance(recipe.manifest, dict) else None
        for term, weight in search_terms(c.macro, c.title, stream_tags(recipe, c.stream), description,
                                         [(col.name, col.description) for col in c.columns]):
            terms.append(f"({sql_literal(c.macro)}, {sql_literal(term)}, {round(weight, 2)})")
        info.append(f"({sql_literal(c.macro)}, {sql_literal(example_call(recipe, c))}, {sql_literal(docs_link(recipe, c))}, "
                    f"{sql_literal(_source_title(recipe))}, "
                    f"{'NULL::VARCHAR' if description is None else sql_literal(str(description))})")
    stop = ", ".join(sql_literal(w) for w in sorted(_STOPWORDS))
    return (
        "CREATE OR REPLACE MACRO _opendata_search_stem(w) AS CASE\n"
        "  WHEN length(w) > 4 AND suffix(w, 'ies') THEN left(w, length(w) - 3) || 'y'\n"
        "  WHEN suffix(w, 'sses') THEN left(w, length(w) - 2)\n"
        "  WHEN length(w) > 3 AND suffix(w, 's') AND NOT (suffix(w, 'ss') OR suffix(w, 'us') OR suffix(w, 'is'))\n"
        "    THEN left(w, length(w) - 1)\n"
        "  ELSE w END;\n"
        "CREATE OR REPLACE MACRO _opendata_search_terms() AS TABLE\n"
        "SELECT * FROM (VALUES\n  " + ",\n  ".join(terms) + "\n) AS t(macro, term, weight);\n"
        "CREATE OR REPLACE MACRO _opendata_search_info() AS TABLE\n"
        "SELECT * FROM (VALUES\n  " + ",\n  ".join(info) + "\n) AS t(macro, example, docs, publisher, description);\n"
        # BM25 (k1 1.2, b 0.75) over the weighted terms; a query word also matches the longer words it starts
        # the functions' half of opendata_search (C++), which adds the catalog's ArcGIS services. _rank orders the two
        # halves together, since BM25 scores of different collections don't compare: the query words matched (twice),
        # plus one when each matched in a name, title or tags
        "CREATE OR REPLACE MACRO _opendata_search_functions(query) AS TABLE\n"
        "WITH q AS (\n"
        "  SELECT DISTINCT term FROM (\n"
        "    SELECT _opendata_search_stem(w) AS term\n"
        "    FROM (SELECT unnest(regexp_split_to_array(lower(coalesce(query, '')), '[^a-z0-9]+')) AS w)\n"
        "    WHERE length(w) >= 2 AND regexp_matches(w, '[a-z]'))\n"
        f"  WHERE term NOT IN ({stop})\n"
        "), p AS (FROM _opendata_search_terms()),\n"
        "dl AS (SELECT macro, sum(weight) AS len FROM p GROUP BY macro),\n"
        "n AS (SELECT count(*) AS docs, avg(len) AS avglen FROM dl),\n"
        "per AS (\n"
        "  SELECT p.macro, q.term, sum(p.weight * CASE WHEN p.term = q.term THEN 1.0 ELSE 0.5 END) AS tf\n"
        "  FROM p JOIN q ON p.term = q.term OR (length(q.term) >= 3 AND starts_with(p.term, q.term))\n"
        "  GROUP BY ALL\n"
        "), df AS (SELECT term, count(*) AS df FROM per GROUP BY term),\n"
        "scored AS (\n"
        "  SELECT per.macro,\n"
        "         sum(ln(1 + (n.docs - df.df + 0.5) / (df.df + 0.5))\n"
        "             * per.tf * 2.2 / (per.tf + 1.2 * (0.25 + 0.75 * dl.len / n.avglen))) AS score,\n"
        "         list(per.term ORDER BY per.term) AS matched,\n"
        "         count(*) * 2 + bool_and(per.tf >= 3)::INT AS rank\n"
        "  FROM per JOIN df USING (term) JOIN dl USING (macro) CROSS JOIN n\n"
        "  GROUP BY per.macro\n"
        ")\n"
        + _search_select(kind="'function'", macro="s.macro", title="c.title", publisher="i.publisher",
                         score="round(s.score, 3)", matched="s.matched", usage="c.usage", example="i.example",
                         tags="c.tags", needs_key="c.auth IS NOT NULL", auth_secret="c.auth_secret", docs="i.docs",
                         url="nullif(c.homepage, '')", description="i.description", license="c.license",
                         attribution="c.attribution", bbox="NULL::DOUBLE[]") + ", s.rank AS _rank\n"
        "FROM scored s JOIN opendata_catalog() c USING (macro) JOIN _opendata_search_info() i USING (macro);\n"
    )


def _catalog_search_sql() -> str:
    """_opendata_search_catalog(catalog, query, bbox, kinds): the catalog's half of opendata_search (C++), which passes
    the opendata_catalog_url setting (a macro that read the setting itself would read the catalog when it is created).
    BM25, as for the functions, over the rows of catalog.parquet of the kinds asked for: 'arcgis' (ArcGIS services) and
    'portolan' (GeoParquet collections), ranked together. With a bbox, only services whose extent overlaps it, and the larger a
    service's extent is than the bbox, the lower it ranks (a state's or the world's layer overlaps every city);
    with a bbox and no words, the most local services first."""
    stop = ", ".join(sql_literal(w) for w in sorted(_STOPWORDS))
    return (
        "CREATE OR REPLACE MACRO _opendata_search_catalog(catalog, query, bbox, kinds) AS TABLE\n"
        "WITH box AS (\n"
        "  SELECT CASE WHEN bbox IS NULL THEN NULL\n"
        "         ELSE list_transform(string_split(CAST(bbox AS VARCHAR), ','), lambda x: trim(x)::DOUBLE) END AS b\n"
        "), d AS (\n"
        "  SELECT c.* FROM read_parquet(catalog) c, box\n"
        "  WHERE list_contains(kinds, c.kind) AND (box.b IS NULL OR\n"
        "        (c.xmin <= box.b[3] AND c.xmax >= box.b[1] AND c.ymin <= box.b[4] AND c.ymax >= box.b[2]))\n"
        "), q AS (\n"
        "  SELECT DISTINCT term FROM (\n"
        "    SELECT _opendata_search_stem(w) AS term\n"
        "    FROM (SELECT unnest(regexp_split_to_array(lower(coalesce(query, '')), '[^a-z0-9]+')) AS w)\n"
        "    WHERE length(w) >= 2 AND regexp_matches(w, '[a-z]'))\n"
        f"  WHERE term NOT IN ({stop})\n"
        "), n AS (SELECT count(*) AS docs, avg(length) AS avglen FROM d),\n"
        "p AS (SELECT url, t.term, t.weight FROM (SELECT url, unnest(terms) AS t FROM d)),\n"
        "per AS (\n"
        "  SELECT p.url, q.term, sum(p.weight * CASE WHEN p.term = q.term THEN 1.0 ELSE 0.5 END) AS tf\n"
        "  FROM p JOIN q ON p.term = q.term OR (length(q.term) >= 3 AND starts_with(p.term, q.term))\n"
        "  GROUP BY ALL\n"
        "), df AS (SELECT term, count(*) AS df FROM per GROUP BY term),\n"
        "scored AS (\n"
        "  SELECT per.url,\n"
        "         sum(ln(1 + (n.docs - df.df + 0.5) / (df.df + 0.5))\n"
        "             * per.tf * 2.2 / (per.tf + 1.2 * (0.25 + 0.75 * d.length / n.avglen)))\n"
        "         / any_value(CASE WHEN box.b IS NULL THEN 1 ELSE 1 + log10(greatest(\n"
        "             (d.xmax - d.xmin) * (d.ymax - d.ymin) / greatest((box.b[3] - box.b[1]) * (box.b[4] - box.b[2]),\n"
        "                                                              1e-9), 1)) END) AS score,\n"
        "         list(per.term ORDER BY per.term) AS matched,\n"
        "         count(*) * 2 + bool_and(per.tf >= 3)::INT AS rank\n"
        "  FROM per JOIN df USING (term) JOIN d USING (url) CROSS JOIN n CROSS JOIN box\n"
        "  GROUP BY per.url\n"
        "), ranked AS (\n"
        "  SELECT url, score, matched, rank FROM scored\n"
        "  UNION ALL\n"  # no words, a bbox: every service there, the smallest extent first
        "  SELECT url, NULL, []::VARCHAR[], 0 FROM d WHERE NOT EXISTS (FROM q) AND (SELECT b FROM box) IS NOT NULL\n"
        ")\n"
        + _search_select(kind="d.kind", macro="NULL::VARCHAR", title="d.title", publisher="d.publisher",
                         score="round(r.score, 3)", matched="r.matched", usage="d.usage", example="d.example",
                         tags="d.tags", needs_key="false", auth_secret="NULL::VARCHAR", docs="d.docs", url="d.url",
                         description="d.description", license="d.license", attribution="d.attribution",
                         bbox="CASE WHEN d.xmin IS NOT NULL THEN [d.xmin, d.ymin, d.xmax, d.ymax] END") + ", r.rank AS _rank\n"
        "FROM ranked r JOIN d USING (url);\n"
    )


_SCHEMA_TO_DUCKDB = {**_JSON_TO_DUCKDB, "object": "JSON", "array": "JSON"}


def _describe_sql(compiled: list[CompiledStream]) -> str:
    """opendata_describe(name): one row per argument, then per column, of a function."""
    rows = []
    for c in compiled:
        for p in c.params:
            t = p.schema.get("type", "string")
            t = next((x for x in (t if isinstance(t, list) else [t]) if x != "null"), "string")
            limits = ", ".join(
                f"{k} {p.schema[k]}" for k in ("minimum", "maximum") if k in p.schema
            ) or (f"one of {p.schema['enum']}" if "enum" in p.schema else "")
            examples = "; ".join(str(e) for e in p.schema.get("examples") or [])
            default = "" if p.required or p.default is None else str(p.default)
            desc = ("(secret) " if p.schema.get("airbyte_secret") else "") + p.description
            rows.append((c.macro, "argument", p.name, _SCHEMA_TO_DUCKDB.get(t, "VARCHAR"),
                         "yes" if p.required else "no", default, desc, limits, examples))
        for col in c.columns:
            rows.append((c.macro, "column", col.name, col.type, "", "", col.description, "", ""))
    values = ",\n  ".join("(" + ", ".join(_sql_str(str(v)) for v in r) + ")" for r in rows)
    return (
        "CREATE OR REPLACE MACRO opendata_describe(fn) AS TABLE\n"
        "SELECT * EXCLUDE (function) FROM (VALUES\n  " + values + "\n"
        ") AS t(function, kind, name, type, required, \"default\", description, limits, examples)\n"
        "WHERE function = fn;\n"
    )


def build_bundle(recipe_paths: list[Path], runtime: int | None = None) -> str:
    """Every recipe's macros, plus the runtime helpers, catalog and describe, as the extension runs them. With
    `runtime`, only the streams an extension of that runtime can run, behind the `-- opendata-runtime: <n>` line
    opendata_load checks."""
    recipes = [load_recipe(p) for p in sorted(recipe_paths)]
    ids = [r.id for r in recipes]
    dupes = {i for i in ids if ids.count(i) > 1}
    if dupes:
        raise CompileError(f"duplicate recipe ids: {sorted(dupes)}")
    compiled: list[CompiledStream] = []
    for r in recipes:
        compiled += compile_recipe(r)
    names = [c.macro for c in compiled]
    clashes = {n for n in names if names.count(n) > 1}
    if clashes:
        raise CompileError(f"functions defined twice: {sorted(clashes)}")
    if runtime is not None:
        compiled = [c for c in compiled if c.runtime <= runtime]
    body = "\n".join(f"-- {c.macro}: {c.title} ({c.recipe_id})\n{c.sql}" for c in compiled)
    macros = (runtime_sql(RUNTIME if runtime is None else runtime) + "\n" + body + "\n" + _catalog_sql(recipes, compiled) + "\n" + _describe_sql(compiled)
              + "\n" + _search_sql(recipes, compiled) + "\n" + _catalog_search_sql())
    if runtime is None:  # embedded in the extension, which loads spatial itself when a function needs it
        return macros
    # a file for opendata_load
    needs = max([1] + [c.runtime for c in compiled])
    if runtime >= 3 and "_opendata_bbox(" in body:  # its helper calls opendata_bbox
        needs = max(needs, 3)
    return (f"-- opendata-runtime: {needs}\n"
            "-- opendata recipes for the extension: CALL opendata_update(), or CALL opendata_load('<this url>').\n"
            "-- Generated by `opendata docs` from recipes/. Do not edit.\n" + macros)


def macros_header(recipe_paths: list[Path]) -> str:
    """The extension's macros as a C++ header: one string per CREATE MACRO statement.

    Each statement is split into raw-string pieces of at most 8 KB (MSVC caps a single literal at 16 KB). The array is
    fenced off from clang-format: `make format-check` would reflow it once a statement is split into pieces.
    """
    sql = build_bundle(recipe_paths)
    statements = ["CREATE " + part.strip() for part in re.split(r"(?m)^CREATE ", sql) if part.strip() and not part.strip().startswith("--")]
    # re.split drops leading comments into the previous part; keep only the statements
    statements = [st for st in statements if st.startswith("CREATE OR REPLACE MACRO")]
    delim = "__opendata__"
    lines = [
        "// Generated by `opendata build` from recipes/. Do not edit.",
        "#pragma once",
        "",
        "namespace duckdb {",
        "",
        "// clang-format off",
        "static const char *const OPENDATA_MACROS[] = {",
    ]
    for st in statements:
        st = "\n".join(line for line in st.splitlines() if not line.startswith("-- "))
        if f'){delim}"' in st:
            raise CompileError("macro SQL contains the raw string delimiter")
        pieces = [st[i : i + 8000] for i in range(0, len(st), 8000)]
        lines.append("    " + "\n    ".join(f'R"{delim}({piece}){delim}"' for piece in pieces) + ",")
    lines += ["    nullptr};", "// clang-format on", "", "} // namespace duckdb", ""]
    return "\n".join(lines)
