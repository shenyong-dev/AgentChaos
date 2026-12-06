<script setup lang="ts">
import { CirclePlay } from '@lucide/vue'
</script>

<template>
  <RouterLink class="ac-action offline-demo-link" :to="{ name: 'offline-demo' }">
    <CirclePlay aria-hidden="true" />运行离线演示
  </RouterLink>
</template>

<style scoped>
.offline-demo-link {
  display: inline-flex; align-items: center; justify-content: center; gap: 7px;
  min-height: 36px; padding: 0 11px; border: 1px solid var(--ac-glass-line);
  border-radius: 9px; color: var(--ac-ink); background: var(--ac-glass-control);
  text-decoration: none; font-weight: 550;
}
.offline-demo-link svg { width: 16px; height: 16px; }
@media (max-width: 760px) {
  .offline-demo-link { min-height: 44px; }
}
</style>
