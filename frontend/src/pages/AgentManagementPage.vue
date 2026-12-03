<script setup lang="ts">
import { computed } from 'vue'
import { session } from '../api/session'
import { accessible, agentManagement, agentPages } from '../navigation'

const pages = computed(() => Object.values(agentPages).filter(page =>
  accessible(page.path, session.identity.value?.role)))
</script>

<template>
  <section class="workspace-page quality-page agent-management" aria-labelledby="agent-management-title">
    <header class="quality-heading">
      <div class="quality-title">
        <span class="quality-glyph" aria-hidden="true"><component :is="agentManagement.icon" /></span>
        <h1 id="agent-management-title">{{ agentManagement.label }}</h1>
      </div>
      <nav class="quality-view-nav agent-management-nav" aria-label="Agent 管理页面">
        <RouterLink v-for="page in pages" :key="page.path" :to="page.path">
          <component :is="page.icon" aria-hidden="true" />{{ page.label }}
        </RouterLink>
      </nav>
    </header>
    <RouterView />
  </section>
</template>

<style scoped>
.agent-management { max-width: 1320px; margin-inline: auto; }
.agent-management-nav { min-width: min(100%, 236px); margin: 0; grid-template-columns: none; grid-auto-flow: column; }
@media (max-width: 540px) { .agent-management-nav { width: 100%; } }
</style>
