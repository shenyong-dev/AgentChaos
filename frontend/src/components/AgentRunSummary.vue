<script setup lang="ts">
import { computed } from 'vue'
import { ChartNoAxesCombined, ChevronDown, MessageSquareQuote } from '@lucide/vue'
import type { RunSnapshot } from '../types/evidence'
import { statuses } from '../types/workbench'
import '../agent-run-evidence.css'

const props = defineProps<{
  execution: RunSnapshot['executions'][number]
  source: string
  receipts: { label: string; value: string; detail: string }
  reply: { label: string; text: string } | null
  glass?: boolean
}>()

const verdictLabels: Record<string, string> = {
  passed: '规则通过', failed: '规则未通过', inconclusive: '证据不足', error: '评价错误', na: '不适用',
}
function resultTone(status?: string) {
  if (status === 'passed') return 'success'
  if (status === 'failed' || status === 'error') return 'danger'
  if (status === 'inconclusive') return 'warning'
}
const verdict = computed(() => props.execution.timing?.evaluation?.verdict)
const previewLength = 96
const replyText = computed(() => props.reply?.text.trim() ?? '')
const characters = computed(() => Array.from(replyText.value.replace(/\s+/g, ' ')))
const expandable = computed(() => characters.value.length > previewLength || replyText.value.split('\n').length > 3)
const preview = computed(() => characters.value.slice(0, previewLength).join('') + (characters.value.length > previewLength ? '…' : ''))
</script>

<template>
  <section class="agent-run-panel ac-material-card" :class="{ 'agent-run-summary--glass': glass }" aria-labelledby="agent-run-result-title">
    <header class="agent-run-heading">
      <div class="agent-run-heading-main">
        <span class="agent-run-heading-icon"><ChartNoAxesCombined aria-hidden="true" /></span>
        <div><h2 id="agent-run-result-title">执行结果</h2><p>{{ source }}</p></div>
      </div>
      <div class="agent-run-actions"><slot name="actions" /></div>
    </header>
    <dl class="agent-run-metrics" aria-label="执行结果摘要">
      <div class="agent-run-execution" :data-tone="resultTone(execution.status)">
        <dt>执行状态</dt>
        <dd><span :class="{ 'agent-run-status-badge': glass }">{{ statuses[execution.status] ?? '状态待核对' }}</span></dd>
      </div>
      <div class="agent-run-verdict" :data-tone="resultTone(verdict)">
        <dt>规则判定</dt>
        <dd>{{ verdict ? verdictLabels[verdict] ?? '判定待核对' : '尚无保存判定' }}</dd>
      </div>
      <div class="agent-run-receipts">
        <dt>{{ receipts.label }}</dt>
        <dd>{{ receipts.value }}</dd>
        <dd class="agent-run-metric-detail">{{ receipts.detail }}</dd>
      </div>
    </dl>
    <section class="agent-run-reply" :key="execution.execution_id" aria-labelledby="agent-run-reply-title">
      <h3 id="agent-run-reply-title"><MessageSquareQuote v-if="glass" aria-hidden="true" />{{ reply?.label ?? '回答预览' }}</h3>
      <template v-if="reply">
        <details v-if="expandable" class="agent-run-disclosure">
          <summary><span class="agent-run-reply-preview">{{ preview }}</span><span class="agent-run-disclosure-label">查看完整回答 <ChevronDown aria-hidden="true" /></span></summary>
          <p class="agent-run-reply-text">{{ reply.text }}</p>
        </details>
        <p v-else class="agent-run-reply-text">{{ reply.text }}</p>
      </template>
      <p v-else class="agent-run-muted">尚无可预览的回答。</p>
    </section>
    <slot />
  </section>
</template>

<style scoped>
.agent-run-summary--glass {
  container: run-summary / inline-size;
  --run-glass: rgb(255 255 255 / 57%);
  --run-glass-edge: rgb(255 255 255 / 86%);
  --run-glass-shade: rgb(38 75 132 / 12%);
  --run-wash: #ecf1ff;
  --run-veil: #f6f9ff;
  color: var(--ac-ink);
  border-color: var(--ac-border);
  background: linear-gradient(152deg, var(--ac-surface) 25%, var(--ac-surface-soft));
}
:global(html.dark) .agent-run-summary--glass {
  --run-glass: rgb(27 42 69 / 74%);
  --run-glass-edge: rgb(192 218 255 / 22%);
  --run-glass-shade: rgb(0 0 0 / 21%);
  --run-wash: #263453;
  --run-veil: #1d2940;
}
.agent-run-summary--glass .agent-run-heading { gap: 16px 24px; }
.agent-run-summary--glass .agent-run-heading-main > div { min-width: 0; }
.agent-run-summary--glass .agent-run-heading h2 { font-size: clamp(20px, 3cqi, 26px); letter-spacing: -.03em; font-weight: 750; }
.agent-run-summary--glass .agent-run-heading-icon {
  width: 44px;
  height: 44px;
  border-radius: 15px;
  background: linear-gradient(155deg, var(--ac-surface), var(--ac-accent-soft));
  color: var(--ac-link, var(--ac-accent));
  box-shadow: 0 3px 10px var(--run-glass-shade), inset 0 1px 0 var(--run-glass-edge);
}
.agent-run-summary--glass .agent-run-actions :deep(:is(.el-button, .ac-action)) { border-radius: 999px; }
.agent-run-summary--glass .agent-run-actions :deep(.ac-action:not(.el-button--primary)) {
  background: var(--run-glass);
  box-shadow: inset 0 1px 0 var(--run-glass-edge), 0 1px 4px var(--run-glass-shade);
}
.agent-run-summary--glass .agent-run-actions :deep(.ac-action:hover) { background: var(--ac-accent-soft); }

.agent-run-summary--glass .agent-run-metrics {
  position: relative;
  isolation: isolate;
  overflow: hidden;
  display: grid;
  grid-template-columns: minmax(0, 1.38fr) minmax(0, 1fr);
  grid-template-rows: auto auto;
  gap: 8px 18px;
  padding: clamp(14px, 3cqi, 24px);
  margin: 20px 0 14px;
  border: 1px solid color-mix(in srgb, var(--ac-accent) 15%, var(--ac-border));
  border-radius: 24px;
  background:
    radial-gradient(ellipse at 87% 130%, rgb(114 224 217 / 39%), transparent 59%),
    radial-gradient(ellipse at 55% -27%, rgb(156 121 255 / 42%), transparent 66%),
    linear-gradient(116deg, var(--run-veil) 5%, var(--run-wash) 64%, var(--run-veil));
  box-shadow: inset 0 1px 1px var(--run-glass-edge), 0 8px 24px -14px var(--run-glass-shade);
}
.agent-run-summary--glass .agent-run-metrics::before,
.agent-run-summary--glass .agent-run-metrics::after {
  content: '';
  position: absolute;
  z-index: -1;
  pointer-events: none;
  border-radius: 45% 56% 44% 56%;
  transform: rotate(-24deg);
}
.agent-run-summary--glass .agent-run-metrics::before {
  width: clamp(210px, 58%, 640px);
  height: 142%;
  inset: -40% auto auto 27%;
  background: linear-gradient(145deg, rgb(206 188 255 / 12%) 12%, rgb(134 147 255 / 33%) 48%, rgb(164 248 255 / 64%) 84%);
  border: 1px solid rgb(255 255 255 / 60%);
  box-shadow: inset 0 0 26px rgb(255 255 255 / 36%), 0 18px 64px rgb(109 93 234 / 23%);
  animation: result-glass-drift 9s ease-in-out infinite alternate;
}
.agent-run-summary--glass .agent-run-metrics::after {
  width: 61%;
  height: 145%;
  inset: 56% -5% auto auto;
  background: linear-gradient(150deg, rgb(122 188 255 / 35%), rgb(169 249 227 / 10%));
  border: 1px solid rgb(255 255 255 / 48%);
  box-shadow: inset 0 3px 12px rgb(255 255 255 / 25%);
  animation: result-glass-drift 11s ease-in-out -4s infinite alternate-reverse;
}
@keyframes result-glass-drift {
  from { transform: translate3d(-3%, -5%, 0) rotate(-24deg); }
  to { transform: translate3d(5%, 7%, 0) rotate(-13deg); }
}
.agent-run-summary--glass .agent-run-metrics > div {
  grid-column: auto;
  display: grid;
  align-content: center;
  min-width: 0;
  gap: 3px;
  padding: 11px 16px;
  border: 1px solid var(--run-glass-edge);
  border-radius: 15px;
  background: var(--run-glass);
  backdrop-filter: blur(18px) saturate(140%);
  box-shadow: inset 0 1px 0 var(--run-glass-edge), 0 4px 16px -8px var(--run-glass-shade);
}
.agent-run-summary--glass .agent-run-metrics > .agent-run-execution {
  grid-row: 1 / span 2;
  min-height: 138px;
  gap: 9px;
  padding: 14px clamp(12px, 2cqi, 24px);
  border: 0;
  background: none;
  backdrop-filter: none;
  box-shadow: none;
}
.agent-run-summary--glass .agent-run-metrics dt { font-size: 13px; color: var(--ac-text); font-weight: 650; }
.agent-run-summary--glass .agent-run-metrics dd { margin: 0; }
.agent-run-summary--glass .agent-run-metrics dt + dd { font-size: 17px; line-height: 1.42; }
.agent-run-summary--glass .agent-run-metrics .agent-run-execution dt + dd { color: var(--ac-ink); font-size: clamp(27px, 5.2cqi, 49px); letter-spacing: -.055em; font-weight: 780; }
.agent-run-status-badge { display: inline-flex; align-items: center; gap: clamp(7px, 1.5cqi, 13px); }
.agent-run-status-badge::before {
  content: '';
  width: .26em;
  height: .26em;
  margin: 0 .10em;
  flex: none;
  border-radius: 50%;
  background: var(--agent-evidence-tone, var(--ac-accent));
  box-shadow: 0 0 0 .11em color-mix(in srgb, var(--agent-evidence-tone, var(--ac-accent)) 18%, transparent);
}
.agent-run-summary--glass .agent-run-receipts dd { font-variant-numeric: tabular-nums; }
.agent-run-summary--glass .agent-run-metric-detail { font-size: 12px; color: var(--ac-text); }
.agent-run-summary--glass .agent-run-reply {
  padding: 15px 18px;
  border-radius: 17px;
  background: color-mix(in srgb, var(--ac-surface) 80%, var(--run-wash));
  box-shadow: inset 0 1px 0 var(--run-glass-edge);
}
.agent-run-summary--glass .agent-run-reply h3 { display: flex; align-items: center; gap: 8px; font-weight: 680; }
.agent-run-summary--glass .agent-run-reply h3 svg { width: 17px; height: 17px; color: var(--ac-link, var(--ac-accent)); flex: none; }
.agent-run-summary--glass :is(.agent-run-reply-text, .agent-run-reply-preview) { max-inline-size: 70ch; }

@container run-summary (max-width: 610px) {
  .agent-run-summary--glass .agent-run-metrics {
    grid-template-columns: repeat(2, minmax(0, 1fr));
    grid-template-rows: auto auto;
    gap: 8px;
    padding: 12px;
    border-radius: 20px;
    margin: 15px 0 10px;
  }
  .agent-run-summary--glass .agent-run-metrics > .agent-run-execution {
    grid-column: 1 / -1;
    grid-row: auto;
    min-height: 100px;
    gap: 3px;
    padding: 4px 9px;
  }
  .agent-run-summary--glass .agent-run-metrics > :not(.agent-run-execution) { padding: 10px; }
  .agent-run-summary--glass .agent-run-metrics dt + dd { font-size: 15px; }
  .agent-run-summary--glass .agent-run-actions { gap: 6px; width: 100%; }
  .agent-run-summary--glass .agent-run-actions :deep(:is(.el-button, .ac-action)) {
    flex: 1 1 auto;
    min-height: 44px;
    padding-inline: 8px;
    font-size: 13px;
  }
  .agent-run-summary--glass .agent-run-reply { padding: 13px; }
}
@container run-summary (max-width: 300px) {
  .agent-run-summary--glass .agent-run-actions :deep(.el-button--primary) { flex-basis: 100%; }
}
@media (prefers-reduced-motion: reduce) {
  .agent-run-summary--glass .agent-run-metrics::before,
  .agent-run-summary--glass .agent-run-metrics::after { animation: none; }
}
@media (prefers-reduced-transparency: reduce), (prefers-contrast: more) {
  .agent-run-summary--glass .agent-run-metrics > :not(.agent-run-execution) {
    background: var(--ac-surface);
    border-color: var(--ac-border-hover);
    backdrop-filter: none;
  }
}
</style>
