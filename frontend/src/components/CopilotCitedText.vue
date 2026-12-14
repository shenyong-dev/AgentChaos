<script setup lang="ts">
import { computed, ref } from 'vue'
import type { Source, Statement } from '../copilot'

const props = defineProps<{ line: Statement | string; sources: Source[] }>()
const emit = defineEmits<{ cite: [id: string, event: MouseEvent] }>()

type InlineToken =
  | { type: 'text' | 'bold' | 'code' | 'kv'; value: string }
  | { type: 'cite'; index: number; source: Source }

type RichBlock =
  | { kind: 'inline'; tokens: InlineToken[] }
  | { kind: 'para'; tokens: InlineToken[] }
  | { kind: 'list'; items: InlineToken[][] }
  | { kind: 'code'; id: number; lang: string; code: string }

const copyResult = ref<{ id: number; message: string } | null>(null)

async function copyCode(id: number, code: string) {
  try {
    await navigator.clipboard.writeText(code)
    copyResult.value = { id, message: '已复制' }
  } catch {
    copyResult.value = { id, message: '请手动复制' }
  }
  const result = copyResult.value
  window.setTimeout(() => {
    if (copyResult.value === result) copyResult.value = null
  }, 2000)
}

const blocks = computed<RichBlock[]>(() => {
  const { text, citations } = typeof props.line === 'string' ? { text: props.line, citations: [] } : props.line
  const allowed = new Set(citations)
  const seen = new Set<string>()

  function parseInline(rawLine: string, allowKvLead = true): InlineToken[] {
    const out: InlineToken[] = []
    let rest = rawLine
    if (allowKvLead && !rest.startsWith('**')) {
      const kv = rest.match(/^([\u4e00-\u9fa5A-Za-z][\u4e00-\u9fa5A-Za-z0-9_/\s-]{1,10}[：:])(?=\s*\S)/)
      if (kv && !/^(https?|mailto|file):$/i.test(kv[1]!)) {
        out.push({ type: 'kv', value: kv[1]! })
        rest = rest.slice(kv[1]!.length)
      }
    }
    let last = 0
    for (const match of rest.matchAll(/(\*\*[^*]+\*\*|`[^`]+`|\[([1-9]\d*)\])/g)) {
      const [raw, , marker] = match
      if (match.index > last) out.push({ type: 'text', value: rest.slice(last, match.index) })
      if (raw.startsWith('**')) {
        out.push({ type: 'bold', value: raw.slice(2, -2) })
      } else if (raw.startsWith('`')) {
        out.push({ type: 'code', value: raw.slice(1, -1) })
      } else {
        const index = Number(marker)
        const source = props.sources[index - 1]
        if (!source || !allowed.has(source.source_id)) out.push({ type: 'text', value: raw })
        else if (!seen.has(source.source_id)) {
          out.push({ type: 'cite', index, source })
          seen.add(source.source_id)
        }
      }
      last = match.index + raw.length
    }
    if (last < rest.length) out.push({ type: 'text', value: rest.slice(last) })
    return out
  }

  function trailingCitations(): InlineToken[] {
    const tail: InlineToken[] = []
    for (const [index, source] of props.sources.entries()) {
      if (allowed.has(source.source_id) && !seen.has(source.source_id)) {
        tail.push({ type: 'cite', index: index + 1, source })
        seen.add(source.source_id)
      }
    }
    return tail
  }

  if (!text.includes('\n') && !text.includes('```')) {
    const bullet = text.match(/^\s*[-•*]\s+(.+)$/)
    if (bullet) {
      const tokens = parseInline(bullet[1]!)
      tokens.push(...trailingCitations())
      return [{ kind: 'list', items: [tokens] }]
    }
    const tokens = parseInline(text)
    tokens.push(...trailingCitations())
    return [{ kind: 'inline', tokens }]
  }

  const out: RichBlock[] = []
  let cursor = 0
  let codeSeq = 0
  const pushProse = (chunk: string) => {
    let listItems: InlineToken[][] = []
    const flushList = () => {
      if (listItems.length) {
        out.push({ kind: 'list', items: listItems })
        listItems = []
      }
    }
    for (const raw of chunk.split(/\r?\n/)) {
      const trimmed = raw.trim()
      if (!trimmed) {
        flushList()
        continue
      }
      const bullet = trimmed.match(/^[-•*]\s+(.+)$/)
      if (bullet) {
        listItems.push(parseInline(bullet[1]!))
      } else {
        flushList()
        out.push({ kind: 'para', tokens: parseInline(trimmed) })
      }
    }
    flushList()
  }

  for (const fence of text.matchAll(/```([a-zA-Z0-9_-]*)\r?\n([\s\S]*?)```/g)) {
    if (fence.index > cursor) pushProse(text.slice(cursor, fence.index))
    codeSeq += 1
    out.push({
      kind: 'code',
      id: codeSeq,
      lang: (fence[1] || 'code').toLowerCase(),
      code: (fence[2] || '').replace(/\r?\n$/, ''),
    })
    cursor = fence.index + fence[0].length
  }
  if (cursor < text.length) pushProse(text.slice(cursor))

  const tail = trailingCitations()
  if (tail.length) {
    const last = out.at(-1)
    if (last?.kind === 'para' || last?.kind === 'inline') last.tokens.push(...tail)
    else if (last?.kind === 'list' && last.items.length) last.items.at(-1)!.push(...tail)
    else out.push({ kind: 'inline', tokens: tail })
  }
  return out.length ? out : [{ kind: 'inline', tokens: parseInline(text) }]
})
</script>

<template>
  <template v-for="(block, bIndex) in blocks" :key="bIndex">
    <template v-if="block.kind === 'inline'">
      <template v-for="(token, index) in block.tokens" :key="index">
        <strong v-if="token.type === 'bold'">{{ token.value }}</strong>
        <span v-else-if="token.type === 'kv'" class="copilot-kv-label">{{ token.value }}</span>
        <code v-else-if="token.type === 'code'" class="copilot-inline-code">{{ token.value }}</code>
        <button v-else-if="token.type === 'cite'" type="button" class="copilot-citation"
          :title="token.source.title" :aria-label="`查看引用：${token.source.title}`"
          @click="emit('cite', token.source.source_id, $event)">[{{ token.index }}]</button>
        <template v-else>{{ token.value }}</template>
      </template>
    </template>
    <p v-else-if="block.kind === 'para'" class="copilot-rich-para">
      <template v-for="(token, index) in block.tokens" :key="index">
        <strong v-if="token.type === 'bold'">{{ token.value }}</strong>
        <span v-else-if="token.type === 'kv'" class="copilot-kv-label">{{ token.value }}</span>
        <code v-else-if="token.type === 'code'" class="copilot-inline-code">{{ token.value }}</code>
        <button v-else-if="token.type === 'cite'" type="button" class="copilot-citation"
          :title="token.source.title" :aria-label="`查看引用：${token.source.title}`"
          @click="emit('cite', token.source.source_id, $event)">[{{ token.index }}]</button>
        <template v-else>{{ token.value }}</template>
      </template>
    </p>
    <ul v-else-if="block.kind === 'list'" class="copilot-rich-list">
      <li v-for="(item, lIndex) in block.items" :key="lIndex">
        <template v-for="(token, index) in item" :key="index">
          <strong v-if="token.type === 'bold'">{{ token.value }}</strong>
          <span v-else-if="token.type === 'kv'" class="copilot-kv-label">{{ token.value }}</span>
          <code v-else-if="token.type === 'code'" class="copilot-inline-code">{{ token.value }}</code>
          <button v-else-if="token.type === 'cite'" type="button" class="copilot-citation"
            :title="token.source.title" :aria-label="`查看引用：${token.source.title}`"
            @click="emit('cite', token.source.source_id, $event)">[{{ token.index }}]</button>
          <template v-else>{{ token.value }}</template>
        </template>
      </li>
    </ul>
    <div v-else-if="block.kind === 'code'" class="copilot-code-block">
      <div class="copilot-code-head">
        <span>{{ block.lang }}</span>
        <button type="button" class="copilot-code-copy" aria-live="polite" @click="copyCode(block.id, block.code)">{{ copyResult?.id === block.id ? copyResult.message : '复制代码' }}</button>
      </div>
      <pre><code>{{ block.code }}</code></pre>
    </div>
  </template>
</template>

<style scoped>
.copilot-kv-label { color: var(--ac-ink); font-weight: 640; }
.copilot-inline-code {
  padding: 1.5px 6px; border-radius: 6px;
  border: 1px solid color-mix(in srgb, var(--ac-glass-line) 82%, var(--ac-border));
  background: color-mix(in srgb, var(--ac-accent-soft) 52%, var(--ac-surface-soft));
  font: 12px/1.45 var(--ac-mono); color: var(--ac-ink);
}
.copilot-citation {
  display: inline-flex; align-items: center; justify-content: center;
  min-width: 22px; min-height: 20px; margin-inline: 3px 1px; padding: 0 6px;
  vertical-align: baseline;
  border: 1px solid color-mix(in srgb, var(--ac-link) 25%, var(--ac-glass-line));
  border-radius: 999px;
  background: color-mix(in srgb, var(--ac-accent-soft) 90%, var(--ac-surface));
  color: var(--ac-link); font: inherit; font-size: 11px; font-weight: 660;
  line-height: 1; white-space: nowrap; cursor: pointer;
  transition: background 140ms var(--ac-ease), border-color 140ms var(--ac-ease), transform 140ms var(--ac-ease);
}
.copilot-citation:hover {
  border-color: var(--ac-link);
  background: var(--ac-glass-hover);
  transform: translateY(-1px);
}
.copilot-rich-para { margin: 0 0 8px; line-height: 1.72; white-space: pre-wrap; overflow-wrap: anywhere; }
.copilot-rich-para:last-child { margin-bottom: 0; }
.copilot-rich-list {
  display: grid; gap: 5px; margin: 4px 0 8px; padding-inline-start: 18px;
  line-height: 1.68; overflow-wrap: anywhere;
}
.copilot-rich-list:last-child { margin-bottom: 0; }
.copilot-rich-list li::marker { color: var(--ac-link); }
.copilot-code-block {
  margin: 7px 0 9px; border: 1px solid var(--ac-glass-line); border-radius: 11px;
  background: var(--ac-surface-soft); overflow: hidden;
}
.copilot-code-block:last-child { margin-bottom: 0; }
.copilot-code-head {
  display: flex; align-items: center; justify-content: space-between; gap: 8px;
  padding: 4px 10px; border-bottom: 1px solid var(--ac-border);
  background: color-mix(in srgb, var(--ac-glass-control) 75%, var(--ac-surface-soft));
  color: var(--ac-muted); font: 11px/1.4 var(--ac-mono);
}
.copilot-code-copy {
  padding: 2px 8px; min-height: 22px; border: 1px solid var(--ac-glass-line); border-radius: 6px;
  background: var(--ac-surface); color: var(--ac-text); font-family: inherit; font-size: 11px; cursor: pointer;
}
.copilot-code-copy:hover { border-color: var(--ac-border-hover); background: var(--ac-glass-hover); color: var(--ac-ink); }
.copilot-code-block pre {
  margin: 0; padding: 9px 11px; overflow-x: auto;
  font: 12px/1.6 var(--ac-mono); color: var(--ac-ink); white-space: pre-wrap; overflow-wrap: anywhere;
}
@media (max-width: 760px) {
  .copilot-citation {
    position: relative; z-index: 0; min-width: 44px; min-height: 44px; margin-inline: 0; border: 0;
    background: transparent; vertical-align: middle;
  }
  .copilot-citation::before {
    position: absolute; z-index: -1; inset: 12px 8px; content: '';
    border: 1px solid color-mix(in srgb, var(--ac-link) 25%, var(--ac-glass-line));
    border-radius: 999px; background: color-mix(in srgb, var(--ac-accent-soft) 90%, var(--ac-surface));
  }
  .copilot-code-copy { min-height: 36px; padding-inline: 10px; }
}
@media (prefers-reduced-motion: reduce) {
  .copilot-citation { transition: none; }
  .copilot-citation:hover { transform: none; }
}
</style>
