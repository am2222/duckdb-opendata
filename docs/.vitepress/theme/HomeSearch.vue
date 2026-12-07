<script setup lang="ts">
// The home page's search. As you type, the recipes' functions that match, from catalog.json (13 KB, fetched when the
// box is first focused); the last option, or Enter, opens the catalog with the words, which searches the ArcGIS
// services too. Those need DuckDB-WASM and the catalog (about 20 MB), so the home page never searches them itself.
import { computed, ref } from 'vue'
import { useRouter, withBase } from 'vitepress'
import summary from '../catalog-arcgis.json'

type Row = { function: string; title: string; source: string; license: string; tags: string[]; columns: string[] }

const EXAMPLES = ['parcels', 'bridges', 'flood zones', 'hospitals']
const collections = (summary as { collections?: number }).collections ?? 0
const SHOWN = 5
const query = ref('')
const rows = ref<Row[] | null>(null)
const open = ref(false)
const active = ref(-1) // the highlighted option; the last one is the catalog
const router = useRouter()

async function load() {
  rows.value ??= ((await import('../catalog.json')).default as Row[])
}

const words = computed(() => query.value.toLowerCase().split(/\s+/).filter(Boolean))
const matches = computed(() => {
  if (!rows.value || !words.value.length) return []
  const ws = words.value
  const hits = rows.value.filter((r) =>
    ws.every((w) => [r.function, r.title, r.source, r.license, ...r.tags, ...r.columns].join(' ').toLowerCase().includes(w)),
  )
  // the words in the name or title first: "bridges" is about bts_bridges, not every table with a BRIDGE column
  const named = (r: Row) => ws.every((w) => `${r.function} ${r.title}`.toLowerCase().includes(w))
  return hits.sort((a, b) => Number(named(b)) - Number(named(a))).slice(0, SHOWN)
})
const optionCount = computed(() => matches.value.length + 1)
const showList = computed(() => open.value && words.value.length > 0 && rows.value !== null)

const catalogHref = (q: string) => withBase(`/catalog${q.trim() ? `?q=${encodeURIComponent(q.trim())}` : ''}`)
const functionHref = (fn: string) => withBase(`/catalog#${fn}`)

function go(href: string) {
  open.value = false
  router.go(href)
}
function submit() {
  const r = matches.value[active.value]
  go(r ? functionHref(r.function) : catalogHref(query.value))
}
function onKey(e: KeyboardEvent) {
  if (e.key === 'Escape') {
    open.value = false
    active.value = -1
    return
  }
  if (e.key !== 'ArrowDown' && e.key !== 'ArrowUp') return
  e.preventDefault()
  open.value = true
  if (!showList.value) return
  const n = optionCount.value
  active.value = e.key === 'ArrowDown' ? (active.value + 1) % n : (active.value - 1 + n) % n
}
function onInput() {
  open.value = true
  active.value = -1
}
</script>

<template>
  <form class="home-search" role="search" @submit.prevent="submit">
    <label for="home-search-input" class="label">
      Search {{ summary.services ? `the functions, the open data ArcGIS services${collections ? ' and Portolan collections' : ''}` : 'the functions' }}
    </label>
    <div class="row">
      <div class="field">
        <input
          id="home-search-input"
          v-model="query"
          type="search"
          placeholder="parcels, bridges, flood zones…"
          autocomplete="off"
          role="combobox"
          aria-autocomplete="list"
          aria-controls="home-search-options"
          :aria-expanded="showList"
          :aria-activedescendant="showList && active >= 0 ? `home-search-option-${active}` : undefined"
          @focus="load(); open = true"
          @blur="open = false"
          @input="onInput"
          @keydown="onKey"
        />
        <ul v-show="showList" id="home-search-options" class="options" role="listbox" aria-label="Matches">
          <li
            v-for="(r, i) in matches"
            :id="`home-search-option-${i}`"
            :key="r.function"
            role="option"
            :aria-selected="i === active"
            :class="['option', { active: i === active }]"
            @mousedown.prevent="go(functionHref(r.function))"
            @mousemove="active = i"
          >
            <span class="name">{{ r.title }}</span>
            <span class="meta"><span class="badge">Recipe</span><code>{{ r.function }}</code></span>
          </li>
          <li v-if="!matches.length" class="none" role="presentation">No function matches.</li>
          <li
            :id="`home-search-option-${matches.length}`"
            role="option"
            :aria-selected="active === matches.length"
            :class="['option', 'all', { active: active === matches.length }]"
            @mousedown.prevent="go(catalogHref(query))"
            @mousemove="active = matches.length"
          >
            <template v-if="summary.services">Search the ArcGIS services{{ collections ? ' and Portolan collections' : '' }} too, in the catalog</template>
            <template v-else>See every match in the catalog</template>
          </li>
        </ul>
      </div>
      <button type="submit">Search</button>
    </div>
    <p class="examples">
      Try
      <template v-for="(q, i) in EXAMPLES" :key="q">
        <a :href="catalogHref(q)">{{ q }}</a><template v-if="i < EXAMPLES.length - 1">, </template>
      </template>
    </p>
  </form>
</template>

<style scoped>
.home-search { margin-top: 28px; max-width: 560px; }
.label { display: block; margin-bottom: 8px; font-size: 14px; font-weight: 500; color: var(--vp-c-text-2); }
.row { display: flex; gap: 8px; }
.field { position: relative; flex: 1; min-width: 0; }
input {
  width: 100%;
  padding: 11px 16px;
  font-size: 16px;
  border: 1px solid var(--vp-c-divider);
  border-radius: 10px;
  background: var(--vp-c-bg);
  color: var(--vp-c-text-1);
}
input:focus { outline: 2px solid var(--vp-c-brand-1); outline-offset: 1px; border-color: transparent; }
button {
  flex: none;
  padding: 0 20px;
  font-size: 15px;
  font-weight: 600;
  border-radius: 10px;
  color: var(--vp-button-brand-text);
  background: var(--vp-button-brand-bg);
  cursor: pointer;
}
button:hover { background: var(--vp-button-brand-hover-bg); }
button:focus-visible { outline: 2px solid var(--vp-c-brand-1); outline-offset: 2px; }

/* the matches, over the page under the box */
.options {
  position: absolute;
  z-index: 20;
  top: calc(100% + 6px);
  left: 0;
  right: 0;
  margin: 0;
  padding: 6px;
  list-style: none;
  border: 1px solid var(--vp-c-divider);
  border-radius: 10px;
  background: var(--vp-c-bg-elv);
  box-shadow: var(--vp-shadow-3);
}
.option { display: grid; gap: 2px; padding: 8px 10px; border-radius: 7px; cursor: pointer; }
.option.active { background: var(--vp-c-default-soft); }
.name { font-size: 14.5px; font-weight: 550; color: var(--vp-c-text-1); }
.meta { display: flex; align-items: baseline; gap: 8px; min-width: 0; }
.meta code { font-size: 12.5px; color: var(--vp-c-text-2); background: none; padding: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.badge { font-size: 11.5px; font-weight: 600; line-height: 1; padding: 4px 7px; border-radius: 4px; color: var(--vp-c-brand-1); background: var(--vp-c-brand-soft); }
.none { padding: 8px 10px; font-size: 14px; color: var(--vp-c-text-2); }
.option.all { margin-top: 4px; border-top: 1px solid var(--vp-c-divider); border-radius: 0 0 7px 7px; font-size: 14px; color: var(--vp-c-brand-1); font-weight: 550; }

.examples { margin: 8px 0 0; font-size: 13.5px; color: var(--vp-c-text-3); }
.examples a { color: var(--vp-c-brand-1); text-decoration: underline; text-underline-offset: 2px; }
</style>
