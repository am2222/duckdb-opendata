# How It Works

```
recipes/*.yaml, recipes/*/datapackage.yaml
   │  opendata validate: Airbyte CDK 7.49.0 / Data Package 2.0 JSON Schema, then the supported subset
   ▼
opendata build ──► dist/opendata.sql                  SQL macros; requests via http_client
               ──► src/include/opendata_macros.hpp    the same macros, embedded in the extension
opendata docs  ──► docs/sources/*.md                  these reference pages (the docs workflow runs it)
               ──► docs/public/recipes/recipes-r<n>.sql   what opendata_update() downloads, per runtime
```

## API recipes

Each stream becomes a table macro built on a recursive CTE with one row per page. Each HTTP request is
made exactly once:

```sql
WITH RECURSIVE _pages AS (
  SELECT 0 AS _page, <first url> AS _url, _opendata_fetch(_url) AS _resp
  UNION ALL
  SELECT _page + 1, <next url>, _opendata_fetch(<next url>) FROM _pages
  WHERE <the last page was full>
)
SELECT <columns from each record> FROM _pages, unnest(<records of each page>)
```

Paging stops at the first page shorter than `page_size`, Airbyte's rule. Argument limits are checked
in the first row's URL expression, so a bad argument fails before any request is made.

## File recipes

Each resource becomes `SELECT <typed columns> FROM read_parquet([<urls>]) WHERE <bbox test>`. The bbox
coordinates are constants once the macro is expanded, so DuckDB pushes the test into the Parquet reader,
which skips row groups whose statistics fall outside the box.

## Two backends

| | SQL bundle | Extension |
|---|---|---|
| Install | `load_macro_from_url(...)` | `INSTALL opendata` |
| Requests | Query.Farm's `http_client` | `opendata_http_get`: DuckDB's HTTP stack (httpfs) |
| Settings, proxy, HTTP secrets | `http_client`'s own | DuckDB's |
| Retries | `http_retries` | `http_retries`, plus 200-with-error bodies that ask to come back later |

Both run the same conformance tests against a fake API (paging, NULL arguments, retries, error bodies,
404s), and every recipe's live tests.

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

- Pages are fetched one after another, and a `LIMIT` does not stop fetching early. A native table
  function that streams pages is planned
  ([design](https://github.com/am2222/duckdb-opendata/blob/main/docs/design/phase2-cpp-extension.md)).
- No authentication (API keys, OAuth) and no POST requests yet.
- The SQL bundle does not run in DuckDB-Wasm (`http_client` is native only).
