// The catalog's ArcGIS services and Portolan (GeoParquet) collections: opendata_search over the site's
// catalog.parquet, run in the browser by DuckDB-WASM and the opendata extension (the same ranking as in DuckDB).
// Nothing is downloaded until the first search.
//
// The catalog is downloaded whole and handed to DuckDB, not read by range requests: GitHub Pages gzips it for a
// browser, so a HEAD gives the compressed length and DuckDB looks for the Parquet footer in the wrong place. A
// search reads the terms of every row group anyway.
import { withBase } from 'vitepress'
import { duckdb, registerFile, rows } from './duckdb'

/** Where a result's data is: an ArcGIS service, or the GeoParquet of a Portolan collection. */
export type ServiceKind = 'arcgis' | 'portolan'

export type Service = {
  kind: ServiceKind
  title: string
  publisher: string
  url: string
  example: string
  description: string | null
  license: string | null
  attribution: string | null
  docs: string | null
  bbox: (number | null)[] | null
  tags: string[]
  score: number | null
  /** what the data is: an ArcGIS service's type, or GeoParquet, or Table for a Portolan collection without geometry */
  service_type: string | null
}

export const RESULTS = 60

const literal = (s: string) => `'${s.replace(/'/g, "''")}'`
let catalog: Promise<void> | null = null

async function loadCatalog(conn: Awaited<ReturnType<typeof duckdb>>, onStep: (step: string) => void) {
  onStep('Downloading the catalog')
  const res = await fetch(withBase('/catalog.parquet'))
  if (!res.ok) throw new Error(`The catalog didn't download (HTTP ${res.status})`)
  await registerFile('catalog.parquet', new Uint8Array(await res.arrayBuffer()))
  await conn.query("SET opendata_catalog_url = 'catalog.parquet'")
}

/** The best matches of the kinds asked for, in one ranking. */
export async function searchServices(query: string, bbox: number[] | null, kinds: ServiceKind[], onStep: (step: string) => void): Promise<Service[]> {
  const conn = await duckdb(onStep)
  catalog ??= loadCatalog(conn, onStep).catch((e) => {
    catalog = null // the next search tries again
    throw e
  })
  await catalog
  onStep('Searching')
  const box = bbox ? literal(bbox.map((v) => +v.toFixed(5)).join(',')) : 'NULL'
  // one kind: opendata_search keeps it; both: every match, less the functions (the page lists those itself)
  const call = kinds.length === 1
    ? `opendata_search(${literal(query)}, bbox := ${box}, kind := ${literal(kinds[0])}, k := ${RESULTS})`
    : `opendata_search(${literal(query)}, bbox := ${box}, k := 1000000)`
  const found = (await rows(conn, `SELECT kind, title, publisher, url, example, description, license, attribution, docs, bbox, tags, score
    FROM ${call} WHERE kind <> 'function' LIMIT ${RESULTS}`)) as Service[]
  // the kind of data (an ArcGIS service's type, GeoParquet, or Table) is the catalog's, not the search's. A query of
  // its own: DuckDB-WASM fails one that joins the search with the catalog ("called without active transaction")
  const urls = found.filter((s) => s.kind === 'portolan').map((s) => literal(s.url))
  if (urls.length) {
    const types = new Map((await rows(conn, `SELECT url, service_type FROM 'catalog.parquet' WHERE url IN (${urls.join(', ')})`))
      .map((r) => [r.url as string, r.service_type as string]))
    for (const s of found) s.service_type = types.get(s.url) ?? null
  }
  return found
}

/** The `bbox` a link gives (?bbox=w,s,e,n), when it is a valid one. */
export function bboxFrom(text: string | null): number[] | null {
  const v = (text ?? '').split(',').map(Number)
  return v.length === 4 && v.every(Number.isFinite) && v[0] < v[2] && v[1] < v[3] ? v : null
}

export const bboxText = (b: number[]) => b.map((v) => +v.toFixed(3)).join(', ')

/** The call the page shows: the first 100 features of the service (or of one of its layers), or of the collection. */
export const callOf = (s: Service, layer = '') => {
  const call = s.example.replace(/;\s*$/, '')
  return layer ? call.replace(literal(s.url), literal(`${s.url}/${layer}`)) : call
}

export type Layer = { id: string; name: string }

/**
 * The layers of a service that hold features, as opendata_arcgis counts them: its layers and tables, less the group
 * layers and rasters. A service with one of them is read as it is; with several, opendata_arcgis needs one of them.
 */
export async function layersOf(url: string): Promise<Layer[]> {
  const res = await fetch(`${url}?f=json`)
  if (!res.ok) throw new Error(`HTTP ${res.status}`)
  const body = await res.json()
  if (body.error) throw new Error(body.error.message ?? `error ${body.error.code}`)
  type Entry = { id?: unknown; name?: unknown; type?: unknown; subLayerIds?: unknown }
  return ([...(body.layers ?? []), ...(body.tables ?? [])] as Entry[])
    .filter((l) => typeof l.id === 'number' && !Array.isArray(l.subLayerIds) && (!l.type || l.type === 'Feature Layer' || l.type === 'Table'))
    .sort((a, b) => (a.id as number) - (b.id as number))
    .map((l) => ({ id: String(l.id), name: String(l.name ?? `Layer ${l.id}`) }))
}
