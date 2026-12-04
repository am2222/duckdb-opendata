"""The ArcGIS recipe generator, against a canned service (no network)."""

from __future__ import annotations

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
