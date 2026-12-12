<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { ElButton } from 'element-plus'
import { ChevronDown } from '@lucide/vue'
import { hostedErrors, hostedRequest, hostedStatus, type HostedChat, type HostedTurn } from '../api/hostedAgents'
import { workspace } from '../api/workspace'
import { moduleIcons } from '../icons'
import type { RunSnapshot } from '../types/evidence'
import { statuses } from '../types/workbench'
import AgentRunSummary from './AgentRunSummary.vue'

const props = defineProps<{ snapshot: RunSnapshot; executionId: string; diagnosis: boolean }>()
const emit = defineEmits<{ execution: [id: string]; assertions: []; trace: []; diagnose: [id: string] }>()
const read = ref<HostedChat | null>(), busy = ref(false), error = ref('')
const item = computed(() => props.snapshot.executions.find(e => e.execution_id === props.executionId) ?? props.snapshot.executions[0])
const output = computed(() => item.value?.output as { assistant_text?: string | null; hosted_receipt?: { turns?: HostedTurn[]; code?: string } } | undefined)
const savedTurns = computed(() => output.value?.hosted_receipt?.turns ?? [])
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
  const last = savedTurns.value.filter(turn => turn.status === 'received' && turn.reply?.trim()).at(-1)
  return last?.reply ? { label: last.finish === 'length' ? '最近一轮回复（已截断）' : '最近一轮回复', text: last.reply } : null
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
  if (turn.status === 'failed') return 'danger'
  if (turn.status === 'unknown' || turn.status === 'pending' || turn.finish === 'length') return 'warning'
  return turn.status === 'received' ? 'success' : undefined
}
function turnLabel(turn: HostedTurn) {
  if (turn.not_sent) return '请求未发送'
  if (turn.finish === 'length') return '回复截断'
  return hostedStatus[turn.status] ?? '状态待核对'
}

let generation = 0
watch([() => props.snapshot.run_id, () => item.value?.execution_id, () => item.value?.attempt, workspace.authorization], () => {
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
    <div v-if="item" class="agent-run-toolbar ac-material-card">
      <label>查看执行
        <select :value="item.execution_id" aria-label="查看执行" @change="emit('execution', ($event.target as HTMLSelectElement).value)">
          <option v-for="row in snapshot.executions" :key="row.execution_id" :value="row.execution_id">
            {{ row.case_key ?? row.execution_id.slice(0, 8) }}{{ row.repeat_no == null ? '' : ` · 第 ${row.repeat_no} 次` }} · {{ statuses[row.status] ?? row.status }}
          </option>
        </select>
      </label>
      <ul v-if="!diagnosis && snapshot.executions.length > 1" class="hosted-run-counts" aria-label="执行分布" role="list">
        <li v-for="[status, count] in totals" :key="status" class="agent-run-state">{{ statuses[status] ?? status }} {{ count }}</li>
      </ul>
    </div>

    <AgentRunSummary v-if="item && !diagnosis" glass :execution="item" source="自建 Agent · 个人模型账户计费" :receipts="receipts" :reply="reply">
      <template #actions>
        <ElButton type="primary" @click="emit('diagnose', item.execution_id)">前往链路诊断</ElButton>
        <ElButton class="ac-action" @click="emit('assertions')">查看规则判定</ElButton>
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
      <ol v-if="turns.length" :key="item.execution_id" class="agent-run-timeline" aria-label="模型请求阶段">
        <li v-for="(turn, index) in turns" :key="turn.request_id" :data-tone="turnTone(turn)">
          <details :open="turn.request_id === issues[0]?.request_id">
            <summary>
              <span class="agent-run-stage-title">第 {{ index + 1 }} 轮模型请求</span>
              <span class="agent-run-state">{{ turnLabel(turn) }}</span>
              <ChevronDown class="agent-run-stage-chevron" aria-hidden="true" />
            </summary>
            <div class="agent-run-stage-detail">
              <p v-if="turn.code" class="hosted-run-note">{{ hostedErrors[turn.code] ?? turn.code }}</p>
              <dl class="hosted-run-inspector">
                <div><dt>原请求标识</dt><dd><code>{{ turn.request_id }}</code></dd></div>
                <div><dt>用量</dt><dd>{{ turn.usage ? `输入 ${turn.usage.input_tokens} · 输出 ${turn.usage.output_tokens} Token` : turn.not_sent ? '请求未发送' : '模型商用量未返回' }}</dd></div>
                <div><dt>测试输入</dt><dd>{{ turn.user }}</dd></div>
                <div v-if="turn.reply"><dt>模型回复</dt><dd>{{ turn.reply }}</dd></div>
              </dl>
            </div>
          </details>
        </li>
      </ol>
    </section>
    <p v-else class="agent-run-panel agent-run-muted">尚无可查看的执行。</p>
  </div>
</template>

<style scoped>
.hosted-run-counts { display: flex; flex-wrap: wrap; gap: 6px; list-style: none; align-self: center; padding: 0; margin: 0; }
.hosted-run-note { margin: 10px 0 0; padding: 8px 10px; border-radius: 8px; background: var(--ac-surface-soft); color: var(--agent-evidence-tone, var(--ac-text)); font-size: 13px; overflow-wrap: anywhere; }
.agent-run-stage-detail .hosted-run-note { margin: 0 0 10px; background: var(--ac-surface); }
.hosted-run-inspector { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px 16px; }
.hosted-run-inspector dd { white-space: pre-wrap; }
@media (max-width: 580px) {
  .hosted-run-inspector { grid-template-columns: minmax(0, 1fr); }
}
</style>
