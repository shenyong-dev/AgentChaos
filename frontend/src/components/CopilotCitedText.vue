<script setup lang="ts">
import { computed } from 'vue'
import type { Source, Statement } from '../copilot'

const props = defineProps<{ line: Statement | string; sources: Source[] }>()
const emit = defineEmits<{ cite: [id: string, event: MouseEvent] }>()
type Token = { type: 'text' | 'bold' | 'code'; value: string } | { type: 'cite'; index: number; source: Source }

const tokens = computed(() => {
  const { text, citations } = typeof props.line === 'string' ? { text: props.line, citations: [] } : props.line
  const allowed = new Set(citations)
  const seen = new Set<string>()
  const result: Token[] = []
  let last = 0
  for (const match of text.matchAll(/(\*\*[^*]+\*\*|`[^`]+`|\[([1-9]\d*)\])/g)) {
    const [raw, , marker] = match
    if (match.index > last) result.push({ type: 'text', value: text.slice(last, match.index) })
    if (raw.startsWith('**')) {
      result.push({ type: 'bold', value: raw.slice(2, -2) })
    } else if (raw.startsWith('`')) {
      result.push({ type: 'code', value: raw.slice(1, -1) })
    } else {
      const index = Number(marker)
      const source = props.sources[index - 1]
      if (!source || !allowed.has(source.source_id)) result.push({ type: 'text', value: raw })
      else if (!seen.has(source.source_id)) {
        result.push({ type: 'cite', index, source })
        seen.add(source.source_id)
      }
    }
    last = match.index + raw.length
  }
  if (last < text.length) result.push({ type: 'text', value: text.slice(last) })
  for (const [index, source] of props.sources.entries()) {
    if (allowed.has(source.source_id) && !seen.has(source.source_id)) {
      result.push({ type: 'cite', index: index + 1, source })
    }
  }
  return result
})
</script>

<template>
  <template v-for="(token, index) in tokens" :key="index">
    <strong v-if="token.type === 'bold'">{{ token.value }}</strong>
    <code v-else-if="token.type === 'code'" class="copilot-inline-code">{{ token.value }}</code>
    <button v-else-if="token.type === 'cite'" type="button" class="copilot-citation"
      :aria-label="`查看引用：${token.source.title}`" @click="emit('cite', token.source.source_id, $event)">[{{ token.index }}]</button>
    <template v-else>{{ token.value }}</template>
  </template>
</template>

<style scoped>
.copilot-inline-code {
  padding: 1px 5px; border-radius: 5px; border: 1px solid var(--ac-border);
  background: var(--ac-surface-soft); font: 12px var(--ac-mono); color: var(--ac-ink);
}
.copilot-citation {
  display: inline-flex; align-items: center; justify-content: center; min-width: 24px; min-height: 24px;
  margin-left: 3px; padding: 0 3px; vertical-align: baseline; border: 1px solid var(--ac-glass-line); border-radius: 6px;
  background: var(--ac-glass-control); color: var(--ac-ink); font: inherit; font-size: 11px; line-height: 1; white-space: nowrap; cursor: pointer;
}
.copilot-citation:hover { background: var(--ac-glass-hover); color: var(--ac-ink); }
@media (max-width: 760px) {
  .copilot-citation {
    position: relative; z-index: 0; min-width: 44px; min-height: 44px; margin-left: 0; border: 0;
    background: transparent; vertical-align: middle;
  }
  .copilot-citation::before {
    position: absolute; z-index: -1; inset: 11px 10px; content: '';
    border: 1px solid var(--ac-glass-line); border-radius: 6px; background: var(--ac-glass-control);
  }
}
</style>
