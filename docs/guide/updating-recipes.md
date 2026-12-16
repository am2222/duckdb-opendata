# Updating Recipes

The extension embeds the recipes it was built with. New and fixed recipes reach it without a new release:

```sql
LOAD opendata;
CALL opendata_update();
```
```
┌─────────────────────────────────────────────────────────────────────┬─────────┬────────┐
│                                 url                                 │ runtime │ macros │
├─────────────────────────────────────────────────────────────────────┼─────────┼────────┤
│ https://am2222.github.io/duckdb-opendata/recipes/recipes-r4.sql     │       4 │     60 │
└─────────────────────────────────────────────────────────────────────┴─────────┴────────┘
```

It downloads the recipes as they are on `main` today and replaces the functions with them: a new source,
a new ArcGIS layer, a renamed field or a fixed default is there at once. `opendata_catalog()` lists the
updated set.

- **It lasts for the database instance.** A new DuckDB process starts with the embedded recipes again: run
  `CALL opendata_update();` in each session that wants the latest, or put it in `~/.duckdbrc`.
- **`LOAD opendata` never downloads anything** on its own, so it works offline and loads fast.

## Which recipes an extension can run

Recipes compile to SQL that calls only a few functions of the extension. That set is the extension's **runtime**, a number:

```sql
SELECT opendata_runtime();   -- 4
```

| Runtime | Adds | First in |
|---|---|---|
| 1 | `opendata_http_get(url)` | 0.1.0 |
| 2 | `opendata_http_get(url, headers)` (API keys), `opendata_http(method, url, headers, body)` (POST) | 0.1.1 |
| 3 | `opendata_bbox(geometry)` (a `GEOMETRY` as a bbox argument) | 0.1.1 |
| 4 | `_opendata_pages(…)` (pages fetched ahead, and a `LIMIT` that stops them) | 0.3.0 |

**Runtimes 1 to 3 are frozen.** Every API recipe needs runtime 4, so an older extension keeps the functions it was
built with, and its `opendata_update()` fails with a message to run `UPDATE EXTENSIONS (opendata)`.

Each recipe needs a runtime, and the recipes are published once per runtime, at
`…/recipes/recipes-r<runtime>.sql`, each holding the recipes that runtime can run. `opendata_update()`
downloads the file for its own runtime, so from runtime 4 on an older extension keeps receiving every recipe it
can run; only a recipe that needs something new from C++ waits for `UPDATE EXTENSIONS`. Most changes to recipes and
to the compiler are SQL and never do.

## Load a file of your own

`opendata_load(url)` loads any recipe file, e.g. one built from your own recipes with
`uv run opendata docs` (it writes `docs/public/recipes/recipes-r<runtime>.sql`):

```sql
CALL opendata_load('https://example.org/my-recipes/recipes-r4.sql');
```

`opendata_update()` reads its URL from a setting, for a mirror or a fork:

```sql
SET opendata_recipes_url = 'https://example.org/my-recipes/';   -- holds recipes-r<runtime>.sql
CALL opendata_update();
```

A recipe file defines the whole set: its `opendata_catalog()` replaces the one before.

## What a recipe file can do

Recipe SQL runs inside your database, so `opendata_load` accepts a file only when it is safe to:

- **Every statement must be `CREATE MACRO`.** A file with anything else (`CREATE TABLE`, `DROP`, `COPY`,
  `ATTACH`, …) is refused.
- **It may only replace opendata's own functions, or add new names.** A file that defines `read_parquet`,
  `opendata_http_get` or any other function that opendata did not create is refused.
- **It needs a `-- opendata-runtime: <n>` line**, and is refused when `n` is newer than the extension's runtime.
- **All or nothing.** A file is checked whole before anything is replaced; a refused file changes nothing.

A macro can still make requests and read what DuckDB can read when you call it, like any SQL you run: load
files only from sources you trust, as you would install an extension. The default URL is this project's
docs site, built from the reviewed recipes on `main`.
