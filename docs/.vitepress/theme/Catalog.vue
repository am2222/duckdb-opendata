<script setup lang="ts">
// The catalog: every function in a searchable list (catalog.json, written by `opendata docs`), and the selected
// function's page beside it (public/catalog/<function>.json, fetched when it is opened). Each function's live
// status comes from the nightly tests (status.json on the live-status branch, fetched so it is always current).
// The same search finds open data ArcGIS services in catalog.parquet (arcgis.ts), listed under the functions; a link
// with ?bbox=w,s,e,n (the home page's globe) lists those of that area, and ?type=recipes|services shows one kind.
import { computed, nextTick, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue'
import { withBase } from 'vitepress'
import rows from '../catalog.json'
import summary from '../catalog-arcgis.json'
import Sample from './Sample.vue'
import { type Layer, RESULTS, type Service, type ServiceKind, bboxFrom, bboxText, callOf, layersOf, searchServices } from './arcgis'

type Row = (typeof rows)[number]
type Status = { status: 'live' | 'dead' | 'untested'; checked: string; last_passed: string | null; error?: string }
type Param = { name: string; type: string; required: boolean; default: string | null; description: string; limits: string; secret: boolean; examples: string[] }
type Column = { name: string; type: string; description: string }
type Detail = Row & {
  description: string; signature: string; call: string; example: string; attribution: string
  field_guide: string | null; generated_from: string | null; auth_scope: string | null; auth_secret: string | null
  params: Param[]; columns: Column[]
}

const STATUS_URL = 'https://raw.githubusercontent.com/am2222/duckdb-opendata/live-status/status.json'

const query = ref('')
const picked = ref<string[]>([])
const selected = ref<string>('')
const detail = ref<Detail | null>(null)
const loadError = ref('')
const columnFilter = ref('')
const status = ref<Record<string, Status>>({})
const statusLoaded = ref(false)
const copied = ref('')
const listEl = ref<HTMLElement | null>(null)
const detailEl = ref<HTMLElement | null>(null)
const cache = new Map<string, Detail>()

const words = computed(() => query.value.toLowerCase().split(/\s+/).filter(Boolean))
const tagCounts = rows.flatMap((r) => r.tags).reduce<Record<string, number>>((m, t) => ((m[t] = (m[t] || 0) + 1), m), {})
const tags = Object.keys(tagCounts).sort((a, b) => tagCounts[b] - tagCounts[a] || a.localeCompare(b))
const allTags = ref(false)
const TOP_TAGS = 8
// the most common tags, plus any picked one so it can be unpicked
const shownTags = computed(() => (allTags.value ? tags : tags.filter((t, i) => i < TOP_TAGS || picked.value.includes(t))))

const shown = computed(() =>
  rows.filter((r) => {
    if (!picked.value.every((t) => r.tags.includes(t))) return false
    const text = [r.function, r.title, r.source, r.license, ...r.tags, ...r.columns].join(' ').toLowerCase()
    return words.value.every((w) => text.includes(w))
  }),
)
const groups = computed(() => {
  const out = new Map<string, Row[]>()
  for (const r of [...shown.value].sort((a, b) => a.category.localeCompare(b.category) || a.function.localeCompare(b.function)))
    out.set(r.category, [...(out.get(r.category) || []), r])
  return [...out.entries()].map(([category, items]) => ({ category, items }))
})
const order = computed(() => groups.value.flatMap((g) => g.items.map((r) => r.function)))
const label = (category: string) => category.replace(/-/g, ' ').replace(/^./, (c) => c.toUpperCase())

// columns that matched the search, so a search for `BEDS` shows which column it found
const matchedColumns = (r: Row) => (words.value.length ? r.columns.filter((c) => words.value.some((w) => c.toLowerCase().includes(w))) : [])

async function open(fn: string, focusDetail = false) {
  selected.value = fn
  view.value = 'function'
  loadError.value = ''
  const row = rows.find((r) => r.function === fn)
  columnFilter.value = row ? matchedColumns(row).join(' ') : ''
  if (cache.has(fn)) detail.value = cache.get(fn)!
  else {
    detail.value = null
    try {
      const res = await fetch(withBase(`/catalog/${fn}.json`))
      if (!res.ok) throw new Error(`HTTP ${res.status}`)
      const d = (await res.json()) as Detail
      cache.set(fn, d)
      if (selected.value === fn) detail.value = d
    } catch (e) {
      loadError.value = `Couldn't load ${fn} (${(e as Error).message}). Reload the page to try again.`
    }
  }
  if (focusDetail) {
    await nextTick()
    detailEl.value?.focus({ preventScroll: true })
    detailEl.value?.scrollIntoView({ block: 'start' })
  }
}

function onListKey(e: KeyboardEvent) {
  if (e.key !== 'ArrowDown' && e.key !== 'ArrowUp') return
  e.preventDefault()
  if ((e.target as HTMLElement).dataset.url) {
    const i = services.value.findIndex((x) => x.url === service.value?.url)
    const s = services.value[Math.max(0, Math.min(services.value.length - 1, i + (e.key === 'ArrowDown' ? 1 : -1)))]
    if (s) {
      openService(s)
      nextTick(() => listEl.value?.querySelector<HTMLElement>(`[data-url="${CSS.escape(s.url)}"]`)?.focus())
    }
    return
  }
  const i = order.value.indexOf(selected.value)
  const next = order.value[Math.max(0, Math.min(order.value.length - 1, i + (e.key === 'ArrowDown' ? 1 : -1)))]
  if (next) {
    open(next)
    nextTick(() => listEl.value?.querySelector<HTMLElement>(`[data-fn="${next}"]`)?.focus())
  }
}

const toggle = (t: string) => {
  picked.value = picked.value.includes(t) ? picked.value.filter((x) => x !== t) : [...picked.value, t]
}

async function copy(text: string, what: string) {
  await navigator.clipboard.writeText(text)
  copied.value = what
  setTimeout(() => (copied.value = ''), 1600)
}

const columns = computed(() => {
  const d = detail.value
  if (!d) return []
  const ws = columnFilter.value.toLowerCase().split(/\s+/).filter(Boolean)
  return ws.length ? d.columns.filter((c) => ws.some((w) => `${c.name} ${c.description}`.toLowerCase().includes(w))) : d.columns
})
const described = computed(() => detail.value?.columns.filter((c) => c.description).length ?? 0)
const typeFamily = (t: string) =>
  t === 'GEOMETRY' ? 'geo' : /INT|DOUBLE|DECIMAL|FLOAT/.test(t) ? 'num' : t === 'BOOLEAN' ? 'bool' : t === 'JSON' ? 'json' : /DATE|TIME/.test(t) ? 'time' : 'text'

const ago = (iso: string | null | undefined) => {
  if (!iso) return 'never'
  const days = Math.floor((Date.now() - new Date(iso).getTime()) / 86_400_000)
  return days <= 0 ? 'today' : days === 1 ? 'yesterday' : `${days} days ago`
}
const statusOf = (fn: string) => status.value[fn]
const statusText = (fn: string) => {
  const s = statusOf(fn)
  if (!s) return statusLoaded.value ? 'Not checked yet' : 'Checking…'
  if (s.status === 'live') return `Live: passed its test ${ago(s.checked)}`
  if (s.status === 'dead') return `Failing: last passed ${ago(s.last_passed)}`
  return 'Not tested: the nightly run has no key for it'
}

// ---------------------------------------------------------------- the ArcGIS services and GeoParquet collections
// Every search with words or an area searches them too, in one ranking. The first one starts DuckDB-WASM and
// downloads the catalog.
type Kind = 'all' | 'function' | 'service' | 'collection'
const KIND_PARAM: Record<Kind, string> = { all: '', function: 'recipes', service: 'services', collection: 'collections' }
const KIND_NAME: Record<ServiceKind, string> = { arcgis: 'ArcGIS service', portolan: 'Portolan' }
const kind = ref<Kind>('all')
const view = ref<'function' | 'service'>('function')
const abox = ref<number[] | null>(null)
const services = shallowRef<Service[]>([])
const astate = ref<'idle' | 'running' | 'done' | 'error'>('idle')
const astep = ref('')
const aerror = ref('')
const service = ref<Service | null>(null)
let searchTimer: ReturnType<typeof setTimeout> | undefined
let searchId = 0

// with an area and no words, the services there: the functions would be the whole list
const showFunctions = computed(() => (kind.value === 'all' || kind.value === 'function') && !(abox.value && !words.value.length))
const hasCollections = !!(summary as { collections?: number }).collections
const showServices = computed(() => !!summary.services && kind.value !== 'function')
const serviceKinds = computed<ServiceKind[]>(() =>
  kind.value === 'service' ? ['arcgis'] : kind.value === 'collection' ? ['portolan'] : hasCollections ? ['arcgis', 'portolan'] : ['arcgis'])
const servicesTitle = computed(() =>
  serviceKinds.value.length > 1 ? 'ArcGIS services and Portolan collections' : serviceKinds.value[0] === 'portolan' ? 'Portolan collections' : 'ArcGIS services')
const searching = computed(() => words.value.length > 0)

async function runSearch() {
  const q = query.value.trim()
  if (!showServices.value || (!q && !abox.value)) {
    astate.value = 'idle'
    services.value = []
    return
  }
  const id = ++searchId
  astate.value = 'running'
  aerror.value = ''
  try {
    const found = await searchServices(q, abox.value, serviceKinds.value, (s) => (astep.value = s))
    if (id !== searchId) return // a newer search started meanwhile
    services.value = found
    astate.value = 'done'
    const kept = service.value && found.some((x) => x.url === service.value!.url)
    if (!kept) service.value = found[0] ?? null
    // no function to show (an area alone, or words no function matches): the first service instead
    if ((!showFunctions.value || !order.value.length) && service.value) view.value = 'service'
    if (view.value === 'service' && !service.value) view.value = 'function'
  } catch (e) {
    if (id !== searchId) return
    aerror.value = (e as Error).message
    astate.value = 'error'
  }
}

// the search and the area in the address, so a search can be shared; the open function in the hash
function syncAddress() {
  if (typeof history === 'undefined') return
  const params = new URLSearchParams()
  if (query.value.trim()) params.set('q', query.value.trim())
  if (abox.value) params.set('bbox', abox.value.join(','))
  if (KIND_PARAM[kind.value]) params.set('type', KIND_PARAM[kind.value])
  const search = params.toString()
  const hash = view.value === 'function' && selected.value ? `#${selected.value}` : ''
  history.replaceState(null, '', location.pathname + (search ? `?${search}` : '') + hash)
}

watch([query, abox, kind], () => {
  clearTimeout(searchTimer)
  searchTimer = setTimeout(runSearch, 350)
  syncAddress()
})
watch([view, selected], syncAddress)

// one kind only: open the first of it
watch(kind, (k) => {
  if ((k === 'service' || k === 'collection') && services.value.length && view.value !== 'service') openService(services.value[0])
  if (k === 'function' && view.value === 'service' && order.value.length) open(order.value[0])
})

// the open service's layers, asked of the service itself: one with several needs one of them in its URL
const layers = ref<Layer[] | null>(null) // null until the service answers, or when it can't be asked
const layer = ref('')
const layerCache = new Map<string, Layer[]>()
watch(service, async (s) => {
  layers.value = null
  layer.value = ''
  if (!s || s.kind !== 'arcgis') return
  let found = layerCache.get(s.url)
  if (!found) {
    try {
      found = await layersOf(s.url)
      layerCache.set(s.url, found)
    } catch {
      return // the service doesn't answer the browser: the call stays the service's own
    }
  }
  if (service.value?.url !== s.url) return
  layers.value = found
  layer.value = found.length > 1 ? found[0].id : ''
})
const serviceCall = computed(() => (service.value ? callOf(service.value, layer.value) : ''))

function openService(s: Service, focusDetail = false) {
  service.value = s
  view.value = 'service'
  if (focusDetail) nextTick(() => {
    detailEl.value?.focus({ preventScroll: true })
    detailEl.value?.scrollIntoView({ block: 'start' })
  })
}

const servicesCount = computed(() => {
  if (astate.value === 'running') return `${astep.value}…`
  if (astate.value !== 'done') return ''
  const n = services.value.length
  if (n < RESULTS) return String(n)
  return query.value.trim() ? `the best ${RESULTS}` : `the ${RESULTS} most local`
})
const n = (v: number) => v.toLocaleString('en-US')
const serviceArea = (s: Service) => (s.bbox && s.bbox.every((v) => v !== null) ? bboxText(s.bbox as number[]) : '')

// a link to another function on this page (or back/forward) changes only the hash
function onHash() {
  const fn = decodeURIComponent(location.hash.slice(1))
  if (fn !== selected.value && rows.some((r) => r.function === fn)) open(fn, true)
}
onBeforeUnmount(() => window.removeEventListener('hashchange', onHash))

onMounted(async () => {
  window.addEventListener('hashchange', onHash)
  const params = new URLSearchParams(location.search)
  query.value = params.get('q') ?? ''
  if (summary.services) abox.value = bboxFrom(params.get('bbox'))
  const k = (Object.keys(KIND_PARAM) as Kind[]).find((x) => KIND_PARAM[x] && KIND_PARAM[x] === params.get('type'))
  if (k) kind.value = k
  const fromHash = decodeURIComponent(location.hash.slice(1))
  // words no function matches leave nothing to open: the services' search opens one
  const first = rows.some((r) => r.function === fromHash) ? fromHash : order.value[0]
  if (first) await open(first)
  // scroll only the list, not the page, to the open function
  const item = listEl.value?.querySelector<HTMLElement>(`[data-fn="${selected.value}"]`)
  if (item && listEl.value) listEl.value.scrollTop = item.offsetTop - listEl.value.clientHeight / 2
  try {
    const res = await fetch(STATUS_URL, { cache: 'no-cache' })
    if (res.ok) status.value = (await res.json()).functions || {}
  } catch {
    // offline or not published yet: each function says "Not checked yet"
  }
  statusLoaded.value = true
})

// keep the open function in the list when a search leaves it out: open the first match instead
watch(order, (fns) => {
  if (view.value === 'function' && fns.length && !fns.includes(selected.value)) open(fns[0])
})
</script>

<template>
  <div class="catalog">
    <header class="top">
      <h1>Catalog</h1>
      <p class="lede">
        <template v-if="summary.services">
          {{ rows.length }} functions written as recipes, each tested every night, {{ n(summary.services) }} open data
          ArcGIS services from {{ n(summary.publishers) }} cities, counties, states and agencies<template v-if="hasCollections">,
          and {{ n(summary.collections) }} collections from {{ n(summary.collection_publishers) }} publishers
          in <a href="https://portolan-sdi.org/" target="_blank" rel="noopener">Portolan</a> catalogs</template>. All of them run in DuckDB.
        </template>
        <template v-else>{{ rows.length }} functions written as recipes, each tested every night.</template>
      </p>
      <div class="searchbar">
        <input
          v-model="query"
          type="search"
          :placeholder="summary.services ? `Search functions, ArcGIS services${hasCollections ? ' and Portolan collections' : ''}, e.g. parcels, bridges, flood zones` : 'Search names, sources, columns…'"
          aria-label="Search the catalog"
        />
        <div v-if="summary.services" class="kinds" role="group" aria-label="Show">
          <button type="button" :aria-pressed="kind === 'all'" @click="kind = 'all'">All</button>
          <button type="button" :aria-pressed="kind === 'function'" @click="kind = 'function'">
            <span class="swatch recipe" />Recipes <span class="n">{{ rows.length }}</span>
          </button>
          <button type="button" :aria-pressed="kind === 'service'" @click="kind = 'service'">
            <span class="swatch arcgis" />ArcGIS services <span class="n">{{ n(summary.services) }}</span>
          </button>
          <button v-if="hasCollections" type="button" :aria-pressed="kind === 'collection'" @click="kind = 'collection'">
            <span class="swatch portolan" />Portolan <span class="n">{{ n(summary.collections) }}</span>
          </button>
        </div>
      </div>
      <p v-if="abox" class="area">
        In the area {{ bboxText(abox) }}
        <button type="button" class="clear" @click="abox = null">Search everywhere</button>
      </p>
    </header>

    <aside class="list" aria-label="Search results">
      <div v-if="showFunctions" class="tags" aria-label="Filter recipes by tag">
        <button v-for="t in shownTags" :key="t" type="button" :class="['tag', { on: picked.includes(t) }]" :aria-pressed="picked.includes(t)" @click="toggle(t)">
          {{ t }}<span class="n">{{ tagCounts[t] }}</span>
        </button>
        <button v-if="tags.length > TOP_TAGS" type="button" class="clear" @click="allTags = !allTags">{{ allTags ? 'Fewer tags' : `All ${tags.length} tags` }}</button>
        <button v-if="picked.length" type="button" class="clear" @click="picked = []">Clear tags</button>
      </div>
      <nav ref="listEl" class="groups" @keydown="onListKey">
        <template v-if="showFunctions">
          <h2 v-if="searching || picked.length" class="kind-head">Recipes <span>{{ shown.length }} of {{ rows.length }}</span></h2>
          <p v-if="!shown.length" class="empty">No recipe matches. Try fewer words or clear the tags.</p>
          <section v-for="g in groups" :key="g.category" class="group">
            <h2 v-if="!searching && !picked.length">{{ label(g.category) }} <span>{{ g.items.length }}</span></h2>
            <button
              v-for="r in g.items"
              :key="r.function"
              type="button"
              :data-fn="r.function"
              :class="['item', { active: view === 'function' && r.function === selected }]"
              :aria-current="view === 'function' && r.function === selected ? 'true' : undefined"
              @click="open(r.function, true)"
            >
              <span class="name">{{ r.title }}</span>
              <span class="badges">
                <span class="badge recipe">Recipe</span>
                <span class="fn">{{ r.function }}</span>
                <span :class="['dot', statusOf(r.function)?.status || 'unknown']" :title="statusText(r.function)" />
              </span>
              <span v-if="matchedColumns(r).length" class="hit">column {{ matchedColumns(r).slice(0, 3).join(', ') }}</span>
            </button>
          </section>
        </template>

        <section v-if="showServices" class="group services" :aria-label="servicesTitle">
          <h2 class="kind-head">{{ servicesTitle }} <span>{{ servicesCount }}</span></h2>
          <p v-if="astate === 'idle'" class="empty">
            Type what you need to search the open data services<template v-if="hasCollections"> and collections</template>,
            or open an area from the <a :href="withBase('/')">globe</a>.
          </p>
          <p v-else-if="astate === 'running' && !services.length" class="empty">
            The first search starts DuckDB in your browser and downloads the catalog, about 20 MB, once.
          </p>
          <p v-else-if="astate === 'error'" class="error" role="alert">The search failed: {{ aerror }}</p>
          <p v-else-if="astate === 'done' && !services.length" class="empty">Nothing matches{{ abox ? ' in this area' : '' }}.</p>
          <button
            v-for="s in services"
            :key="s.url"
            type="button"
            :data-url="s.url"
            :class="['item', 'svc', s.kind, { active: view === 'service' && s.url === service?.url }]"
            :aria-current="view === 'service' && s.url === service?.url ? 'true' : undefined"
            @click="openService(s, true)"
          >
            <span class="name">{{ s.title }}</span>
            <span class="badges"><span :class="['badge', s.kind]">{{ KIND_NAME[s.kind] }}</span><span v-if="s.service_type === 'Table'" class="badge table">Table</span><span class="pub">{{ s.publisher }}</span></span>
          </button>
        </section>
      </nav>
    </aside>

    <main ref="detailEl" class="detail" tabindex="-1" aria-live="polite">
      <template v-if="view === 'service' && service">
        <article>
          <header>
            <p class="badges"><span :class="['badge', service.kind]">{{ KIND_NAME[service.kind] }}</span><span v-if="service.service_type === 'Table'" class="badge table" title="A table without geometry: no map, and a bbox can't select its rows">Table</span></p>
            <h1>{{ service.title }}</h1>
            <p class="source">{{ service.publisher }}</p>
          </header>

          <div v-if="layers && layers.length > 1" class="layer">
            <label for="service-layer">Layer <span class="count">({{ layers.length }})</span></label>
            <select id="service-layer" v-model="layer">
              <option v-for="l in layers" :key="l.id" :value="l.id">{{ l.id }}: {{ l.name }}</option>
            </select>
          </div>
          <div class="call">
            <code>{{ serviceCall }}</code>
            <button type="button" @click="copy(serviceCall + ';', 'call')">{{ copied === 'call' ? 'Copied' : 'Copy' }}</button>
          </div>
          <p v-if="service.kind === 'portolan'" class="call-note">
            Reads its first 100 rows; without <code>max_features</code> it reads them all. With a <code>bbox</code>, it
            reads only the parts of the file that hold it.
          </p>
          <p v-else class="call-note">
            Reads its first 100 features; without <code>max_features</code> it reads them all.
            <template v-if="layers && layers.length > 1">The service has {{ layers.length }} layers: the call reads the one chosen above.</template>
            <template v-else-if="!layers">A service with several layers needs one at the end of the URL (<code>/0</code>, <code>/1</code>…): the error lists them.</template>
          </p>

          <p v-if="service.description && service.description !== service.title" class="description">{{ service.description }}</p>

          <dl class="facts">
            <div><dt>License</dt><dd>
              <a v-if="service.license && /^https?:\/\//.test(service.license)" :href="service.license" target="_blank" rel="noopener">The publisher's terms</a>
              <template v-else>{{ service.license || 'Not stated: check with the publisher' }}</template>
            </dd></div>
            <div v-if="service.attribution"><dt>{{ service.kind === 'portolan' ? 'Producer' : 'Credit' }}</dt><dd>{{ service.attribution }}</dd></div>
            <div v-if="serviceArea(service)"><dt>Area</dt><dd>{{ serviceArea(service) }}</dd></div>
            <div v-if="service.kind === 'portolan'"><dt>Links</dt><dd class="links">
              <a v-if="service.docs" :href="service.docs" target="_blank" rel="noopener">Portolan browser</a>
              <a :href="service.url" target="_blank" rel="noopener">Collection (STAC)</a>
            </dd></div>
            <div v-else><dt>Links</dt><dd class="links">
              <a v-if="service.docs" :href="service.docs" target="_blank" rel="noopener">ArcGIS Online page</a>
              <a :href="service.url" target="_blank" rel="noopener">Service</a>
            </dd></div>
          </dl>

          <Sample :key="serviceCall" :fn="service.title" :source="service.kind === 'portolan' ? 'the collection' : layer ? 'the layer' : 'the service'" :call="serviceCall" :needs-key="false" :columns="[]" :params="[]" />

          <aside v-if="service.kind === 'portolan'" class="aside-note portolan">
            <p>
              From a <a href="https://portolan-sdi.org/" target="_blank" rel="noopener">Portolan</a> catalog:
              <code>opendata_portolan</code> reads its GeoParquet where the publisher keeps it, and gives the geometry in
              longitude and latitude. <a :href="withBase('/guide/portolan')">Portolan catalogs</a>
            </p>
          </aside>
          <aside v-else class="aside-note">
            <p>
              No recipe for it yet: <code>opendata_arcgis</code> reads it as it is. A recipe would give it a function
              name, described columns and a nightly test.
              <a :href="withBase('/guide/writing-recipes#recipe-or-not')">When to write one</a>
            </p>
          </aside>
        </article>
      </template>
      <template v-else>
      <p v-if="loadError" class="error">{{ loadError }}</p>
      <p v-else-if="!selected" class="empty">{{ astate === 'running' ? 'Searching…' : 'Nothing matches your search.' }}</p>
      <p v-else-if="!detail" class="loading">Loading {{ selected }}…</p>
      <article v-else>
        <header>
          <p class="badges"><span class="badge recipe">Recipe</span><code class="fn-name">{{ detail.function }}</code></p>
          <h1>{{ detail.title }}</h1>
          <p class="source">{{ detail.source }}</p>
          <p class="status"><span :class="['dot', statusOf(detail.function)?.status || 'unknown']" />{{ statusText(detail.function) }}</p>
        </header>

        <div class="call">
          <code>{{ detail.call }}</code>
          <button type="button" @click="copy(detail.call + ';', 'call')">{{ copied === 'call' ? 'Copied' : 'Copy' }}</button>
        </div>
        <p class="call-note">A query that runs: its arguments are the ones the nightly test uses. <code>LOAD opendata;</code> first.</p>

        <p v-if="detail.description" class="description">{{ detail.description }}</p>

        <dl class="facts">
          <div><dt>License</dt><dd>{{ detail.license }}</dd></div>
          <div v-if="detail.field_guide"><dt>Field definitions</dt><dd><a :href="detail.field_guide" target="_blank" rel="noopener">Official data dictionary</a></dd></div>
          <div><dt>Links</dt><dd class="links">
            <a v-if="detail.homepage" :href="detail.homepage" target="_blank" rel="noopener">Website</a>
            <a :href="detail.recipe" target="_blank" rel="noopener">Recipe</a>
            <a :href="withBase(detail.link)">Reference page</a>
          </dd></div>
          <div v-if="detail.generated_from"><dt>Updates</dt><dd>Regenerated weekly from its ArcGIS service</dd></div>
        </dl>

        <section v-if="detail.auth" class="key">
          <h2>Needs a key</h2>
          <p>Sent as {{ detail.auth }}. Store it once for the session, then call the function without it:</p>
          <div v-if="detail.auth_secret" class="call small">
            <code>LOAD httpfs; {{ detail.auth_secret }};</code>
            <button type="button" @click="copy(`LOAD httpfs;\n${detail.auth_secret};`, 'secret')">{{ copied === 'secret' ? 'Copied' : 'Copy' }}</button>
          </div>
          <p><a :href="withBase('/guide/api-keys')">More ways to pass a key</a></p>
        </section>

        <Sample
          :key="detail.function"
          :fn="detail.function"
          :call="detail.call"
          :needs-key="!!detail.auth"
          :columns="detail.columns"
          :params="detail.params"
        />

        <section v-if="detail.params.length">
          <h2>Arguments</h2>
          <table class="params">
            <thead><tr><th>Name</th><th>Type</th><th>Default</th><th>Description</th></tr></thead>
            <tbody>
              <tr v-for="p in detail.params" :key="p.name">
                <td><code>{{ p.name }}</code><span v-if="p.required" class="req">required</span></td>
                <td :class="['type', typeFamily(p.type)]">{{ p.type }}</td>
                <td><code v-if="p.default !== null">{{ p.default }}</code></td>
                <td>
                  <span v-if="p.secret" class="secret">Secret. </span>{{ p.description }}
                  <span v-if="p.limits" class="limits">{{ p.limits }}</span>
                </td>
              </tr>
            </tbody>
          </table>
        </section>

        <section>
          <div class="columns-head">
            <h2>Columns <span>{{ detail.columns.length }}, {{ described }} described</span></h2>
            <input v-model="columnFilter" type="search" placeholder="Filter columns" aria-label="Filter columns" />
          </div>
          <table class="columns">
            <thead><tr><th>Name</th><th>Type</th><th>Description</th></tr></thead>
            <tbody>
              <tr v-for="c in columns" :key="c.name">
                <td><code>{{ c.name }}</code></td>
                <td :class="['type', typeFamily(c.type)]">{{ c.type }}</td>
                <td :class="{ none: !c.description }">{{ c.description || 'No description yet' }}</td>
              </tr>
            </tbody>
          </table>
          <p v-if="!columns.length" class="empty">No column matches “{{ columnFilter }}”.</p>
        </section>

        <section>
          <h2>Example</h2>
          <div class="call small">
            <pre><code>{{ detail.example }}</code></pre>
            <button type="button" @click="copy(detail.example, 'example')">{{ copied === 'example' ? 'Copied' : 'Copy' }}</button>
          </div>
        </section>
      </article>
      </template>
    </main>
  </div>
</template>

<style scoped>
.catalog {
  --list-w: 360px;
  --gap: 32px;
  --mono: var(--vp-font-family-mono);
  --num: #2f6fb3;
  --text: #8a5a14;
  --geo: #2c8a5a;
  --other: #7a4fb0;
  display: grid;
  grid-template-columns: var(--list-w) minmax(0, 1fr);
  gap: 20px var(--gap);
  max-width: 1440px;
  margin: 0 auto;
  padding: 24px 24px 64px;
  color: var(--vp-c-text-1);
}
:root.dark .catalog { --num: #7fb2ec; --text: #e3b062; --geo: #6fcf9b; --other: #b89be3; }

/* what a result is: a recipe's function (the site's colour) or an ArcGIS service (the map's green) */
.catalog { --recipe: var(--vp-c-brand-1); --recipe-soft: var(--vp-c-brand-soft); --arcgis: #1f7a4d; --arcgis-soft: rgba(44, 138, 90, 0.12); --portolan: #9a5b0f; --portolan-soft: rgba(196, 122, 30, 0.13); }
:root.dark .catalog { --arcgis: #6fcf9b; --arcgis-soft: rgba(111, 207, 155, 0.14); --portolan: #f0b764; --portolan-soft: rgba(240, 183, 100, 0.14); }
.badges { display: flex; align-items: center; gap: 8px; margin: 0; }
.badge {
  display: inline-block;
  font-size: 11.5px;
  font-weight: 600;
  line-height: 1;
  padding: 4px 7px;
  border-radius: 4px;
  white-space: nowrap;
}
.badge.recipe { color: var(--recipe); background: var(--recipe-soft); }
.badge.arcgis { color: var(--arcgis); background: var(--arcgis-soft); }
.badge.portolan { color: var(--portolan); background: var(--portolan-soft); }
.badge.table { color: var(--vp-c-text-2); background: var(--vp-c-default-soft); margin-left: 4px; }
.swatch { display: inline-block; width: 9px; height: 9px; border-radius: 2px; margin-right: 7px; vertical-align: 0; }
.swatch.recipe { background: var(--recipe); }
.swatch.arcgis { background: var(--arcgis); }
.swatch.portolan { background: var(--portolan); }

/* the header: what the catalog holds, and the one search box */
.top { grid-column: 1 / -1; padding: 8px 0 4px; border-bottom: 1px solid var(--vp-c-divider); }
.top h1 { font-size: 34px; line-height: 1.1; font-weight: 700; letter-spacing: -0.02em; margin: 8px 0 8px; }
.lede { margin: 0 0 20px; max-width: 70ch; font-size: 16px; line-height: 1.55; color: var(--vp-c-text-2); }
.searchbar { display: flex; flex-wrap: wrap; align-items: center; gap: 12px 16px; margin-bottom: 18px; }
.searchbar input {
  flex: 1 1 420px;
  min-width: 0;
  padding: 12px 16px;
  font-size: 17px;
  border: 1px solid var(--vp-c-divider);
  border-radius: 10px;
  background: var(--vp-c-bg);
}
.searchbar input:focus { outline: 2px solid var(--vp-c-brand-1); outline-offset: 1px; border-color: transparent; }
.kinds { display: inline-flex; padding: 3px; gap: 2px; border-radius: 9px; background: var(--vp-c-bg-soft); border: 1px solid var(--vp-c-divider); }
.kinds button { padding: 6px 12px; font-size: 13.5px; border-radius: 6px; color: var(--vp-c-text-2); white-space: nowrap; }
.kinds button:hover { color: var(--vp-c-text-1); }
.kinds button[aria-pressed='true'] { background: var(--vp-c-bg); color: var(--vp-c-text-1); font-weight: 600; box-shadow: 0 0 0 1px var(--vp-c-divider); }
.kinds .n { font-weight: 400; color: var(--vp-c-text-3); margin-left: 3px; }
.top .area { margin: -6px 0 14px; }

/* the list: its own scroll, beside the page */
.list {
  position: sticky;
  top: calc(var(--vp-nav-height) + 16px);
  align-self: start;
  max-height: calc(100vh - var(--vp-nav-height) - 32px);
  display: flex;
  flex-direction: column;
  border-right: 1px solid var(--vp-c-divider);
  padding-right: 20px;
}
.tags { display: flex; flex-wrap: wrap; gap: 4px; margin-bottom: 8px; }
.tag {
  font-size: 12px;
  padding: 1px 9px;
  border-radius: 999px;
  border: 1px solid var(--vp-c-divider);
  color: var(--vp-c-text-2);
}
.tag:hover { color: var(--vp-c-text-1); border-color: var(--vp-c-text-3); }
.tag.on { color: var(--vp-c-brand-1); border-color: var(--vp-c-brand-1); background: var(--vp-c-brand-soft); }
.tag .n { margin-left: 4px; color: var(--vp-c-text-3); }
.clear { font-size: 12px; color: var(--vp-c-brand-1); text-decoration: underline; }
.groups { position: relative; overflow-y: auto; margin-right: -8px; padding-right: 8px; }
.group h2 {
  position: sticky;
  top: 0;
  background: var(--vp-c-bg);
  z-index: 1;
  margin: 0;
  padding: 14px 0 6px;
  font-size: 13px;
  font-weight: 600;
  color: var(--vp-c-text-2);
}
.group h2 span, .kind-head span { font-weight: 400; color: var(--vp-c-text-3); }
.groups .kind-head {
  position: sticky;
  top: 0;
  z-index: 2;
  background: var(--vp-c-bg);
  margin: 0;
  padding: 14px 0 6px;
  font-size: 15px;
  font-weight: 650;
  color: var(--vp-c-text-1);
}
.item {
  display: grid;
  row-gap: 3px;
  width: 100%;
  text-align: left;
  padding: 10px 10px 10px 12px;
  border-left: 3px solid transparent;
  border-radius: 0 8px 8px 0;
  border-bottom: 1px solid var(--vp-c-divider);
}
.item:hover { background: var(--vp-c-bg-soft); }
.item:focus-visible { outline: 2px solid var(--vp-c-brand-1); outline-offset: -2px; }
.item.active { background: var(--recipe-soft); border-left-color: var(--recipe); }
.item.svc.active { background: var(--arcgis-soft); border-left-color: var(--arcgis); }
.item.svc.portolan.active { background: var(--portolan-soft); border-left-color: var(--portolan); }
.item .badges { align-items: baseline; min-width: 0; }
.item .badges .dot { flex: none; margin-left: auto; align-self: center; }
.item .fn, .item .pub { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.name { font-size: 14.5px; font-weight: 550; line-height: 1.35; color: var(--vp-c-text-1); overflow-wrap: anywhere; }
.fn { font-family: var(--mono); font-size: 12.5px; color: var(--vp-c-text-2); overflow-wrap: anywhere; }
.pub, .hit { font-size: 12.5px; color: var(--vp-c-text-2); line-height: 1.35; }
.hit { color: var(--geo); font-family: var(--mono); font-size: 11.5px; }

/* the ArcGIS services, under the functions */
.groups .group { margin-top: 0; }
.groups .services { margin-top: 8px; border-top: 1px solid var(--vp-c-divider); }
.area { display: flex; flex-wrap: wrap; gap: 4px 10px; margin: 0 2px 10px; font-size: 13px; color: var(--vp-c-text-2); }

.dot { display: inline-block; width: 8px; height: 8px; border-radius: 50%; background: var(--vp-c-text-3); opacity: 0.5; }
.dot.live { background: #22a559; opacity: 1; }
.dot.dead { background: #d4373c; opacity: 1; }
.dot.untested { background: transparent; border: 1.5px solid var(--vp-c-text-3); opacity: 1; }

/* the open function */
.detail { min-width: 0; outline: none; scroll-margin-top: calc(var(--vp-nav-height) + 56px); }
.detail article { max-width: 920px; }
.detail header .badges { margin-bottom: 10px; }
.fn-name { font-family: var(--mono); font-size: 13px; color: var(--vp-c-text-2); background: none; padding: 0; }
.aside-note { margin-top: 32px; padding: 14px 18px; border-left: 3px solid var(--arcgis); background: var(--arcgis-soft); border-radius: 0 8px 8px 0; font-size: 14px; line-height: 1.6; }
.aside-note.portolan { border-left-color: var(--portolan); background: var(--portolan-soft); }
.aside-note p { margin: 0; }
.aside-note a { margin-left: 4px; }
.detail header h1 { font-size: 30px; line-height: 1.2; font-weight: 650; letter-spacing: -0.01em; margin: 4px 0 6px; }
.source { margin: 0; color: var(--vp-c-text-2); font-size: 15px; max-width: 75ch; }
.status { display: flex; align-items: center; gap: 8px; margin: 10px 0 0; font-size: 13px; color: var(--vp-c-text-2); }

/* the call is the point of the page: big, copyable */
.call {
  display: flex;
  align-items: flex-start;
  gap: 12px;
  margin: 22px 0 6px;
  padding: 16px 18px;
  border-radius: 10px;
  background: var(--vp-c-bg-alt);
  border: 1px solid var(--vp-c-divider);
}
.call code, .call pre {
  flex: 1;
  min-width: 0;
  margin: 0;
  font-family: var(--mono);
  font-size: 19px;
  line-height: 1.45;
  color: var(--vp-c-text-1);
  overflow-wrap: anywhere;
  white-space: pre-wrap;
  background: none;
}
.call.small code, .call.small pre { font-size: 14px; }
.call button {
  flex: none;
  font-size: 13px;
  padding: 4px 12px;
  border-radius: 6px;
  border: 1px solid var(--vp-c-divider);
  background: var(--vp-c-bg);
  color: var(--vp-c-text-1);
}
.call button:hover { border-color: var(--vp-c-brand-1); color: var(--vp-c-brand-1); }
.call-note { margin: 0; font-size: 13px; color: var(--vp-c-text-3); }
.layer { display: flex; align-items: center; gap: 10px; margin-bottom: 10px; }
.layer label { flex: none; font-size: 14px; font-weight: 550; color: var(--vp-c-text-2); }
.layer .count { font-weight: 400; color: var(--vp-c-text-3); }
.layer select {
  flex: 1;
  min-width: 0;
  padding: 7px 10px;
  font-size: 14px;
  border: 1px solid var(--vp-c-divider);
  border-radius: 8px;
  background: var(--vp-c-bg);
  color: var(--vp-c-text-1);
  text-overflow: ellipsis;
}
.layer select:focus-visible { outline: 2px solid var(--vp-c-brand-1); outline-offset: 1px; }
.call-note code { font-size: 12px; }

.description { margin: 22px 0 0; max-width: 72ch; line-height: 1.65; color: var(--vp-c-text-1); }

.facts {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(240px, 1fr));
  gap: 14px 28px;
  margin: 24px 0 8px;
  padding: 16px 0;
  border-top: 1px solid var(--vp-c-divider);
  border-bottom: 1px solid var(--vp-c-divider);
}
.facts dt { font-size: 12.5px; color: var(--vp-c-text-3); }
.facts dd { margin: 2px 0 0; font-size: 14px; line-height: 1.45; }
.links { display: flex; flex-wrap: wrap; gap: 4px 14px; }
a { color: var(--vp-c-brand-1); text-decoration: underline; text-underline-offset: 2px; }

section { margin-top: 32px; }
section h2 { font-size: 19px; font-weight: 600; margin: 0 0 10px; }
section h2 span { font-size: 14px; font-weight: 400; color: var(--vp-c-text-2); margin-left: 6px; }
.key { padding: 16px 18px; border-radius: 10px; background: var(--vp-c-warning-soft); }
.key p { margin: 6px 0; font-size: 14px; }

table { display: table; width: 100%; border-collapse: collapse; font-size: 14px; }
th { text-align: left; font-size: 12.5px; font-weight: 500; color: var(--vp-c-text-3); padding: 6px 10px 6px 0; border-bottom: 1px solid var(--vp-c-divider); }
td { vertical-align: top; padding: 8px 12px 8px 0; border-bottom: 1px solid var(--vp-c-divider); line-height: 1.5; }
td code { font-family: var(--mono); font-size: 13px; overflow-wrap: anywhere; }
.columns td:first-child { width: 30%; }
.columns td:nth-child(2) { width: 90px; }
td.none { color: var(--vp-c-text-3); font-style: italic; }
.type { font-family: var(--mono); font-size: 12px; white-space: nowrap; }
.type.num { color: var(--num); }
.type.text { color: var(--text); }
.type.geo { color: var(--geo); font-weight: 600; }
.type.bool, .type.json, .type.time { color: var(--other); }
.req { margin-left: 6px; font-size: 11.5px; color: var(--vp-c-brand-1); }
.secret { font-weight: 600; }
.limits { display: block; font-size: 12.5px; color: var(--vp-c-text-2); }
.columns-head { display: flex; align-items: baseline; justify-content: space-between; gap: 12px; flex-wrap: wrap; }
.columns-head input { padding: 5px 10px; font-size: 13px; border: 1px solid var(--vp-c-divider); border-radius: 6px; background: var(--vp-c-bg); }
.columns-head input:focus { outline: 2px solid var(--vp-c-brand-1); outline-offset: 1px; }
.empty, .loading, .error { color: var(--vp-c-text-2); font-size: 14px; }
.error { color: var(--vp-c-danger-1); }

button { cursor: pointer; font: inherit; background: none; border: 0; color: inherit; }
button:focus-visible, a:focus-visible { outline: 2px solid var(--vp-c-brand-1); outline-offset: 2px; }

@media (max-width: 900px) {
  .top h1 { font-size: 28px; }
  .kinds { max-width: 100%; }
  .kinds button { padding: 6px 9px; }
  .kinds .n { display: none; }
  .catalog { grid-template-columns: 1fr; padding: 16px 16px 48px; }
  .list { position: static; max-height: 55vh; border-right: 0; border-bottom: 1px solid var(--vp-c-divider); padding: 0 0 12px; }
  .call code { font-size: 16px; }
  .columns td:first-child { width: auto; }
  table { table-layout: fixed; }
  td, th { overflow-wrap: anywhere; }
  .params th:nth-child(3), .params td:nth-child(3) { display: none; }
  .columns td:nth-child(2), .columns th:nth-child(2) { width: 72px; }
}
@media (prefers-reduced-motion: no-preference) {
  .item, .tag, .call button { transition: background-color 0.12s, color 0.12s, border-color 0.12s; }
}
</style>
