import { createApp, h } from 'vue'
import { createRouter, createWebHashHistory, RouterView } from 'vue-router'
import '../public/theme-init.js'
import '../src/styles.css'
import '../src/quality.css'
import '../src/design-system.css'
import OfflineDemoPage from '../src/pages/OfflineDemoPage.vue'

const router = createRouter({
  history: createWebHashHistory(),
  routes: [
    { path: '/offline-demo', component: OfflineDemoPage, props: { standalone: true } },
    { path: '/:pathMatch(.*)*', redirect: '/offline-demo' }
  ]
})
createApp({ render: () => h(RouterView) }).use(router).mount('#app')
