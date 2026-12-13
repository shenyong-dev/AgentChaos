<script setup lang="ts">
import { computed } from 'vue'
import { useRoute } from 'vue-router'
import { ElTooltip } from 'element-plus'
import 'element-plus/es/components/tooltip/style/css'
import { Close } from '@element-plus/icons-vue'
import { session } from '../api/session'
import { sectionLink } from '../sectionMemory'
import { navigationPath, groupsFor } from '../navigation'

defineProps<{ collapsed?: boolean; drawer?: boolean }>()
const emit = defineEmits<{ navigate: []; close: [] }>()
const route = useRoute()
const active = computed(() => navigationPath(route.path))
const groups = computed(() => groupsFor(session.identity.value?.role))
const teamCloud = import.meta.env.VITE_DEPLOYMENT_MODE === 'team'
const brandIcon = `${import.meta.env.BASE_URL}favicon.svg?v=ac2`
</script>

<template>
  <aside class="app-sidebar" :class="{ 'app-sidebar--collapsed': collapsed, 'app-sidebar--drawer': drawer }" aria-label="项目侧栏">
    <div class="sidebar-brand-row">
      <RouterLink class="sidebar-brand" to="/workspace" aria-label="AgentChaos 首页" @click="emit('navigate')">
        <img class="sidebar-monogram" :src="brandIcon" alt="" width="36" height="36" />
        <span class="sidebar-brand-copy"><span translate="no">AgentChaos</span><small>智能体可靠性测试</small></span>
      </RouterLink>
      <button v-if="drawer" class="navigation-icon-button" type="button" aria-label="关闭导航" @click="emit('close')"><Close aria-hidden="true" /></button>
    </div>
    <nav class="sidebar-navigation" aria-label="主导航">
      <section v-for="group in groups" :key="group.label" class="side-nav-group" :aria-label="group.label">
        <h2>{{ group.label }}</h2>
        <ElTooltip v-for="item in group.items" :key="item.path" :content="item.label" :disabled="!collapsed || drawer" placement="right" :show-after="150">
          <RouterLink :to="sectionLink(item.path, route.path)" class="side-nav-link" :class="{ 'is-current': active === item.path }" :aria-label="item.label" :aria-current="active === item.path ? 'page' : undefined" @click="emit('navigate')">
            <span class="side-nav-tile" aria-hidden="true"><component :is="item.icon" class="side-nav-icon" /></span>
            <span class="side-nav-label">{{ item.label }}</span>
            <span v-if="active === item.path" class="side-nav-current-mark" aria-hidden="true"></span>
          </RouterLink>
        </ElTooltip>
      </section>
    </nav>
    <footer class="app-sidebar-footer"><span class="sidebar-footer-label">{{ teamCloud ? '团队云端' : '本地开发环境' }}</span><span class="sidebar-dev-badge">{{ teamCloud ? 'TEAM' : 'DEV' }}</span></footer>
  </aside>
</template>

<style scoped>
.app-sidebar {
  background:
    radial-gradient(ellipse at 12% 0%, color-mix(in srgb, var(--ac-glass-sky) 47%, transparent), transparent 53%),
    radial-gradient(ellipse at 100% 72%, color-mix(in srgb, var(--ac-glass-lilac) 36%, transparent), transparent 57%),
    linear-gradient(165deg, var(--ac-navigation-start), var(--ac-navigation-end));
  box-shadow: inset -1px 0 var(--ac-glass-edge);
}
.sidebar-brand-row { padding: 0 2px; }
.sidebar-brand {
  width: 100%;
  min-height: 52px;
  gap: 8px;
  padding: 7px;
  border: 1px solid var(--ac-glass-line);
  border-radius: 13px;
  background: linear-gradient(135deg, var(--ac-glass-face), color-mix(in srgb, var(--ac-surface) 60%, transparent));
  box-shadow: inset 0 1px var(--ac-glass-edge), var(--ac-glass-depth);
}
.sidebar-brand:focus-visible { outline-offset: 2px; }
.sidebar-brand .sidebar-monogram { width: 32px; height: 32px; }
.sidebar-navigation { margin-top: 19px; }
.app-sidebar .side-nav-link {
  isolation: isolate;
  overflow: hidden;
  gap: 7px;
  min-height: 42px;
  padding: 5px 7px;
  border-radius: 10px;
  transition: transform 145ms var(--ac-ease);
}
.app-sidebar .side-nav-link::before {
  position: absolute;
  z-index: -1;
  inset: 0;
  content: '';
  background: linear-gradient(111deg, transparent 10%, var(--ac-glass-edge) 49%, transparent 85%);
  opacity: 0;
  transform: translateX(-34%);
  transition: opacity 160ms var(--ac-ease), transform 180ms var(--ac-ease);
  pointer-events: none;
}
.app-sidebar .side-nav-link.is-current {
  border-color: var(--ac-glass-line);
  background: linear-gradient(120deg, var(--ac-glass-face), var(--ac-surface)), var(--ac-surface);
  box-shadow: inset 2px 0 var(--ac-link), inset 0 1px var(--ac-glass-edge), 0 3px 9px #24457a18;
}
.app-sidebar .side-nav-link.is-current::before { opacity: .7; transform: translateX(14%); }
.side-nav-tile {
  display: grid;
  place-items: center;
  width: 25px;
  height: 25px;
  flex: none;
  border: 1px solid transparent;
  border-radius: 7px;
}
.is-current .side-nav-tile {
  border-color: var(--ac-glass-line);
  background: color-mix(in srgb, var(--ac-glass-sky) 30%, var(--ac-surface));
}
.app-sidebar .side-nav-label { min-width: 0; overflow: hidden; text-overflow: ellipsis; }
.app-sidebar .side-nav-link:focus-visible { outline: 2px solid var(--ac-link); outline-offset: -2px; }
.app-sidebar .side-nav-link:active { transform: scale(.98); }
.app-sidebar--collapsed .sidebar-brand { justify-content: center; padding: 6px 2px; }
.app-sidebar--collapsed .side-nav-link { padding-inline: 1px; }
.app-sidebar--drawer .side-nav-link, .app-sidebar--drawer .navigation-icon-button { min-height: 44px; }
.app-sidebar--drawer .navigation-icon-button { min-width: 44px; }
@media (hover: hover) and (pointer: fine) {
  .app-sidebar .side-nav-link:hover::before { opacity: .7; transform: translateX(14%); }
}
@media (prefers-reduced-motion: reduce) {
  .app-sidebar .side-nav-link, .app-sidebar .side-nav-link::before { transition: none; }
  .app-sidebar .side-nav-link:active, .app-sidebar .side-nav-link:is(.is-current, :hover)::before { transform: none; }
}
@media (prefers-reduced-transparency: reduce) {
  .sidebar-brand { background: var(--ac-surface); }
}
</style>
