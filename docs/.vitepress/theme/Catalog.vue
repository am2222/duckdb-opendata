<script setup lang="ts">
// The catalog of every function, from catalog.json (written by `opendata build`).
import { computed, ref } from 'vue'
import { withBase } from 'vitepress'
import rows from '../catalog.json'

const query = ref('')
const kind = ref('')
const kinds = [...new Set(rows.map((r) => r.kind))].sort()

const shown = computed(() => {
  const words = query.value.toLowerCase().split(/\s+/).filter(Boolean)
  return rows.filter((r) => {
    if (kind.value && r.kind !== kind.value) return false
    const text = [r.function, r.title, r.source, r.license, ...r.columns].join(' ').toLowerCase()
    return words.every((w) => text.includes(w))
  })
})
const matchedColumns = (r: (typeof rows)[number]) => {
  const words = query.value.toLowerCase().split(/\s+/).filter(Boolean)
  return words.length ? r.columns.filter((c) => words.some((w) => c.toLowerCase().includes(w))) : []
}
</script>

<template>
  <div class="catalog">
    <div class="filters">
      <input v-model="query" type="search" placeholder="Search functions, sources, licenses, column names…" />
      <select v-model="kind">
        <option value="">All kinds</option>
        <option v-for="k in kinds" :key="k" :value="k">{{ k }}</option>
      </select>
      <span class="count">{{ shown.length }} of {{ rows.length }} functions</span>
    </div>
    <table>
      <thead>
        <tr><th>Function</th><th>Source</th><th>Kind</th><th>License</th></tr>
      </thead>
      <tbody>
        <tr v-for="r in shown" :key="r.function">
          <td>
            <a :href="withBase(r.link)"><code>{{ r.usage }}</code></a>
            <div class="title">{{ r.title }}</div>
            <div v-if="matchedColumns(r).length" class="columns">
              columns: <code v-for="c in matchedColumns(r)" :key="c">{{ c }}</code>
            </div>
          </td>
          <td>{{ r.source }}</td>
          <td><span class="kind">{{ r.kind }}</span></td>
          <td>{{ r.license }}</td>
        </tr>
      </tbody>
    </table>
  </div>
</template>

<style scoped>
.filters { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; margin: 16px 0; }
.filters input { flex: 1 1 280px; padding: 6px 10px; border: 1px solid var(--vp-c-divider); border-radius: 6px; }
.filters select { padding: 6px 8px; border: 1px solid var(--vp-c-divider); border-radius: 6px; }
.count { color: var(--vp-c-text-2); font-size: 13px; }
.title { color: var(--vp-c-text-2); font-size: 13px; margin-top: 2px; }
.columns { font-size: 12px; margin-top: 2px; }
.columns code { margin-right: 4px; }
.kind { white-space: nowrap; font-size: 12px; padding: 2px 8px; border-radius: 10px; background: var(--vp-c-default-soft); }
table { display: table; width: 100%; }
td code { word-break: break-word; }
</style>
