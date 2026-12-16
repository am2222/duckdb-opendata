# Core Functions

These come with every build, whatever the recipes are.

## opendata_search

### Signature

```sql
TABLE opendata_search(query VARCHAR, bbox := 'west,south,east,north', kind := 'function' | 'arcgis' | 'portolan',
                       k BIGINT := 10)
```

### Description

What can answer a question, best first: the functions the recipes define (`kind` `function`), the open data
ArcGIS services of the catalog (`kind` `arcgis`), which `opendata_arcgis` reads, and the GeoParquet collections of
[Portolan catalogs](/guide/portolan) (`kind` `portolan`), which `opendata_portolan` reads. Each row has:

- `kind`, `macro` (the function's name; NULL for a service or a collection), `title` and `publisher`
- `score` and `matched`, the words that matched
- `usage`, and `example`: a query that runs (a function's nightly live test, or the first 100 features of a service
  or a collection)
- `tags`, `description`, `license`, `attribution`, `url` and `docs` (a function's reference page, a service's
  ArcGIS Online page, or a collection's page in the Portolan browser)
- `needs_key` and `auth_secret`, for a source that needs a credential
- `bbox`, a service's or a collection's extent (NULL for a function)

Words are matched with BM25: in a function's name, title and tags (which count most), its source's description and
its columns; in a service's or a collection's title, tags (keywords), description and publisher. Plurals match singulars (`bridges`, `bridge`),
and a word matches longer words it starts (`flood` finds `flooding`). It matches words, not meanings: `train`
doesn't find `bts_amtrak_stations`, so try the words a source would use (`rail`, `amtrak`).

Results that match more of the words come first, then those that match in a name, title or tags. Among results that
match as well, a function comes before a service or a collection: functions are tested every night and their columns
are described. Then the higher score. Services and collections are ranked together.

`bbox` (EPSG:4326) keeps the services and collections whose extent overlaps it, and ranks one whose extent is much
larger than the bbox (a state's layer, or one that claims the whole world) below a local one. Functions are kept:
most of them take a `bbox`. With a bbox and an empty `query`, it lists the services and collections there, the
smallest extent first.

`kind := 'function'` searches the functions only, without the network. The services and collections come from the
catalog, `catalog.parquet` on the docs site, which the `opendata_catalog_url` setting names: when it can't be read
(offline), the search has the functions only, and `kind := 'arcgis'` or `'portolan'` is an error. Point the setting
at a local copy to search them offline.

### Example

```sql
SELECT kind, macro, title, matched FROM opendata_search('affordable housing', k := 3);
```
```
┌──────────┬───────────┬──────────────────────────────────────────┬───────────────────────┐
│   kind   │   macro   │                  title                   │        matched        │
├──────────┼───────────┼──────────────────────────────────────────┼───────────────────────┤
│ function │ hud_lihtc │ Low_Income_Housing_Tax_Credit_Properties │ [affordable, housing] │
│ arcgis   │ NULL      │ AffordableHousing                        │ [affordable, housing] │
│ arcgis   │ NULL      │ hex_affordable_housing                   │ [affordable, housing] │
└──────────┴───────────┴──────────────────────────────────────────┴───────────────────────┘
```

Then run the `example` of the one you want:

```sql
SELECT example FROM opendata_search('affordable housing', k := 1);
-- FROM hud_lihtc('-95.6,29.6,-95.2,29.9') LIMIT 10;

-- the services published for downtown Raleigh
SELECT title, publisher FROM opendata_search('', bbox := '-78.65,35.77,-78.63,35.79');

-- a local copy of the catalog
SET opendata_catalog_url = 'catalog.parquet';
```

## opendata_catalog

### Signature

```sql
TABLE opendata_catalog()
```

### Description

One row per function: `macro`, `recipe`, `stream`, `title`, `usage` (how to call it), `license`,
`attribution`, `homepage` and `tags`. Cite `attribution` when you publish results.

For a source that needs a credential: `auth` (how it is sent, e.g. `header X-API-Key`), `auth_scope`
(the URL prefix a DuckDB secret must be scoped to) and `auth_secret` (the `CREATE SECRET` statement to
run). They are NULL for a public source. See [API Keys](/guide/api-keys).

### Example

```sql
SELECT macro, recipe, usage FROM opendata_catalog() WHERE recipe = 'hifld' LIMIT 3;
```
```
┌──────────────────────────┬─────────┬────────────────────────────────────────┐
│          macro           │ recipe  │                 usage                  │
├──────────────────────────┼─────────┼────────────────────────────────────────┤
│ hifld_transmission_lines │ hifld   │ hifld_transmission_lines(bbox := NULL) │
│ hifld_antenna_structures │ hifld   │ hifld_antenna_structures(bbox := NULL) │
│ hifld_cellular_towers    │ hifld   │ hifld_cellular_towers(bbox := NULL)    │
└──────────────────────────┴─────────┴────────────────────────────────────────┘
```

## opendata_describe

### Signature

```sql
TABLE opendata_describe(fn VARCHAR)
```

### Description

The arguments, then the columns, of one function: `kind` (`argument` or `column`), `name`, `type`,
`required`, `default`, `description`, `limits` (checked before the first request) and `examples`.

### Example

```sql
SELECT kind, name, type, required, "default", limits FROM opendata_describe('usfws_wetlands') LIMIT 5;
```
```
┌──────────┬──────────────┬─────────┬──────────┬─────────┬────────────────────────┐
│   kind   │     name     │  type   │ required │ default │         limits         │
├──────────┼──────────────┼─────────┼──────────┼─────────┼────────────────────────┤
│ argument │ bbox         │ VARCHAR │ yes      │         │                        │
│ argument │ where        │ VARCHAR │ no       │         │                        │
│ argument │ page_size    │ BIGINT  │ no       │ 500     │ minimum 1, maximum 500 │
│ column   │ OBJECTID     │ BIGINT  │          │         │                        │
│ column   │ WETLAND_TYPE │ VARCHAR │          │         │                        │
└──────────┴──────────────┴─────────┴──────────┴─────────┴────────────────────────┘
```

## opendata_http_get

Extension only.

### Signature

```sql
STRUCT(status INTEGER, reason VARCHAR, body VARCHAR) opendata_http_get(url VARCHAR)
STRUCT(status INTEGER, reason VARCHAR, body VARCHAR) opendata_http_get(url VARCHAR, headers MAP(VARCHAR, VARCHAR))
```

### Description

A GET through DuckDB's own HTTP stack, so `http_retries`, `http_timeout`, `http_proxy`, HTTP secrets and
`allowed_directories` apply. `https` URLs load httpfs automatically.

`headers` are added to the request (a recipe sends its API key this way); an HTTP secret whose scope
matches the URL applies as well.

It never raises an error for a failed request: a connection failure comes back as status `-1` with the
error as `reason`, and an HTTP error as its status. The recipe functions decide what is an error. An
HTTP 200 whose body is an error document that asks to come back later (`{"error": {"code": 429}}`, as
ArcGIS Online sends when its quota runs out; also 503, 500, 502 and 504) is retried like that status,
with DuckDB's back-off.

The function is volatile: every call is a request, never cached or folded.

### Example

```sql
SELECT r.status, r.reason, r.body
FROM (SELECT opendata_http_get('https://earthquake.usgs.gov/fdsnws/event/1/version') r);
```
```
┌────────┬─────────┬─────────┐
│ status │ reason  │  body   │
├────────┼─────────┼─────────┤
│    200 │ OK      │ 2.8.4   │
└────────┴─────────┴─────────┘
```

```sql
SELECT r.status, r.reason FROM (SELECT opendata_http_get('https://does-not-exist.invalid/') r);
```
```
┌────────┬────────────────────────────┐
│ status │           reason           │
├────────┼────────────────────────────┤
│     -1 │ Could not resolve hostname │
└────────┴────────────────────────────┘
```

## opendata_http

Extension only.

### Signature

```sql
STRUCT(status INTEGER, reason VARCHAR, body VARCHAR) opendata_http(method VARCHAR, url VARCHAR, headers MAP(VARCHAR, VARCHAR), body VARCHAR)
```

### Description

Like `opendata_http_get`, for `GET` or `POST`. `headers` and `body` may be NULL; a `GET` has no body.
Set the body's type in `headers` (`MAP {'Content-Type': 'application/json'}`). It is the request
function recipes that send a body will compile to, so they load into this extension without a new release.

### Example

```sql
SELECT r.status, r.body
FROM (SELECT opendata_http('POST', 'https://httpbin.org/post', MAP {'Content-Type': 'application/json'}, '{"q": 1}') r);
```

## opendata_arcgis

Extension only. A layer with geometry needs `spatial`, which is autoloaded when autoloading is on.

### Signature

```sql
TABLE opendata_arcgis(url VARCHAR, bbox := 'west,south,east,north', "where" := '...', max_features := n)
```

### Description

Any ArcGIS FeatureServer or MapServer layer as a table, without a recipe. `url` is a layer
(`.../FeatureServer/0`); a service URL works when the service has a single layer, and otherwise the error
lists its layers. `bbox` (EPSG:4326) and `where` (ArcGIS SQL) are sent to the server. Write `"where"` in
double quotes: `where` is an SQL keyword.

The columns are the layer's fields, typed from the layer's own field list: ArcGIS dates come back as
`TIMESTAMP`, and the geometry as `geometry` in EPSG:4326. It reads every matching feature, in pages no larger
than the server's page size, so a layer larger than one page is never cut short (`ST_Read` on an ArcGIS URL stops
at the first page). An error from the server, such as a bad `where`, is an error here too.

Pages are fetched as the query reads them: the first one alone, then more side by side. A `LIMIT` that the first
page meets costs one request, and a full read of a large layer holds only the pages in flight in memory:

```sql
FROM opendata_arcgis('https://maps.wake.gov/arcgis/rest/services/Property/Parcels/MapServer/0') LIMIT 10;
```

`max_features` asks the server for only the first features by id, so the last page is cut to size too:

```sql
FROM opendata_arcgis('https://maps.wake.gov/arcgis/rest/services/Property/Parcels/MapServer/0', max_features := 10);
```

A recipe adds what this can't: a stable name, column descriptions, a license and a nightly test.

### Example

```sql
SELECT count(*) AS parcels
FROM opendata_arcgis('https://maps.wake.gov/arcgis/rest/services/Property/Parcels/MapServer/0',
                     bbox := '-78.66,35.77,-78.62,35.80');

FROM opendata_arcgis('https://services.arcgis.com/xOi1kZaI0eWDREZv/arcgis/rest/services/NTAD_Aviation_Facilities/FeatureServer/0',
                     "where" := 'STATE_CODE = ''TX'' AND SITE_TYPE_CODE = ''H''');
```

## opendata_portolan

Extension only. A file with geometry needs `spatial`, which is autoloaded when autoloading is on.

### Signature

```sql
TABLE opendata_portolan(url VARCHAR, bbox := 'west,south,east,north', "where" := '...', max_features := n)
```

### Description

The GeoParquet of a [Portolan](/guide/portolan) collection as a table, read where its publisher keeps it. `url` is
the collection's `collection.json`, a `catalog.json` with a single collection (otherwise the error lists its
children), or the `.parquet` itself. The collection's data is its asset called `data`, else its one GeoParquet with
the `data` role, else its one GeoParquet; a collection with several lists them in the error, and one whose data is in
items or rasters only says so.

The columns are the file's own. The geometry comes back in longitude and latitude (EPSG:4326, x the longitude)
whatever the file's CRS: DuckDB reads the CRS from the file. `bbox` (EPSG:4326) keeps the rows whose geometry
intersects it; it is converted to the file's CRS first, and with the file's bbox column (GeoParquet 1.1) only the
parts of the file that can hold it are downloaded. `where` is DuckDB SQL over the file's columns; write `"where"` in
double quotes: `where` is an SQL keyword. `max_features` reads at most that many rows.

### Example

```sql
-- the public schools in Mississippi, from the NCES file of every US public school
SELECT NAME, CITY, ENROLLMENT, geometry
FROM opendata_portolan('https://parquetry.geomermaids.com/schools/catalog/public/collection.json',
                       bbox := '-91.66,30.17,-88.10,35.00')
WHERE STATE = 'MS';

-- California's schools are in EPSG:3310: the bbox is converted, and the geometry comes back in longitude/latitude
FROM opendata_portolan('https://parquetry.geomermaids.com/ca/catalog/community/public_schools_2025_26/collection.json',
                       bbox := '-122.52,37.70,-122.35,37.81');
```

## opendata_update

Extension only.

### Signature

```sql
TABLE opendata_update()
```

### Description

Downloads the latest recipes for this extension's runtime and replaces the recipe functions with them:
`url`, `runtime` and `macros` (how many were created or replaced) come back. The URL is
`opendata_recipes_url` (default `https://am2222.github.io/duckdb-opendata/recipes/`) followed by
`recipes-r<runtime>.sql`. See [Updating Recipes](/guide/updating-recipes).

```sql
CALL opendata_update();
```

## opendata_load

Extension only.

### Signature

```sql
TABLE opendata_load(url VARCHAR)
```

### Description

Loads a recipe file from `url`, as `opendata_update` does. The file must start with
`-- opendata-runtime: <n>`, hold only `CREATE MACRO` statements, and replace only opendata's own functions;
otherwise nothing is loaded.

## opendata_runtime

Extension only.

### Signature

```sql
INTEGER opendata_runtime()
```

### Description

What recipe SQL may call in this extension: the recipe file `opendata_update` downloads is the one built
for this number. See [which recipes an extension can run](/guide/updating-recipes#which-recipes-an-extension-can-run).

