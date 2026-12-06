import DefaultTheme from 'vitepress/theme'
import type { Theme } from 'vitepress'
import { h } from 'vue'
import Catalog from './Catalog.vue'
import Globe from './Globe.vue'
import HomeSearch from './HomeSearch.vue'
import RecipeFlow from './RecipeFlow.vue'
import './custom.css'

export default {
  extends: DefaultTheme,
  // the home page's hero: a globe of public ArcGIS services, and the catalog's search under the buttons
  Layout: () => h(DefaultTheme.Layout, null, { 'home-hero-image': () => h(Globe), 'home-hero-actions-after': () => h(HomeSearch) }),
  enhanceApp({ app }) {
    app.component('Catalog', Catalog)
    app.component('RecipeFlow', RecipeFlow)
  },
} satisfies Theme
