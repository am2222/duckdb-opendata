"""Generate and refresh recipes for ArcGIS REST services (MapServer / FeatureServer).

`opendata arcgis add <service url> --id fema --test-bbox w,s,e,n` reads the service's layer list and
writes one recipe with a stream (one DuckDB function) per feature layer. `opendata arcgis sync` re-reads
every generated recipe's service and rewrites it, so new layers, removed layers and changed fields show
up as a diff (a scheduled CI job turns that diff into a pull request).

What the generator owns: `streams`, `definitions`, `spec`, `check`, `metadata.opendata.streams`,
`metadata.opendata.tests` and `metadata.opendata.generator.snapshot`. What people own and sync keeps:
the rest of `metadata.opendata` (homepage, license, attribution, maintainers, the generator settings).
"""

from __future__ import annotations

import html
import json
import re
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

AIRBYTE_VERSION = "7.49.0"
USER_AGENT = "duckdb-opendata-recipe-generator"
MAX_TEST_FEATURES = 2000  # a live test should page a little, not download a layer

# esriFieldType -> JSON Schema type; anything else (geometry, blob, raster, xml) is not a column
_FIELD_TYPES = {
    "esriFieldTypeOID": "integer",
    "esriFieldTypeSmallInteger": "integer",
    "esriFieldTypeInteger": "integer",
    "esriFieldTypeBigInteger": "integer",
    "esriFieldTypeSingle": "number",
    "esriFieldTypeDouble": "number",
    "esriFieldTypeString": "string",
    "esriFieldTypeGUID": "string",
    "esriFieldTypeGlobalID": "string",
    "esriFieldTypeDate": "integer",  # GeoJSON output: ms since epoch
    "esriFieldTypeDateOnly": "string",
    "esriFieldTypeTimeOnly": "string",
    "esriFieldTypeTimestampOffset": "string",
}


class ArcGISError(RuntimeError):
    pass


def _get_json(url: str, params: dict[str, Any] | None = None, attempts: int = 4) -> dict[str, Any]:
    query = urllib.parse.urlencode({**(params or {}), "f": "json"})
    full = f"{url}?{query}"
    last: Exception | None = None
    for attempt in range(attempts):
        try:
            req = urllib.request.Request(full, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=60) as resp:
                data = json.load(resp)
            if "error" in data:
                raise ArcGISError(f"{url}: {data['error']}")
            return data
        except ArcGISError:
            raise
        except Exception as e:  # network errors and 5xx: back off and retry
            last = e
            time.sleep(2**attempt)
    raise ArcGISError(f"{url}: {last}")


def _get_text(url: str) -> str:
    """A document, or "" when it can't be fetched (item metadata is optional)."""
    try:
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=60) as resp:
            return resp.read().decode("utf-8", "replace")
    except Exception:
        return ""


def _field_description(field: dict[str, Any]) -> str:
    """A field's own description (newer services keep one, as JSON {"value": ...}), else its alias when that says
    more than the name."""
    raw = field.get("description")
    if raw:
        try:
            value = json.loads(raw).get("value") if isinstance(raw, str) and raw.lstrip().startswith("{") else raw
        except (ValueError, AttributeError):
            value = raw
        if value and str(value).strip():
            return _plain(str(value))
    alias = field.get("alias")
    return _plain(alias) if alias not in (None, field["name"]) else ""


def _norm(text: str) -> str:
    return re.sub(r"[^0-9a-z]+", "", text.lower())


def _item_definitions(info: dict[str, Any]) -> dict[str, dict[str, str]]:
    """{entity label: {field: definition}} from the FGDC metadata of the service's ArcGIS Online item, where an
    agency documents its fields (`<detailed><attr><attrlabl>/<attrdef>`). Parsed with regular expressions: the
    document is someone else's, and these few tags need no XML parser."""
    item = info.get("serviceItemId")
    if not item or not re.fullmatch(r"[0-9a-f]{32}", str(item)):
        return {}
    xml = _get_text(f"https://www.arcgis.com/sharing/rest/content/items/{item}/info/metadata/metadata.xml")
    out: dict[str, dict[str, str]] = {}
    for block in re.findall(r"<detailed\b.*?</detailed>", xml, re.S):
        label = re.search(r"<enttypl>(.*?)</enttypl>", block, re.S)
        defs = {}
        for attr in re.findall(r"<attr>.*?</attr>", block, re.S):
            name = re.search(r"<attrlabl>(.*?)</attrlabl>", attr, re.S)
            definition = re.search(r"<attrdef>(.*?)</attrdef>", attr, re.S)
            if name and definition and _plain(html.unescape(definition.group(1))):
                defs[name.group(1).strip()] = _plain(html.unescape(definition.group(1)))
        out[_norm(label.group(1)) if label else ""] = defs
    return out


def service_url(url: str) -> str:
    """The MapServer/FeatureServer URL of a service or of one of its layers."""
    m = re.match(r"(?i)^(https?://.+?/(?:MapServer|FeatureServer))(?:/\d+)?/?$", url.strip())
    if not m:
        raise ArcGISError(f"not an ArcGIS MapServer/FeatureServer URL: {url}")
    return m.group(1)


def snake(text: str) -> str:
    s = re.sub(r"[^0-9a-zA-Z]+", "_", text).strip("_").lower()
    s = re.sub(r"_+", "_", s)
    m = re.match(r"^(\d+)_(.+)$", s)  # "2020 Census Blocks" -> census_blocks_2020
    if m:
        s = f"{m.group(2)}_{m.group(1)}"
    if not s or not s[0].isalpha():
        s = f"layer_{s}"
    return s


def _plain(text: str | None, limit: int = 300) -> str:
    text = re.sub(r"<[^>]+>", " ", text or "")
    text = re.sub(r"\s+", " ", text).strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


@dataclass
class Layer:
    id: int
    name: str
    stream: str
    title: str
    description: str
    geometry_type: str
    max_record_count: int
    oid_field: str
    fields: list[tuple[str, str, str]]  # (name, json type, description)


def read_layers(service: str, only: list[int] | None = None) -> tuple[dict[str, Any], list[Layer]]:
    """The service's info and its feature layers (tables, group, raster and annotation layers skipped)."""
    info = _get_json(service)
    by_id = {l["id"]: l for l in info.get("layers", [])}
    details = _get_json(f"{service}/layers").get("layers", [])
    definitions = _item_definitions(info)
    layers: list[Layer] = []
    for d in details:
        if d.get("type") != "Feature Layer" or not d.get("geometryType"):
            continue
        if only is not None and d["id"] not in only:
            continue
        names = [d["name"]]
        parent = by_id.get(d["id"], {}).get("parentLayerId", -1)
        while parent is not None and parent >= 0 and parent in by_id:  # group layers prefix the name
            names.insert(0, by_id[parent]["name"])
            parent = by_id[parent].get("parentLayerId", -1)
        # the layer's own definitions in the item metadata, or the only ones there
        item_defs = definitions.get(_norm(d["name"])) or (next(iter(definitions.values())) if len(definitions) == 1 else {})
        fields = [
            (f["name"], _FIELD_TYPES[f["type"]], _field_description(f) if f.get("description") else
             item_defs.get(f["name"]) or _field_description(f))
            for f in d.get("fields") or []
            if f.get("type") in _FIELD_TYPES
        ]
        layers.append(
            Layer(
                id=d["id"],
                name=d["name"],
                stream=snake(" ".join(names)),
                title=" / ".join(names),
                description=_plain(d.get("description")),
                geometry_type=d["geometryType"],
                max_record_count=int(d.get("maxRecordCount") or info.get("maxRecordCount") or 1000),
                oid_field=d.get("objectIdField")
                or next((f["name"] for f in d.get("fields") or [] if f.get("type") == "esriFieldTypeOID"), "OBJECTID"),
                fields=fields,
            )
        )
    seen: dict[str, int] = {}
    for layer in sorted(layers, key=lambda l: l.id):  # unique stream names, stable across syncs
        if layer.stream in seen:
            layer.stream = f"{layer.stream}_{layer.id}"
        seen[layer.stream] = layer.id
    return info, sorted(layers, key=lambda l: l.id)


def _count(service: str, layer: int, bbox: list[float]) -> int:
    data = _get_json(
        f"{service}/{layer}/query",
        {
            "returnCountOnly": "true",
            "geometry": ",".join(map(str, bbox)),
            "geometryType": "esriGeometryEnvelope",
            "inSR": "4326",
            "spatialRel": "esriSpatialRelIntersects",
        },
    )
    return int(data.get("count", 0))


SIMPLIFY = 0.0001  # degrees, about 10 m: the default max_allowable_offset
# ArcGIS Online answers HTTP 404 to a GET URL of about 2 KB, so a long field list becomes outFields=*
MAX_OUT_FIELDS = 1200


def _out_fields(layer: Layer) -> str:
    names = ",".join(f[0] for f in layer.fields)
    return names if names and len(names) <= MAX_OUT_FIELDS else "*"


def _simplifies(service: str, layer: Layer, bbox: list[float]) -> bool:
    """False when simplifying makes the server drop the layer's geometry: some Z-enabled layers answer
    maxAllowableOffset with "geometry": null on every feature. Points are never simplified."""
    if layer.geometry_type == "esriGeometryPoint":
        return True
    params = {"f": "geojson", "outSR": "4326", "inSR": "4326", "geometry": ",".join(map(str, bbox)),
              "geometryType": "esriGeometryEnvelope", "spatialRel": "esriSpatialRelIntersects",
              "outFields": layer.oid_field, "resultRecordCount": "1"}
    try:
        plain = _get_json(f"{service}/{layer.id}/query", params).get("features") or []
        simple = _get_json(f"{service}/{layer.id}/query", {**params, "maxAllowableOffset": str(SIMPLIFY)}).get("features") or []
    except ArcGISError:
        return True  # can't tell: keep the default
    return not (plain and plain[0].get("geometry") and simple and not simple[0].get("geometry"))


def _shrink(bbox: list[float], factor: float) -> list[float]:
    w, s, e, n = bbox
    cx, cy = (w + e) / 2, (s + n) / 2
    hw, hh = (e - w) / 2 * factor, (n - s) / 2 * factor
    return [round(cx - hw, 5), round(cy - hh, 5), round(cx + hw, 5), round(cy + hh, 5)]


def test_for(service: str, layer: Layer, bbox: list[float], volatile: bool = False) -> dict[str, Any]:
    """A live test for one layer: a bbox with some but not too many features, and a floor on the count. A volatile
    layer (current warnings, active fires) may be empty any day, so its test only proves the query runs."""
    count = _count(service, layer.id, bbox)
    for _ in range(8):
        if count <= MAX_TEST_FEATURES:
            break
        bbox = _shrink(bbox, 0.5)
        count = _count(service, layer.id, bbox)
    test: dict[str, Any] = {"stream": layer.stream, "config": {"bbox": ",".join(map(str, bbox))}}
    if count == 0:
        test["min_rows"] = 0  # no features here: the test still proves the query and its columns bind
        return test
    test["min_rows"] = 0 if volatile else max(1, count // 2)  # half of today's count catches a broken query
    test["columns"] = {"geometry": "GEOMETRY"}
    return test


def _schema(layer: Layer) -> dict[str, Any]:
    props: dict[str, Any] = {}
    for name, jtype, desc in layer.fields:
        prop: dict[str, Any] = {"type": [jtype, "null"]}
        if desc:
            prop["description"] = desc
        props[name] = prop
    props["geometry"] = {"type": "object", "format": "geojson", "description": f"{layer.geometry_type}, EPSG:4326"}
    return {"type": "object", "properties": props}


def build_recipe(service: str, recipe_id: str, test_bbox: list[float], only: list[int] | None,
                 keep: dict[str, Any] | None = None) -> dict[str, Any]:
    """The whole recipe for a service. `keep` is an existing recipe's metadata.opendata, whose
    human-owned keys are carried over."""
    info, layers = read_layers(service, only)
    if not layers:
        raise ArcGISError(f"{service}: no feature layers")
    page_max = min(l.max_record_count for l in layers)
    page_default = min(page_max, 1000)

    keep = dict(keep or {})
    volatile = bool((keep.get("generator") or {}).get("volatile"))
    simplify = all(_simplifies(service, l, test_bbox) for l in layers)
    meta: dict[str, Any] = {
        "id": recipe_id,
        "homepage": keep.get("homepage") or service,
        "license": keep.get("license") or "see the service's terms of use",
        "attribution": keep.get("attribution") or _plain(info.get("copyrightText")) or service,
        "maintainers": keep.get("maintainers") or [],
        "generator": {
            "type": "arcgis",
            "url": service,
            "layers": only if only is not None else "all",
            "test_bbox": test_bbox,
            **({"volatile": True} if volatile else {}),
            **({} if simplify else {"simplify": False}),  # found by the generator: geometry is null when simplified
            "snapshot": {"layers": {l.stream: l.id for l in layers}},
        },
        # a stream's title comes from the service; its other keys (tags) are people's and stay
        "streams": {l.stream: {**((keep.get("streams") or {}).get(l.stream) or {}), "title": l.title} for l in layers},
        "tests": [test_for(service, l, test_bbox, volatile) for l in layers],
    }
    for k, v in keep.items():  # anything else people added stays
        if k not in meta:
            meta[k] = v

    streams = []
    for l in layers:
        streams.append(
            {
                "$ref": "#/definitions/layer_stream",
                "name": l.stream,
                "$parameters": {"layer": str(l.id), "order_by": l.oid_field, "out_fields": _out_fields(l)},
                "schema_loader": {"type": "InlineSchemaLoader", "schema": _schema(l)},
            }
        )
    description = _plain(info.get("serviceDescription") or info.get("description")) or f"ArcGIS service {service}"
    return {
        "version": AIRBYTE_VERSION,
        "type": "DeclarativeSource",
        "description": description,
        "metadata": {"opendata": meta},
        "spec": {
            "type": "Spec",
            "documentation_url": service,
            "connection_specification": {
                "$schema": "http://json-schema.org/draft-07/schema#",
                "type": "object",
                "required": ["bbox"],
                "properties": {
                    "bbox": {
                        "type": "string",
                        "description": "west,south,east,north in EPSG:4326, or a GEOMETRY whose bounding box is used",
                        "examples": [",".join(map(str, test_bbox))],
                    },
                    "where": {"type": "string", "description": "ArcGIS WHERE clause on the layer's fields (not sent when NULL)"},
                    "max_allowable_offset": {
                        "type": "number",
                        **({"default": SIMPLIFY} if simplify else {}),
                        "minimum": 0,
                        "description": "simplify geometry by this many degrees (0.0001 is about 10 m); NULL for full detail"
                        + ("" if simplify else " (the default: this service drops the geometry when asked to simplify it)"),
                    },
                    "page_size": {
                        "type": "integer",
                        "default": page_default,
                        "minimum": 1,
                        "maximum": page_max,
                        "description": f"features per request (the service's maxRecordCount is {page_max})",
                    },
                },
            },
        },
        "check": {"type": "CheckStream", "stream_names": [layers[0].stream]},
        "definitions": {
            "arcgis_query": {
                "type": "HttpRequester",
                "url_base": service,
                "path": "/{{ parameters.layer }}/query",
                "http_method": "GET",
                "request_parameters": {
                    "f": "geojson",
                    "outSR": "4326",
                    "inSR": "4326",
                    "outFields": "{{ parameters.out_fields }}",
                    "orderByFields": "{{ parameters.order_by }}",  # stable paging
                    "geometryType": "esriGeometryEnvelope",
                    "spatialRel": "esriSpatialRelIntersects",
                    "geometry": "{{ config['bbox'] }}",
                    "where": "{{ config['where'] }}",
                    "maxAllowableOffset": "{{ config['max_allowable_offset'] }}",
                    "geometryPrecision": "6",
                },
                "error_handler": {
                    "type": "DefaultErrorHandler",
                    "max_retries": 3,
                    "response_filters": [
                        {
                            "type": "HttpResponseFilter",
                            "action": "FAIL",
                            "predicate": "{{ 'error' in response }}",
                            "error_message": "API error",
                        }
                    ],
                },
            },
            "layer_stream": {
                "type": "DeclarativeStream",
                "retriever": {
                    "type": "SimpleRetriever",
                    "requester": {"$ref": "#/definitions/arcgis_query"},
                    "paginator": {
                        "type": "DefaultPaginator",
                        "pagination_strategy": {"type": "OffsetIncrement", "page_size": "{{ config['page_size'] }}"},
                        "page_size_option": {"type": "RequestOption", "inject_into": "request_parameter", "field_name": "resultRecordCount"},
                        "page_token_option": {"type": "RequestOption", "inject_into": "request_parameter", "field_name": "resultOffset"},
                    },
                    "record_selector": {
                        "type": "RecordSelector",
                        "extractor": {"type": "DpathExtractor", "field_path": ["features"]},
                    },
                },
                "transformations": [{"type": "DpathFlattenFields", "field_path": ["properties"]}],
            },
        },
        "streams": streams,
    }


HEADER = """\
# Generated by `opendata arcgis add` from {url}
# Refreshed by `opendata arcgis sync`: edit only metadata.opendata (homepage, license, attribution,
# maintainers, generator settings). Everything else is rewritten from the service on each sync.
"""


def dump(recipe: dict[str, Any]) -> str:
    class Dumper(yaml.SafeDumper):
        pass

    Dumper.ignore_aliases = lambda *_: True  # type: ignore[method-assign]
    url = recipe["metadata"]["opendata"]["generator"]["url"]
    return HEADER.format(url=url) + yaml.dump(recipe, Dumper=Dumper, sort_keys=False, width=120, allow_unicode=True)


def write(path: Path, recipe: dict[str, Any]) -> str:
    """Write the recipe; returns a one-line summary of what changed against the file on disk."""
    old_layers: dict[str, int] = {}
    old_fields: dict[str, list[str]] = {}
    if path.exists():
        old = yaml.safe_load(path.read_text())
        old_layers = ((old["metadata"]["opendata"].get("generator") or {}).get("snapshot") or {}).get("layers") or {}
        for s in old.get("streams") or []:
            old_fields[s["name"]] = list(((s.get("schema_loader") or {}).get("schema") or {}).get("properties") or {})
    new_layers = recipe["metadata"]["opendata"]["generator"]["snapshot"]["layers"]
    added = sorted(set(new_layers) - set(old_layers))
    removed = sorted(set(old_layers) - set(new_layers))
    changed = sorted(
        s["name"]
        for s in recipe["streams"]
        if s["name"] in old_fields and old_fields[s["name"]] != list(s["schema_loader"]["schema"]["properties"])
    )
    text = dump(recipe)
    rewritten = path.exists() and path.read_text() != text
    if not path.exists() or rewritten:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    parts = [f"+{a}" for a in added] + [f"-{r}" for r in removed] + [f"~{c} (fields)" for c in changed]
    if parts:
        return ", ".join(parts)
    # descriptions, a test's row count or a page size: worth a look in the diff, not a change to the functions
    return "no layer or field changes, other details updated" if rewritten else "no layer or field changes"
