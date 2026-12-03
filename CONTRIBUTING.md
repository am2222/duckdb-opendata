# Adding a recipe

There are three ways in. Pick the first that fits.

## An ArcGIS MapServer or FeatureServer: generate it

```sh
uv run opendata arcgis add https://<host>/arcgis/rest/services/<name>/MapServer \
    --id <agency_name> --test-bbox=<w,s,e,n> --tags <category,tag,...> [--layers 0,3,7] [--function <name>] [--volatile]
```

This writes `recipes/<id>.yaml` with one function per feature layer, field types from the service,
paging limits from its `maxRecordCount`, and a live test per layer sized from today's counts in the test
box. Move it under `recipes/<agency>/` if you like, then fill in `homepage`, `license`, `attribution` and
`maintainers` in `metadata.opendata`: those are yours (see [ArcGIS Services](docs/guide/arcgis.md) for
`--function` and `--volatile`), and `opendata arcgis sync` (run weekly by CI,
which opens a PR) keeps them while it rewrites the rest from the service.

## Files (Parquet, CSV) at https URLs: a Data Package

Copy `recipes/hifld/datapackage.yaml` to `recipes/<name>/datapackage.yaml`, list the files under each
resource's `path`, and the columns under `schema.fields`. See [spec/SUBSET.md](spec/SUBSET.md#file-recipes-frictionless-data-package).

## Any other JSON API: an Airbyte manifest

1. Find the API's docs and a small query that always returns data (a fixed bbox, a past date range).
2. Copy the closest recipe in `recipes/` (ArcGIS layer → `fema/nfhl.yaml`, plain JSON API →
   `usgs/earthquakes.yaml`, several layers of one service → `census/tigerweb.yaml`) to
   `recipes/<agency>/<name>.yaml`.
3. Fill in `metadata.opendata` (id, homepage, license, attribution, maintainers) and at least
   one test per stream. A good test proves the important filters actually narrow the result:
   some APIs ignore unknown parameters and answer the unfiltered data.

You can also build or debug a recipe in Airbyte's Connector Builder UI and export the YAML: it is the
same format. Components outside [spec/SUBSET.md](spec/SUBSET.md) are refused by `opendata validate`.

## Then, for any recipe

```sh
uv run opendata validate     # the format's JSON Schema + what the compiler supports
uv run opendata build        # regenerates dist/opendata.sql and src/include/opendata_macros.hpp (commit both)
uv run pytest                # offline: compiler, generators, bundle
uv run pytest -m live -k <id>   # your recipe against the real source
```

Open a PR. CI runs the offline suite and the live tests of the recipes you changed; the nightly job runs
every live test. The extension embeds every recipe, so a merged recipe ships in its next release.
