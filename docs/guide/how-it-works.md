# How It Works

```
recipes/*.yaml, recipes/*/datapackage.yaml
   │  opendata validate: Airbyte CDK 7.49.0 / Data Package 2.0 JSON Schema, then the supported subset
   ▼
opendata build ──► src/include/opendata_macros.hpp    the macros, embedded in the extension
opendata docs  ──► docs/sources/*.md                  these reference pages (the docs workflow runs it)
               ──► docs/public/recipes/recipes-r<n>.sql   what opendata_update() downloads, per runtime
```

## API recipes

Each stream becomes a table macro. The macro builds the URL from its arguments, the extension's
`_opendata_pages` fetches the pages, one row each, and SQL turns each page into typed rows:

```sql
WITH _records AS (
  SELECT unnest(<records of _body>) AS _r
  FROM _opendata_pages(<url>, <headers>, <how to page>) AS _pages(_body)
)
SELECT <columns from _r> FROM _records
```

- **Paging stops at the first page shorter than `page_size`**, Airbyte's rule.
- **Pages are read ahead.** The first page is fetched alone, then 2, 4 and up to 8 at once; rows keep the
  API's order. A few requests may ask for pages past the last one; their answers are dropped.
- **A `LIMIT` stops the paging.** One that the first page satisfies costs one request. `ORDER BY`, `count(*)`
  and other queries that need every row read every page.
- **A source that takes an API key is read one page at a time**, since such APIs have request quotas.

Argument limits are checked in the URL expression, so a bad argument fails before any request is made.

## File recipes

Each resource becomes `SELECT <typed columns> FROM read_parquet([<urls>]) WHERE <bbox test>`. The bbox
coordinates are constants once the macro is expanded, so DuckDB pushes the test into the Parquet reader,
which skips row groups whose statistics fall outside the box.

## Requests

Requests go through DuckDB's own HTTP stack (httpfs), as `opendata_http_get`'s do: its settings, proxy and HTTP
secrets apply. It retries with `http_retries`, and also retries a 200 whose error body asks to come back
later. The conformance tests run against a fake API (paging, NULL arguments, retries, error bodies, 404s),
and every recipe has live tests.

## Build the extension

```sh
git clone --recurse-submodules https://github.com/am2222/duckdb-opendata
cd duckdb-opendata
OVERRIDE_GIT_DESCRIBE=v2.0.1 GEN=ninja make release     # the version must match your DuckDB
build/release/test/unittest --test-dir . "test/sql/*"
duckdb -unsigned -c "LOAD 'build/release/extension/opendata/opendata.duckdb_extension'; FROM opendata_catalog()"
```

Without `OVERRIDE_GIT_DESCRIBE`, DuckDB 2.0 builds call themselves `v2.0.0-dev…`: httpfs cannot be
installed for them, and the extension does not load into a released DuckDB.

## What is not done (yet)

- No OAuth, and no recipes that send POST requests.
- In the browser (DuckDB-WASM) pages are fetched one after another.
