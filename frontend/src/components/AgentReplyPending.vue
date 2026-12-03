<script setup lang="ts">
defineProps<{ label: string; tone?: 'refund' | 'assistant' }>()
</script>

<template>
  <div class="agent-reply-pending" :data-tone="tone" role="status">
    <span v-if="$slots.icon" class="agent-pending-icon" aria-hidden="true"><slot name="icon" /></span>
    <span class="agent-pending-copy">
      <strong>{{ label }}</strong>
      <span class="agent-pending-lines" aria-hidden="true"><i></i><i></i></span>
    </span>
    <span class="agent-pending-wave" aria-hidden="true"><i></i><i></i><i></i><i></i></span>
  </div>
</template>

<style scoped>
.agent-reply-pending {
  --pending-tint: var(--ac-glass-sky);
  display: flex;
  align-items: center;
  gap: 10px;
  width: min(100%, 340px);
  min-width: 0;
  padding: 10px 12px;
  border: 1px solid var(--ac-glass-line);
  border-radius: 13px;
  background: linear-gradient(115deg, color-mix(in srgb, var(--pending-tint) 46%, var(--ac-surface)), var(--ac-surface));
}
.agent-reply-pending[data-tone] { --pending-tint: var(--ac-glass-lilac); }
.agent-pending-icon {
  display: grid;
  place-items: center;
  width: 35px;
  height: 35px;
  flex: none;
  border-radius: 10px;
  background: var(--ac-glass-control);
  color: var(--ac-link);
  --fox-size: 32px;
}
.agent-pending-icon :deep(svg) { width: 17px; height: 17px; }
.agent-pending-copy { display: grid; gap: 7px; flex: 1; min-width: 0; color: var(--ac-ink); }
.agent-pending-copy strong { font-size: 12px; font-weight: 650; overflow-wrap: anywhere; }
.agent-pending-lines { display: grid; gap: 4px; width: min(100%, 146px); }
.agent-pending-lines i { height: 3px; border-radius: 4px; background: color-mix(in srgb, var(--ac-link) 19%, var(--ac-border)); }
.agent-pending-lines i:last-child { width: 60%; }
.agent-pending-wave { display: flex; align-items: center; gap: 4px; color: var(--ac-link); }
.agent-pending-wave i {
  width: 4px;
  height: 16px;
  border-radius: 4px;
  background: currentColor;
  transform: scaleY(.45);
  opacity: .65;
  animation: agent-pending-pulse 1s var(--ac-ease) infinite;
}
.agent-pending-wave i:nth-child(2) { animation-delay: 105ms; }
.agent-pending-wave i:nth-child(3) { animation-delay: 210ms; }
.agent-pending-wave i:nth-child(4) { animation-delay: 315ms; }
@keyframes agent-pending-pulse {
  0%, 36%, 100% { transform: scaleY(.45); opacity: .55; }
  18% { transform: scaleY(1); opacity: 1; }
}
@media (prefers-reduced-motion: reduce) {
  .agent-pending-wave i { animation: none; }
  .agent-pending-wave i:nth-child(2) { transform: scaleY(.72); }
  .agent-pending-wave i:nth-child(3) { transform: scaleY(1); }
}
</style>
