<script setup lang="ts">
// A function's sample, run on demand in the browser: its catalog call (the nightly test's arguments) with a LIMIT,
// through DuckDB-WASM and the opendata extension. Rows with a geometry go on a MapLibre map; the first rows show
// in a table under it. Nothing is downloaded until the reader asks for it. Without columns (an ArcGIS service, whose
// fields are known only once it is asked), the call is described first to find its geometry.
import { computed, nextTick, onBeforeUnmount, ref, shallowRef } from 'vue'
import { useData } from 'vitepress'
import { duckdb, requestProblem, rows as query } from './duckdb'

const props = defineProps<{
  fn: string
  call: string
  needsKey: boolean
  columns: { name: string; type: string }[]
  params: { name: string }[]
  source?: string // what the call reads, for the note under the button (default: <fn>'s source)
}>()

const LIMIT = 500
const TABLE_ROWS = 10
const STYLE = { light: 'https://tiles.openfreemap.org/styles/positron', dark: 'https://tiles.openfreemap.org/styles/dark' }
const COLOR = { light: '#1f7a4c', dark: '#6fcf9b' }

const { isDark } = useData()
const state = ref<'idle' | 'running' | 'done' | 'error'>('idle')
const step = ref('')
const error = ref('')
const blocked = ref(false) // the source doesn't let web pages read it: trying again can't help
const result = shallowRef<Record<string, unknown>[]>([])
const seconds = ref(0)
const elapsed = ref(0) // while it runs: some sources take most of a minute to answer
let tick: ReturnType<typeof setInterval> | undefined
const mapEl = ref<HTMLElement | null>(null)
let map: { remove(): void } | null = null

// the geometry columns DESCRIBE found, when no columns were given: GEOMETRY, or GEOMETRY('EPSG:3310') with a CRS
const described = ref<string[]>([])
const geometries = computed(() => {
  const given = props.columns.filter((c) => c.type.startsWith('GEOMETRY')).map((c) => c.name)
  return given.length ? given : described.value
})
const geometry = computed(() => geometries.value[0] ?? null) // the one on the map
// every geometry as GeoJSON text: DuckDB-WASM can't hand a geometry with a CRS to the page as it is
const sql = computed(() => {
  const from = props.call.replace(/^FROM\s+/i, '')
  const g = geometries.value
  return g.length
    ? `SELECT * REPLACE (${g.map((c) => `ST_AsGeoJSON("${c}")::VARCHAR AS "${c}"`).join(', ')}) FROM ${from} LIMIT ${LIMIT}`
    : `${props.call} LIMIT ${LIMIT}`
})
// the call's bbox, drawn on the map so the reader sees the area asked for
const bbox = computed(() => {
  if (!props.params.some((p) => p.name === 'bbox')) return null
  const m = props.call.match(/'(-?[\d.]+),(-?[\d.]+),(-?[\d.]+),(-?[\d.]+)'/)
  return m ? (m.slice(1, 5).map(Number) as [number, number, number, number]) : null
})
const shownColumns = computed(() => (result.value[0] ? Object.keys(result.value[0]).filter((k) => k !== geometry.value) : []))
const mapped = computed(() => result.value.filter((r) => geometry.value && r[geometry.value]).length)

async function run() {
  state.value = 'running'
  error.value = ''
  const t0 = performance.now()
  elapsed.value = 0
  tick = setInterval(() => (elapsed.value = Math.round((performance.now() - t0) / 1000)), 1000)
  try {
    const conn = await duckdb((s) => (step.value = s))
    if (!props.columns.length) {
      step.value = 'Reading its fields'
      const fields = await query(conn, `DESCRIBE SELECT * FROM ${props.call.replace(/^FROM\s+/i, '').replace(/;\s*$/, '')}`)
      described.value = fields.filter((f) => String(f.column_type).startsWith('GEOMETRY')).map((f) => f.column_name as string)
    }
    step.value = `Querying ${props.fn}`
    result.value = await query(conn, sql.value)
    seconds.value = (performance.now() - t0) / 1000
    state.value = 'done'
    await nextTick() // the map's element is rendered once the state is done
    if (geometry.value && mapped.value) await draw()
  } catch (e) {
    const message = (e as Error).message
    const problem = await requestProblem(message)
    blocked.value = problem?.kind === 'cors'
    error.value =
      problem?.kind === 'cors' ? `${problem.host} doesn't let web pages read its data (CORS), so this sample can't run in the browser. Run the call above in DuckDB on your computer instead.`
      : problem ? `${problem.host} didn't answer. The server may be down, or a content blocker stopped the request. Try again later, or run the call above in DuckDB on your computer.`
      : message
    state.value = 'error'
  } finally {
    clearInterval(tick)
  }
}

const show = (v: unknown) => (v === null || v === undefined ? '' : v instanceof Date ? v.toISOString() : typeof v === 'object' ? JSON.stringify(v) : String(v))

async function draw() {
  const [maplibre, { default: workerUrl }] = await Promise.all([
    import('maplibre-gl'),
    // MapLibre runs its tile work in a worker it loads by URL: ship that file as an asset and point MapLibre at it
    import('maplibre-gl/dist/maplibre-gl-worker.mjs?url'),
    import('maplibre-gl/dist/maplibre-gl.css'),
  ])
  maplibre.setWorkerUrl(workerUrl)
  const g = geometry.value!
  const features = result.value
    .filter((r) => r[g])
    .map((r, id) => ({ type: 'Feature' as const, id, geometry: JSON.parse(String(r[g])), properties: Object.fromEntries(shownColumns.value.map((k) => [k, show(r[k])])) }))
  const bounds = new maplibre.LngLatBounds()
  const extend = (c: unknown): void => (Array.isArray(c) && typeof c[0] === 'number' ? void bounds.extend(c as [number, number]) : Array.isArray(c) ? c.forEach(extend) : undefined)
  features.forEach((f) => extend(f.geometry.coordinates ?? f.geometry.geometries?.map((x: { coordinates: unknown }) => x.coordinates)))
  if (bbox.value) bounds.extend([bbox.value[0], bbox.value[1]]).extend([bbox.value[2], bbox.value[3]])

  const theme = isDark.value ? 'dark' : 'light'
  const color = COLOR[theme]
  const m = new maplibre.Map({ container: mapEl.value!, style: STYLE[theme], bounds, fitBoundsOptions: { padding: 32, maxZoom: 15 }, attributionControl: { compact: true },
    // on a touch screen one finger scrolls the page, two move the map
    cooperativeGestures: matchMedia('(pointer: coarse)').matches,
  })
  map = m
  m.addControl(new maplibre.NavigationControl({ showCompass: false }))
  m.on('load', () => {
    // the attribution starts folded into its (i) button, so it doesn't cover a small map
    m.getContainer().querySelector('.maplibregl-ctrl-attrib')?.classList.remove('maplibregl-compact-show')
    if (bbox.value) {
      const [w, s, e, n] = bbox.value
      m.addSource('bbox', { type: 'geojson', data: { type: 'Feature', properties: {}, geometry: { type: 'Polygon', coordinates: [[[w, s], [e, s], [e, n], [w, n], [w, s]]] } } })
      m.addLayer({ id: 'bbox', type: 'line', source: 'bbox', paint: { 'line-color': isDark.value ? '#aaa' : '#555', 'line-width': 1.5, 'line-dasharray': [3, 2] } })
    }
    m.addSource('rows', { type: 'geojson', data: { type: 'FeatureCollection', features } })
    const is = (...t: string[]): any => ['in', ['geometry-type'], ['literal', t]]
    m.addLayer({ id: 'fill', type: 'fill', source: 'rows', filter: is('Polygon', 'MultiPolygon'), paint: { 'fill-color': color, 'fill-opacity': 0.22 } })
    m.addLayer({ id: 'line', type: 'line', source: 'rows', filter: is('Polygon', 'MultiPolygon', 'LineString', 'MultiLineString'), paint: { 'line-color': color, 'line-width': 1.6 } })
    m.addLayer({
      id: 'point', type: 'circle', source: 'rows', filter: is('Point', 'MultiPoint'),
      paint: { 'circle-color': color, 'circle-radius': 5, 'circle-stroke-color': isDark.value ? '#1b1b1f' : '#fff', 'circle-stroke-width': 1.5 },
    })
    for (const layer of ['fill', 'line', 'point']) {
      m.on('click', layer, (e) => {
        const f = e.features?.[0]
        if (f) new maplibre.Popup({ maxWidth: '320px' }).setLngLat(e.lngLat).setDOMContent(popup(f.properties as Record<string, string>)).addTo(m)
      })
      m.on('mouseenter', layer, () => (m.getCanvas().style.cursor = 'pointer'))
      m.on('mouseleave', layer, () => (m.getCanvas().style.cursor = ''))
    }
  })
}

// a feature's non-empty values, built as DOM nodes so source text is never read as HTML
function popup(props: Record<string, string>): HTMLElement {
  const dl = document.createElement('dl')
  dl.className = 'sample-popup'
  for (const [k, v] of Object.entries(props).filter(([, v]) => v !== '').slice(0, 14)) {
    const dt = document.createElement('dt')
    const dd = document.createElement('dd')
    dt.textContent = k
    dd.textContent = v.length > 120 ? v.slice(0, 117) + '…' : v
    dl.append(dt, dd)
  }
  return dl
}

onBeforeUnmount(() => {
  clearInterval(tick)
  map?.remove()
})
</script>

<template>
  <section class="sample" aria-label="Sample data">
    <div class="head">
      <h2>Sample</h2>
      <p v-if="state === 'done'" class="meta">
        {{ result.length }} {{ result.length === 1 ? 'row' : 'rows' }}<template v-if="result.length === LIMIT"> (the first {{ LIMIT }})</template>
        in {{ seconds.toFixed(1) }} s<template v-if="geometry && mapped < result.length">, {{ mapped }} with a geometry</template>
      </p>
    </div>

    <div v-if="needsKey" class="panel quiet">
      <p>This source needs a key, so its sample can't run on this page. Run the call above in DuckDB with your key.</p>
    </div>
    <div v-else-if="state === 'idle' || state === 'running' || state === 'error'" class="panel" :class="{ tall: geometry }">
      <p class="what">Runs the call above in your browser with DuckDB-WASM and shows up to {{ LIMIT }} rows{{ geometry ? ' on a map' : '' }}.</p>
      <button v-if="!blocked" type="button" class="run" :disabled="state === 'running'" @click="run">
        {{ state === 'running' ? `${step}… ${elapsed ? elapsed + ' s' : ''}` : state === 'error' ? 'Try again' : 'Load sample' }}
      </button>
      <p v-if="state === 'idle'" class="cost">Downloads about 7 MB the first time, then queries {{ source ?? `${fn}'s source` }} directly.</p>
      <p v-if="error" class="error" role="alert">{{ error }}</p>
    </div>

    <template v-if="state === 'done'">
      <div v-if="geometry && mapped" ref="mapEl" class="map" />
      <p v-else-if="!result.length" class="panel quiet">The call returned no rows.</p>
      <div v-if="result.length" class="rows">
        <table>
          <thead><tr><th v-for="k in shownColumns" :key="k">{{ k }}</th></tr></thead>
          <tbody>
            <tr v-for="(r, i) in result.slice(0, TABLE_ROWS)" :key="i">
              <td v-for="k in shownColumns" :key="k" :title="show(r[k])">{{ show(r[k]) }}</td>
            </tr>
          </tbody>
        </table>
      </div>
      <p v-if="result.length > TABLE_ROWS" class="cost">The first {{ TABLE_ROWS }} rows; the map shows them all.</p>
    </template>
  </section>
</template>

<style scoped>
.sample { margin-top: 32px; }
.head { display: flex; align-items: baseline; gap: 12px; flex-wrap: wrap; }
h2 { font-size: 19px; font-weight: 600; margin: 0 0 10px; }
.meta { margin: 0; font-size: 13.5px; color: var(--vp-c-text-2); }
.panel {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 10px;
  padding: 28px 20px;
  border: 1px dashed var(--vp-c-divider);
  border-radius: 10px;
  text-align: center;
}
.panel.tall { min-height: 240px; }
.panel.quiet { align-items: flex-start; text-align: left; border-style: solid; color: var(--vp-c-text-2); font-size: 14px; }
.panel p { margin: 0; }
.what { font-size: 14.5px; color: var(--vp-c-text-1); max-width: 52ch; }
.cost { font-size: 12.5px; color: var(--vp-c-text-3); margin: 6px 0 0; }
.run {
  font: inherit;
  font-size: 14.5px;
  font-weight: 600;
  padding: 8px 20px;
  border-radius: 8px;
  border: 0;
  background: var(--vp-button-brand-bg);
  color: var(--vp-button-brand-text);
  cursor: pointer;
}
.run:hover:not(:disabled) { background: var(--vp-button-brand-hover-bg); }
.run:disabled { cursor: progress; background: var(--vp-c-brand-soft); color: var(--vp-c-brand-1); }
.run:focus-visible { outline: 2px solid var(--vp-c-brand-1); outline-offset: 2px; }
.error { color: var(--vp-c-danger-1); font-size: 13.5px; max-width: 70ch; overflow-wrap: anywhere; text-align: left; }
.map { height: 420px; border-radius: 10px; overflow: hidden; border: 1px solid var(--vp-c-divider); }
.rows { margin-top: 12px; overflow-x: auto; border: 1px solid var(--vp-c-divider); border-radius: 8px; }
.rows table { display: table; width: max-content; min-width: 100%; border-collapse: collapse; font-size: 12.5px; margin: 0; }
.rows th, .rows td { text-align: left; padding: 5px 10px; border: 0; border-bottom: 1px solid var(--vp-c-divider); white-space: nowrap; max-width: 260px; overflow: hidden; text-overflow: ellipsis; }
.rows th { font-family: var(--vp-font-family-mono); font-weight: 500; color: var(--vp-c-text-2); background: var(--vp-c-bg-soft); position: sticky; top: 0; }
.rows td { font-family: var(--vp-font-family-mono); }
.rows tr:last-child td { border-bottom: 0; }
@media (max-width: 900px) { .map { height: 320px; } }
</style>

<style>
/* the popup is outside the component, in MapLibre's own DOM */
.sample-popup { display: grid; grid-template-columns: auto 1fr; gap: 2px 10px; margin: 0; font-size: 12px; line-height: 1.4; color: #222; }
.sample-popup dt { font-family: var(--vp-font-family-mono); color: #666; }
.sample-popup dd { margin: 0; overflow-wrap: anywhere; }
</style>
