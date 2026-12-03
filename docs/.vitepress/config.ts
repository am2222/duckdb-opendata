import { defineConfig } from 'vitepress'
// one page per recipe, written by `opendata build`
import sources from './sources.json'

export default defineConfig({
  title: 'duckdb-opendata',
  description: 'Public data sources as DuckDB table functions, from tested declarative recipes',
  base: '/duckdb-opendata/',
  // design notes, not site pages
  srcExclude: ['design/**'],
  head: [['link', { rel: 'icon', href: '/duckdb-opendata/favicon.svg' }]],
  themeConfig: {
    logo: '/favicon.svg',
    nav: [
      { text: 'Guide', link: '/guide/getting-started' },
      { text: 'Catalog', link: '/catalog' },
      { text: 'GitHub', link: 'https://github.com/am2222/duckdb-opendata' },
    ],
    sidebar: [
      {
        text: 'Guide',
        items: [
          { text: 'Getting Started', link: '/guide/getting-started' },
          { text: 'Writing Recipes', link: '/guide/writing-recipes' },
          { text: 'ArcGIS Services', link: '/guide/arcgis' },
          { text: 'How It Works', link: '/guide/how-it-works' },
        ],
      },
      { text: 'Functions', items: [{ text: 'Core', link: '/functions/core' }] },
      { text: 'Sources', items: [{ text: 'Catalog', link: '/catalog' }, ...sources] },
    ],
    search: { provider: 'local' },
    outline: [2, 3],
    editLink: { pattern: 'https://github.com/am2222/duckdb-opendata/edit/main/docs/:path' },
  },
})
