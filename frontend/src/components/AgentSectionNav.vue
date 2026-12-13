<script setup lang="ts">
import { computed } from 'vue'
import { session } from '../api/session'
import { accessible, agentSections } from '../navigation'

const pages = computed(() => agentSections.filter(page =>
  accessible(page.path, session.identity.value?.role)))
</script>

<template>
  <nav class="quality-view-nav agent-management-nav" aria-label="Agent 管理页面">
    <RouterLink v-for="page in pages" :key="page.path" :to="page.path">
      <component :is="page.icon" aria-hidden="true" />{{ page.label }}
    </RouterLink>
  </nav>
</template>

<style scoped>
.agent-management-nav { min-width: min(100%, 236px); margin: 0 0 0 auto; grid-template-columns: none; grid-auto-flow: column; }
@media (max-width: 540px) { .agent-management-nav { width: 100%; } }
@media (max-width: 360px) { .agent-management-nav > a { flex-direction: column; gap: 3px; } }
</style>
