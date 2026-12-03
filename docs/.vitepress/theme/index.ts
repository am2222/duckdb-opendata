import DefaultTheme from 'vitepress/theme'
import type { Theme } from 'vitepress'
import Catalog from './Catalog.vue'
import './custom.css'

export default {
  extends: DefaultTheme,
  enhanceApp({ app }) {
    app.component('Catalog', Catalog)
  },
} satisfies Theme
