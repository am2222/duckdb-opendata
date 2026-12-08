"""The ArcGIS recipe generator, against a canned service (no network)."""

from __future__ import annotations

import json
import re

import pytest
import yaml

from opendata import arcgis
from opendata.cli import airbyte_validator
from opendata.compiler import _resolve_refs, compile_recipe, load_recipe

SERVICE = "https://example.test/arcgis/rest/services/Demo/MapServer"


def fields(*extra):
    return [
        {"name": "OBJECTID", "type": "esriFieldTypeOID", "alias": "OBJECTID"},
        {"name": "NAME", "type": "esriFieldTypeString", "alias": "Name"},
        {"name": "AREA", "type": "esriFieldTypeDouble", "alias": "AREA"},
        {"name": "Shape", "type": "esriFieldTypeGeometry"},
        *extra,
    ]


def fake_service(layers):
    """A _get_json stand-in: service info, /layers, and returnCountOnly queries."""
    info = {
        "serviceDescription": "<p>Demo <b>service</b></p>",
        "copyrightText": "Demo Agency",
        "maxRecordCount": 2000,
        "layers": [{"id": l["id"], "name": l["name"], "parentLayerId": l.get("parent", -1)} for l in layers],
    }

    def get_json(url, params=None, attempts=4):
        if url == SERVICE:
            return info
        if url == f"{SERVICE}/layers":
            return {"layers": [{k: v for k, v in l.items() if k != "parent"} for l in layers]}
        if url.endswith("/query") and params and params.get("returnCountOnly"):
            w, s, e, n = map(float, params["geometry"].split(","))
            return {"count": int((e - w) * (n - s) * 10_000)}  # density: features per square degree
        if url.endswith("/query") and params and params.get("resultRecordCount") == "1":  # the simplify probe
            layer = int(url.split("/")[-2])
            broken = "maxAllowableOffset" in params and layer in BREAKS_ON_SIMPLIFY
            return {"features": [{"geometry": None if broken else {"type": "Point", "coordinates": [0, 0]}}]}
        raise AssertionError(f"unexpected request {url} {params}")

    return get_json


BREAKS_ON_SIMPLIFY: set[int] = set()  # layers whose geometry comes back null with maxAllowableOffset

LAYERS = [
    {"id": 0, "name": "Parcels", "type": "Feature Layer", "geometryType": "esriGeometryPolygon", "fields": fields()},
    {"id": 1, "name": "Group A", "type": "Group Layer"},
    {"id": 2, "name": "Parcels", "parent": 1, "type": "Feature Layer", "geometryType": "esriGeometryPolygon",
     "maxRecordCount": 500, "objectIdField": "FID",
     "fields": [{"name": "FID", "type": "esriFieldTypeOID"}, {"name": "BLOB", "type": "esriFieldTypeBlob"}]},
    {"id": 3, "name": "2020 Points", "type": "Feature Layer", "geometryType": "esriGeometryPoint", "fields": fields()},
    {"id": 4, "name": "Lookup", "type": "Table", "fields": fields()},
    {"id": 5, "name": "Elevation", "type": "Raster Layer"},
]


@pytest.fixture
def recipe(monkeypatch):
    monkeypatch.setattr(arcgis, "_get_json", fake_service(LAYERS))
    return arcgis.build_recipe(SERVICE, "demo", [-1.0, -1.0, 1.0, 1.0], None)


def test_service_url():
    assert arcgis.service_url(f"{SERVICE}/28") == SERVICE
    assert arcgis.service_url(f"{SERVICE}/") == SERVICE
    with pytest.raises(arcgis.ArcGISError):
        arcgis.service_url("https://example.test/data.geojson")


@pytest.mark.parametrize(
    "text, name",
    [("Flood Hazard Zones", "flood_hazard_zones"), ("2020 Census Blocks", "census_blocks_2020"), ("S_FIRM_Pan", "s_firm_pan"), ("123", "layer_123")],
)
def test_snake(text, name):
    assert arcgis.snake(text) == name


def test_only_feature_layers_with_unique_names(recipe):
    streams = {s["name"]: s["$parameters"]["layer"] for s in recipe["streams"]}
    # tables, group and raster layers are skipped; group names prefix their children
    assert streams == {"parcels": "0", "group_a_parcels": "2", "points_2020": "3"}
    assert recipe["metadata"]["opendata"]["streams"]["group_a_parcels"]["title"] == "Group A / Parcels"


def test_fields_and_paging(recipe):
    by_name = {s["name"]: s for s in recipe["streams"]}
    props = by_name["parcels"]["schema_loader"]["schema"]["properties"]
    assert props["OBJECTID"]["type"] == ["integer", "null"]
    assert props["AREA"]["type"] == ["number", "null"]
    assert props["NAME"]["description"] == "Name"
    assert "Shape" not in props  # the geometry field comes back as GeoJSON geometry instead
    assert props["geometry"]["format"] == "geojson"
    # blobs are not columns; each layer pages by its own object-id field
    assert list(by_name["group_a_parcels"]["schema_loader"]["schema"]["properties"]) == ["FID", "geometry"]
    assert by_name["group_a_parcels"]["$parameters"]["order_by"] == "FID"
    # page_size may not exceed the smallest maxRecordCount among the layers
    page = recipe["spec"]["connection_specification"]["properties"]["page_size"]
    assert page["maximum"] == 500 and page["default"] == 500


def test_tests_shrink_the_bbox_to_a_small_sample(recipe):
    for t in recipe["metadata"]["opendata"]["tests"]:
        w, s, e, n = map(float, t["config"]["bbox"].split(","))
        assert (e - w) * (n - s) * 10_000 <= arcgis.MAX_TEST_FEATURES
        assert t["min_rows"] >= 1 and t["columns"] == {"geometry": "GEOMETRY"}


def test_generated_recipe_is_valid_airbyte_and_compiles(recipe, tmp_path):
    errors = list(airbyte_validator().iter_errors(_resolve_refs(recipe, recipe)))
    assert not errors, [e.message for e in errors]
    path = tmp_path / "demo.yaml"
    path.write_text(arcgis.dump(recipe))
    macros = [s.macro for s in compile_recipe(load_recipe(path))]
    assert macros == ["demo_parcels", "demo_group_a_parcels", "demo_points_2020"]


def test_dump_round_trips(recipe):
    assert yaml.safe_load(arcgis.dump(recipe)) == recipe


def test_sync_keeps_human_metadata_and_reports_changes(monkeypatch, tmp_path, recipe):
    path = tmp_path / "demo.yaml"
    recipe["metadata"]["opendata"]["license"] = "CC-BY-4.0"
    recipe["metadata"]["opendata"]["maintainers"] = ["someone"]
    recipe["metadata"]["opendata"]["notes"] = "kept"
    assert arcgis.write(path, recipe) == "+group_a_parcels, +parcels, +points_2020"

    # the service gains a layer, loses one, and a field changes
    changed = [l for l in LAYERS if l["id"] != 3]
    changed[0] = {**changed[0], "fields": fields({"name": "ZONE", "type": "esriFieldTypeString"})}
    changed.append({"id": 6, "name": "Roads", "type": "Feature Layer", "geometryType": "esriGeometryPolyline", "fields": fields()})
    monkeypatch.setattr(arcgis, "_get_json", fake_service(changed))
    keep = yaml.safe_load(path.read_text())["metadata"]["opendata"]
    new = arcgis.build_recipe(SERVICE, "demo", [-1.0, -1.0, 1.0, 1.0], None, keep)
    assert arcgis.write(path, new) == "+roads, -points_2020, ~parcels (fields)"
    meta = yaml.safe_load(path.read_text())["metadata"]["opendata"]
    assert (meta["license"], meta["maintainers"], meta["notes"]) == ("CC-BY-4.0", ["someone"], "kept")
    assert arcgis.write(path, new) == "no layer or field changes"


def test_service_without_feature_layers(monkeypatch):
    monkeypatch.setattr(arcgis, "_get_json", fake_service([LAYERS[4], LAYERS[5]]))
    with pytest.raises(arcgis.ArcGISError, match="no feature layers"):
        arcgis.build_recipe(SERVICE, "demo", [-1.0, -1.0, 1.0, 1.0], None)


def test_volatile_layers_are_tested_without_a_row_floor(monkeypatch):
    """Current warnings or active fires come and go: the test proves the query runs, and sync keeps the setting."""
    monkeypatch.setattr(arcgis, "_get_json", fake_service(LAYERS))
    keep = {"generator": {"volatile": True}}
    meta = arcgis.build_recipe(SERVICE, "demo", [-1.0, -1.0, 1.0, 1.0], None, keep)["metadata"]["opendata"]
    assert meta["generator"]["volatile"] is True
    assert {t["min_rows"] for t in meta["tests"]} == {0}
    again = arcgis.build_recipe(SERVICE, "demo", [-1.0, -1.0, 1.0, 1.0], None, meta)["metadata"]["opendata"]
    assert again["generator"]["volatile"] is True


def test_a_layer_without_features_today_keeps_its_geometry_check(monkeypatch):
    """No warnings today must not drop the check from the recipe, only for the next sync to put it back."""
    monkeypatch.setattr(arcgis, "_count", lambda *a: 0)
    test = arcgis.test_for(SERVICE, arcgis.Layer(0, "Warnings", "warnings", "Warnings", "", "esriGeometryPolygon", 1000, "OBJECTID", []), [-1.0, -1.0, 1.0, 1.0])
    assert test["min_rows"] == 0 and test["columns"] == {"geometry": "GEOMETRY"}


def test_a_layer_keeps_its_function_name_across_syncs(monkeypatch, tmp_path, recipe):
    recipe["metadata"]["opendata"]["streams"]["parcels"]["function"] = "demo_lots"
    path = tmp_path / "demo.yaml"
    arcgis.write(path, recipe)
    keep = yaml.safe_load(path.read_text())["metadata"]["opendata"]
    new = arcgis.build_recipe(SERVICE, "demo", [-1.0, -1.0, 1.0, 1.0], None, keep)
    arcgis.write(path, new)
    assert "demo_lots" in [c.macro for c in compile_recipe(load_recipe(path))]


def test_add_names_a_single_layer_function(monkeypatch, tmp_path):
    from opendata import cli

    monkeypatch.setattr(arcgis, "_get_json", fake_service(LAYERS))
    out = tmp_path / "lots.yaml"
    cli.main(["arcgis", "add", SERVICE, "--id", "demo", "--layers", "0", "--test-bbox=-1,-1,1,1",
              "--function", "demo", "--volatile", "--out", str(out)])
    meta = yaml.safe_load(out.read_text())["metadata"]["opendata"]
    assert meta["streams"]["parcels"]["function"] == "demo"
    assert meta["generator"]["volatile"] is True
    with pytest.raises(SystemExit):  # one name can't go to several layers
        cli.main(["arcgis", "add", SERVICE, "--id", "demo", "--test-bbox=-1,-1,1,1", "--function", "demo",
                  "--out", str(tmp_path / "all.yaml")])


def test_long_field_lists_ask_for_every_field(monkeypatch):
    """ArcGIS Online answers 404 to a GET URL of about 2 KB: a layer with many fields asks for outFields=*."""
    many = fields(*({"name": f"FIELD_NUMBER_{i:03}_WITH_A_LONG_NAME", "type": "esriFieldTypeString"} for i in range(80)))
    layers = [{**LAYERS[0], "fields": many}, LAYERS[3]]
    monkeypatch.setattr(arcgis, "_get_json", fake_service(layers))
    recipe = arcgis.build_recipe(SERVICE, "demo", [-1.0, -1.0, 1.0, 1.0], None)
    out = {s["name"]: s["$parameters"]["out_fields"] for s in recipe["streams"]}
    assert out["parcels"] == "*"
    assert out["points_2020"] == "OBJECTID,NAME,AREA"


def test_a_layer_that_loses_its_geometry_when_simplified_is_not_simplified(monkeypatch):
    monkeypatch.setattr(arcgis, "_get_json", fake_service(LAYERS))
    props = lambda r: r["spec"]["connection_specification"]["properties"]["max_allowable_offset"]
    assert props(arcgis.build_recipe(SERVICE, "demo", [-1.0, -1.0, 1.0, 1.0], None))["default"] == 0.0001
    BREAKS_ON_SIMPLIFY.add(2)
    try:
        recipe = arcgis.build_recipe(SERVICE, "demo", [-1.0, -1.0, 1.0, 1.0], None)
    finally:
        BREAKS_ON_SIMPLIFY.clear()
    assert "default" not in props(recipe)
    assert recipe["metadata"]["opendata"]["generator"]["simplify"] is False


# ---------------------------------------------------------------- column descriptions

FGDC = """<?xml version="1.0"?><metadata><eainfo>
<detailed><enttyp><enttypl>Parcels</enttypl></enttyp>
  <attr><attrlabl>NAME</attrlabl><attrdef>Parcel name, as
     recorded</attrdef></attr>
  <attr><attrlabl>AREA</attrlabl><attrdef>Area in acres</attrdef></attr>
</detailed>
<detailed><enttyp><enttypl>Other Layer</enttypl></enttyp>
  <attr><attrlabl>NAME</attrlabl><attrdef>Not this one</attrdef></attr>
</detailed>
</eainfo></metadata>"""


def test_descriptions_come_from_the_fields_then_the_item_metadata(monkeypatch):
    described = fields()
    described[2] = {**described[2], "description": '{"value": "Area of the parcel, from the field", "fieldValueType": ""}'}
    layers = [{**LAYERS[0], "fields": described}]
    get_json = fake_service(layers)

    def with_item(url, params=None, attempts=4):
        data = get_json(url, params, attempts)
        return {**data, "serviceItemId": "0123456789abcdef0123456789abcdef"} if url == SERVICE else data

    monkeypatch.setattr(arcgis, "_get_json", with_item)
    monkeypatch.setattr(arcgis, "_get_text", lambda url: FGDC if url.endswith("/items/0123456789abcdef0123456789abcdef/info/metadata/metadata.xml") else "")
    recipe = arcgis.build_recipe(SERVICE, "demo", [-1.0, -1.0, 1.0, 1.0], None)
    props = recipe["streams"][0]["schema_loader"]["schema"]["properties"]
    assert props["NAME"]["description"] == "Parcel name, as recorded"          # item metadata, whitespace folded
    assert props["AREA"]["description"] == "Area of the parcel, from the field"  # the field's own wins


def test_no_item_metadata_is_fine(monkeypatch, recipe):
    props = recipe["streams"][0]["schema_loader"]["schema"]["properties"]
    assert props["NAME"]["description"] == "Name"  # the alias, as before


def test_sync_skips_recipes_that_are_not_generated(monkeypatch, tmp_path):
    from opendata import cli

    (tmp_path / "datapackage.yaml").write_text("name: files\nresources: []\n")
    assert cli.main(["arcgis", "sync", str(tmp_path / "datapackage.yaml")]) == 0


# ------------------------------------------------------------------ search


def _item(title, url, extent, owner="town", views=10, **extra):
    return {"title": title, "url": url, "owner": owner, "type": "Feature Service", "numViews": views,
            "extent": extent, "id": title.lower().replace(" ", ""), **extra}


SEARCH_RESULTS = [
    _item("World class exercise", "https://services.arcgis.com/a/arcgis/rest/services/Hydrants/FeatureServer",
          [[-180, -90], [180, 90]]),
    _item("Town hydrants", "https://services.arcgis.com/b/arcgis/rest/services/Hydrants/FeatureServer/0",
          [[-78.95, 35.65], [-78.73, 35.9]], accessInformation="Town GIS", licenseInfo="<a href='x'>Public &amp; free</a>"),
    _item("Tiles", "https://tiles.arcgis.com/tiles/c/arcgis/rest/services/Parcels/MapServer", [[-79, 35], [-78, 36]]),
    _item("No service", "", [[-79, 35], [-78, 36]]),
    _item("Town hydrants again", "https://services.arcgis.com/b/arcgis/rest/services/Hydrants/FeatureServer",
          [[-78.95, 35.65], [-78.73, 35.9]]),
    _item("State hydrants", "https://state.gov/arcgis/rest/services/Water/MapServer", [[-84.3, 33.8], [-75.4, 36.6]]),
]


@pytest.fixture
def searched(monkeypatch):
    calls = []

    def get_json(url, params=None, attempts=4):
        calls.append(params)
        assert url == arcgis.SEARCH_URL
        return {"total": 1307, "results": SEARCH_RESULTS, "nextStart": -1}

    monkeypatch.setattr(arcgis, "_get_json", get_json)
    return calls


def test_search_keeps_queryable_services_once(searched):
    total, hits = arcgis.search("hydrants")
    assert total == 1307
    assert [h.title for h in hits] == ["World class exercise", "Town hydrants", "State hydrants"]  # best match first
    q = searched[0]["q"]
    assert q.startswith("(hydrants) AND (") and 'type:"Feature Service"' in q and 'type:"Map Service"' in q
    town = hits[1]
    assert town.credits == "Town GIS" and town.license == "Public & free" and town.extent == [-78.95, 35.65, -78.73, 35.9]


def test_search_in_a_bbox_lists_local_services_first(searched):
    _, hits = arcgis.search("hydrants", bbox=[-79, 35.7, -78.5, 36], owner="townofcary", kind="feature", limit=2)
    assert [h.title for h in hits] == ["Town hydrants", "State hydrants"]
    assert hits[0].extent == [-78.95, 35.7, -78.73, 35.9]  # tested where the search asked
    p = searched[0]
    assert p["bbox"] == "-79,35.7,-78.5,36" and 'owner:"townofcary"' in p["q"] and "Map Service" not in p["q"]


def test_add_command_for_a_hit(searched):
    _, hits = arcgis.search("hydrants", bbox=[-79, 35.7, -78.5, 36], limit=1)
    assert arcgis.add_command(hits[0]) == (
        "uv run opendata arcgis add https://services.arcgis.com/b/arcgis/rest/services/Hydrants/FeatureServer/0"
        " --id town_hydrants --test-bbox=-78.95,35.7,-78.73,35.9")


@pytest.mark.parametrize(
    "info, status",
    [
        ({"capabilities": "Map,Query,Data", "layers": [{"id": 0}]}, "ok"),
        ({"capabilities": "Map", "layers": [{"id": 0}]}, "no Query capability (a picture of a map)"),
        ({"capabilities": "Query", "layers": []}, "no layers"),
    ],
)
def test_check(monkeypatch, info, status):
    monkeypatch.setattr(arcgis, "_get_json", lambda url, params=None, attempts=4: info)
    assert arcgis.check(arcgis.Hit("t", "o", "Feature Service", "https://x/arcgis/rest/services/S/FeatureServer/0",
                                   None, 0, "", "", "", "i")) == status


def test_known_services_names_the_recipe_of_a_service():
    from opendata.cli import RECIPES, recipe_paths

    known = arcgis.known_services(recipe_paths())
    assert known["https://services2.arcgis.com/fiapa4ga0iqkduv3/arcgis/rest/services/nid_v1/featureserver"] == RECIPES / "usace" / "dams.yaml"


# ------------------------------------------------------------------ harvest


def _fake_catalog(n_items, t0, t1):
    """n_items service items spread over [t0, t1), and a search that caps results like ArcGIS Online."""
    step = (t1 - t0) / n_items
    items = [_item(f"S{i}", f"https://h/arcgis/rest/services/S{i}/FeatureServer", None) | {"created": int(t0 + i * step)}
             for i in range(n_items)]
    calls = []

    def get_json(url, params=None, attempts=4):
        calls.append(params)
        lo, hi = map(int, re.search(r"created:\[(\d+) TO (\d+)\]", params["q"]).groups())
        match = [it for it in items if lo <= it["created"] <= hi]
        start = params["start"]
        if start + params["num"] - 1 > arcgis._CAP:
            raise arcgis.ArcGISError("Result window is too large")
        page = match[start - 1:start - 1 + params["num"]]
        nxt = start + len(page) if start - 1 + len(page) < len(match) else -1
        return {"total": min(len(match), arcgis._CAP), "results": page, "nextStart": nxt}

    return items, calls, get_json


def test_harvest_splits_a_window_over_the_cap(monkeypatch):
    monkeypatch.setattr(arcgis, "_CAP", 250)  # small, so the test needs no 10,000 items
    items, calls, get_json = _fake_catalog(600, 0, 600_000)
    monkeypatch.setattr(arcgis, "_get_json", get_json)
    rows = arcgis.harvest_window(0, 600_000, None, pause=0)
    assert sorted(r["id"] for r in rows) == sorted(it["id"] for it in items)  # every item, once
    assert all(p["sortField"] == "created" for p in calls)


def test_harvest_writes_a_file_per_month_and_resumes(monkeypatch, tmp_path):
    t0 = arcgis._months("2024-01", "2024-01")[0][1]
    _, calls, get_json = _fake_catalog(30, t0, t0 + 86_400_000 * 60)  # 30 items over January and February
    monkeypatch.setattr(arcgis, "_get_json", get_json)
    assert arcgis.harvest(tmp_path, "2024-01", "2024-02", None, pause=0, log=lambda m: None) == 30
    jan = (tmp_path / "2024-01.jsonl").read_text().splitlines()
    assert len(jan) == 16 and json.loads(jan[0])["service_url"].endswith("/FeatureServer")
    calls.clear()
    arcgis.harvest(tmp_path, "2024-01", "2024-02", None, pause=0, log=lambda m: None)
    assert len(calls) == 1  # January is done; only the last month is read again


def test_hub_pages_are_sorted_and_read_to_the_end(monkeypatch):
    seen = []

    def page(params, attempts=4):
        seen.append(params)
        start = params["startindex"]
        ids = [f"id{i}" for i in range(start, min(start + 100, 231))]
        return {"numberMatched": 230, "features": [{"properties": {"id": x}} for x in ids]}

    monkeypatch.setattr(arcgis, "_hub_page", page)
    ids = arcgis.hub_window(0, 1000, [-80, 35, -78, 36], kind="feature", pause=0)
    assert len(ids) == len(set(ids)) == 230
    assert [p["startindex"] for p in seen] == [1, 101, 201]
    assert all(p["sortBy"] == "properties.created" and p["openData"] == "true" and p["bbox"] == "-80,35,-78,36" for p in seen)
