# duckdb-opendata

[![Nightly live tests](https://img.shields.io/github/actions/workflow/status/am2222/duckdb-opendata/ci.yml?branch=main&style=flat&label=nightly%20live%20tests&labelColor=1d1d1b)](https://github.com/am2222/duckdb-opendata/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/am2222/duckdb-opendata?style=flat&label=release&labelColor=1d1d1b&color=fff100)](https://github.com/am2222/duckdb-opendata/releases/latest)
[![DuckDB 2.0](https://img.shields.io/badge/DuckDB-2.0-fff100?style=flat&logo=duckdb&logoColor=fff100&labelColor=1d1d1b)](https://duckdb.org)
[![Docs](https://img.shields.io/badge/docs-catalog-fff100?style=flat&labelColor=1d1d1b)](https://am2222.github.io/duckdb-opendata/catalog)
[![License: MIT](https://img.shields.io/github/license/am2222/duckdb-opendata?style=flat&labelColor=1d1d1b&color=fff100)](LICENSE)

Query public data sources as DuckDB tables. Each source is a **recipe**, a declarative file in a
standard format, compiled into DuckDB table functions. Every recipe is tested against the live source
every night.

```sql
SELECT FLD_ZONE, count(*) AS polygons
FROM fema_flood_zones('-90.20,32.29,-90.17,32.31')   -- bbox: west,south,east,north
GROUP BY ALL ORDER BY polygons DESC;
```
```
┌──────────┬──────────┐
│ FLD_ZONE │ polygons │
├──────────┼──────────┤
│ AE       │       29 │
│ X        │       21 │
│ A        │        1 │
└──────────┴──────────┘
```

## Three kinds of recipes

| Kind | Format | Example |
|---|---|---|
| **API recipes**: paged HTTP APIs | [Airbyte declarative manifest](https://docs.airbyte.com/platform/connector-development/config-based/understanding-the-yaml-file/reference) | [recipes/usgs/earthquakes.yaml](recipes/usgs/earthquakes.yaml) |
| **Generated ArcGIS recipes**: one function per layer of an ArcGIS MapServer/FeatureServer, refreshed weekly | Airbyte manifest, written by `opendata arcgis add` | [recipes/usfws/critical_habitat.yaml](recipes/usfws/critical_habitat.yaml) |
| **File recipes**: Parquet/CSV files read in place | [Frictionless Data Package](https://datapackage.org/) | [recipes/hifld/datapackage.yaml](recipes/hifld/datapackage.yaml) |

Both formats are existing standards: a recipe is also a working Airbyte source or Data Package.

## Use it

The `opendata` extension (DuckDB 2.0) embeds every recipe and makes requests through DuckDB's own HTTP
stack (httpfs settings, proxy and secrets apply):

```sql
INSTALL opendata FROM community;   -- once it is published
LOAD opendata;
```

Until it is published, download your platform's file from the
[latest release](https://github.com/am2222/duckdb-opendata/releases/latest) and load it in DuckDB 2.0.1 with
unsigned extensions allowed:

```sh
duckdb -unsigned -c "LOAD 'opendata-osx_arm64.duckdb_extension'; FROM opendata_catalog()"
```

From Python: `duckdb.connect(config={"allow_unsigned_extensions": True})`, then the same `LOAD`.

You can also build it yourself ([below](#build-the-extension)).

Then:

```sql
FROM opendata_search('flood zones');         -- the functions for a question, with a query that runs
FROM opendata_catalog();                     -- every function, its arguments, license and attribution
FROM opendata_describe('hifld_hospitals');   -- arguments (limits, examples) and columns of one function

SELECT id, mag, place, epoch_ms(time) AS at
FROM usgs_earthquakes('2024-01-01', endtime := '2024-01-08', minmagnitude := 5)
ORDER BY mag DESC LIMIT 3;

-- the largest hospitals in Jackson, MS, and their census tracts: a Parquet file joined with an API
SELECT t.NAME AS tract, h.NAME AS hospital, h.BEDS
FROM hifld_hospitals('-90.25,32.28,-90.15,32.36') h
JOIN census_tracts('-90.25,32.28,-90.15,32.36') t ON ST_Intersects(h.geometry, t.geometry)
ORDER BY h.BEDS DESC NULLS LAST LIMIT 3;
```
```
┌─────────────────┬──────────────────────────────────────────┬────────┐
│      tract      │                 hospital                 │  BEDS  │
├─────────────────┼──────────────────────────────────────────┼────────┤
│ Census Tract 13 │ UNIVERSITY OF MISSISSIPPI MEDICAL CENTER │  697.0 │
│ Census Tract 16 │ MISSISSIPPI BAPTIST MEDICAL CENTER       │  638.0 │
│ Census Tract 13 │ ST. DOMINIC - JACKSON MEMORIAL HOSPITAL  │  571.0 │
└─────────────────┴──────────────────────────────────────────┴────────┘
```

- Required arguments are positional; optional ones are named (`minmagnitude := 5`). An optional
  argument left out is not sent to the source.
- Arguments are sent to the source. A SQL `WHERE` filters the result after it arrives: put what the
  source can filter on in the arguments.
- Paging is automatic. Argument limits (`page_size` must be <= the server's maximum, …) are checked
  before the first request.
- Failures are loud: an HTTP error after DuckDB's retries (`http_retries`), or an API's error body
  (ArcGIS answers HTTP 200 with `{"error": ...}`), raises an error. It never comes back as an empty table.
  An error body that asks to come back later (`{"error": {"code": 429}}`, ArcGIS Online's quota) is
  retried, with DuckDB's back-off.
- An API that needs a key reads it from a DuckDB secret, so it never appears in a query, or from an
  `api_key := ...` argument ([API Keys](https://am2222.github.io/duckdb-opendata/guide/api-keys)):
  `CREATE SECRET road511 (TYPE http, EXTRA_HTTP_HEADERS MAP {'X-API-Key': '...'}, SCOPE 'https://api.road511.com/')`.
- Geometry columns are `GEOMETRY` in EPSG:4326, unless the column's type names another CRS: a file recipe keeps the
  file's own (`tiger_*` is in EPSG:4269). Joining two fails with an error until you `ST_Transform` one.
- Results are ordinary tables: `CREATE TABLE hospitals AS FROM hifld_hospitals()`.

New and fixed recipes reach an installed extension without a new release: `CALL opendata_update();`
downloads the latest ([Updating Recipes](https://am2222.github.io/duckdb-opendata/guide/updating-recipes)).

From Python it is the same SQL after `LOAD opendata`.

## Sources

| Function | Source |
|---|---|
| `usgs_earthquakes(starttime, ...)` | USGS earthquake catalog |
| `fema_flood_zones(bbox, ...)` | FEMA National Flood Hazard Layer |
| `census_tracts(bbox, ...)`, `census_block_groups(bbox, ...)` | Census TIGERweb |
| `tiger_county`, `tiger_tract`, `tiger_place`, `tiger_cd`, `tiger_zcta520` and 34 more (all `bbox := NULL`) | Census TIGER/Line 2026, every layer with a file for the country or per state (GeoParquet) |
| `usfws_wetlands(bbox, ...)` | USFWS National Wetlands Inventory |
| `usfws_critical_habitat_final_critical_habitat_features(bbox, ...)`, `..._proposed_...` | USFWS Critical Habitat (generated) |
| `road511_events(...)`, `road511_features(feature_type, ...)` | Road511 traffic events and road features (needs an API key) |
| `bts_bridges`, `bts_tunnels`, `bts_rail_lines`, `bts_grade_crossings`, `bts_amtrak_stations`, `bts_transit_stops`, `bts_airports`, `bts_truck_parking`, `bts_alt_fuel_corridors`, `bts_fatal_crashes` (all `bbox, ...`) | U.S. DOT National Transportation Atlas Database (generated) |
| `nws_warnings(bbox, ...)` | NWS current watches, warnings and advisories (generated) |
| `nifc_fire_perimeters(bbox, ...)`, `nifc_fire_incidents(bbox, ...)` | Current wildfires, NIFC (generated) |
| `usace_dams(bbox, ...)`, `usace_levees_*(bbox, ...)` (18 layers), `usace_locks(bbox, ...)`, `usace_ports(bbox, ...)` | USACE National Inventory of Dams, National Levee Database, locks and principal ports (generated) |
| `hud_public_housing(bbox, ...)`, `hud_lihtc(bbox, ...)` | HUD public housing buildings and tax-credit properties (generated) |
| `hifld_hospitals`, `hifld_ems_stations`, `hifld_transmission_lines`, `hifld_electric_retail_territories`, `hifld_cellular_towers`, `hifld_antenna_structures` (all `bbox := NULL`) | HIFLD Open archive on Source Cooperative (GeoParquet) |
| `eia_petroleum_terminals(bbox, ...)` | EIA petroleum product terminals, via HIFLD (generated) |
| `entsog_operational_data(start_date, end_date, ...)`, `entsog_interconnections()` | ENTSOG gas flows and capacities in Europe, and the points that connect countries |
| `elexon_interconnector_flows(start_date, end_date)`, `elexon_generation_by_fuel(start_date, end_date)` | Elexon BMRS: Great Britain's electricity, by half-hour |
| `neso_generation_mix(...)` | NESO generation mix and carbon intensity of Great Britain since 2009 |
| `ember_electricity_yearly()` | Ember yearly electricity generation, capacity and emissions by country |
| `jodi_oil_primary()`, `jodi_oil_secondary()` | JODI monthly oil production, trade, demand and stocks by country, since January 2025 |
| `nve_reservoirs()`, `nve_reservoir_ranges()`, `ons_reservoirs()` | Hydropower reservoir filling in Norway (NVE) and Brazil (ONS) |
| `epoch_data_centers()`, `epoch_data_center_timelines()` | Epoch AI's largest AI data centers: power, capacity, cost |
| `climatetrace_sources(subsector, year, ...)` | Climate TRACE emissions of individual plants, mines and other sources |
| `climatewatch_historical_emissions(...)`, `climatewatch_ndc_content(iso_code3)` | Climate Watch emissions by country, and national climate pledges |
| `pegelonline_stations()`, `pegelonline_measurements(station, ...)` | Water levels on Germany's federal waterways (WSV PEGELONLINE) |
| `swpc_kp_index()`, `swpc_kp_forecast()`, `swpc_alerts()` | NOAA space weather: geomagnetic activity and alerts |
| `ofac_sdn()` | U.S. Treasury (OFAC) sanctions list, vessels included |

## Add a source

See [CONTRIBUTING.md](CONTRIBUTING.md). For an ArcGIS service it is one command:

```sh
uv run opendata arcgis add https://<host>/arcgis/rest/services/<name>/MapServer --id <id> --test-bbox=w,s,e,n --tags <category>
uv run opendata build && uv run pytest && uv run pytest -m live -k <id>
```

## How it works

`opendata build` checks every recipe against its format's own JSON Schema ([spec/](spec/): Airbyte
CDK 7.49.0 and Data Package 2.0), then compiles each stream or resource into a `CREATE MACRO … AS TABLE`:

- An API recipe becomes a query over its pages, which the extension fetches a few at a time, stopping early for a `LIMIT`.
- A file recipe becomes a `read_parquet`/`read_csv` over https URLs. Its bbox argument filters on the
  GeoParquet bbox column, so Parquet skips row groups outside it.

The macros are written to a C++ header the extension embeds; their requests go through DuckDB's HTTP stack. `opendata docs` also publishes them per runtime, for
`opendata_update()`.

The compiler supports a subset of Airbyte's components ([spec/SUBSET.md](spec/SUBSET.md)) and refuses
the rest with an error, so a recipe never compiles into SQL that does less than it says.

## Build the extension

```sh
git submodule update --init --recursive
OVERRIDE_GIT_DESCRIBE=v2.0.1 GEN=ninja make release        # the version must match your DuckDB
build/release/test/unittest --test-dir . "test/sql/*"
duckdb -unsigned -c "LOAD 'build/release/extension/opendata/opendata.duckdb_extension'; FROM opendata_catalog()"
```

`uv run pytest` then also runs the conformance tests against the built extension.

## License

MIT. Each source's data has its own license and attribution: see `opendata_catalog()`.
