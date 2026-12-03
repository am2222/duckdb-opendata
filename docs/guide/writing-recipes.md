# Writing Recipes

A recipe is a file under `recipes/` in one of two standard formats. Pick by what the source is:

| The source is | Write | Start from |
|---|---|---|
| An ArcGIS MapServer or FeatureServer | nothing: [generate it](/guide/arcgis) | `opendata arcgis add` |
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

## A file recipe

```yaml
name: hifld                         # functions are named hifld_<resource>
title: HIFLD Open (archived snapshot)
homepage: https://source.coop/seerai/hifld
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
uv run opendata build            # dist/opendata.sql and the extension header
uv run pytest
uv run pytest -m live -k <id>
```

Commit the recipe with what `opendata build` wrote, and open a pull request. Its reference page is
generated when the docs site is built; to preview it, run `npm run dev` in `docs/`.
