import { createApp } from 'vue'
import { createPinia } from 'pinia'
import { createRouter, createWebHistory } from 'vue-router'
import App from './App.vue'
// Include Dialog's Overlay dependency so its fixed positioning and stacking apply on every route.
import 'element-plus/es/components/dialog/style/css'
import 'element-plus/es/components/select/style/css'
import './styles.css'
import './evidence.css'
import './workbench.css'
import './workspace.css'
import './navigation.css'
import './reports.css'
import './design-system.css'
import './materials.css'
import './quality.css'
import { agentManagement, agentPages, pageTitle } from './navigation'
import { rememberSection, resumedView } from './sectionMemory'
import { guideAnchorPath } from './guidance'

const WorkspacePage = () => import('./pages/WorkspacePage.vue')
const AgentTestPage = () => import('./pages/AgentTestPage.vue')

let cancelRestoration: (() => void) | undefined
function restoreScroll(position: { top: number; left: number }) {
  const canRestore = () => {
    const root = document.scrollingElement
    return Boolean(root && position.top <= root.scrollHeight - root.clientHeight + 1)
  }
  if (canRestore()) return position

  // A run or case list may still be loading when the router tries to restore its scroll position.
  return new Promise<typeof position | false>(resolve => {
    const listeners = new AbortController()
    function finish(restore: boolean) {
      if (listeners.signal.aborted) return
      observer.disconnect()
      window.clearTimeout(timeout)
      listeners.abort()
      cancelRestoration = undefined
      resolve(restore ? position : false)
    }
    const observer = new ResizeObserver(() => { if (canRestore()) finish(true) })
    const timeout = window.setTimeout(() => finish(true), 15_000)
    cancelRestoration = () => finish(false)
    for (const type of ['wheel', 'pointerdown', 'keydown']) {
      window.addEventListener(type, cancelRestoration, { passive: true, signal: listeners.signal })
    }
    observer.observe(document.body)
  })
}

const router = createRouter({
  history: createWebHistory(),
  scrollBehavior(to, from, savedPosition) {
    // A data refresh can replace the current URL with itself before the list has rendered.
    if (cancelRestoration && to === from && !savedPosition) return false
    cancelRestoration?.()
    guideAnchorPath.value = !savedPosition && ['#worker-operations', '#execution-controls'].includes(to.hash) ? to.fullPath : ''
    if (savedPosition) return restoreScroll(savedPosition)
    if (guideAnchorPath.value) return false
    const visit = resumedView(to.path)
    if (visit && to.path !== from.path) return restoreScroll(visit.position)
    if (to.matched.at(-1) !== from.matched.at(-1)) return { top: 0, left: 0 }
    return false
  },
  routes: [
    { path: '/', redirect: '/workspace' },
    { path: '/workspace', component: WorkspacePage },
    { path: '/offline-demo', name: 'offline-demo', component: () => import('./pages/OfflineDemoPage.vue') },
    { path: '/admin', component: () => import('./pages/AdminPage.vue') },
    { path: '/targets', component: WorkspacePage },
    {
      path: agentManagement.path,
      component: () => import('./pages/AgentManagementPage.vue'),
      children: [
        { path: '', redirect: agentPages.external.path },
        { path: agentPages.external.path, component: () => import('./pages/ExternalAgentsPage.vue') },
        { path: agentPages.hosted.path, component: () => import('./pages/HostedAgentsPage.vue') },
      ],
    },
    { path: '/library', component: WorkspacePage },
    { path: '/workbench', component: WorkspacePage },
    { path: '/reports', component: () => import('./pages/ReportsPage.vue') },
    { path: '/reports/research', component: () => import('./pages/ResearchPage.vue') },
    { path: '/interactive/refund/:refundSessionId?', component: AgentTestPage },
    { path: '/interactive/hosted/:hostedSessionId?', component: AgentTestPage },
    { path: '/interactive/external', component: AgentTestPage },
    { path: '/interactive/:sessionId?', component: AgentTestPage },
    { path: '/environment', component: () => import('./pages/EnvironmentPage.vue') },
    { path: '/runs/:runId?', component: () => import('./pages/EvidencePage.vue') },
    { path: '/cases/:batchId?', component: () => import('./pages/CasesPage.vue') },
    { path: '/judging/:batchId?', component: () => import('./pages/JudgingPage.vue') },
    { path: '/semantic/:executionId?', component: () => import('./pages/SemanticPage.vue') },
    { path: '/:pathMatch(.*)*', redirect: '/environment' },
  ],
})
router.beforeEach(() => { cancelRestoration?.() })
router.afterEach(rememberSection)
router.afterEach(to => { document.title = `${to.name === 'offline-demo' ? '离线演示' : pageTitle(to.path)} · AgentChaos` })

createApp(App).use(createPinia()).use(router).mount('#app')
