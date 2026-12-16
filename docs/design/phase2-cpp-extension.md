# Phase 2: the `opendata` C++ extension

> **Status (2026-12-03).** Built as §1 below says, with one change: instead of a `recipes.json` IR
> read at runtime, `opendata build` emits the same macros twice, as `dist/opendata.sql` and as
> `src/include/opendata_macros.hpp`, which the extension registers at load. Requests go through
> `opendata_http_get` (DuckDB's HTTP stack, with a body-aware retry for 200-with-error documents).
> `dist/opendata.sql` is gone since: the extension is the only backend. §2 (stop at LIMIT, fetch pages in parallel) is
> built for API recipes as [api-recipe-pages.md](api-recipe-pages.md) says, not as a scan per recipe.

Status: plan (2026-12-03). Phase 1 (SQL macros in `dist/opendata.sql`) stays; both backends
read the same recipes and expose the same functions.

## 1. Two backends, one recipe format

```
recipes/*.yaml  (Airbyte manifests + metadata.opendata)
      │  opendata build (Python: Airbyte schema check, $ref resolution, subset check)
      ├──► dist/opendata.sql   phase 1: table macros + http_client
      └──► dist/recipes.json         phase 2: normalised recipe IR, read by the C++ extension
```

- Validation stays in one place, Python. The extension never parses Airbyte YAML: it reads
  `recipes.json`, a resolved and already validated form (no `$ref`, no Jinja, only supported
  components). The IR carries a `ir_version`; the extension refuses a newer one.
- The extension embeds the `recipes.json` it was built with, and `CALL opendata_load_recipes('https://…/recipes.json')`
  replaces it at runtime, so a new recipe needs no extension release.
- **Same names, same signatures.** `fema_flood_zones(bbox, "where" := …, page_size := …)` is a
  macro in phase 1 and a table function in phase 2. A query written against one runs on the other.
  The extension is what you `INSTALL`; the SQL bundle is the fallback where it can't be installed.
- **One conformance suite.** Every recipe's `tests:` block runs against both backends in CI
  (`pytest -m live --backend=macro|extension`).

| | macros (phase 1) | extension (phase 2) |
|---|---|---|
| install | `load_macro_from_url(...)` | `INSTALL opendata FROM community` (or our repo) |
| HTTP | `http_client` | DuckDB `HTTPUtil` (httpfs): secrets, proxy, CA, `allowed_directories`, Wasm fetch |
| `LIMIT` | fetches every page | stops fetching (§2) |
| filters | function arguments → API; `WHERE` local | same (§3) |
| paging | sequential | prefetch window, parallel when the count is known |

## 2. LIMIT: stop fetching when DuckDB has enough rows

DuckDB's execution is pull-based: a table function's `function` callback is called for one chunk
(≤ 2048 rows) at a time, and `PhysicalStreamingLimit` returns `FINISHED` once the limit is met,
after which the scan is never called again (`physical_streaming_limit.cpp`). So the rule is simply:

> **Fetch a page only when a chunk is asked for and the buffer is empty.**

```
global state: url of next page, buffered records, in-flight page fetches (≤ prefetch)
function(context, input, output):
    while buffer.size < STANDARD_VECTOR_SIZE and not done:
        if no page in flight: start_fetch(next_page)       # HTTPUtil, async
        page = wait(oldest in-flight)                       # the only blocking point
        buffer.append(extract(page)); next_page = paginate(page)
        if prefetch > 1 and more pages: start_fetch(next_page)  # keep the window full
    output ← buffer.pop(STANDARD_VECTOR_SIZE)
```

- `SELECT … LIMIT 10` on a 1,000-feature layer with `page_size` 1000: one request. Today: all pages.
- Over-fetch is bounded by the prefetch window (default 2 pages, `SET opendata_prefetch_pages`).
- `page_size` is a recipe parameter, not something we infer from `LIMIT`: DuckDB has no LIMIT
  pushdown for table functions, and a small `LIMIT` already ends after the first page.
- Not helped, by nature: `ORDER BY x LIMIT n` (TopN needs every row) and aggregates without
  `LIMIT`. If a recipe declares a server-side sort, an `ORDER BY` on that column can be pushed
  later with `set_scan_order`; out of scope for v1.
- Parallel paging (when `returnCountOnly`/`count` endpoints give the total, ArcGIS/Socrata):
  `MaxThreads = min(pages, opendata_max_parallel)` and each thread claims the next offset. With a
  `LIMIT`, threads stop claiming once the limit operator finishes the pipeline; over-fetch is
  then bounded by the number of threads.

Test: the fake API of `tests/conftest.py` counts requests: `LIMIT 1` over 6 pages must send 1
(prefetch 1) or ≤ 2 (prefetch 2) requests.

## 3. Filters are function arguments; WHERE is local

Decided 2026-12-03: **no translation of SQL `WHERE` into API parameters.** It would need a
translator per API dialect (ArcGIS, SoQL, OData, plain params), each with its own quoting, type
and semantics quirks, and a wrong mapping silently loses rows.

- **What the API filters is what the user passes as arguments**, exactly as the recipe declares
  them (`spec.connection_specification`): `fema_flood_zones(bbox, "where" := 'SFHA_TF = ''T''')`,
  `usgs_earthquakes('2024-01-01', minmagnitude := 6)`. The value goes into the request as is.
- **SQL `WHERE` runs in DuckDB on the result**, like on any table. Always correct; it just doesn't
  reduce what is downloaded.

```sql
FROM fema_flood_zones('-90.35,32.20,-90.05,32.45', "where" := 'FLD_ZONE = ''A'' OR FLD_ZONE = ''AE''')
WHERE STATIC_BFE > 0          -- local
```

The extension registers no `pushdown_complex_filter`; `projection_pushdown` only (skip parsing
unused columns). Both backends behave identically, so the conformance suite needs no special cases.

To make arguments easy to find, without translation code:
- `FROM opendata_catalog()` lists each function with its arguments, defaults and descriptions (from the spec);
- `FROM opendata_describe('fema_flood_zones')`: one row per argument and per column, with descriptions
  and examples, so an agent or a user can learn what to pass;
- recipes may give example values (`examples:` in the JSON Schema, which Airbyte already allows), e.g.
  FEMA's useful `where` clauses (`SFHA_TF = 'T'`), shown by `opendata_describe`.

Pushdown can be revisited per recipe later, as an opt-in that changes nothing for existing queries.

## 4. Build plan

1. **IR:** `opendata build` also writes `dist/recipes.json` (schema in `spec/ir.schema.json`).
2. **Extension skeleton** from `duckdb/extension-template`, built for our DuckDB versions the same
   way as our other extensions. One table function per stream, registered from the IR at load.
3. **HTTP** via `HTTPUtil::Get(db)`, `InitializeParameters(context, url)`, `SendRequest`, so
   `CREATE SECRET (TYPE http, …)`, proxies and `allowed_directories` apply; retries with backoff
   and `Retry-After`.
4. **Streaming scan + LIMIT** (§2) against the fake API, then the live conformance suite on both backends.
5. **`opendata_catalog` / `opendata_describe`** in both backends (§3).
6. **Wasm build** (needs CORS on the API side: a CORS-blocked source fails in the browser whatever we do).

Open question:
- Geometry as `GEOMETRY` when `spatial` is loaded, or always GeoJSON `JSON` (as the macros do)?
