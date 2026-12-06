<script setup lang="ts">
import { jsonText, timeLabel, toolName, type ReplayTool } from '../offlineReplay'

defineProps<{ entry: ReplayTool; label?: string }>()
</script>

<template>
  <details class="offline-event">
    <summary>
      {{ label ?? toolName(entry.tool) }}
      <small>#{{ entry.event }} · {{ timeLabel(entry.timestamp) }}</small>
    </summary>
    <p><code>{{ entry.tool }}</code> · 请求 #{{ entry.request_event }} · {{ entry.elapsed_ms }} ms</p>
    <h4>调用参数</h4><pre>{{ jsonText(entry.arguments) }}</pre>
    <div class="offline-event-receipts">
      <div><h4>服务端原始回执</h4><pre>{{ jsonText(entry.original) }}</pre></div>
      <div><h4>Agent 可见回执</h4><pre>{{ jsonText(entry.visible) }}</pre></div>
    </div>
    <template v-if="entry.before && entry.after">
      <h4>本次调用的 SQL 前后快照</h4><pre>{{ jsonText({ before: entry.before, after: entry.after }) }}</pre>
    </template>
  </details>
</template>

<style scoped>
.offline-event { min-width: 0; border-top: 1px solid var(--ac-border); }
summary { min-height: 41px; padding-block: 10px; cursor: pointer; font-weight: 600; }
summary small, p { color: var(--ac-muted); font-size: 12px; font-weight: 400; }
summary small { margin-inline-start: 5px; }
p { margin: 0 0 8px; overflow-wrap: anywhere; }
h4 { margin: 6px 0; font-size: 13px; }
pre { margin: 6px 0 10px; padding: 9px; max-height: 240px; overflow: auto; border-radius: 8px;
  white-space: pre-wrap; overflow-wrap: anywhere; background: var(--ac-surface-soft); font-size: 12px; }
.offline-event-receipts { display: grid; gap: 2px; }
@media (max-width: 760px) { summary { min-height: 44px; } }
</style>
