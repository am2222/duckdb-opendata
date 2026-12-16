import { defineConfig } from 'vitepress'
// the Recipes menu: categories, then one page per recipe, written by `opendata docs`
import sources from './sources.json'

export default defineConfig({
  title: 'duckdb-opendata',
  description: 'Public data sources as DuckDB table functions, from tested declarative recipes',
  base: '/duckdb-opendata/',
  // design notes, not site pages
  srcExclude: ['design/**'],
  head: [
    ['link', { rel: 'icon', href: '/duckdb-opendata/favicon.svg' }],
    // the card a link to the site shows in chats and social posts (also the repository's social preview)
    ['meta', { property: 'og:image', content: 'https://am2222.github.io/duckdb-opendata/social-preview.png' }],
    ['meta', { property: 'og:image:width', content: '1280' }],
    ['meta', { property: 'og:image:height', content: '640' }],
    ['meta', { name: 'twitter:card', content: 'summary_large_image' }],
  ],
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
          { text: 'API Keys', link: '/guide/api-keys' },
          { text: 'Updating Recipes', link: '/guide/updating-recipes' },
          { text: 'AI Agents', link: '/guide/agents' },
          { text: 'Writing Recipes', link: '/guide/writing-recipes' },
          { text: 'Sources to Add', link: '/guide/sources-to-add' },
          { text: 'ArcGIS Services', link: '/guide/arcgis' },
          { text: 'Portolan Catalogs', link: '/guide/portolan' },
          { text: 'How It Works', link: '/guide/how-it-works' },
        ],
      },
      { text: 'Functions', items: [{ text: 'Core', link: '/functions/core' }] },
      { text: 'Catalog', link: '/catalog' },
      // one group per category (a recipe's first tag), written by `opendata docs`
      { text: 'Recipes', collapsed: false, items: sources },
    ],
    search: { provider: 'local' },
    outline: [2, 3],
    editLink: { pattern: 'https://github.com/am2222/duckdb-opendata/edit/main/docs/:path' },
  },
})
