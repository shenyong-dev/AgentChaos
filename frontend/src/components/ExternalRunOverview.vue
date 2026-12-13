<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import RunExecutionPicker from './RunExecutionPicker.vue'
import { ElButton } from 'element-plus'
import { ChevronDown } from '@lucide/vue'
import { workspace, workspacePost } from '../api/workspace'
import { moduleIcons } from '../icons'
import { externalFaultNames } from '../types/workbench'
import { simulatedFaultLabels } from '../types/fault-pairs'
import type { RunSnapshot, TraceFact } from '../types/evidence'
import RunJourney from './RunJourney.vue'
import { focusedStep, receiptEvent, type EvidenceStep } from '../runJourney'
import AgentRunSummary from './AgentRunSummary.vue'
const props = defineProps<{ snapshot: RunSnapshot; facts: TraceFact[]; executionId?: string; diagnosis: boolean; refresh: () => Promise<void>; showAnalysis?: boolean }>()
const emit = defineEmits<{ execution: [id: string]; assertions: []; trace: []; locate: [id: string]; diagnose: [id: string]; analysis: [id: string]; receiptPending: [execution?: string] }>()
const selected = computed(() => props.snapshot.executions.find(e => e.execution_id === props.executionId) ?? props.snapshot.executions[0])
const busy = ref(false), error = ref(''), lookupMessage = ref('')
const reconciled = ref(new Map<string, unknown>())
let lookupGeneration = 0
const record = (value: unknown) => value && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, unknown> : {}
const mapped = computed(() => props.snapshot.manifest && 'external_fault' in props.snapshot.manifest)
const fault = computed(() => props.snapshot.manifest?.external_fault)
const source = computed(() => props.snapshot.manifest?.workflow?.source_run_id)
const evidence = computed(() => record(record(selected.value?.output).external_evidence))
const transport = computed(() => record(evidence.value.transport))
const mediaTypes = new Set(['application/json', 'application/problem+json', 'application/octet-stream',
  'application/xml', 'text/event-stream', 'text/html', 'text/plain'])
const failedResponses: Record<string, string> = {
  encoding: '响应编码不支持', media_type: '响应类型不支持', invalid_response: '响应解析失败',
  answer_mapping: '回复字段映射失败', session_mapping: '会话字段映射失败',
  external_address_invalid: '调用被拦截', external_calls_disabled: '调用被拦截',
  external_credential_missing: '调用缺少凭据', external_input_limit: '请求超出大小上限',
}
function requestFailure(value: unknown, id: string) {
  const { status, request_id, reason, http_status, content_type, error_kind, code } = record(value)
  if ((status !== 'unknown' && status !== 'receipt_timeout' && status !== 'simulated_no_request') || request_id !== id) return
  const noRequest = status === 'simulated_no_request' || error_kind === 'simulated_429' || error_kind === 'simulated_503'
  const httpStatus = !noRequest && typeof http_status === 'number' && Number.isInteger(http_status) && http_status >= 100 && http_status <= 599
    ? http_status : undefined
  const kind = typeof error_kind === 'string' ? error_kind
    : code === 'external_response_mapping' ? 'answer_mapping' : code === 'external_session_mapping' ? 'session_mapping' : undefined
  const failed = httpStatus !== undefined && httpStatus !== 200 ? 'HTTP 响应失败'
    : kind && Object.hasOwn(failedResponses, kind) ? failedResponses[kind] : undefined
  return {
    label: (kind && simulatedFaultLabels[kind]) || failed || (status === 'receipt_timeout' ? '平台模拟回执缺失'
      : kind === 'timeout' ? '等待响应超时' : kind === 'network' ? '外部服务通信中断' : undefined),
    tone: failed ? 'danger' : 'warning',
    noRequest,
    reason: typeof reason === 'string' ? reason : undefined,
    httpStatus,
    contentType: typeof content_type === 'string' && mediaTypes.has(content_type) ? content_type : undefined,
  }
}
function failureFor(intent: Record<string, unknown>, id: string) {
  return requestFailure(intent.transport_error, id) ?? requestFailure(transport.value, id)
}
const rounds = computed(() => Array.isArray(evidence.value.rounds) ? evidence.value.rounds.map(record) : [])
const business = computed(() => record(evidence.value.business))
const lateFacts = computed(() => Object.entries(record(record(selected.value?.timing).external_readback_checks)))
const toolsFor = (item: Record<string, unknown>) => {
  const trace = record(item.trace)
  return Array.isArray(trace.tools) ? trace.tools.map(record) : []
}
const savedIntents = computed(() => record(record(selected.value?.timing).external_intents))
const intents = computed(() => Object.fromEntries(Object.entries(savedIntents.value).map(([id, value]) => {
  const intent = record(value)
  return [id, intent.state !== 'received' && reconciled.value.has(id)
    ? { ...intent, state: 'received', late: true, response: reconciled.value.get(id) }
    : intent]
})))
const turns = computed(() => Object.entries(intents.value).flatMap(([id, value]) => {
  const intent = record(value), request = record(intent.request), input = record(request.data)
  if (request.operation !== 'execute' || typeof input.text !== 'string' ||
    typeof input.expected_revision !== 'number' || !Number.isSafeInteger(input.expected_revision) || input.expected_revision < 0 ||
    request.request_id !== id) return []
  const received = intent.state === 'received'
  const response = received ? record(intent.response) : {}
  const state = typeof response.state === 'string' ? response.state : undefined
  const late = received && intent.late === true
  const failure = failureFor(intent, id)
  const label = failure?.noRequest ? '仅本地模拟' : received
    ? state === 'failed' ? '远端失败' : late ? '补录回执' : (state && remoteStates[state]) || '已收到回执'
    : terminal.value ? '回执待查明' : '等待回执'
  return [{ id, revision: input.expected_revision, input: input.text, received, late, state, label,
    answer: typeof response.assistant_text === 'string' ? response.assistant_text : null,
    failure }]
}).sort((a, b) => a.revision - b.revision))
const reply = computed(() => {
  const answer = record(selected.value?.output).assistant_text
  if (typeof answer === 'string' && answer.trim()) return { label: '已保存的回答', text: answer }
  const last = turns.value.filter(turn => turn.received && turn.answer?.trim()).at(-1)
  return last?.answer ? { id: last.id, label: last.late ? '最近一轮回答（补录）' : '最近一轮回答', text: last.answer } : null
})
const executionStatus = computed(() => selected.value?.status ?? '')
const terminalLookup = computed(() => ['error', 'cancelled', 'inconclusive'].includes(executionStatus.value) ||
  (mapped.value && executionStatus.value === 'failed'))
const terminal = computed(() => terminalLookup.value || ['passed', 'failed', 'skipped'].includes(executionStatus.value))
const pending = computed(() => Object.entries(intents.value).some(([id, value]) =>
  record(value).state !== 'received' && !failureFor(record(value), id)?.noRequest))
const receipts = computed(() => {
  const total = turns.value.length
  const received = turns.value.filter(turn => turn.received).length
  const failed = turns.value.filter(turn => turn.failure?.tone === 'danger' || turn.state === 'failed').length
  const late = turns.value.filter(turn => turn.late).length
  const detail = [total ? '已收回执 / 已记录轮次' : '没有已记录的对话请求']
  if (late) detail.push(`${late} 轮为补录回执`)
  if (failed) detail.push(`${failed} 轮有明确异常`)
  const simulated = turns.value.filter(turn => turn.failure?.noRequest).length
  if (simulated) detail.push(`${simulated} 轮仅本地模拟`)
  const waiting = turns.value.filter(turn => !turn.received && !turn.failure?.noRequest && turn.failure?.tone !== 'danger').length
  if (waiting) detail.push(`${waiting} 轮${terminal.value ? '待查明' : '等待回执'}`)
  return { label: '对话回执', value: total ? `${received} / ${total} 轮` : '尚无记录', detail: detail.join(' · ') }
})
const remoteStates: Record<string, string> = {
  completed: '已回复', waiting_input: '等待输入', failed: '远端失败', cancelled: '远端取消', working: '远端处理中',
}
const cancellationStates: Record<string, string> = {
  requested: '远端已受理取消', confirmed: '远端已确认取消', already_terminal: '远端任务此前已结束', not_supported: '远端未支持取消',
}
const requests = computed(() => {
  const dialogue = Object.entries(intents.value).map(([id, value]) => {
    const item = record(value), envelope = record(item.request)
    const operation = envelope.operation
    const revision = record(envelope.data).expected_revision
    const round = typeof revision === 'number' && Number.isSafeInteger(revision) && revision >= 0 ? revision + 1 : undefined
    const received = item.state === 'received'
    const state = record(item.response).state
    return {
      id, received, late: received && item.late === true, cancellation: false, value: savedIntents.value[id],
      remoteFailed: received && state === 'failed',
      failure: operation === 'execute' && envelope.request_id === id ? failureFor(item, id) : undefined,
      rank: operation === 'prepare' ? 0 : round ?? Number.MAX_SAFE_INTEGER,
      title: operation === 'prepare' ? '准备会话' : round ? `第 ${round} 轮消息` : '外部请求',
      result: operation === 'prepare' && record(item.response).ready === true ? '会话已就绪'
        : typeof state === 'string' ? remoteStates[state] : '',
    }
  }).sort((a, b) => a.rank - b.rank)
  const cancellations = Object.entries(record(record(selected.value?.timing).external_cancellations)).map(([id, value]) => {
    const item = record(value), state = record(item.response).status
    return { id, value, title: '取消请求', received: item.state === 'received', late: false, cancellation: true,
      remoteFailed: false, failure: undefined, result: typeof state === 'string' ? cancellationStates[state] : '' }
  })
  return [...dialogue, ...cancellations].map(request => ({
    ...request,
    tone: request.failure?.noRequest ? 'warning' : request.remoteFailed || request.failure?.tone === 'danger' ? 'danger'
      : request.received ? 'success' : terminal.value ? 'warning' : undefined,
  } as const))
})
const chosen = ref<string>()
const steps = computed<(EvidenceStep & { request: typeof requests.value[number] })[]>(() => {
  const execution = selected.value
  if (!execution) return []
  const byId = new Map(turns.value.map(t => [t.id, t]))
  return requests.value.map(r => {
    const turn = byId.get(r.id)
    const label = r.failure?.noRequest ? '仅本地模拟' : r.late ? '补录回执' : r.received ? '已收回执'
      : r.cancellation && terminal.value ? '取消回执未知' : terminal.value ? '回执待查明' : '等待回执'
    return {
      request: r, id: r.id, title: r.title, label, tone: r.tone, input: turn?.input, answer: turn?.answer,
      answerLabel: reply.value?.id === r.id ? reply.value.label : undefined,
      note: r.failure?.label ?? (r.remoteFailed ? '远端返回失败状态。' : undefined),
      meta: [r.result, r.failure?.contentType].filter(Boolean).join(' · '),
      eventId: receiptEvent(props.facts, execution.execution_id, execution.attempt, r.id),
    }
  })
})
const awaiting = computed(() => requests.value.filter(request => !request.received && !request.failure?.noRequest).length)
const receivedCount = computed(() => requests.value.filter(request => request.received).length)
const selectedAnswer = computed(() => {
  const step = focusedStep(steps.value, chosen.value)
  return reply.value?.id && reply.value.id !== step?.id ? undefined : step?.answer
})
watch([() => props.snapshot.run_id, () => selected.value?.execution_id, () => selected.value?.attempt, workspace.authorization], () => {
  chosen.value = undefined
  lookupGeneration++
  busy.value = false; error.value = ''; lookupMessage.value = ''
  reconciled.value.clear()
}, { flush: 'sync' })
watch(() => terminal.value && turns.value.some(turn => !turn.received && !turn.failure?.noRequest && turn.failure?.tone !== 'danger')
  ? selected.value?.execution_id : undefined, execution => emit('receiptPending', execution), { immediate: true })
onBeforeUnmount(() => { lookupGeneration++; emit('receiptPending', undefined) })
async function lookup() {
  const id = selected.value?.execution_id, identity = workspace.authorization.value
  if (!id || !identity || busy.value || !terminalLookup.value || !pending.value) return
  const current = ++lookupGeneration
  busy.value = true; error.value = ''; lookupMessage.value = ''
  try {
    const result = await workspacePost<{ items: { request_id: string; status: string; response?: unknown }[] }>(`/runs/${props.snapshot.run_id}/executions/${id}/external-receipt`, {}, identity)
    if (current !== lookupGeneration) return
    const items = result.items.filter(item => Object.hasOwn(savedIntents.value, item.request_id))
    const found = items.filter(item => item.status === 'received' && item.response && typeof item.response === 'object')
    for (const item of found) {
      reconciled.value.set(item.request_id, item.response)
    }
    const received = found.length
    const facts = items.filter(item => item.status === 'fact_observed').length
    const unresolved = items.length - received - facts
    lookupMessage.value = facts ? `已查到 ${facts} 条原请求的业务状态。`
      : received ? `已查到 ${received} 条原回执${unresolved ? `，${unresolved} 条仍待查明` : ''}。`
      : pending.value ? '原回执仍待查明。' : '当前没有待查证的原回执。'
    await props.refresh()
  } catch (e) { if (current === lookupGeneration) error.value = (e as Error).message }
  finally { if (current === lookupGeneration) busy.value = false }
}
</script>
<template>
  <div class="agent-run-view external-overview">
    <RunExecutionPicker v-if="selected" :rows="snapshot.executions" :current="selected" label="选择外部执行" @select="emit('execution', $event)">
      <RouterLink v-if="mapped && snapshot.status === 'completed' && !fault" class="ac-action" :to="{ path: '/workbench', query: { source: snapshot.run_id, action: 'copy', external_fault: 'response_timeout' } }">复制为回执超时组 →</RouterLink>
      <RouterLink v-if="mapped && snapshot.status === 'completed' && fault && source" class="ac-action" :to="{ path: '/reports', query: { tab: 'compare', mode: 'fault', run: source, peer: snapshot.run_id } }">与来源运行对照 →</RouterLink>
    </RunExecutionPicker>
    <AgentRunSummary v-if="selected && !diagnosis" :execution="selected" source="接入 Agent · 外部服务" :receipts="receipts" :reply="reply" :selected-answer="selectedAnswer">
      <template #actions>
        <ElButton v-if="!pending || !terminalLookup" class="ac-action" @click="emit('diagnose', selected.execution_id)">查看请求链路</ElButton>
        <ElButton v-if="pending && terminalLookup" type="primary" @click="emit('diagnose', selected.execution_id)">前往链路诊断</ElButton>
        <ElButton :type="pending && terminalLookup ? 'default' : 'primary'" @click="emit('assertions')">{{ mapped ? '查看证据判定' : '查看文本判定' }}</ElButton>
        <ElButton v-if="showAnalysis" class="ac-action" title="按需使用测试助手额度" @click="emit('analysis', selected.execution_id)">解读这次执行</ElButton>
        <RouterLink v-if="['completed','cancelled','failed'].includes(snapshot.status)" class="ac-action" :to="`/reports?run=${snapshot.run_id}`">打开运行报告</RouterLink>
      </template>
      <template #journey>
        <RunJourney v-if="steps.length" :key="selected.execution_id + selected.attempt" :steps="steps" title="外部请求顺序" :initial="chosen"
          @select="chosen = $event" @locate="emit('locate', $event)" />
      </template>
      <details v-if="turns.length" :key="selected.execution_id" class="agent-run-disclosure external-dialogue">
        <summary><span class="agent-run-disclosure-label">查看多轮对话 <small>{{ turns.length }} 轮</small><ChevronDown aria-hidden="true" /></span></summary>
        <ol class="external-turns" aria-label="多轮对话">
          <li v-for="turn in turns" :key="turn.id" class="external-turn">
            <header><h3>第 {{ turn.revision + 1 }} 轮</h3>
              <span class="receipt-state" :data-tone="turn.received && turn.state === 'failed' ? 'danger' : !turn.received && terminal ? 'warning' : undefined">
                {{ turn.label }}
              </span>
            </header>
            <dl>
              <div><dt>测试消息</dt><dd>{{ turn.input }}</dd></div>
              <div v-if="turn.received"><dt>外部回答</dt><dd>{{ turn.answer || '回执未附回答文本' }}</dd></div>
            </dl>
            <div v-if="turn.failure" class="receipt-diagnosis" :data-tone="turn.failure.tone">
              <strong v-if="turn.failure.label">{{ turn.received ? '原请求 · ' : '' }}{{ turn.failure.label }}</strong>
              <code v-if="turn.failure.httpStatus !== undefined">HTTP {{ turn.failure.httpStatus }}</code>
              <p v-if="turn.failure.reason">{{ turn.failure.reason }}</p>
            </div>
          </li>
        </ol>
      </details>
      <section v-if="mapped && rounds.length" class="observations">
        <h3>本次证据</h3>
        <p v-if="fault" class="evidence-note">{{ externalFaultNames[fault] }}故障组</p>
        <div class="observation-grid">
          <div>
            <h4>检索来源</h4>
            <ul v-if="rounds.some(round => Array.isArray(round.documents))">
              <template v-for="round in rounds" :key="String(round.turn)">
                <li v-if="Array.isArray(round.documents)">第 {{ round.turn }} 轮 · {{ round.documents.join('、') || '返回空列表' }}</li>
              </template>
            </ul>
            <p v-else>本次无可用检索来源。</p>
          </div>
          <div>
            <h4>工具调用 <small>OpenTelemetry</small></h4>
            <ul v-if="rounds.some(round => toolsFor(round).length)">
              <template v-for="round in rounds" :key="String(round.turn)">
                <li v-for="(tool, index) in toolsFor(round)" :key="index">第 {{ round.turn }} 轮 · {{ tool.name }}<span v-if="tool.status === 'error'"> · 工具失败</span></li>
              </template>
            </ul>
            <p v-else>本次无可用工具轨迹。</p>
          </div>
        </div>
        <details v-if="Object.keys(business).length" class="business-evidence">
          <summary>只读业务快照</summary>
          <div class="observation-grid">
            <div v-for="stage in ['before','after']" :key="stage">
              <h4>{{ stage === 'before' ? '调用前' : '调用后' }}</h4>
              <pre v-if="record(business[stage]).status === 'observed'">{{ JSON.stringify(record(business[stage]).data, null, 2) }}</pre>
              <p v-else>{{ record(business[stage]).reason ?? '无可用证据' }}</p>
            </div>
          </div>
        </details>
      </section>
    </AgentRunSummary>
    <section v-else-if="selected" class="agent-run-panel ac-material-card" aria-labelledby="external-requests-title">
      <header class="agent-run-heading">
        <div class="agent-run-heading-main">
          <span class="agent-run-heading-icon"><component :is="moduleIcons.diagnosis" aria-hidden="true" /></span>
          <div>
            <h2 id="external-requests-title">请求与回执</h2>
            <p v-if="requests.length">{{ receivedCount }} 条已收回执<span v-if="awaiting"> · {{ awaiting }} 条尚无回执</span></p>
          </div>
        </div>
        <div class="agent-run-actions">
          <ElButton v-if="pending && terminalLookup" type="primary" :loading="busy" @click="lookup">{{ mapped ? '查证原请求' : '查证原回执' }}</ElButton>
          <ElButton class="ac-action" @click="emit('trace')">查看调用轨迹</ElButton>
        </div>
      </header>
      <p v-if="error" role="alert" class="evidence-error">{{ error }}</p>
      <p v-if="lookupMessage" class="agent-run-muted" role="status">{{ lookupMessage }}</p>
      <details v-if="lateFacts.length" class="business-evidence">
        <summary>补录的业务查证</summary>
        <pre>{{ JSON.stringify(Object.fromEntries(lateFacts), null, 2) }}</pre>
      </details>
      <dl v-if="requests.length" class="request-stats" aria-label="外部请求统计">
        <div><dt>请求记录</dt><dd>{{ requests.length }}</dd></div>
        <div><dt>收到回执</dt><dd>{{ receivedCount }}</dd></div>
        <div><dt>未收回执</dt><dd>{{ awaiting }}</dd></div>
        <div><dt>仅本地模拟</dt><dd>{{ requests.filter(r => r.failure?.noRequest).length }}</dd></div>
      </dl>
      <RunJourney v-if="steps.length" class="request-list" :key="selected.execution_id + selected.attempt" :steps="steps" title="外部请求阶段" diagnosis
        :initial="chosen" @select="chosen = $event" @locate="emit('locate', $event)">
        <template #badges="{ step: { request } }">
          <span v-if="request.failure?.httpStatus !== undefined" class="agent-run-state" :data-tone="request.failure.tone">HTTP {{ request.failure.httpStatus }}</span>
          <span v-if="request.failure?.label && request.failure.label !== 'HTTP 响应失败'" class="agent-run-state" :data-tone="request.failure.tone">{{ request.failure.label }}</span>
          <span v-if="request.result" class="agent-run-state" :data-tone="request.remoteFailed ? 'danger' : undefined">{{ request.result }}</span>
        </template>
        <template #technical="{ step: { request } }">
          <dl>
            <div><dt>{{ request.cancellation ? '取消请求 ID' : '请求 ID' }}</dt><dd><code>{{ request.id }}</code></dd></div>
            <div v-if="request.failure?.contentType"><dt>响应类型</dt><dd><code>{{ request.failure.contentType }}</code></dd></div>
          </dl>
          <p v-if="request.failure?.reason" class="request-reason">{{ request.failure.reason }}</p>
          <pre tabindex="0" aria-label="请求与回执原始记录">{{ JSON.stringify({ original: request.value, reconciliation: reconciled.get(request.id) }, null, 2) }}</pre>
        </template>
      </RunJourney>
      <p v-else class="agent-run-muted">尚无已记录的外部请求。</p>
    </section>
    <p v-else class="agent-run-panel agent-run-muted">尚无可查看的执行。</p>
  </div>
</template>
<style scoped>
.external-dialogue { margin-top:12px; }
.external-dialogue small { color:var(--ac-muted); font-size:12px; font-weight:400; }
.external-turns { list-style:none; padding:0; margin:6px 0 0; display:grid; gap:10px; }
.external-turn { border:1px solid var(--el-border-color-light); border-radius:10px; overflow:hidden; }
.external-turn header { display:flex; align-items:center; justify-content:space-between; gap:12px; background:var(--ac-glass-control); padding:10px 16px; }
.external-turn h3 { margin:0; font-size:15px; }
.external-turn header span, .external-turn dt { color:var(--el-text-color-secondary); font-size:13px; }
.external-turn dl { display:grid; grid-template-columns:repeat(2, minmax(0, 1fr)); margin:0; }
.external-turn dl > div { padding:12px 16px; }
.external-turn dl > div + div { border-inline-start:1px solid var(--el-border-color-light); }
.external-turn dl > div:last-child:not(:only-child) { background:var(--ac-surface-soft); }
.external-turn dl > div:only-child { grid-column:1 / -1; }
.external-turn dd { margin:5px 0 0; line-height:1.7; white-space:pre-wrap; overflow-wrap:anywhere; }
.external-overview summary { cursor:pointer; }
.external-overview pre { white-space:pre-wrap; overflow-wrap:anywhere; max-height:480px; overflow:auto; }
.observations { margin-top:24px; border-top:1px solid var(--el-border-color-light); padding-top:16px; }
.observations h3, .observations h4 { margin:0 0 8px; }
.observation-grid { display:grid; gap:12px; grid-template-columns:repeat(2, minmax(0, 1fr)); margin-block:12px; }
.observation-grid > div { padding:12px; background:var(--el-fill-color-light); border-radius:8px; min-width:0; overflow-wrap:anywhere; }
.observation-grid ul { margin:0; padding-inline-start:1.25em; }
.observation-grid p { margin:0; color:var(--el-text-color-secondary); }
.observations small, .evidence-note { color:var(--el-text-color-secondary); font-size:13px; }
.business-evidence { margin-top:12px; border-top:1px solid var(--el-border-color-light); padding-top:12px; }
.external-turn .receipt-state[data-tone="danger"], .receipt-diagnosis[data-tone="danger"] strong { color:var(--ac-danger); font-weight:600; }
.external-turn .receipt-state[data-tone="warning"], .receipt-diagnosis[data-tone="warning"] strong { color:var(--ac-warning); font-weight:600; }
.receipt-diagnosis { padding:10px 16px; border-top:1px solid var(--el-border-color-light); background:var(--el-fill-color-light); font-size:13px; overflow-wrap:anywhere; }
.receipt-diagnosis[data-tone=danger] { background:var(--el-color-danger-light-9); }
.receipt-diagnosis[data-tone=warning] { background:var(--el-color-warning-light-9); }
.receipt-diagnosis code { margin-inline-start:8px; }
.receipt-diagnosis p { margin:4px 0 0; line-height:1.6; }
.request-list dl { display:flex; flex-wrap:wrap; gap:8px 24px; margin:0; font-size:13px; }
.request-reason { margin:12px 0 0; overflow-wrap:anywhere; }
.request-list dd { margin:4px 0 0; overflow-wrap:anywhere; }
.request-list pre { margin:12px 0 0; padding:12px; background:var(--el-fill-color-light); border-radius:6px; }
@media(max-width:760px) { .business-evidence summary { min-height:44px; } }
@media(max-width:540px) {
  .observation-grid { grid-template-columns:minmax(0,1fr); }
  .external-turn dl { grid-template-columns:minmax(0, 1fr); }
  .external-turn dl > div + div { border-inline-start:0; border-top:1px solid var(--el-border-color-light); }
}
</style>
