// DuckDB-WASM with the opendata extension, started on first use and shared by every function page.
//
// The extension is built for WASM by CI (MainDistributionPipeline.yml, the extension-ci-tools wasm_* targets) and
// copied into the site as /wasm/<platform>/opendata.duckdb_extension.wasm (docs.yml): DuckDB names the init function
// after the file, so the file keeps its name. A WASM extension only loads
// into the exact DuckDB it was built for, so DUCKDB_WASM must be the DuckDB-WASM release that bundles the
// duckdb_version CI builds against: bump them together.
import { withBase } from 'vitepress'

export const DUCKDB_WASM = '1.33.1-dev128.0' // bundles DuckDB v2.0.1
const CDN = `https://cdn.jsdelivr.net/npm/@duckdb/duckdb-wasm@${DUCKDB_WASM}`

type Conn = { query: (sql: string) => Promise<{ toArray(): { toJSON(): Record<string, unknown> }[] }> }

let started: Promise<Conn> | null = null
let database: { registerFileBuffer(name: string, bytes: Uint8Array): Promise<void> } | null = null

export function duckdb(onStep: (step: string) => void = () => {}): Promise<Conn> {
  started ??= start(onStep).catch((e) => {
    started = null // let the next click try again
    throw e
  })
  return started
}

async function start(onStep: (step: string) => void): Promise<Conn> {
  onStep('Downloading DuckDB')
  const lib = await import(/* @vite-ignore */ `${CDN}/+esm`)
  const bundle = await lib.selectBundle(lib.getJsDelivrBundles())
  const worker = await lib.createWorker(bundle.mainWorker)
  const db = new lib.AsyncDuckDB(new lib.VoidLogger(), worker)
  await db.instantiate(bundle.mainModule, bundle.pthreadWorker)
  // the extension is not signed by DuckDB: it is this site's own build
  await db.open({ allowUnsignedExtensions: true })
  database = db
  const conn: Conn = await db.connect()
  // the browser's cache can answer a second read of a Parquet file with another ETag than the first, and DuckDB-WASM
  // sends the ETag back percent-encoded (If-Match: %22…%22), which servers reject
  await conn.query('SET GLOBAL unsafe_disable_etag_checks = true')
  // In DuckDB-WASM, once spatial has loaded, looking up the OGC:CRS84 coordinate system for the first time fails
  // ("stoi: no conversion"), and so does every read of a GeoParquet file without a CRS of its own, which means
  // OGC:CRS84. Samples load spatial (ST_AsGeoJSON, opendata_portolan), so look it up once before: DuckDB keeps it.
  await conn.query(`SELECT typeof(NULL::GEOMETRY('OGC:CRS84'))`)
  onStep('Loading the opendata extension')
  const platform = String((await conn.query('SELECT platform FROM pragma_platform()')).toArray()[0].toJSON().platform)
  const url = new URL(withBase(`/wasm/${platform}/opendata.duckdb_extension.wasm`), location.href).href
  try {
    await conn.query(`LOAD '${url}'`)
  } catch (e) {
    throw new Error(`The opendata extension for ${platform} didn't load from ${url}: ${(e as Error).message}`)
  }
  return conn
}

/** Give DuckDB a file's bytes under a name its queries can read. */
export async function registerFile(name: string, bytes: Uint8Array): Promise<void> {
  if (!database) throw new Error('DuckDB has not started')
  await database.registerFileBuffer(name, bytes)
}

/**
 * Why a query's request failed, when the browser is the reason. DuckDB-WASM can't tell: it reports a response the
 * browser withheld as "HTTP 404". So ask for the URL in its message again. Failing with CORS but not without it means
 * the server answers and doesn't let web pages read it; failing both ways means no answer at all.
 */
export async function requestProblem(message: string): Promise<{ kind: 'cors' | 'unreachable'; host: string } | null> {
  if (!/HTTP (HEAD|GET) error on|no response/.test(message)) return null
  const url = message.match(/https?:\/\/[^\s'"]+/)?.[0].replace(/:$/, '')
  if (!url) return null
  // GET, as some servers redirect only that (OFAC's, to a bucket without CORS); stopped once the headers are in
  const answers = async (mode: RequestMode) => {
    const stop = new AbortController()
    const timer = setTimeout(() => stop.abort(), 15000)
    try {
      await fetch(url, { mode, cache: 'no-store', signal: stop.signal })
      return true
    } catch {
      return false
    } finally {
      clearTimeout(timer)
      stop.abort()
    }
  }
  if (await answers('cors')) return null // readable from here: the message is right as it is
  return { kind: (await answers('no-cors')) ? 'cors' : 'unreachable', host: new URL(url).host }
}

/** Query rows as plain objects: BIGINTs become numbers, and lists and structs JSON text, ready to show. */
export async function rows(conn: Conn, sql: string): Promise<Record<string, unknown>[]> {
  const plain = (v: unknown): unknown =>
    typeof v === 'bigint' ? Number(v)
    : v && typeof v === 'object' && !(v instanceof Date) ? JSON.parse(JSON.stringify(v, (_, x) => (typeof x === 'bigint' ? Number(x) : x)))
    : v
  return (await conn.query(sql)).toArray().map((r) => Object.fromEntries(Object.entries(r.toJSON()).map(([k, v]) => [k, plain(v)])))
}
