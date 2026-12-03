# This file is included by DuckDB's build system. It specifies which extension to load

# Extension from this repo
duckdb_extension_load(opendata
    SOURCE_DIR ${CMAKE_CURRENT_LIST_DIR}
)

# JSON is needed by the recipe macros; httpfs (DuckDB's HTTP client) is autoloaded at run time
duckdb_extension_load(json)
