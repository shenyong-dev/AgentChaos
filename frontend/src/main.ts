import { createApp } from 'vue'
import { createPinia } from 'pinia'
import { createRouter, createWebHistory } from 'vue-router'
import App from './App.vue'
import EnvironmentPage from './pages/EnvironmentPage.vue'
import EvidencePage from './pages/EvidencePage.vue'
import CasesPage from './pages/CasesPage.vue'
import JudgingPage from './pages/JudgingPage.vue'
import SemanticPage from './pages/SemanticPage.vue'
import WorkspacePage from './pages/WorkspacePage.vue'
import ReportsPage from './pages/ReportsPage.vue'
import AgentTestPage from './pages/AgentTestPage.vue'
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
import { agentManagement, agentPages, navigationPath, pageTitle } from './navigation'

const router = createRouter({
  history: createWebHistory(),
  scrollBehavior(to, from, savedPosition) {
    if (savedPosition) return savedPosition
    if (to.name === 'offline-demo' || from.name === 'offline-demo') return { top: 0 }
    if (navigationPath(to.path) === agentManagement.path && to.path !== from.path) {
      return { top: 0 }
    }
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
    { path: '/reports', component: ReportsPage },
    { path: '/reports/research', component: () => import('./pages/ResearchPage.vue') },
    { path: '/interactive/refund/:refundSessionId?', component: AgentTestPage },
    { path: '/interactive/hosted/:hostedSessionId?', component: AgentTestPage },
    { path: '/interactive/:sessionId?', component: AgentTestPage },
    { path: '/environment', component: EnvironmentPage },
    { path: '/runs/:runId?', component: EvidencePage },
    { path: '/cases/:batchId?', component: CasesPage },
    { path: '/judging/:batchId?', component: JudgingPage },
    { path: '/semantic/:executionId?', component: SemanticPage },
    { path: '/:pathMatch(.*)*', redirect: '/environment' },
  ],
})
router.afterEach(to => { document.title = `${to.name === 'offline-demo' ? '离线演示' : pageTitle(to.path)} · AgentChaos` })

createApp(App).use(createPinia()).use(router).mount('#app')
