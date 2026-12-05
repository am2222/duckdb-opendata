import DefaultTheme from 'vitepress/theme'
import type { Theme } from 'vitepress'
import { h } from 'vue'
import Catalog from './Catalog.vue'
import Globe from './Globe.vue'
import './custom.css'

export default {
  extends: DefaultTheme,
  // the home page's hero image is a globe of public ArcGIS services
  Layout: () => h(DefaultTheme.Layout, null, { 'home-hero-image': () => h(Globe) }),
  enhanceApp({ app }) {
    app.component('Catalog', Catalog)
  },
} satisfies Theme
