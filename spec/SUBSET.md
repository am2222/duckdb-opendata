# Supported Airbyte components

Recipes are Airbyte declarative manifests, validated against
`airbyte_declarative_component_schema.yaml` (vendored from airbyte-cdk 7.49.0, MIT licence).
The compiler supports the components below and **refuses** anything else with an error.

| Component | Supported | Notes |
|---|---|---|
| `DeclarativeSource` | `streams`, `definitions`, `spec`, `check`, `metadata`, `description` | `$ref: "#/definitions/..."` resolved, sibling keys override |
| `DeclarativeStream` | `name`, `primary_key`, `retriever`, `schema_loader`, `transformations`, `$parameters` | name must be lower_snake_case |
| `SimpleRetriever` | `requester`, `paginator`, `record_selector` | no `partition_router` yet |
| `HttpRequester` | `url_base` + `path`, or `url`; `http_method: GET`; `request_parameters`; `request_headers`; `authenticator`; `error_handler` | no request bodies |
| `ApiKeyAuthenticator` | `api_token: "{{ config['x'] }}"`; `inject_into` a `header` or `request_parameter` (or the older `header:`) | the credential must be an optional argument without a default and `airbyte_secret: true`; a query-parameter credential is masked (`***`) in error messages |
| `BearerAuthenticator` | `api_token: "{{ config['x'] }}"` → `Authorization: Bearer <token>` | as above |
| `BasicHttpAuthenticator` | `username`, `password` from config → `Authorization: Basic base64(username:password)` | as above; the username need not be secret; no username, no header |
| `NoAuth` | | |
| `DefaultPaginator` | `OffsetIncrement`, `PageIncrement` with `page_size`; `RequestOption` into `request_parameter` | stops at the first page shorter than `page_size` (Airbyte's rule) |
| `RecordSelector` + `DpathExtractor` | `field_path` of plain keys | no wildcards, no `record_filter`; `null` at the path is no records |
| `DpathFlattenFields` | `field_path` | lifts e.g. GeoJSON `properties` to columns |
| `InlineSchemaLoader` | `properties` → columns | string→VARCHAR, integer→BIGINT, number→DOUBLE, boolean→BOOLEAN, object/array→JSON; `{type: object, format: geojson}`→GEOMETRY |
| `DefaultErrorHandler` | `HttpResponseFilter` with `action: FAIL` and `predicate: "{{ 'key' in response }}"` | retries are DuckDB's (`http_retries`, back-off, 429/503 honoured); `max_retries` is kept for Airbyte and ignored here |

Interpolation: only `{{ config['x'] }}` / `{{ config.x }}` (each becomes a macro parameter declared in
`spec.connection_specification`) and `{{ parameters.x }}` (`$parameters`, resolved at build time).

## opendata metadata

Airbyte's `metadata` object takes any keys; ours live under `metadata.opendata`:

```yaml
metadata:
  opendata:
    id: fema                     # macro prefix: fema_<stream>
    homepage: https://...
    license: Public Domain (U.S. Government work)
    attribution: FEMA National Flood Hazard Layer
    maintainers: [github-handle]
    tags: [hazards, flood]       # lower-kebab-case; the first is the category in the docs menu
    credentials:                 # only with an authenticator: each credential argument's environment
      api_key: ROAD511_API_KEY   # variable for the live tests, which skip when it is unset
    streams:
      flood_zones: { title: FEMA flood hazard zones (NFHL), tags: [insurance] }   # tags added for this stream
    tests:                       # run live by `pytest -m live`; every stream needs one
      - stream: flood_zones
        config: { bbox: "-90.20,32.29,-90.17,32.31", page_size: 20 }
        min_rows: 40             # a floor: 0 rows means the service changed, not "no data"
        columns: { FLD_ZONE: VARCHAR, geometry: GEOMETRY }   # type, and not always NULL
        expect_sql: "SELECT bool_and(SFHA_TF = 'T') FROM result"   # proves a filter narrows
        # or: expect_error: "API error"
```

A recipe written by `opendata arcgis add` also has `metadata.opendata.generator` (`type: arcgis`, the
service `url`, `layers`, `test_bbox`, `volatile` when the features come and go, and a `snapshot` of layer
ids). `opendata arcgis sync` rewrites everything except the human-owned keys of `metadata.opendata`.

Any API recipe may name a stream's function with `metadata.opendata.streams.<stream>.function`: the recipe id,
or a name that starts with `<id>_`. Without it the function is `<id>_<stream>`.

`metadata.opendata.streams.<stream>.columns` maps column names to descriptions that replace the schema's (and
survive `sync`); `metadata.opendata.field_guide` links the data dictionary they come from.

# File recipes: Frictionless Data Package

A `datapackage.yaml` (validated against `frictionless_datapackage_v2.json`, from datapackage.org)
whose resources DuckDB reads in place. Each resource becomes `<name>_<resource>(bbox := NULL)`.

| Data Package field | Used as |
|---|---|
| `name` | recipe id (macro prefix) |
| `homepage`, `licenses[].title`, `sources[].title` | catalog homepage, license, attribution |
| resource `name`, `title`, `description` | stream name and title |
| resource `path` | an http(s) URL or a list of them (no `s3://`: the spec allows URLs and relative paths only) |
| resource `format` | `parquet` (`read_parquet`) or `csv` (`read_csv`) |
| resource `dialect` `header`, `commentChar` | CSV only: `header: false` names the columns from `schema.fields`, in file order; lines after `commentChar` are skipped. DuckDB detects the rest |
| `schema.fields[]` `name`, `type`, `description` | output columns, cast with `TRY_CAST`: string, integer, number, boolean, date, datetime, time, year, object/array (JSON), geojson (GEOMETRY) |
| `missingValues` (field or schema) | values that become NULL, e.g. `["-999"]` |

Ours, under `opendata:` keys (the spec allows extra properties):

```yaml
keywords: [infrastructure]      # the tags (Data Package's own field); the first is the category
opendata:                       # on the package
  maintainers: [github-handle]
  tests: [{ stream: hospitals, config: { bbox: "-90.4,32.2,-90.0,32.5" }, min_rows: 8, columns: { geometry: GEOMETRY } }]
resources:
  - name: hospitals
    opendata:
      tags: [health]            # added to the package's keywords for this resource
      bbox_column: bbox         # GeoParquet bbox covering column: the bbox argument filters on it and Parquet
                                # skips row groups outside it. Without it, bbox uses ST_Intersects on the geometry.
```
