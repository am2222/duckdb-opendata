# Changelog

## [0.3.2](https://github.com/am2222/duckdb-opendata/compare/v0.3.1...v0.3.2) (2027-01-01)


### Features

* **tiger:** add Census TIGER/Line 2026 recipes ([#50](https://github.com/am2222/duckdb-opendata/issues/50)) ([a1bb159](https://github.com/am2222/duckdb-opendata/commit/a1bb159902f59723606c072b035be5d73a90a6d6))

## [0.3.1](https://github.com/am2222/duckdb-opendata/compare/v0.3.0...v0.3.1) (2026-12-21)


### Bug Fixes

* **docs:** explain CORS failures in browser samples ([#47](https://github.com/am2222/duckdb-opendata/issues/47)) ([93743b0](https://github.com/am2222/duckdb-opendata/commit/93743b051e54051a48c5b6dd2446907cf2beb493))

## [0.3.0](https://github.com/am2222/duckdb-opendata/compare/v0.2.2...v0.3.0) (2026-12-16)


### ⚠ BREAKING CHANGES

* **api:** fetch recipe pages incrementally

### Features

* **api:** fetch recipe pages incrementally ([c79ea78](https://github.com/am2222/duckdb-opendata/commit/c79ea78fe661606a734d4cb787f7d26a961ff5ed))
* **compiler:** handle null records as empty results in generated macros ([8b3117a](https://github.com/am2222/duckdb-opendata/commit/8b3117ad066e94c2659447ef0cfab617ddccc2ff))
* **files:** support headerless CSVs and comment characters ([8b3117a](https://github.com/am2222/duckdb-opendata/commit/8b3117ad066e94c2659447ef0cfab617ddccc2ff))


### Bug Fixes

* **docs:** quote column names that require it in query examples ([8b3117a](https://github.com/am2222/duckdb-opendata/commit/8b3117ad066e94c2659447ef0cfab617ddccc2ff))

## [0.2.2](https://github.com/am2222/duckdb-opendata/compare/v0.2.1...v0.2.2) (2026-12-08)


### Features

* **docs:** show Portolan collections on the home page globe ([8e917c4](https://github.com/am2222/duckdb-opendata/commit/8e917c47dbfa0e8de8f803dce4e854bba8f3dd80))
* **portolan:** add opendata_portolan and search Portolan collections ([#35](https://github.com/am2222/duckdb-opendata/issues/35)) ([4d3753b](https://github.com/am2222/duckdb-opendata/commit/4d3753b5cc2e5a36fe0fa39a3226e41db6f6f010))
* **portolan:** mark collections without geometry as tables in the catalog ([8e917c4](https://github.com/am2222/duckdb-opendata/commit/8e917c47dbfa0e8de8f803dce4e854bba8f3dd80))
* **search:** rank Portolan collections beside functions and ArcGIS services ([4d3753b](https://github.com/am2222/duckdb-opendata/commit/4d3753b5cc2e5a36fe0fa39a3226e41db6f6f010))


### Bug Fixes

* **arcgis:** keep geometry check for layers with no features today ([#40](https://github.com/am2222/duckdb-opendata/issues/40)) ([e2e4fd8](https://github.com/am2222/duckdb-opendata/commit/e2e4fd83b686fc43a9873965ef2dc477afe5f81f))
* catalog layer picker, weekly check on ArcGIS Online, and the community PR for an existing release ([#33](https://github.com/am2222/duckdb-opendata/issues/33)) ([4913d7c](https://github.com/am2222/duckdb-opendata/commit/4913d7c588efe83f2b39507cecf66b16190a283d))
* **catalog:** never give up on ArcGIS Online servers in the service check ([4913d7c](https://github.com/am2222/duckdb-opendata/commit/4913d7c588efe83f2b39507cecf66b16190a283d))
* **docs:** disable ETag checks globally for DuckDB-WASM Portolan reads ([#36](https://github.com/am2222/duckdb-opendata/issues/36)) ([50e1ee6](https://github.com/am2222/duckdb-opendata/commit/50e1ee6a79ea9d23b8be93012ae58e999a2ff47e))
* **docs:** handle geometries with a CRS in DuckDB-WASM samples ([#38](https://github.com/am2222/duckdb-opendata/issues/38)) ([7bd1b73](https://github.com/am2222/duckdb-opendata/commit/7bd1b73ecd73cd57683c438f2e0f2383b53d93a2))
* **docs:** read Parquet before spatial loads in DuckDB-WASM ([8e917c4](https://github.com/am2222/duckdb-opendata/commit/8e917c47dbfa0e8de8f803dce4e854bba8f3dd80))
* **wasm:** report and retry requests the browser got no response to ([#41](https://github.com/am2222/duckdb-opendata/issues/41)) ([5252b7c](https://github.com/am2222/duckdb-opendata/commit/5252b7ccebf3364e0ddf67251eb5efd999c14ec5))

## [0.2.1](https://github.com/am2222/duckdb-opendata/compare/v0.2.0...v0.2.1) (2026-12-06)


### Features

* **arcgis:** add weekly service check that hides unreadable services ([#30](https://github.com/am2222/duckdb-opendata/issues/30)) ([b6f2d2a](https://github.com/am2222/duckdb-opendata/commit/b6f2d2a4ad11810d4dfe489d972462e2f3d95909))
* **docs:** choose a layer for a multi-layer service on the catalog page ([c0ee730](https://github.com/am2222/duckdb-opendata/commit/c0ee730828ed62a453c0ef073b1f3dbe248f39d3))


### Bug Fixes

* **arcgis:** read only feature layers and let the catalog pick a layer ([#32](https://github.com/am2222/duckdb-opendata/issues/32)) ([c0ee730](https://github.com/am2222/duckdb-opendata/commit/c0ee730828ed62a453c0ef073b1f3dbe248f39d3))
* **catalog:** never give up on ArcGIS Online servers in the service check ([c0ee730](https://github.com/am2222/duckdb-opendata/commit/c0ee730828ed62a453c0ef073b1f3dbe248f39d3))
* **catalog:** send service URLs percent-encoded when checking them ([c0ee730](https://github.com/am2222/duckdb-opendata/commit/c0ee730828ed62a453c0ef073b1f3dbe248f39d3))

## [0.2.0](https://github.com/am2222/duckdb-opendata/compare/v0.1.2...v0.2.0) (2026-12-06)


### ⚠ BREAKING CHANGES

* dist/opendata.sql and the http_client SQL macros are gone. Install the opendata extension (INSTALL opendata FROM community, or load a build from the latest release) instead of load_macro_from_url.

### Features

* **arcgis:** add max_features option to opendata_arcgis ([e5855d3](https://github.com/am2222/duckdb-opendata/commit/e5855d3107f03cd92c2472deb29be968ab256d3c))
* **catalog:** add opendata catalog and arcgis snapshot commands ([03de115](https://github.com/am2222/duckdb-opendata/commit/03de115f9cbb611047ede0eb08296912083e9642))
* **docs:** redesign catalog page with one search and kind filter ([#28](https://github.com/am2222/duckdb-opendata/issues/28)) ([25f89a9](https://github.com/am2222/duckdb-opendata/commit/25f89a9f02549c0820353e8f993e3be5de51d364))
* **docs:** search and open ArcGIS services on the catalog page and globe ([03de115](https://github.com/am2222/duckdb-opendata/commit/03de115f9cbb611047ede0eb08296912083e9642))
* **search:** add ArcGIS services to opendata_search via catalog.parquet ([#26](https://github.com/am2222/duckdb-opendata/issues/26)) ([03de115](https://github.com/am2222/duckdb-opendata/commit/03de115f9cbb611047ede0eb08296912083e9642))


### Bug Fixes

* **ci:** save live-test extension as opendata.duckdb_extension ([#25](https://github.com/am2222/duckdb-opendata/issues/25)) ([e9bbdcb](https://github.com/am2222/duckdb-opendata/commit/e9bbdcbd20b49946208b696ba252e0b6d2214774))
* **ci:** update release PR through REST to avoid read:org scope ([#22](https://github.com/am2222/duckdb-opendata/issues/22)) ([440eb35](https://github.com/am2222/duckdb-opendata/commit/440eb35c571395c71b18f5f5c955772f2880e9f6))
* **docs:** download catalog whole so the browser search works ([#27](https://github.com/am2222/duckdb-opendata/issues/27)) ([1a3e86b](https://github.com/am2222/duckdb-opendata/commit/1a3e86b0414a6f01f479c7c03f7d07221055f29b))
* **docs:** show the first service when no function matches a search ([1a3e86b](https://github.com/am2222/duckdb-opendata/commit/1a3e86b0414a6f01f479c7c03f7d07221055f29b))


### Performance Improvements

* **arcgis:** fetch pages lazily and in parallel for opendata_arcgis ([#24](https://github.com/am2222/duckdb-opendata/issues/24)) ([e5855d3](https://github.com/am2222/duckdb-opendata/commit/e5855d3107f03cd92c2472deb29be968ab256d3c))
* **arcgis:** fetch pages on demand in the browser build ([03de115](https://github.com/am2222/duckdb-opendata/commit/03de115f9cbb611047ede0eb08296912083e9642))


### Code Refactoring

* drop the SQL macro bundle; recipes run on the extension only ([#18](https://github.com/am2222/duckdb-opendata/issues/18)) ([d781916](https://github.com/am2222/duckdb-opendata/commit/d7819162bd24e8b8dfd2dbaa5173791fd480a143))

## [0.1.2](https://github.com/am2222/duckdb-opendata/compare/v0.1.1...v0.1.2) (2026-12-05)


### Features

* **arcgis:** add harvest command to list every ArcGIS Online service ([bf761f0](https://github.com/am2222/duckdb-opendata/commit/bf761f0f6a5f545c76b24a2c0023d1f714435126))
* **arcgis:** add opendata_arcgis to read any layer without a recipe ([#19](https://github.com/am2222/duckdb-opendata/issues/19)) ([c9f21d9](https://github.com/am2222/duckdb-opendata/commit/c9f21d97b9c6ca67e97aa5a7c6fe1a2362199561))
* **arcgis:** add search command to find ArcGIS Online services ([bf761f0](https://github.com/am2222/duckdb-opendata/commit/bf761f0f6a5f545c76b24a2c0023d1f714435126))
* **docs:** add a css glow around the dark theme globe ([#21](https://github.com/am2222/duckdb-opendata/issues/21)) ([2061158](https://github.com/am2222/duckdb-opendata/commit/20611586989fc5805443ca02b51b66e63974d4f5))
* **docs:** add a globe of public arcgis services to the home page ([#15](https://github.com/am2222/duckdb-opendata/issues/15)) ([f2f92f1](https://github.com/am2222/duckdb-opendata/commit/f2f92f1da23e17b653a793b3564aa9aaa0648a05))

## [0.1.1](https://github.com/am2222/duckdb-opendata/compare/v0.1.0...v0.1.1) (2026-12-04)


### Features

* **bbox:** accept a GEOMETRY as the bbox argument ([991d1af](https://github.com/am2222/duckdb-opendata/commit/991d1afc752bdd1865d92a6a831b8733621c959f))
* **catalog:** add tags, auth details and live status to the catalog ([3997937](https://github.com/am2222/duckdb-opendata/commit/399793749b44cbfb01732b11e3e39b7d5262aeba))
* **catalog:** add tags, auth details and live status to the catalog ([5551278](https://github.com/am2222/duckdb-opendata/commit/55512780381def72d63f9b7b87e31b26a4a636ba))
* **catalog:** add tags, auth details and live status to the catalog ([2898900](https://github.com/am2222/duckdb-opendata/commit/2898900428fda7bf775ad887cca715ef5b787cd8))
* **catalog:** add tags, auth details and live status to the catalog ([61b9b6a](https://github.com/am2222/duckdb-opendata/commit/61b9b6ab86499926f80f1fa888dea54ce085f37d))
* **catalog:** add tags, auth details and live status to the catalog ([64c4995](https://github.com/am2222/duckdb-opendata/commit/64c499506839fd93f89f55487551d80141f33296))
* **catalog:** add tags, auth details and live status to the catalog ([e0a4955](https://github.com/am2222/duckdb-opendata/commit/e0a4955e3748292fc3abd0f6d19bdf9624874eb4))
* **catalog:** add tags, auth details and live status to the catalog ([ab486e8](https://github.com/am2222/duckdb-opendata/commit/ab486e8de07939b34ed506746e0a2f653f1a7cc1))
* **recipes:** add api key, bearer and basic auth for recipes ([3997937](https://github.com/am2222/duckdb-opendata/commit/399793749b44cbfb01732b11e3e39b7d5262aeba))
* **recipes:** add api key, bearer and basic auth for recipes ([5551278](https://github.com/am2222/duckdb-opendata/commit/55512780381def72d63f9b7b87e31b26a4a636ba))
* **recipes:** add api key, bearer and basic auth for recipes ([2898900](https://github.com/am2222/duckdb-opendata/commit/2898900428fda7bf775ad887cca715ef5b787cd8))
* **recipes:** add api key, bearer and basic auth for recipes ([61b9b6a](https://github.com/am2222/duckdb-opendata/commit/61b9b6ab86499926f80f1fa888dea54ce085f37d))
* **recipes:** add api key, bearer and basic auth for recipes ([64c4995](https://github.com/am2222/duckdb-opendata/commit/64c499506839fd93f89f55487551d80141f33296))
* **recipes:** add api key, bearer and basic auth for recipes ([e0a4955](https://github.com/am2222/duckdb-opendata/commit/e0a4955e3748292fc3abd0f6d19bdf9624874eb4))
* **recipes:** add api key, bearer and basic auth for recipes ([ab486e8](https://github.com/am2222/duckdb-opendata/commit/ab486e8de07939b34ed506746e0a2f653f1a7cc1))
* **recipes:** add column descriptions to arcgis recipes ([#8](https://github.com/am2222/duckdb-opendata/issues/8)) ([87e2ec4](https://github.com/am2222/duckdb-opendata/commit/87e2ec41eed682981631a31372041d891dedb976))
* **recipes:** add the road511 source ([3997937](https://github.com/am2222/duckdb-opendata/commit/399793749b44cbfb01732b11e3e39b7d5262aeba))
* **recipes:** add the road511 source ([5551278](https://github.com/am2222/duckdb-opendata/commit/55512780381def72d63f9b7b87e31b26a4a636ba))
* **recipes:** add the road511 source ([2898900](https://github.com/am2222/duckdb-opendata/commit/2898900428fda7bf775ad887cca715ef5b787cd8))
* **recipes:** add the road511 source ([61b9b6a](https://github.com/am2222/duckdb-opendata/commit/61b9b6ab86499926f80f1fa888dea54ce085f37d))
* **recipes:** add the road511 source ([64c4995](https://github.com/am2222/duckdb-opendata/commit/64c499506839fd93f89f55487551d80141f33296))
* **recipes:** add the road511 source ([e0a4955](https://github.com/am2222/duckdb-opendata/commit/e0a4955e3748292fc3abd0f6d19bdf9624874eb4))
* **recipes:** add the road511 source ([ab486e8](https://github.com/am2222/duckdb-opendata/commit/ab486e8de07939b34ed506746e0a2f653f1a7cc1))
* **search:** add opendata_search to find functions by question ([#10](https://github.com/am2222/duckdb-opendata/issues/10)) ([accaa8a](https://github.com/am2222/duckdb-opendata/commit/accaa8a3bd5bc6a0448b3b5b62165388184e86c2))


### Bug Fixes

* **arcgis:** skip non-generated recipes in arcgis sync ([83b52ed](https://github.com/am2222/duckdb-opendata/commit/83b52ed975d544f3d08ed5cc1ad880270e8c202a))
* **arcgis:** skip non-generated recipes in arcgis sync ([87e2ec4](https://github.com/am2222/duckdb-opendata/commit/87e2ec41eed682981631a31372041d891dedb976))
* **build:** exclude generated macros header from clang-format ([83b52ed](https://github.com/am2222/duckdb-opendata/commit/83b52ed975d544f3d08ed5cc1ad880270e8c202a))
* **docs:** escape html and vue syntax in reference page cells ([87e2ec4](https://github.com/am2222/duckdb-opendata/commit/87e2ec41eed682981631a31372041d891dedb976))


### Performance Improvements

* **recipes:** parse each JSON record once per macro ([#11](https://github.com/am2222/duckdb-opendata/issues/11)) ([4596fc1](https://github.com/am2222/duckdb-opendata/commit/4596fc1c43d5439a36333d16032f7d1b1b65a88a))

## 0.1.0 (2026-12-03)


### Features

* **arcgis:** generate and sync recipes from ArcGIS services ([b36875c](https://github.com/am2222/duckdb-opendata/commit/b36875c8f9d65b0ba47c6e9a9d0f53fae321eebf))
* **extension:** add opendata duckdb extension and recipe compiler ([b36875c](https://github.com/am2222/duckdb-opendata/commit/b36875c8f9d65b0ba47c6e9a9d0f53fae321eebf))
* **recipes:** add fema, census, usfws, usgs and hifld sources ([b36875c](https://github.com/am2222/duckdb-opendata/commit/b36875c8f9d65b0ba47c6e9a9d0f53fae321eebf))


### Bug Fixes

* **loader:** register query_farm repository before installing http_client ([0ad2246](https://github.com/am2222/duckdb-opendata/commit/0ad22465ce4b94573696b965321d5db05a0431ae))
