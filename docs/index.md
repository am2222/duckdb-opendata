---
layout: home
hero:
  name: duckdb-opendata
  text: Public data as DuckDB tables
  tagline: Each source is a declarative recipe in a standard format, compiled into table functions and tested against the live source every night.
  actions:
    - theme: brand
      text: Get Started
      link: /guide/getting-started
    - theme: alt
      text: Write a Recipe
      link: /guide/writing-recipes
    - theme: alt
      text: Browse the Catalog
      link: /catalog

features:
  - title: APIs, files and ArcGIS services
    details: Paged JSON APIs as Airbyte manifests, Parquet and CSV files as Frictionless Data Packages, and ArcGIS MapServers generated layer by layer and refreshed weekly.
  - title: Arguments go to the source
    details: A bbox, a date range or an ArcGIS where clause is sent to the source. DuckDB's WHERE, joins and spatial functions work on what comes back.
  - title: Loud failures
    details: An HTTP error or an API's error body raises an error, never an empty table. Argument limits are checked before the first request.
  - title: One extension
    details: The opendata extension embeds every recipe and makes its requests through DuckDB's HTTP stack, so httpfs settings, proxies and secrets apply.
---
