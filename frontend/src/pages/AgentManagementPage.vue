<script setup lang="ts">
import AgentSectionNav from '../components/AgentSectionNav.vue'
import { agentManagement } from '../navigation'
</script>

<template>
  <section class="workspace-page quality-page agent-management" aria-labelledby="agent-management-title">
    <header class="quality-heading">
      <div class="quality-title">
        <span class="quality-glyph" aria-hidden="true"><component :is="agentManagement.icon" /></span>
        <h1 id="agent-management-title">{{ agentManagement.label }}</h1>
      </div>
      <AgentSectionNav />
    </header>
    <RouterView />
  </section>
</template>

<style scoped>
.agent-management { max-width: 1320px; margin-inline: auto; }
</style>
