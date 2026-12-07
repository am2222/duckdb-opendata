# Portolan Catalogs

[Portolan](https://portolan-sdi.org/) is an open specification for publishing geospatial data as plain files:
GeoParquet (and PMTiles, COG) in cloud storage, described by a static STAC catalog. A `catalog.json` links to
sub-catalogs and collections; a `collection.json` describes one dataset and links to its files. There is no server to
ask: DuckDB reads the GeoParquet itself, and with a bbox only the parts of the file that hold it.

To read a collection, [`opendata_portolan`](/functions/core#opendata-portolan) takes its `collection.json`:

```sql
SELECT NAME, CITY, ENROLLMENT
FROM opendata_portolan('https://parquetry.geomermaids.com/schools/catalog/public/collection.json',
                       bbox := '-91.66,30.17,-88.10,35.00')
WHERE STATE = 'MS';
```

The geometry comes back in longitude and latitude whatever the file's CRS, as from `opendata_arcgis`.

To find one, [`opendata_search`](/functions/core#opendata-search) searches the collections with the functions and
the ArcGIS services, or open the [catalog](/catalog) page:

```sql
SELECT title, publisher, example
FROM opendata_search('schools', bbox := '-91.66,30.17,-88.10,35.00', kind := 'portolan');
```

## The catalog's collections

The catalog (`catalog.parquet`) holds the GeoParquet collections of two lists of Portolan catalogs:

- the [Portolan registry](https://registry.portolan-sdi.org/), which lists the catalogs published to it, with their
  state (a catalog it marks removed or deprecated is left out);
- `catalog/portolan_catalogs.yaml`: the catalogs we add ourselves, such as
  [210maps](https://github.com/bexar-ai/210maps-catalog) (San Antonio and Bexar County), and our changes to how the
  registry's catalogs are listed.

The collections themselves are not committed. A snapshot of them is built by walking every catalog to its
collections, and published as the `portolan-collections.parquet` asset of the `portolan-catalog` release; a weekly
workflow builds it again (`.github/workflows/portolan-catalog.yml`):

```sh
uv run opendata portolan snapshot   # writes .cache/portolan-collections.parquet
uv run opendata catalog             # writes docs/public/catalog.parquet
```

A collection is in the snapshot when it has a GeoParquet: its asset called `data`, else its one GeoParquet with the
`data` role, else its one GeoParquet, as `opendata_portolan` picks it. Collections of rasters, Zarr or tiles only are
left out: DuckDB can't read them as tables. A catalog that can't be read that week is left out until the next one.

### Add a catalog

A Portolan catalog that is not in the registry is added with its root `catalog.json`:

```yaml
catalogs:
  210maps:
    url: https://data.source.coop/isaaccorley/210maps/catalog.json
    name: 210maps (San Antonio and Bexar County)
```

An entry may also set `name` (who publishes, as the catalog shows it; otherwise the collections' producer, or the
catalog's title), `license` (where a collection doesn't say), `skip` (collection URLs to leave out) or
`exclude: true`. A registry catalog is changed the same way, by its registry id. A catalog that publishers keep up
to date is better added to the registry itself, where every Portolan tool finds it.

## Things Portolan catalogs do

- **Relative links.** Hrefs are relative to the document they are in (`./roads/collection.json`, `./roads.parquet`);
  both `opendata_portolan` and the snapshot resolve them.
- **Many CRSs.** Most European catalogs keep their national CRS (UTM zones, Lambert, state planes in the US), and a
  collection doesn't always say which (`proj:code`). The CRS is read from the GeoParquet file instead, which always
  has it.
- **Licenses.** A collection's `license` is often `other`, with a link to the terms: the catalog shows the link.
  Mirrors (copies of another portal's data) keep the original publisher's terms: read them before using the data.
- **Tables without geometry.** Some collections are plain tables (statistics, inspections): the catalog marks them
  Table, from the columns their collection lists and its whole-world extent, and gives them no area, so a search by
  `bbox` doesn't find them everywhere. `opendata_portolan` reads them too; a `bbox` on one is an error.
