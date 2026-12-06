// The catalog's ArcGIS services: opendata_search over the site's catalog.parquet, run in the browser by DuckDB-WASM
// and the opendata extension (the same ranking as in DuckDB). Nothing is downloaded until the first search.
import { withBase } from 'vitepress'
import { duckdb, rows } from './duckdb'

export type Service = {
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
}

export const RESULTS = 60

const literal = (s: string) => `'${s.replace(/'/g, "''")}'`
let configured = false

export async function searchServices(query: string, bbox: number[] | null, onStep: (step: string) => void): Promise<Service[]> {
  const conn = await duckdb(onStep)
  if (!configured) {
    await conn.query(`SET opendata_catalog_url = ${literal(new URL(withBase('/catalog.parquet'), location.href).href)}`)
    configured = true
  }
  onStep('Searching')
  const box = bbox ? literal(bbox.map((v) => +v.toFixed(5)).join(',')) : 'NULL'
  return (await rows(conn, `SELECT title, publisher, url, example, description, license, attribution, docs, bbox, tags, score
    FROM opendata_search(${literal(query)}, bbox := ${box}, kind := 'arcgis', k := ${RESULTS})`)) as Service[]
}

/** The `bbox` a link gives (?bbox=w,s,e,n), when it is a valid one. */
export function bboxFrom(text: string | null): number[] | null {
  const v = (text ?? '').split(',').map(Number)
  return v.length === 4 && v.every(Number.isFinite) && v[0] < v[2] && v[1] < v[3] ? v : null
}

export const bboxText = (b: number[]) => b.map((v) => +v.toFixed(3)).join(', ')

/** The call the page shows: the service's first 100 features. */
export const callOf = (s: Service) => s.example.replace(/;\s*$/, '')
