# Writing Recipes

A recipe is a file under `recipes/` that becomes DuckDB functions: each has a name, described columns, tags, a
reference page, and a live test that runs every night. It is written in one of two standard formats.

## Recipe or not? {#recipe-or-not}

Search first: `FROM opendata_search('your words')`, or the [catalog](/catalog), may already have a function or an
open data ArcGIS service for it. Then:

<RecipeFlow />

A layer read with `opendata_arcgis` works the same on day one; a recipe is worth it when others will query it
often, need its columns explained, or need to know when it breaks.

| The source is | Write | Start from |
|---|---|---|
| An ArcGIS MapServer or FeatureServer | nothing, or [generate it](/guide/arcgis#add-a-service) | `opendata arcgis add` |
| Files (Parquet, CSV) at https URLs | a [Frictionless Data Package](https://datapackage.org/) | `recipes/hifld/datapackage.yaml` |
| Any other JSON API | an [Airbyte declarative manifest](https://docs.airbyte.com/platform/connector-development/config-based/understanding-the-yaml-file/reference) | `recipes/usgs/earthquakes.yaml` |

Either way, `opendata validate` checks the file against its format's official JSON Schema, then against
what the compiler supports. Anything the compiler does not support is refused with an error, so a recipe
never compiles into SQL that does less than it says.

## An API recipe

```yaml
version: 7.49.0
type: DeclarativeSource
metadata:
  opendata:                         # ours; everything else is plain Airbyte
    id: usgs                        # functions are named usgs_<stream>
    homepage: https://earthquake.usgs.gov/fdsnws/event/1/
    license: Public Domain (U.S. Government work)
    attribution: U.S. Geological Survey
    maintainers: [your-github-handle]
    tags: [hazards, earthquakes]    # the first is its category in the docs menu; the catalog filters on all
    tests:
      - stream: earthquakes
        config: { starttime: "2024-01-01", endtime: "2024-01-08", minmagnitude: 5 }
        min_rows: 5
        columns: { mag: DOUBLE, geometry: GEOMETRY }
        expect_sql: "SELECT bool_and(mag >= 5) FROM result"   # proves the filter narrows
spec:
  connection_specification:         # every property is a function argument
    required: [starttime]           # required: positional; the rest: named, NULL by default
    properties:
      starttime: { type: string }
      minmagnitude: { type: number }
streams:
  - name: earthquakes
    retriever:
      type: SimpleRetriever
      requester:
        type: HttpRequester
        url_base: https://earthquake.usgs.gov/fdsnws/event/1
        path: /query
        request_parameters:
          format: geojson
          starttime: "{{ config['starttime'] }}"
          minmagnitude: "{{ config['minmagnitude'] }}"   # left out of the URL when NULL
      record_selector:
        type: RecordSelector
        extractor: { type: DpathExtractor, field_path: [features] }
    schema_loader:
      type: InlineSchemaLoader
      schema:
        properties:                 # the output columns
          mag: { type: number }
          geometry: { type: object, format: geojson }   # becomes GEOMETRY
```

The supported Airbyte components (paging by offset or page, record selection, error filters, …) are
listed in [spec/SUBSET.md](https://github.com/am2222/duckdb-opendata/blob/main/spec/SUBSET.md).

## Function names

A stream's function is `<recipe id>_<stream name>`. To name it yourself, set `function` under
`metadata.opendata.streams.<stream>`:

```yaml
metadata:
  opendata:
    id: bts_bridges
    streams:
      national_bridge_inventory:
        function: bts_bridges     # instead of bts_bridges_national_bridge_inventory
```

The name must be lower_snake_case and be the recipe id or start with it followed by `_`, so a recipe can't take
a name that belongs to another recipe or to DuckDB. `opendata build` fails when two streams name the same function.

## Column descriptions

Describe every column a user would have to guess at: what the value is, its unit, and the main codes of a
coded field. Descriptions show in the reference pages, in `opendata_describe()`, and in what search reads.

In an API recipe they are the `description` of each property in the stream's schema. When the schema is
generated (ArcGIS), write them under `metadata.opendata.streams.<stream>.columns` instead, which `sync` keeps,
and link the official data dictionary you took them from:

```yaml
metadata:
  opendata:
    field_guide: https://www.fhwa.dot.gov/bridge/mtguide.pdf
    streams:
      national_bridge_inventory:
        columns:
          YEAR_BUILT_027: "Year the bridge was built (item 27)."
```

A description there replaces the schema's, and naming a column the stream doesn't have fails the build. In a
Data Package, describe each field in the resource's `schema.fields[].description`, and put the link in
`opendata.field_guide`. Take definitions from the publisher's own dictionary, never a guess.

Describe what a column **means**, not what its values look like today ("most rows are 0", "this archive's dates don't decode"): the data changes and the note goes stale. Declare the type the data really has instead (an integer stays `integer`, not `date`), and leave value checks to the live tests.

## Tags

Every recipe has tags: `metadata.opendata.tags` in an API recipe, `keywords` in a Data Package. They are
lower-kebab-case (`emergency-services`). The first is the recipe's category in the docs menu; the catalog
page and `opendata_catalog().tags` filter on all of them. A stream adds its own under
`metadata.opendata.streams.<stream>.tags` (a resource: `opendata.tags`). Reuse the tags the
[Catalog](/catalog) already shows before making up a new one.

## An API that needs a key

Declare the key as an optional, secret config value, and an Airbyte authenticator that sends it:

```yaml
spec:
  connection_specification:
    properties:
      api_key: { type: string, airbyte_secret: true, description: "API key, sent as the X-API-Key header" }

# in the requester
authenticator:
  type: ApiKeyAuthenticator          # or BearerAuthenticator: Authorization: Bearer <api_token>
  api_token: "{{ config['api_key'] }}"
  inject_into: { type: RequestOption, inject_into: header, field_name: X-API-Key }   # or request_parameter

# or a username and password (HTTP Basic): username need not be secret, password must be
authenticator:
  type: BasicHttpAuthenticator
  username: "{{ config['username'] }}"
  password: "{{ config['password'] }}"

metadata:
  opendata:
    credentials: { api_key: EXAMPLE_API_KEY }   # the live tests read the key from this variable
```

The key becomes an argument, `api_key := NULL`. Left out, nothing is sent, so the key can come from a
DuckDB secret instead and never appears in a query ([API Keys](/guide/api-keys) shows users how):

```sql
CREATE PERSISTENT SECRET example (TYPE http, EXTRA_HTTP_HEADERS MAP {'X-API-Key': '...'}, SCOPE 'https://api.example.com/');
```

The compiler refuses a credential written into the recipe, a required one, or a key, token or password
without `airbyte_secret: true`. `opendata_catalog()` then tells users how the credential is sent and the
secret to create (`auth`, `auth_scope`, `auth_secret`), from the authenticator and the recipe's URL.
A key sent as a query parameter is masked in error messages, but it is still part of the URL, so prefer a
header when the API takes one. The live tests of the recipe skip when its variable is unset; a maintainer
adds it as a repository secret for the nightly run.
[recipes/road511/road511.yaml](https://github.com/am2222/duckdb-opendata/blob/main/recipes/road511/road511.yaml) is an example.

## A file recipe

```yaml
name: hifld                         # functions are named hifld_<resource>
title: HIFLD Open (archived snapshot)
homepage: https://source.coop/seerai/hifld
keywords: [infrastructure]          # the tags: the first is its category in the docs menu
licenses: [{ name: other-pd, title: Public Domain (U.S. Government work) }]
sources: [{ title: "HIFLD Open archive (SeerAI / Source Cooperative)" }]
opendata:
  maintainers: [your-github-handle]
  tests: [{ stream: hospitals, config: { bbox: "-90.4,32.2,-90.0,32.5" }, min_rows: 8 }]
resources:
  - name: hospitals
    path: https://data.source.coop/seerai/hifld/hospitals/…/part-00000.zstd.parquet   # or a list
    format: parquet
    schema:
      fields:
        - { name: NAME, type: string }
        - { name: BEDS, type: number, missingValues: ["-999"] }   # -999 becomes NULL
        - { name: geometry, type: geojson }
    opendata:
      bbox_column: bbox             # GeoParquet bbox column: the bbox argument filters on it
      tags: [health]                # added to the package's keywords for this function
```

Every resource becomes `<name>_<resource>(bbox := NULL)`. Columns are cast to the declared types, so a
recipe can fix a file's types (HIFLD stores `VOLTAGE` as text). With a `bbox_column`, Parquet skips the
row groups outside the box, so a query for one city reads a fraction of a national file.

## Tests

Every stream or resource needs at least one test under `opendata.tests`. They run against the live
source on every pull request that changes the recipe, and every night:

| Key | Checks |
|---|---|
| `config` | the arguments |
| `min_rows` | a floor on the row count; 0 rows from a working query means the source changed |
| `columns` | column types, and that each column is not always NULL (a renamed field) |
| `expect_sql` | a query over `result` that must return true, e.g. that a filter narrowed the result |
| `expect_error` | a regex the call's error must match, e.g. `page_size must be <= 500` |

## Check and submit

```sh
uv run opendata validate
uv run opendata build            # the extension header
uv run pytest
uv run pytest -m live -k <id>
```

Commit the recipe with what `opendata build` wrote, and open a pull request. Once it is merged, the docs site publishes it, and
users get it with `CALL opendata_update();`, without a new extension release. Only a compiler change that
needs something new from the extension's C++ raises the runtime (`RUNTIME` in `compiler.py` and
`OPENDATA_RUNTIME` in the extension, together); recipes that need it then wait for the next release, and
older extensions keep receiving the rest. Its reference page is
generated when the docs site is built; to preview it, run `npm run dev` in `docs/`.
