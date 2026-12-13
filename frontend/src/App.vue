<script setup lang="ts">
import { computed, defineAsyncComponent, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElDrawer } from 'element-plus'
import 'element-plus/es/components/drawer/style/css'
import { CircleHelp, Menu, PanelLeftClose, PanelLeftOpen } from '@lucide/vue'
import AppSidebar from './components/AppSidebar.vue'
import QuickNavigate from './components/QuickNavigate.vue'
import ThemeToggle from './components/ThemeToggle.vue'
import PersonalModelSetup from './components/PersonalModelSetup.vue'
import SessionAccess from './components/SessionAccess.vue'
import { restoreSession, session, startSession } from './api/session'
import { accessible, groupsFor, navigationPath, pageTitle } from './navigation'
import { guideAnchorPath, guideNotice, openGuide } from './guidance'
import './copilotHistory'
const PageGuidance = defineAsyncComponent(() => import('./components/PageGuidance.vue'))
const AssistantWindow = defineAsyncComponent(() => import('./components/AssistantWindow.vue'))
const BasicHome = defineAsyncComponent(() => import('./pages/BasicHome.vue'))
const route = useRoute()
const router = useRouter()
const offlineDemo = computed(() => route.name === 'offline-demo')
const basic = computed(() => session.identity.value?.role === 'user')
const personalModels = computed(() => ['user', 'operator', 'admin'].includes(session.identity.value?.role ?? ''))
const administration = computed(() => route.matched.some(record => record.path === '/admin'))
const currentPath = computed(() => administration.value ? '/admin' : route.path)
const permitted = computed(() => accessible(currentPath.value, session.identity.value?.role))
const showSignIn = computed(() => !session.identity.value && route.path !== '/environment')
const locationTitle = computed(() => pageTitle(currentPath.value, session.identity.value?.role))
const locationIcon = computed(() => groupsFor(session.identity.value?.role).flatMap(group => group.items)
  .find(item => item.path === navigationPath(currentPath.value))?.icon)
void router.isReady().then(() => startSession(() => !offlineDemo.value))
watch(offlineDemo, (offline, wasOffline) => {
  if (!offline && wasOffline) void restoreSession()
})
const collapsed = ref(false), mobileNavigation = ref(false)
let media: MediaQueryList | undefined
function viewportChanged() { if (!media?.matches) mobileNavigation.value = false }
onMounted(() => { media = window.matchMedia('(max-width: 760px)'); media.addEventListener('change', viewportChanged) })
onBeforeUnmount(() => media?.removeEventListener('change', viewportChanged))
watch([() => route.path, session.epoch], () => { mobileNavigation.value = false })
watch([() => route.fullPath, session.epoch], () => { guideNotice.value = '' })
watch([guideAnchorPath, session.epoch], ([path], _, cleanup) => {
  if (!path || route.fullPath !== path) return
  const id = route.hash.slice(1), deadline = Date.now() + 5000
  let timer: ReturnType<typeof setTimeout> | undefined, cancelled = false
  function locate() {
    if (cancelled || route.fullPath !== path) return
    const element = document.getElementById(id)
    if (element) { element.tabIndex = -1; element.scrollIntoView({ block: 'start' }); element.focus({ preventScroll: true }); return }
    if (Date.now() >= deadline) { guideNotice.value = '目标区块尚未加载，请先检查页面错误或重新载入。'; return }
    timer = setTimeout(locate, 100)
  }
  cleanup(() => { cancelled = true; if (timer) clearTimeout(timer) })
  locate()
}, { immediate: true, flush: 'post' })
</script>
<template>
  <a class="skip-navigation" href="#main-content">跳到主要内容</a>
  <RouterView v-if="offlineDemo" />
  <main v-else-if="showSignIn" id="main-content" class="sign-in-main" tabindex="-1">
    <SessionAccess />
  </main>
  <template v-else>
    <div class="app-shell app-shell-modern" :class="{ 'navigation-collapsed': collapsed }">
      <AppSidebar id="desktop-navigation" class="desktop-sidebar" :collapsed="collapsed" />
      <div class="main-shell">
        <header class="topbar app-topbar" aria-label="顶部工具栏">
          <div class="app-topbar-grid">
            <div class="topbar-location">
              <button type="button" class="navigation-icon-button desktop-navigation-toggle" :aria-label="collapsed ? '展开侧栏' : '收起侧栏'" :aria-expanded="!collapsed" aria-controls="desktop-navigation" @click="collapsed = !collapsed">
                <component :is="collapsed ? PanelLeftOpen : PanelLeftClose" aria-hidden="true" />
              </button>
              <button type="button" class="navigation-icon-button mobile-navigation-toggle" aria-label="打开导航" :aria-expanded="mobileNavigation" @click="mobileNavigation = true"><Menu aria-hidden="true" /></button>
              <div class="topbar-current" :title="locationTitle">
                <span v-if="locationIcon" class="topbar-module"><component :is="locationIcon" aria-hidden="true" /></span>
                <span class="topbar-page" aria-current="page">{{ locationTitle }}</span>
              </div>
            </div>
            <div class="topbar-search"><QuickNavigate /></div>
            <div class="app-topbar-tools">
              <div class="app-topbar-preferences">
                <button v-if="!basic && !administration" class="navigation-icon-button" type="button" aria-label="打开页面使用指引" title="使用指引" @click="openGuide('page')"><CircleHelp aria-hidden="true" /></button>
                <PersonalModelSetup v-if="personalModels" :key="session.epoch.value" :show-trigger="permitted" />
                <ThemeToggle />
              </div>
              <SessionAccess v-if="session.identity.value" />
              <RouterLink v-else class="topbar-login-link" to="/workspace">登录平台</RouterLink>
            </div>
          </div>
        </header>
        <main id="main-content" tabindex="-1">
          <PageGuidance v-if="!basic && !administration" />
          <section v-if="!permitted" class="workspace-page">
            <h1>当前账号无权访问此页面</h1>
            <RouterLink to="/workspace">返回项目概览</RouterLink>
          </section>
          <BasicHome v-else-if="basic && route.path === '/workspace'" />
          <RouterView v-else :key="session.epoch.value" />
        </main>
      </div>
    </div>
    <AssistantWindow v-if="!administration || permitted" :local-only="administration" />
    <ElDrawer v-model="mobileNavigation" title="导航菜单" direction="ltr" size="min(258px,84vw)" :with-header="false" class="app-navigation-drawer">
      <AppSidebar drawer @navigate="mobileNavigation = false" @close="mobileNavigation = false" />
    </ElDrawer>
  </template>
</template>
<style scoped>
.sign-in-main {
  display: grid; place-items: center; min-height: 100vh; min-height: 100svh;
  max-width: none; margin: 0; padding: clamp(14px, 4vw, 56px);
  background: radial-gradient(ellipse at 10% 16%, color-mix(in srgb, var(--ac-glass-sky) 40%, transparent), transparent 51%),
              radial-gradient(ellipse at 92% 92%, color-mix(in srgb, var(--ac-glass-lilac) 42%, transparent), transparent 45%), var(--ac-canvas);
}
.app-shell-modern .topbar.app-topbar {
  height: auto; min-height: 64px; padding: 0 clamp(16px, 2.6vw, 40px);
  background: linear-gradient(165deg, var(--ac-surface) 45%, color-mix(in srgb, var(--ac-glass-sky) 15%, var(--ac-surface)));
  border-color: var(--ac-glass-line); box-shadow: inset 0 1px var(--ac-glass-edge), 0 2px 12px #102d5f0b;
}
.app-topbar-grid {
  display: grid; grid-template-areas: 'location search tools';
  grid-template-columns: minmax(0, 1fr) clamp(178px, 20vw, 272px) minmax(max-content, 1fr);
  align-items: center; gap: 12px; width: 100%; min-height: 63px;
}
.app-topbar .topbar-location { grid-area: location; gap: 12px; }
.topbar-current {
  display: flex; align-items: center; gap: 9px; min-width: 0;
  padding-inline-start: 12px; border-inline-start: 1px solid var(--ac-border);
}
.topbar-module {
  display: grid; flex: none; place-items: center; width: 32px; height: 32px; border-radius: 10px;
  border: 1px solid var(--ac-glass-line); background: var(--ac-glass-control); color: var(--ac-link);
}
.topbar-module svg { width: 17px; height: 17px; }
.app-topbar .topbar-page { color: var(--ac-ink); font-size: 14px; font-weight: 650; }
.topbar-search { grid-area: search; min-width: 0; }
.app-topbar-tools { grid-area: tools; justify-self: end; display: flex; align-items: center; gap: 10px; }
.app-topbar-preferences {
  display: flex; align-items: center; gap: 2px; padding: 2px;
  border: 1px solid var(--ac-glass-line); border-radius: 12px; background: var(--ac-glass-control);
}
.app-topbar .navigation-icon-button, .app-topbar :deep(.theme-toggle) {
  min-width: 36px; height: 36px; margin: 0; padding: 0 8px; border: 1px solid transparent;
  border-radius: 9px; background: transparent; color: var(--ac-text); transition: transform 145ms var(--ac-ease);
}
.app-topbar .topbar-location .navigation-icon-button { background: var(--ac-glass-control); border-color: var(--ac-glass-line); }
.app-topbar .navigation-icon-button svg, .app-topbar :deep(.theme-toggle svg) { width: 17px; height: 17px; transition: none; transform: none; }
.app-topbar :deep(.quick-nav-trigger) {
  gap: 9px; width: 100%; min-height: 38px; padding: 0 10px 0 12px; border: 1px solid var(--ac-glass-line);
  border-radius: 11px; color: var(--ac-text); background: var(--ac-glass-control); box-shadow: inset 0 1px var(--ac-glass-edge);
  font-size: 13px; transition: transform 145ms var(--ac-ease);
}
.app-topbar :deep(.quick-nav-trigger svg) { flex: none; width: 17px; height: 17px; }
.app-topbar :deep(.quick-nav-trigger kbd) { margin-inline-start: auto; background: var(--ac-surface); color: var(--ac-muted); border-color: var(--ac-border); }
.app-topbar :is(.navigation-icon-button:hover, .topbar-login-link:hover),
.app-topbar :deep(:is(.theme-toggle:hover, .quick-nav-trigger:hover)) { background: var(--ac-glass-hover); color: var(--ac-ink); }
.app-topbar :is(.navigation-icon-button, .topbar-login-link):active,
.app-topbar :deep(:is(.theme-toggle, .quick-nav-trigger):active) { transform: scale(.97); }
.topbar-login-link {
  display: inline-flex; align-items: center; justify-content: center; min-height: 38px; padding: 0 12px; border: 1px solid var(--ac-glass-line);
  border-radius: 10px; background: var(--ac-glass-control); color: var(--ac-link); font-size: 13px; font-weight: 630; white-space: nowrap;
  transition: transform 145ms var(--ac-ease);
}
@media (max-width: 1100px) {
  .app-topbar-grid { grid-template-columns: minmax(0, 1fr) clamp(155px, 19vw, 214px) auto; gap: 8px; }
  .app-topbar .topbar-location, .topbar-current, .app-topbar-tools { gap: 8px; }
  .topbar-current { padding-inline-start: 8px; }
}
@media (min-width: 561px) and (max-width: 880px) {
  .app-topbar-grid { grid-template-columns: minmax(0, 1fr) 44px auto; }
  .app-topbar :deep(.quick-nav-trigger) { justify-content: center; padding: 0; }
  .app-topbar :deep(.quick-nav-trigger > :is(span, kbd)) { display: none; }
}
@media (max-width: 760px) {
  .app-shell-modern .topbar.app-topbar { min-height: 58px; padding-inline: max(10px, env(safe-area-inset-left)) max(10px, env(safe-area-inset-right)); }
  .app-topbar-grid { min-height: 57px; }
  .app-topbar :is(.navigation-icon-button, .topbar-login-link),
  .app-topbar :deep(:is(.theme-toggle, .quick-nav-trigger)) { min-width: 44px; min-height: 44px; }
  .app-topbar-preferences { gap: 0; padding: 0; }
}
@media (max-width: 560px) {
  .app-topbar-grid { grid-template-areas: 'location search' 'tools tools'; grid-template-columns: minmax(0, 1fr) auto; gap: 4px 8px; padding-block: 4px 6px; }
  .app-topbar .topbar-location { gap: 9px; }
  .topbar-current { border: 0; padding: 0; }
  .topbar-module { display: none; }
  .app-topbar :deep(.quick-nav-trigger) { justify-content: flex-start; padding-inline: 8px; gap: 6px; }
  .app-topbar :deep(.quick-nav-trigger > span) { display: block; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .app-topbar :deep(.quick-nav-trigger kbd) { display: none; }
  .app-topbar-tools { justify-self: stretch; justify-content: space-between; gap: 6px; }
  .app-topbar :deep(.session-identity) { min-width: 0; flex-shrink: 1; }
  .app-topbar :deep(.session-username) { max-width: 114px; }
  :global(html:has(.app-topbar)) { scroll-padding-block-start: 112px; }
}
@media (prefers-reduced-motion: reduce) {
  .app-topbar :is(.navigation-icon-button, .topbar-login-link),
  .app-topbar :deep(:is(.theme-toggle, .quick-nav-trigger)) { transition: none; transform: none; }
}
</style>
