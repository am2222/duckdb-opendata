# API recipe pages in C++

Status: agreed 2026-12-16.

## Why

An API recipe's macro pages with a recursive CTE: one request at a time, and every page before the first row. Reading
63,003 bridges took `bts_bridges` 370 s; `opendata_arcgis`, which pages in C++, read the same ones in 27 s. `LIMIT 5`
costs as many requests as the whole result.

## Approaches

1. **One C++ page function for every API recipe** (chosen). The macro builds the URL, `_opendata_pages` fetches the
   pages, SQL turns each page into rows.
2. ArcGIS recipes through `opendata_arcgis`'s pager. Fastest for those (id ranges), but two paging systems, and its
   arguments can't be subqueries, which recipes allow.
3. Whole recipes in C++. Removes the most SQL; a rewrite, and a new recipe feature would need a release.

## Design

`_opendata_pages` returns one row per page. It is an in-out table function, so its arguments may come from a
subquery, a `LATERAL` join or a bound parameter, as the macros' arguments may today.

- The first page is fetched alone, then 2, 4, up to 8 at once, in order. A `LIMIT` met by the first page costs one
  request.
- A page shorter than `page_size` ends paging (Airbyte's rule). Pages read ahead past it are dropped, errors included.
- A page longer than `page_size` (the server ignored it) restarts the read-ahead at the real offset.
- A recipe with a credential reads one page at a time: such APIs have quotas (Road511: 20 requests a minute).
- Recipes without a paginator use it too, for one page: it is the only way a recipe fetches.

## Breaking

The compiled SQL needs runtime 4. Extensions before it (0.2.2 and older) are frozen: the recipe files they download
(`recipes-r1.sql` to `recipes-r3.sql`) hold only the line that makes them ask for `UPDATE EXTENSIONS`, and their
functions stay as they are. Function names, arguments and columns do not change.
