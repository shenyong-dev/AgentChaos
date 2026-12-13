<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import RunExecutionPicker from './RunExecutionPicker.vue'
import { ElButton } from 'element-plus'
import RunJourney from './RunJourney.vue'
import { focusedStep, receiptEvent, type EvidenceStep } from '../runJourney'
import { hostedErrors, hostedRequest, hostedStatus, type HostedChat, type HostedTurn } from '../api/hostedAgents'
import { workspace } from '../api/workspace'
import { moduleIcons } from '../icons'
import type { RunSnapshot, TraceFact } from '../types/evidence'
import { statuses } from '../types/workbench'
import AgentRunSummary from './AgentRunSummary.vue'

const props = defineProps<{ snapshot: RunSnapshot; facts: TraceFact[]; executionId: string; diagnosis: boolean }>()
const emit = defineEmits<{ execution: [id: string]; assertions: []; trace: []; locate: [id: string]; diagnose: [id: string] }>()
const read = ref<HostedChat | null>(), busy = ref(false), error = ref('')
const item = computed(() => props.snapshot.executions.find(e => e.execution_id === props.executionId) ?? props.snapshot.executions[0])
const output = computed(() => item.value?.output as { assistant_text?: string | null; hosted_receipt?: { turns?: HostedTurn[]; code?: string } } | undefined)
const savedTurns = computed(() => output.value?.hosted_receipt?.turns ?? [])
const fault = computed(() => props.snapshot.manifest?.external_fault)
const sourceRun = computed(() => props.snapshot.manifest?.workflow?.source_run_id)
const turns = computed(() => read.value?.turns.length ? read.value.turns : savedTurns.value)
const code = computed(() => {
  const executionError = item.value?.error as { category?: string; code?: string } | null | undefined
  return output.value?.hosted_receipt?.code ?? (executionError?.category === 'evaluation' ? undefined : executionError?.code)
})
const totals = computed(() => {
  const counts = new Map<string, number>()
  for (const execution of props.snapshot.executions) counts.set(execution.status, (counts.get(execution.status) ?? 0) + 1)
  return [...counts]
})
const receipts = computed(() => {
  const total = savedTurns.value.length
  const received = savedTurns.value.filter(turn => turn.status === 'received').length
  return { label: '模型回复', value: total ? `${received} / ${total} 轮` : '尚无记录', detail: total ? '收到回复 / 已记录轮次' : '没有已保存的模型回执' }
})
const reply = computed(() => {
  if (output.value?.assistant_text?.trim()) return { label: '已保存的回答', text: output.value.assistant_text }
  const turn = savedTurns.value.filter(t => t.status === 'received' && t.reply?.trim()).at(-1)
  const last = turn ? savedTurns.value.indexOf(turn) : -1
  return turn?.reply ? { id: turn.request_id, label: `第 ${last + 1} 轮回复${turn.finish === 'length' ? '（已截断）' : ''}`, text: turn.reply } : null
})
const issues = computed(() => turns.value.filter(turn => turn.status !== 'received' || turn.finish === 'length'))
const note = computed(() => {
  const value = code.value
  if (!value || turns.value.some(turn => turn.code === value)) return
  if (value === 'hosted_receipt_unknown' && read.value?.turns.length) {
    const unresolved = savedTurns.value.filter(turn => turn.status === 'unknown' || turn.status === 'pending')
    if (unresolved.length && unresolved.every(saved => read.value?.turns.some(turn =>
      turn.request_id === saved.request_id && (turn.status === 'received' || turn.status === 'failed')))) return
  }
  return hostedErrors[value] ?? value
})

function turnTone(turn: HostedTurn) {
  if (turn.not_sent || turn.status === 'failed') return 'danger'
  if (turn.status === 'unknown' || turn.status === 'pending' || turn.finish === 'length') return 'warning'
  return turn.status === 'received' ? 'success' : undefined
}
function turnLabel(turn: HostedTurn) {
  if (turn.not_sent) return '请求未发送'
  if (turn.finish === 'length') return '回复截断'
  return hostedStatus[turn.status] ?? '状态待核对'
}

const chosen = ref<string>()
const modelCalls = computed(() => turns.value.every(t => t.provider_requests != null && Number.isSafeInteger(t.provider_requests) && t.provider_requests >= 0)
  ? turns.value.reduce((n, t) => n + t.provider_requests!, 0) : '未完整记录')
const steps = computed<EvidenceStep[]>(() => {
  const execution = item.value
  if (!execution) return []
  // Verification refreshes the inspector only. The overview always represents the saved run.
  const rows = props.diagnosis ? turns.value : savedTurns.value
  return rows.map((turn, i) => ({
    id: turn.request_id, title: `第 ${i + 1} 轮模型请求`, compactTitle: `第 ${i + 1} 轮`, label: turnLabel(turn), tone: turnTone(turn),
    input: turn.user, answer: turn.reply,
    answerLabel: reply.value?.id === turn.request_id ? reply.value.label : undefined,
    note: turn.code ? hostedErrors[turn.code] ?? turn.code
      : turn.finish === 'length' ? '回复达到长度上限，内容可能不完整。' : undefined,
    meta: [turn.provider_requests != null ? `${turn.provider_requests} 次模型请求` : null,
      turn.usage ? `输入 ${turn.usage.input_tokens} · 输出 ${turn.usage.output_tokens} Token` :
        turn.not_sent ? null : '模型商用量未返回',
      turn.tool_calls?.length ? `${turn.tool_calls.length} 次工具调用` : null,
    ].filter(Boolean).join(' · '),
    eventId: receiptEvent(props.facts, execution.execution_id, execution.attempt, turn.request_id),
  }))
})

let generation = 0
const selectedAnswer = computed(() => {
  const step = focusedStep(steps.value, chosen.value)
  return reply.value?.id && reply.value.id !== step?.id ? undefined : step?.answer
})
watch([() => props.snapshot.run_id, () => item.value?.execution_id, () => item.value?.attempt, workspace.authorization], () => {
  chosen.value = undefined
  generation++
  read.value = undefined
  error.value = ''
  busy.value = false
}, { flush: 'sync' })
onBeforeUnmount(() => generation++)
async function verify() {
  const id = item.value?.execution_id
  if (!props.diagnosis || !id || !workspace.authorization.value || busy.value) return
  const token = ++generation
  busy.value = true; error.value = ''
  try {
    const value = await hostedRequest<HostedChat | null>(`/runs/${props.snapshot.run_id}/executions/${id}/receipt`)
    if (token === generation) read.value = value
  } catch (e) { if (token === generation) error.value = (e as Error).message }
  finally { if (token === generation) busy.value = false }
}
</script>

<template>
  <div class="agent-run-view">
    <RunExecutionPicker v-if="item" :rows="snapshot.executions" :current="item" label="查看执行" @select="emit('execution', $event)">
      <RouterLink v-if="snapshot.status === 'completed' && fault && sourceRun" class="ac-action"
        :to="{ path: '/reports', query: { tab: 'compare', mode: 'fault', run: sourceRun, peer: snapshot.run_id } }">
        与来源运行对照 →
      </RouterLink>
      <ul v-if="!diagnosis && snapshot.executions.length > 1" class="hosted-run-counts" aria-label="执行分布" role="list">
        <li v-for="[status, count] in totals" :key="status" class="agent-run-state">{{ statuses[status] ?? status }} {{ count }}</li>
      </ul>
    </RunExecutionPicker>

    <AgentRunSummary v-if="item && !diagnosis" :execution="item" source="自建 Agent · 个人模型账户计费" :receipts="receipts" :reply="reply" :selected-answer="selectedAnswer">
      <template #actions>
        <ElButton type="primary" @click="emit('diagnose', item.execution_id)">前往链路诊断</ElButton>
        <ElButton class="ac-action" @click="emit('assertions')">查看规则判定</ElButton>
        <RouterLink v-if="['completed','cancelled','failed'].includes(snapshot.status)" class="ac-action" :to="`/reports?run=${snapshot.run_id}`">打开运行报告</RouterLink>
      </template>
      <template #journey>
        <RunJourney v-if="steps.length" :key="item.execution_id + item.attempt" :steps="steps" title="模型回复轮次" :initial="chosen"
          @select="chosen = $event" @locate="emit('locate', $event)" />
        <p v-else-if="note" class="hosted-run-note" role="status">{{ note }}</p>
      </template>
    </AgentRunSummary>

    <section v-else-if="item" class="agent-run-panel ac-material-card" aria-labelledby="hosted-receipts-heading">
      <header class="agent-run-heading">
        <div class="agent-run-heading-main">
          <span class="agent-run-heading-icon"><component :is="moduleIcons.diagnosis" aria-hidden="true" /></span>
          <div>
            <h2 id="hosted-receipts-heading">模型请求链路</h2>
            <p v-if="turns.length">{{ turns.length }} 轮已记录<span v-if="issues.length"> · {{ issues.length }} 轮需核对</span></p>
            <p v-else>个人模型回执</p>
          </div>
        </div>
        <div class="agent-run-actions">
          <ElButton type="primary" :loading="busy" @click="verify">查证原模型回执</ElButton>
          <ElButton class="ac-action" @click="emit('trace')">查看调用轨迹</ElButton>
        </div>
      </header>
      <p v-if="error" class="evidence-error" role="alert">{{ error }}</p>
      <p v-if="note" class="hosted-run-note" :data-tone="item.status === 'error' ? 'danger' : 'warning'" role="status">{{ note }}</p>
      <p v-if="read !== undefined" class="agent-run-muted" role="status">{{ read?.turns.length ? '已读取原会话的最新记录。规则判定采用执行结束时保存的证据。' : '未查到此执行的原模型回执。' }}</p>
      <p v-else-if="!turns.length" class="agent-run-muted">当前快照没有已保存的模型回执。</p>
      <dl v-if="turns.length" class="request-stats" aria-label="模型请求统计">
        <div><dt>模型请求次数</dt><dd>{{ modelCalls }}</dd></div>
        <div><dt>收到回复</dt><dd>{{ turns.filter(t => t.status === 'received').length }} 轮</dd></div>
        <div><dt>未发送</dt><dd>{{ turns.filter(t => t.not_sent).length }} 轮</dd></div>
        <div><dt>等待或未知</dt><dd>{{ turns.filter(t => ['pending', 'unknown'].includes(t.status)).length }} 轮</dd></div>
      </dl>
      <RunJourney v-if="steps.length" :key="item.execution_id + item.attempt" :steps="steps" title="模型请求阶段" diagnosis expand-issue
        :initial="chosen" @select="chosen = $event" @locate="emit('locate', $event)">
        <template #technical="{ step }">
          <dl class="hosted-run-inspector">
            <div><dt>原请求标识</dt><dd><code>{{ step.id }}</code></dd></div>
            <div><dt>用量</dt><dd>{{ step.meta }}</dd></div>
          </dl>
        </template>
      </RunJourney>
    </section>
    <p v-else class="agent-run-panel agent-run-muted">尚无可查看的执行。</p>
  </div>
</template>

<style scoped>
.hosted-run-counts { display: flex; flex-wrap: wrap; gap: 6px; list-style: none; align-self: center; padding: 0; margin: 0; }
.hosted-run-note { margin: 10px 0 0; padding: 8px 10px; border-radius: 8px; background: var(--ac-surface-soft); color: var(--agent-evidence-tone, var(--ac-text)); font-size: 13px; overflow-wrap: anywhere; }
.hosted-run-inspector { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px 16px; }
.hosted-run-inspector dd { white-space: pre-wrap; }
@media (max-width: 580px) {
  .hosted-run-inspector { grid-template-columns: minmax(0, 1fr); }
}
</style>
