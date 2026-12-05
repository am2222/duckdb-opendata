-- What an end user types. Build the extension, then run: duckdb -unsigned < examples/demo.sql
LOAD 'build/release/extension/opendata/opendata.duckdb_extension';

-- What's available, and what does one function take?
SELECT macro, title, usage FROM opendata_catalog();
FROM opendata_describe('usfws_wetlands');

-- Earthquakes M5+ in the first week of 2024
SELECT id, mag, place, epoch_ms(time) AS at
FROM usgs_earthquakes('2024-01-01', endtime := '2024-01-08', minmagnitude := 5)
ORDER BY mag DESC LIMIT 5;

-- Flood zones in downtown Jackson, MS (paged: 20 features per request)
SELECT FLD_ZONE, SFHA_TF, count(*) AS polygons
FROM fema_flood_zones('-90.20,32.29,-90.17,32.31', page_size := 20)
GROUP BY ALL ORDER BY polygons DESC;

-- Join two sources: tracts in Jackson with how many 100-year-floodplain polygons touch them
-- (geometry columns are GEOMETRY: the bundle loads spatial)
WITH tracts AS (
  SELECT GEOID, NAME, geometry AS g FROM census_tracts('-90.20,32.29,-90.17,32.31')
), flood AS (
  SELECT geometry AS g
  FROM fema_flood_zones('-90.20,32.29,-90.17,32.31', "where" := 'SFHA_TF = ''T''')
)
SELECT t.GEOID, t.NAME, count(f.g) AS sfha_polygons
FROM tracts t LEFT JOIN flood f ON ST_Intersects(t.g, f.g)
GROUP BY ALL ORDER BY sfha_polygons DESC;

-- Wetlands by type, in acres (5 pages of 500 polygons)
SELECT WETLAND_TYPE, count(*) AS polygons, round(sum(ACRES)) AS acres
FROM usfws_wetlands('-90.35,32.20,-90.05,32.45')
GROUP BY ALL ORDER BY acres DESC LIMIT 5;

-- Or keep a local copy
CREATE TABLE quakes AS FROM usgs_earthquakes('2024-01-01', endtime := '2024-02-01', minmagnitude := 4.5);
SELECT count(*) AS quakes_2024_01 FROM quakes;
