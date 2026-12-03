<script setup lang="ts">
// The catalog of every function, from catalog.json (written by `opendata docs`), with each function's live status
// from the nightly tests (status.json on the live-status branch, fetched in the browser so it is always current).
import { computed, onMounted, ref } from 'vue'
import { withBase } from 'vitepress'
import rows from '../catalog.json'

type Status = { status: 'live' | 'dead' | 'untested'; checked: string; last_passed: string | null; error?: string }
const STATUS_URL = 'https://raw.githubusercontent.com/am2222/duckdb-opendata/live-status/status.json'

const query = ref('')
const kind = ref('')
const selected = ref<string[]>([])
const status = ref<Record<string, Status>>({})
const statusLoaded = ref(false)

const kinds = [...new Set(rows.map((r) => r.kind))].sort()
// tags by how many functions carry them, then by name
const tagCounts = rows.flatMap((r) => r.tags).reduce<Record<string, number>>((m, t) => ((m[t] = (m[t] || 0) + 1), m), {})
const tags = Object.keys(tagCounts).sort((a, b) => tagCounts[b] - tagCounts[a] || a.localeCompare(b))

onMounted(async () => {
  try {
    const res = await fetch(STATUS_URL, { cache: 'no-cache' })
    if (res.ok) status.value = (await res.json()).functions || {}
  } catch {
    // offline or not published yet: the column says "not checked yet"
  }
  statusLoaded.value = true
})

const toggle = (t: string) => {
  selected.value = selected.value.includes(t) ? selected.value.filter((x) => x !== t) : [...selected.value, t]
}

const shown = computed(() => {
  const words = query.value.toLowerCase().split(/\s+/).filter(Boolean)
  return rows.filter((r) => {
    if (kind.value && r.kind !== kind.value) return false
    if (!selected.value.every((t) => r.tags.includes(t))) return false
    const text = [r.function, r.title, r.source, r.license, ...r.tags, ...r.columns].join(' ').toLowerCase()
    return words.every((w) => text.includes(w))
  })
})
const matchedColumns = (r: (typeof rows)[number]) => {
  const words = query.value.toLowerCase().split(/\s+/).filter(Boolean)
  return words.length ? r.columns.filter((c) => words.some((w) => c.toLowerCase().includes(w))) : []
}

const ago = (iso: string | null | undefined) => {
  if (!iso) return 'never'
  const days = Math.floor((Date.now() - new Date(iso).getTime()) / 86_400_000)
  return days <= 0 ? 'today' : days === 1 ? 'yesterday' : `${days} days ago`
}
const day = (iso: string | null | undefined) => (iso ? iso.slice(0, 10) : 'never')
const statusOf = (fn: string) => status.value[fn]
const statusTitle = (s: Status | undefined) => {
  if (!s) return statusLoaded.value ? 'Not in the nightly results yet' : 'Loading…'
  const lines = [`Checked ${day(s.checked)}`, `Last passed ${day(s.last_passed)}`]
  if (s.status === 'untested') lines.push('Skipped: the nightly run has no API key for it')
  if (s.error) lines.push(s.error)
  return lines.join('\n')
}
</script>

<template>
  <div class="catalog">
    <div class="filters">
      <input v-model="query" type="search" placeholder="Search functions, sources, tags, column names…" />
      <select v-model="kind">
        <option value="">All kinds</option>
        <option v-for="k in kinds" :key="k" :value="k">{{ k }}</option>
      </select>
      <span class="count">{{ shown.length }} of {{ rows.length }} functions</span>
    </div>
    <div class="tags">
      <button
        v-for="t in tags"
        :key="t"
        :class="['tag', { on: selected.includes(t) }]"
        @click="toggle(t)"
      >{{ t }} <span class="n">{{ tagCounts[t] }}</span></button>
      <button v-if="selected.length" class="clear" @click="selected = []">clear</button>
    </div>
    <table>
      <thead>
        <tr><th>Status</th><th>Function</th><th>Source</th><th>License</th></tr>
      </thead>
      <tbody>
        <tr v-for="r in shown" :key="r.function">
          <td class="status" :title="statusTitle(statusOf(r.function))">
            <span :class="['dot', statusOf(r.function)?.status || 'unknown']" />
            <span class="label">{{ statusOf(r.function)?.status || (statusLoaded ? 'not checked' : '…') }}</span>
            <div v-if="statusOf(r.function)" class="when">
              {{ statusOf(r.function)!.status === 'dead' ? 'passed ' + ago(statusOf(r.function)!.last_passed)
                 : 'checked ' + ago(statusOf(r.function)!.checked) }}
            </div>
          </td>
          <td>
            <a :href="withBase(r.link)"><code>{{ r.usage }}</code></a>
            <div class="title">
              {{ r.title }}
              <span v-if="r.auth" class="key" :title="'Needs a credential: ' + r.auth">needs key</span>
            </div>
            <div class="row-tags">
              <button v-for="t in r.tags" :key="t" :class="['tag', 'small', { on: selected.includes(t) }]" @click="toggle(t)">{{ t }}</button>
            </div>
            <div v-if="matchedColumns(r).length" class="columns">
              columns: <code v-for="c in matchedColumns(r)" :key="c">{{ c }}</code>
            </div>
          </td>
          <td>
            {{ r.source }}
            <div class="links">
              <a :href="withBase(r.link)">docs</a>
              <a :href="r.recipe" target="_blank" rel="noopener">recipe</a>
              <a v-if="r.homepage" :href="r.homepage" target="_blank" rel="noopener">website</a>
            </div>
            <span class="kind">{{ r.kind }}</span>
          </td>
          <td>{{ r.license }}</td>
        </tr>
      </tbody>
    </table>
    <p class="note">
      Status comes from the nightly live tests of the SQL macros. <b>live</b>: the last run passed; <b>dead</b>: it
      failed (hover for the error); <b>untested</b>: skipped because the run has no API key for the source.
    </p>
  </div>
</template>

<style scoped>
.filters { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; margin: 16px 0 8px; }
.filters input { flex: 1 1 280px; padding: 6px 10px; border: 1px solid var(--vp-c-divider); border-radius: 6px; }
.filters select { padding: 6px 8px; border: 1px solid var(--vp-c-divider); border-radius: 6px; }
.count { color: var(--vp-c-text-2); font-size: 13px; }
.tags { display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 12px; }
.tag { font-size: 12px; padding: 2px 10px; border-radius: 12px; border: 1px solid var(--vp-c-divider); background: var(--vp-c-bg-soft); cursor: pointer; }
.tag:hover { border-color: var(--vp-c-brand-1); }
.tag.on { background: var(--vp-c-brand-soft); border-color: var(--vp-c-brand-1); color: var(--vp-c-brand-1); }
.tag.small { font-size: 11px; padding: 0 8px; }
.tag .n { color: var(--vp-c-text-3); margin-left: 2px; }
.clear { font-size: 12px; color: var(--vp-c-text-2); text-decoration: underline; background: none; border: none; cursor: pointer; }
.row-tags { display: flex; flex-wrap: wrap; gap: 4px; margin-top: 4px; }
.title { color: var(--vp-c-text-2); font-size: 13px; margin-top: 2px; }
.key { font-size: 11px; padding: 0 6px; margin-left: 4px; border-radius: 8px; background: var(--vp-c-warning-soft); color: var(--vp-c-warning-1); white-space: nowrap; }
.columns { font-size: 12px; margin-top: 2px; }
.columns code { margin-right: 4px; }
.links { display: flex; gap: 8px; font-size: 12px; margin: 2px 0 4px; }
.kind { white-space: nowrap; font-size: 11px; padding: 1px 8px; border-radius: 10px; background: var(--vp-c-default-soft); }
.status { white-space: nowrap; font-size: 13px; cursor: help; }
.dot { display: inline-block; width: 9px; height: 9px; border-radius: 50%; margin-right: 6px; background: var(--vp-c-text-3); }
.dot.live { background: #22a559; box-shadow: 0 0 0 3px rgba(34, 165, 89, 0.15); }
.dot.dead { background: #d4373c; box-shadow: 0 0 0 3px rgba(212, 55, 60, 0.15); }
.dot.untested { background: transparent; border: 1.5px solid var(--vp-c-text-3); }
.when { font-size: 11px; color: var(--vp-c-text-3); margin-left: 15px; }
.note { font-size: 12px; color: var(--vp-c-text-2); }
table { display: table; width: 100%; }
td { vertical-align: top; }
td code { word-break: break-word; }
</style>
