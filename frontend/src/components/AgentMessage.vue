<script setup lang="ts">
import type { Component } from 'vue'

defineProps<{
  author: string
  text: string
  side: 'user' | 'agent' | 'system'
  icon?: Component
  turn?: number
}>()
</script>

<template>
  <article class="agent-message" :data-side="side">
    <span v-if="icon" class="agent-message-icon"><component :is="icon" aria-hidden="true" /></span>
    <div class="agent-message-body">
      <div class="agent-message-author"><strong>{{ author }}</strong><span v-if="turn">第 {{ turn }} 轮</span></div>
      <p>{{ text }}</p>
    </div>
  </article>
</template>

<style scoped>
.agent-message {
  display: grid;
  grid-template-columns: auto minmax(0, 1fr);
  align-items: start;
  gap: 9px;
  min-width: 0;
  overflow-wrap: anywhere;
}
.agent-message[data-side=user] {
  grid-template-columns: minmax(0, 1fr);
  justify-self: end;
  max-width: 86%;
  padding: 8px 13px 10px;
  border: 1px solid var(--ac-glass-line);
  border-radius: 15px 15px 5px 15px;
  background: color-mix(in srgb, var(--ac-glass-sky) 49%, var(--ac-surface));
}
.agent-message[data-side=system] {
  grid-template-columns: minmax(0, 1fr);
  padding: 9px 12px;
  border-inline-start: 2px solid var(--ac-glass-line);
  border-radius: 0 9px 9px 0;
  background: var(--ac-surface-soft);
}
.agent-message-icon {
  display: grid;
  place-items: center;
  width: 30px;
  height: 30px;
  border: 1px solid var(--ac-glass-line);
  border-radius: 9px;
  background: var(--ac-glass-control);
  color: var(--ac-link);
}
.agent-message-icon svg { width: 16px; height: 16px; }
.agent-message-author { display: flex; align-items: center; flex-wrap: wrap; gap: 3px 9px; min-height: 25px; color: var(--ac-ink); font-size: 13px; }
.agent-message-author span, .agent-message[data-side=user] .agent-message-author { color: var(--ac-muted); font-size: 12px; }
.agent-message-body p { margin: 3px 0 0; white-space: pre-wrap; color: var(--ac-text); font-size: 15px; line-height: 1.7; }
.agent-message.source-highlight { outline: 2px solid var(--ac-link); outline-offset: 3px; border-radius: 9px; }
</style>
