# ArcGIS Services

Most public GIS data in the US is served by ArcGIS MapServers and FeatureServers. Their recipes are
generated, not written.

To read a layer once, you don't need a recipe: with the extension,
[`opendata_arcgis`](/functions/core#opendata-arcgis) reads any layer by its URL.

```sql
FROM opendata_arcgis('https://maps.wake.gov/arcgis/rest/services/Property/Parcels/MapServer/0',
                     bbox := '-78.66,35.77,-78.62,35.80');
```

To find one, [`opendata_search`](/functions/core#opendata-search) searches the open data services of the catalog
along with the functions, or open the [catalog](/catalog) page:

```sql
SELECT title, publisher, example
FROM opendata_search('parcels', bbox := '-78.66,35.77,-78.62,35.80', kind := 'arcgis');
```

Add a recipe when a layer is worth a name everyone can use, column descriptions and a nightly test.

## Find a service

Cities, counties, states and federal agencies list most of their services on ArcGIS Online.
`opendata arcgis search` searches it and prints the `add` line for each service it finds:

```sh
uv run opendata arcgis search "fire hydrants" --bbox=-79,35.7,-78.5,36 --check
```
```
Fire_Hydrants_Zones
  Feature Service, GISadmin_apexnc, 780 views
  https://services1.arcgis.com/nry3yyvaEfskMEXA/arcgis/rest/services/Fire_Hydrants_Zones/FeatureServer
  uv run opendata arcgis add https://services1.arcgis.com/.../FeatureServer --id fire_hydrants_zones --test-bbox=-78.9581,35.7,-78.803,35.7782

OutOfServiceHydrants
  Feature Service, townofcary_carync, 28,167 views
  ...
```

- **`--bbox`** keeps services whose extent overlaps it, the most local first: a town's layer comes before a
  state's, and both before a class exercise that claims the whole world. The test bbox it suggests is the
  part of the service's extent inside yours.
- **`--check`** asks each service whether it answers and can be queried, and leaves out the ones that
  can't. Without it, a dead server or a map that only serves pictures shows up too.
- **`--owner nconemap`** keeps one account's services. **`--popular`** sorts by views. **`--json`**
  prints one JSON object per line.
- A service that already has a recipe says so instead of printing an `add` line.
- Anyone can publish on ArcGIS Online: read the credits and license it prints before adding a service.
  A service on an agency's own server that is not listed there won't be found: open its
  `https://<server>/arcgis/rest/services` page instead.

### List every service

`opendata arcgis harvest` lists every public Feature and Map Service on ArcGIS Online in one Parquet file:

```sh
uv run opendata arcgis harvest harvest/ --bbox=-179.2,18.9,-66.9,71.4 --parquet services.parquet
```

- A search returns at most 10,000 results, so each month is split by creation time until every part fits.
  One file per month is written to `harvest/`; run the command again to resume after an interruption or
  to refresh the current month.
- A second pass asks ArcGIS Hub which of those items organizations publish on their open data sites and
  sets `open_data`: `WHERE open_data AND NOT tiles` keeps cities', counties', states' and agencies'
  queryable services.
- One row per item: several items can point at the same service, so group by `service_url`.
- `--pause` (default 0.5 s) is the wait between requests. The US since 2012 is roughly 25,000 requests.

### The catalog's services

The catalog (`catalog.parquet`, which `opendata_search` and the catalog page read) holds the open data
services of the publishers in `catalog/arcgis_publishers.yaml`: a server's host, or an ArcGIS Online
organization (`services<N>.arcgis.com/<org key>`). The services themselves are not committed. A snapshot of them
is built from a harvest and published as the `arcgis-services.parquet` asset of the `arcgis-catalog` release:

```sh
uv run opendata arcgis snapshot services.parquet   # writes .cache/arcgis-services.parquet, adds new publishers
uv run opendata catalog                            # writes docs/public/catalog.parquet
```

`snapshot` keeps open data Feature and Map Services that can be queried, one row per service, and adds the
publishers it hasn't seen to `catalog/arcgis_publishers.yaml`, named after their ArcGIS Online organization where
there is one. It never changes an entry already there: edit an entry to rename a publisher (`name`), give its
services a default `license` or `attribution`, leave out some of its services (`skip`), or leave it out of the
catalog (`exclude: true`).

Every week a workflow asks each service of the snapshot whether it still answers, and publishes the snapshot again
with the answers (`.github/workflows/arcgis-catalog.yml`):

```sh
uv run opendata arcgis check      # one request per service, `<url>?f=json`; writes the result into the snapshot
```

A service is left out of the catalog when its server says it needs a login (an ArcGIS token), can't be queried,
or has no layers, and when it failed two checks in a row (not found, refused, an error, or no answer), so a server
that is down for a day comes back the next week. The check asks a publisher's own server at most 2 requests at a time (ArcGIS Online's servers,
8). It gives up on a publisher's own server that didn't answer 3 requests in a row instead of waiting for each of its
services: those fail the check only when the server answered none of that week's requests, and are asked first the
next week otherwise.

## Add a service

```sh
uv run opendata arcgis add \
  https://services.arcgis.com/QVENGdaPbd4LUkLV/arcgis/rest/services/USFWS_Critical_Habitat/FeatureServer \
  --id usfws_critical_habitat --test-bbox=-84.5,30.0,-83.5,31.0 --tags environment,wildlife
```
```
recipes/usfws_critical_habitat.yaml: +final_critical_habitat_features, +proposed_critical_habitat_features
```

The generator reads the service's layer list and writes one recipe with one function per feature layer:

- **Names** come from the layer names, prefixed by their group layers, so three layers called
  "Census Tracts" become `census_tracts`, `acs_2025_census_tracts` and `census_2020_census_tracts`.
  Tables, group layers and raster layers are skipped. `--layers 0,3,7` keeps only those layers.
- **Columns** come from the layer's fields: integers, doubles, strings and dates (epoch milliseconds),
  plus `geometry` as `GEOMETRY`. Their descriptions come from the service when it has them: a field's own
  description, else the field definitions in the ArcGIS Online item's FGDC metadata, else the field's alias.
  For a service without them, write them in the recipe ([Column descriptions](/guide/writing-recipes#column-descriptions)).
- **Arguments** are `bbox` (required; text or a `GEOMETRY`, whose bounding box is sent), `where` (an ArcGIS WHERE clause, sent to the server),
  `page_size` (at most the service's `maxRecordCount`) and `max_allowable_offset`: geometry is
  simplified by 0.0001° (about 10 m) unless you pass `NULL`. Simplifying cut one Critical Habitat
  query from 27 s to 5 s.
- **Paging** is stable: pages are ordered by each layer's own object-id field.
- **Tests**, one per layer, are sized from today's feature count in the test box, which is shrunk
  until it holds at most 2,000 features. `min_rows` is half of today's count.

Then fill in `homepage`, `license`, `attribution` and `maintainers` under `metadata.opendata`.

Two options for services that need them:

- **`--function <name>`** names the function of a one-layer service, instead of `<id>_<layer>`:
  ```sh
  uv run opendata arcgis add \
    https://services.arcgis.com/xOi1kZaI0eWDREZv/arcgis/rest/services/NTAD_National_Bridge_Inventory/FeatureServer \
    --id bts_bridges --function bts_bridges --test-bbox=-95.6,29.6,-95.2,29.9 --tags transportation,bridges
  ```
  It is stored as `metadata.opendata.streams.<layer>.function` ([Function names](/guide/writing-recipes#function-names)),
  and `sync` keeps it.
- **`--volatile`** is for layers whose features come and go, such as current warnings or active fires: a box
  full of features today may be empty tomorrow. Their tests have `min_rows: 0`, so they prove the query
  runs and returns the right columns without counting rows. It is stored as `generator.volatile: true`.

## Keep it current

```sh
uv run opendata arcgis sync
```
```
recipes/usfws/critical_habitat.yaml: +roads, -points_2020, ~parcels (fields)
```

`sync` re-reads the service of every generated recipe and rewrites it: `+` a new layer, `-` a removed
one, `~` a layer whose fields changed. It keeps what people own in `metadata.opendata` (homepage,
license, attribution, maintainers, and any key you add) and rewrites the rest. A service that is down
fails only its own recipe.

A [scheduled workflow](https://github.com/am2222/duckdb-opendata/blob/main/.github/workflows/arcgis-sync.yml)
runs `sync` every Monday, live-tests the recipes that changed and opens a pull request. A removed layer
removes a function: check that before merging.

## Things ArcGIS servers do

- **HTTP 200 with an error.** A bad `where` answers `200 {"error": {"code": 400, ...}}`. Recipes turn
  it into an error.
- **Quotas.** ArcGIS Online allows 60 large-geometry requests a minute, then answers
  `200 {"error": {"code": 429}}`. The extension retries that like an HTTP 429.
- **`where=1=1`.** Some agency firewalls read it as SQL injection. Generated recipes never send a
  `where` you did not pass.
- **Long URLs.** ArcGIS Online answers `404 Not Found` to a query URL of about 2 KB. A layer with many
  fields (the National Bridge Inventory has 128) asks for `outFields=*` instead of listing them.
- **Simplifying drops the geometry.** Some layers with Z values (the National Levee Database's lines)
  answer `maxAllowableOffset` with `"geometry": null` on every feature. The generator tries one feature
  with and without it; when that happens, `max_allowable_offset` has no default (full detail) and the
  recipe records `generator.simplify: false`. A feature with no geometry is a `NULL` geometry, not an error.
- **Truncated pages.** A request for more than `maxRecordCount` features is cut short. `page_size`
  is capped at `maxRecordCount`, checked before the first request.
