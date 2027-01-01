# Getting Started

## Install

With the extension (DuckDB 2.0):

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

Recipes are added and fixed more often than the extension is released. Get the latest with:

```sql
CALL opendata_update();
```

## Find a source

```sql
FROM opendata_search('flood zones');   -- the functions for a question, best first, with a query that runs
FROM opendata_catalog();               -- every function
```

Each row is one function, with how to call it, its license and its attribution. The
[Catalog](/catalog) lists every function, and the Sources pages list the arguments and columns of every function.

## Query it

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

- **Required arguments are positional, optional ones are named**: `usgs_earthquakes('2024-01-01', minmagnitude := 5)`.
  An optional argument left out is not sent to the source.
- **Arguments filter at the source; `WHERE` filters the result.** `fema_flood_zones(bbox, "where" := 'SFHA_TF = ''T''')`
  asks FEMA for special flood hazard areas only. `WHERE SFHA_TF = 'T'` after it would download every zone first.
- **Limits are checked first.** `usfws_wetlands(bbox, page_size := 600)` fails at once with
  `page_size must be <= 500`, because the server returns at most 500 features per request.
- **A bbox can be a geometry.** Pass a `GEOMETRY` in EPSG:4326 instead of text and its bounding box is sent:
  `hifld_hospitals(bbox := (SELECT geometry FROM census_tracts('-90.20,32.29,-90.17,32.31') WHERE GEOID = '28049001600'))`.
  A geometry in another CRS fails: `ST_Transform` it first.

## Join sources

Results are ordinary tables with `GEOMETRY` columns, in EPSG:4326 unless the column's type names another CRS, so sources
join with each other and with your data:

```sql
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

`ST_Intersects` needs the spatial extension (`INSTALL spatial; LOAD spatial;`).

TIGER/Line (`tiger_*`) is in EPSG:4269, so transform it first. Its larger layers have one file per state: filter on
`state`, and only that state's file is read.

```sql
SELECT h.NAME AS hospital, p.NAMELSAD AS place
FROM hifld_hospitals('-90.25,32.28,-90.15,32.36') h
JOIN (SELECT NAMELSAD, ST_Transform(geometry, 'EPSG:4326', always_xy := true) AS geometry
      FROM tiger_place() WHERE state = '28') p ON ST_Intersects(h.geometry, p.geometry);
```

## When something fails

A query never comes back empty because a source failed:

- An HTTP error, after DuckDB's retries (`SET http_retries`), raises
  `opendata: HTTP 503 Service Unavailable from <url>`. A source that doesn't answer at all raises
  `opendata: no response <reason> from <url>`; in the browser, that includes a request CORS or a content
  blocker stopped.
- In the browser (DuckDB-WASM), a file on a server that doesn't let web pages read it (no CORS headers) fails with
  `HTTP 404 Not Found`, though the file is there. Read that source with DuckDB on your computer.
- An API that answers HTTP 200 with an error body (ArcGIS does) raises `API error: {...}` with that body.
- With the extension, an error body that asks to come back later (`{"error": {"code": 429}}`, ArcGIS
  Online's per-minute quota) is retried with DuckDB's back-off first.

Keep results you reuse: `CREATE TABLE hospitals AS FROM hifld_hospitals();`.
