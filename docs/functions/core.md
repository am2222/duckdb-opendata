# Core Functions

These come with every build, whatever the recipes are.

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
for this number. 1 in 0.1.0; 2 adds request headers and `opendata_http`.

