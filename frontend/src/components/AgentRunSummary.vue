<script setup lang="ts">
import { computed } from 'vue'
import { Activity, ChartNoAxesCombined, MessagesSquare, ShieldCheck } from '@lucide/vue'
import type { RunSnapshot } from '../types/evidence'
import { statuses } from '../types/workbench'
import RunReply from './RunReply.vue'
import '../agent-run-evidence.css'

const props = defineProps<{
  execution: RunSnapshot['executions'][number]
  source: string
  selectedAnswer?: string | null
  receipts: { label: string; value: string; detail: string }
  reply: { label: string; text: string } | null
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
</script>

<template>
  <section class="agent-run-panel ac-material-card" aria-labelledby="agent-run-result-title">
    <header class="agent-run-heading">
      <div class="agent-run-heading-main">
        <span class="agent-run-heading-icon"><ChartNoAxesCombined aria-hidden="true" /></span>
        <div><h2 id="agent-run-result-title">执行结果</h2><p>{{ source }}</p></div>
      </div>
      <div class="agent-run-actions"><slot name="actions" /></div>
    </header>
    <dl class="agent-run-metrics" aria-label="执行结果摘要">
      <div :data-tone="resultTone(execution.status)">
        <dt><Activity aria-hidden="true" />执行状态</dt>
        <dd>{{ statuses[execution.status] ?? '状态待核对' }}</dd>
      </div>
      <div :data-tone="resultTone(verdict)">
        <dt><ShieldCheck aria-hidden="true" />规则判定</dt>
        <dd>{{ verdict ? verdictLabels[verdict] ?? '判定待核对' : '尚无保存判定' }}</dd>
      </div>
      <div>
        <dt><MessagesSquare aria-hidden="true" />{{ receipts.label }}</dt>
        <dd>{{ receipts.value }}</dd>
        <dd class="agent-run-metric-detail">{{ receipts.detail }}</dd>
      </div>
    </dl>
    <slot name="journey" />
    <section v-if="!reply || reply.text !== selectedAnswer" class="agent-run-reply" :key="execution.execution_id" aria-labelledby="agent-run-reply-title">
      <h3 id="agent-run-reply-title">{{ reply?.label ?? '回答预览' }}</h3>
      <RunReply v-if="reply" :text="reply.text" />
      <p v-else class="agent-run-muted">尚无可预览的回答。</p>
    </section>
    <slot />
  </section>
</template>
