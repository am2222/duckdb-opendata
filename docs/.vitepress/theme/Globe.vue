<script setup lang="ts">
// The home page globe: every place with a public ArcGIS service (public/globe/services.json, written by
// docs/scripts/globe_points.py from a harvest of ArcGIS Online), one dot per 0.2° cell, larger where there are more.
// It turns slowly until it is touched; with reduced motion it stays still. MapLibre loads only on the home page.
// Clicking a dot opens the catalog's ArcGIS services in that cell. The Portolan collections are a second set of dots
// (public/globe/collections.json, written by `opendata catalog` from the Portolan snapshot), in their own colour.
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useData, withBase } from 'vitepress'

type Points = { cell: number; services: number; harvested: string; points: number[] }
type CollectionPoints = { cell: number; collections: number; points: number[] }

const { isDark } = useData()
const el = ref<HTMLElement | null>(null)
const services = ref(0)
const collections = ref(0)
const failed = ref(false)
const hover = ref<{ x: number; y: number; n: number; what: 'service' | 'collection' } | null>(null)

// the busiest places (3,000 services or more, about 60 cities) in DuckDB yellow
// OpenFreeMap's vector tiles drawn as land, water and borders only: the dots are the subject
const THEME = {
  light: { land: '#f6f7f4', water: '#d5dee6', border: '#b9c2c9', dot: '#1d1d1b', hot: '#fff100', portolan: '#c2410c' },
  dark: { land: '#24272b', water: '#15181b', border: '#3b4046', dot: '#fff100', hot: '#fff100', portolan: '#ff8a3d' },
}

let map: any = null
let data: GeoJSON.FeatureCollection | null = null
let collectionData: GeoJSON.FeatureCollection | null = null
let cell = 0.2
let spin = 0
let spinning = false
let visible = true
let observer: IntersectionObserver | null = null

function style(theme: keyof typeof THEME): any {
  const c = THEME[theme]
  return {
    version: 8,
    projection: { type: 'globe' },
    sources: { omt: { type: 'vector', url: 'https://tiles.openfreemap.org/planet' } },
    // MapLibre's atmosphere is lit from one side (or hazes the whole face): the dark theme's glow is CSS instead
    sky: { 'atmosphere-blend': 0 },
    layers: [
      { id: 'land', type: 'background', paint: { 'background-color': c.land } },
      { id: 'water', type: 'fill', source: 'omt', 'source-layer': 'water', paint: { 'fill-color': c.water } },
      {
        id: 'borders', type: 'line', source: 'omt', 'source-layer': 'boundary',
        filter: ['all', ['<=', ['get', 'admin_level'], 4], ['!=', ['get', 'maritime'], 1]],
        paint: { 'line-color': c.border, 'line-width': ['match', ['get', 'admin_level'], 2, 0.9, 0.5] },
      },
    ],
  }
}

function addDots(theme: keyof typeof THEME) {
  const c = THEME[theme]
  map.addSource('services', { type: 'geojson', data })
  const n = ['get', 'n']
  map.addLayer({
    id: 'services', type: 'circle', source: 'services',
    paint: {
      // area grows with the count; zooming in spreads the cells apart, so the dots grow too
      'circle-radius': ['interpolate', ['linear'], ['zoom'], 1, ['interpolate', ['linear'], ['sqrt', n], 1, 0.7, 30, 2.8, 120, 6],
        5, ['interpolate', ['linear'], ['sqrt', n], 1, 2, 30, 8, 120, 16]],
      'circle-color': ['step', n, c.dot, 3000, c.hot],
      'circle-opacity': ['interpolate', ['linear'], ['sqrt', n], 1, theme === 'dark' ? 0.45 : 0.35, 10, 0.85],
      'circle-stroke-color': c.dot,
      'circle-stroke-width': ['step', n, 0, 3000, 1],
      'circle-pitch-alignment': 'map',
    },
  })
  if (!collectionData) return
  map.addSource('collections', { type: 'geojson', data: collectionData })
  map.addLayer({
    id: 'collections', type: 'circle', source: 'collections',
    paint: {
      'circle-radius': ['interpolate', ['linear'], ['zoom'], 1, ['interpolate', ['linear'], ['sqrt', n], 1, 1.2, 30, 3.5, 120, 6],
        5, ['interpolate', ['linear'], ['sqrt', n], 1, 3, 30, 9, 120, 16]],
      'circle-color': c.portolan,
      'circle-opacity': 0.85,
      'circle-pitch-alignment': 'map',
    },
  })
}

// [x, y, n, x, y, n, ...] in grid cells, as points; the biggest last, so they are drawn on top
function dots(points: number[], size: number): GeoJSON.FeatureCollection {
  const features: GeoJSON.Feature[] = []
  for (let i = 0; i < points.length; i += 3)
    features.push({ type: 'Feature', properties: { n: points[i + 2] }, geometry: { type: 'Point', coordinates: [points[i] * size, points[i + 1] * size] } })
  return { type: 'FeatureCollection', features: features.reverse() }
}

async function draw() {
  const theme = isDark.value ? 'dark' : 'light'
  if (map) {
    map.setStyle(style(theme))
    map.once('style.load', () => addDots(theme))
    return
  }
  const [maplibre, { default: workerUrl }, res, cres] = await Promise.all([
    import('maplibre-gl'),
    import('maplibre-gl/dist/maplibre-gl-worker.mjs?url'),
    fetch(withBase('/globe/services.json')),
    // the collections are a build's: a site without the Portolan snapshot has none
    fetch(withBase('/globe/collections.json')).catch(() => null),
    import('maplibre-gl/dist/maplibre-gl.css'),
  ])
  if (!res.ok) throw new Error(`HTTP ${res.status}`)
  const p = (await res.json()) as Points
  services.value = p.services
  cell = p.cell
  data = dots(p.points, p.cell)
  if (cres?.ok) {
    try {
      const cp = (await cres.json()) as CollectionPoints
      collections.value = cp.collections
      collectionData = dots(cp.points, cp.cell)
    } catch {
      // no collections file: the services alone
    }
  }

  maplibre.setWorkerUrl(workerUrl)
  map = new maplibre.Map({
    container: el.value!,
    style: style(theme),
    center: [-98, 39],
    zoom: fit(),
    minZoom: 1,
    maxZoom: 7,
    // the page scrolls past the globe: a wheel never zooms it
    scrollZoom: false,
    cooperativeGestures: matchMedia('(pointer: coarse)').matches,
    attributionControl: { compact: true, customAttribution: 'Services: ArcGIS Online; collections: Portolan' },
    renderWorldCopies: false,
  })
  // a resized page refits the globe, unless someone has zoomed in on it
  let fitted = fit()
  map.on('resize', () => {
    if (Math.abs(map.getZoom() - fitted) < 0.01) map.setZoom((fitted = fit()))
  })
  // zoomed in, the globe fills its box and the glow would outline a square: it goes out
  map.on('zoom', () => el.value?.classList.toggle('zoomed', map.getZoom() > fitted + 0.5))
  map.on('style.load', () => {
    addDots(theme)
    map.getContainer().querySelector('.maplibregl-ctrl-attrib')?.classList.remove('maplibregl-compact-show')
  })
  // a dot is a cell centred on its point: the catalog lists the open data services, or the collections, there
  for (const [layer, what, type] of [['services', 'service', ''], ['collections', 'collection', '&type=collections']] as const) {
    map.on('mousemove', layer, (e: any) => {
      const f = e.features?.[0]
      if (f) hover.value = { x: e.point.x, y: e.point.y, n: f.properties.n, what }
      map.getCanvas().style.cursor = 'pointer'
    })
    map.on('click', layer, (e: any) => {
      const [x, y] = e.features?.[0]?.geometry?.coordinates ?? []
      if (typeof x !== 'number') return
      const h = cell / 2
      const bbox = [x - h, y - h, x + h, y + h].map((v) => +v.toFixed(4)).join(',')
      location.href = withBase(`/catalog?bbox=${bbox}${type}`)
    })
    map.on('mouseleave', layer, () => {
      hover.value = null
      map.getCanvas().style.cursor = ''
    })
  }
  for (const ev of ['mousedown', 'touchstart', 'dblclick']) map.on(ev, stop)
  if (!matchMedia('(prefers-reduced-motion: reduce)').matches) start()
}

// the whole globe in its box, with room for the dark theme's glow: its diameter doubles with each zoom level, and
// fills 460 px at 1.5
const fit = () => 1.4 + Math.log2((el.value?.clientWidth || 460) / 460)

// a slow turn westward, a degree every half second; it stops for good once someone takes hold of the globe
function start() {
  spinning = true
  let last = performance.now()
  const step = (t: number) => {
    if (!spinning) return
    if (visible && !document.hidden && !map.isMoving()) {
      const c = map.getCenter()
      map.setCenter([c.lng + ((t - last) / 1000) * 2, c.lat])
    }
    last = t
    spin = requestAnimationFrame(step)
  }
  spin = requestAnimationFrame(step)
}
function stop() {
  spinning = false
  cancelAnimationFrame(spin)
}

onMounted(async () => {
  observer = new IntersectionObserver(([e]) => (visible = e.isIntersecting))
  observer.observe(el.value!)
  try {
    await draw()
  } catch {
    failed.value = true
  }
})
watch(isDark, () => map && draw())
onBeforeUnmount(() => {
  stop()
  observer?.disconnect()
  map?.remove()
})
</script>

<template>
  <figure class="globe">
    <div ref="el" class="map" role="img" :aria-label="services ? `A globe of North America dotted with ${services.toLocaleString('en-US')} public ArcGIS services` : 'A globe of public ArcGIS services'">
      <p v-if="hover" class="tip" :style="{ left: `${hover.x}px`, top: `${hover.y}px` }">
        <template v-if="hover.what === 'service'">{{ hover.n.toLocaleString('en-US') }} service{{ hover.n === 1 ? '' : 's' }}. Click to see the open data ones</template>
        <template v-else>{{ hover.n.toLocaleString('en-US') }} Portolan collection{{ hover.n === 1 ? '' : 's' }}. Click to see them</template>
      </p>
    </div>
    <figcaption v-if="services">
      {{ services.toLocaleString('en-US') }} public ArcGIS services, one dot per place<template v-if="collections">,
      and <span class="key portolan" />{{ collections.toLocaleString('en-US') }} <a :href="withBase('/guide/portolan')">Portolan collections</a></template>.
      <a :href="withBase('/guide/arcgis')">Any of them becomes a function</a>.
    </figcaption>
    <figcaption v-else-if="failed">The globe couldn't load its map. The rest of the page works without it.</figcaption>
  </figure>
</template>

<style scoped>
.globe {
  position: relative;
  margin: 0;
  width: 100%;
  display: flex;
  flex-direction: column;
  align-items: center;
}
.map {
  position: relative;
  width: min(100%, 520px);
  max-width: 78vw;
  aspect-ratio: 1;
}
/* the dark theme's atmosphere: a glow that follows the globe's outline (the canvas is transparent around it), at
   any zoom. On the canvas, so the controls don't glow; the map lets it spill out of its box */
.dark .map { overflow: visible; }
.dark .map :deep(.maplibregl-canvas) {
  filter: drop-shadow(0 0 2px rgb(170 205 255 / 0.7)) drop-shadow(0 0 12px rgb(110 160 255 / 0.45))
    drop-shadow(0 0 36px rgb(70 120 255 / 0.3));
  transition: filter 0.3s;
}
.dark .map.zoomed :deep(.maplibregl-canvas) { filter: none; }
.map:focus-visible { outline: 2px solid var(--vp-c-brand-1); outline-offset: 4px; border-radius: 50%; }
figcaption {
  max-width: 34ch;
  font-size: 13px;
  line-height: 1.5;
  text-align: center;
  color: var(--vp-c-text-2);
}
figcaption a { color: var(--vp-c-brand-1); text-decoration: underline; text-underline-offset: 2px; }
.key { display: inline-block; width: 8px; height: 8px; border-radius: 50%; margin-right: 4px; background: #c2410c; vertical-align: 0; }
:root.dark .key { background: #ff8a3d; }
.tip {
  position: absolute;
  z-index: 2;
  margin: 0;
  transform: translate(10px, -130%);
  padding: 2px 8px;
  border-radius: 4px;
  font-size: 12px;
  white-space: nowrap;
  pointer-events: none;
  color: var(--vp-c-bg);
  background: var(--vp-c-text-1);
}
.map :deep(.maplibregl-ctrl-attrib) { font-size: 10px; background: transparent; }
.map :deep(.maplibregl-canvas) { outline: none; }
</style>

<style>
/* the hero's image box is a fixed square for a logo: the globe takes the whole column */
.VPHero .image-container:has(.globe) { width: 100%; height: auto; transform: none; }
.VPHero .image:has(.globe) { margin: 0 0 8px; }
.VPHero .image-bg:has(+ .globe) { display: none; }
</style>
