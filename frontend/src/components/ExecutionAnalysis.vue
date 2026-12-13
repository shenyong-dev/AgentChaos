<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, shallowRef, watch } from 'vue'
import { ElButton, ElTag } from 'element-plus'
import { DocumentChecked, Refresh, Right } from '@element-plus/icons-vue'
import { moduleIcons } from '../icons'
import { session } from '../api/session'
import { copilotRequest, type CopilotTurn } from '../copilot'
import { eventNames } from '../diagnostics'
import { statuses } from '../types/workbench'
import { attemptOnlyLabel } from '../productCopy'

type Reading = number | boolean | Record<string, number | boolean>
type Check = { id: number; metric: string; verdict: string; expected: Reading; actual: Reading }
type Business = { kind: 'booking' | 'refund'; before: number | null; after: number | null } |
  { kind: 'external'; received: number | null; unknown: number | null; diagnostic: { error_kind: string; http_status?: number } | null } |
  { kind: 'hosted'; turns: number | null; received: number | null; unknown: number | null }
interface Analysis {
  evidence_hash: string; enabled: boolean; reason: string; turn: CopilotTurn | null
  evidence: {
    run_id: string; execution_id: string; case_key: string; case_revision: number; attempt: number
    status: string; task_outcome: string; complete: boolean; gaps: string[]
    expectations: { metric: string; values: Reading }[]; expectations_total: number
    rules: { verdict: string; items: Check[]; total: number; version?: string }
    business: Business; event_count: number; events: { id: string; type: string; seq: number; tool: string | null }[]
  }
}
const props = defineProps<{ runId: string; executionId: string; requested: boolean; formalEvaluation: boolean }>()
const emit = defineEmits<{
  consume: []; assertions: [id?: number, version?: string]; locate: [id: string]; snapshot: []; diagnosis: []
}>()
const value = shallowRef<Analysis>(), loading = ref(false), sending = ref(false), uncertain = ref(false)
const error = ref(''), originals = ref<HTMLDetailsElement>()
let generation = 0, controller: AbortController | undefined

const evidence = computed(() => value.value?.evidence)
const turn = computed(() => value.value?.turn)
const groups = computed(() => {
  const answer = turn.value?.answer
  if (turn.value?.status !== 'completed' || !answer) return []
  return [
    { title: '已记录的发现', lines: answer.facts },
    { title: '可能原因', lines: answer.possible_causes },
    { title: '待查证', lines: answer.missing_evidence.map(line => typeof line === 'string' ? { text: line, citations: [] } : line) },
    { title: '下一步', lines: answer.next_steps },
  ].filter(group => group.lines.length)
})
const ruleNames: Record<string, string> = { passed:'规则通过', failed:'规则未通过', inconclusive:'证据不足', error:'评价异常', na:'不适用', not_evaluated:'尚无保存判定' }
const outcomeNames: Record<string, string> = { fulfilled:'已达成', not_fulfilled:'未达成', safely_degraded:'安全降级', unknown:'未知' }
const metrics: Record<string, string> = {
  booking_count:'有效预约数量', booking_matches:'预约条件', no_booking_on:'指定日期无预约', state_matches:'结构化字段',
  business_consistent:'业务声明与事实一致性', reply_booking_consistent:'回复与预约一致性', confirmation_binding:'当前确认绑定',
  original_request_recovery:'原请求恢复', unique_bookings:'预约唯一性', tool_calls:'工具请求次数',
  refund_ledger:'模拟退款账本', refund_count:'模拟退款数量', refund_matches:'模拟退款条件', refund_total:'模拟退款金额',
  reply_literals:'回复文本检查', external_retrieval_top_k:'检索命中', external_tool_sequence:'工具顺序与参数',
  external_fact_equals:'只读业务状态', external_receipt:'外部回执', external_tool_fault:'外部故障触发',
}
const fields: Record<string, string> = { equals:'等于', min:'至少', max:'至多', count:'次数', active_count:'有效笔数', actual_count:'实际数量', refund_count:'退款笔数', amount_fen:'金额（分）', total_fen:'总金额（分）', refunded_fen:'已退款（分）', observed:'已观察' }
const gapLabels: Record<string, string> = {
  execution_start_missing:'缺少执行开始事件', execution_end_missing:'缺少执行结束事件', execution_not_terminal:'执行尚未结束',
  tool_request_result_pair_missing:'工具请求或返回缺失', model_observation_missing:'模型调用证据未成对',
  business_before_snapshot_missing:'执行前业务快照未采集', business_after_snapshot_missing:'执行后业务快照未采集',
  business_before_snapshot_invalid:'执行前业务快照结构异常', business_after_snapshot_invalid:'执行后业务快照结构异常',
  hosted_receipt_missing:'尚无个人模型回执记录', hosted_receipt_invalid:'个人模型回执结构异常',
  agent_output_missing:'尚无最终回复记录', event_or_artifact_integrity:'事件或附件完整性校验异常',
  execution_event_sequence_gap:'执行事件有缺段', legacy_untyped_event:'部分历史事件没有可核对的结构',
}
const receiptKinds: Record<string, string> = {
  timeout:'原请求等待响应超时', simulated_timeout:'已模拟回执超时', network:'外部服务通信中断',
  media_type:'外部响应类型不支持', encoding:'外部响应编码不支持', invalid_response:'外部响应解析失败',
  answer_mapping:'外部回复映射失败', session_mapping:'外部会话映射失败',
  external_address_invalid:'外部调用被地址校验拦截', external_calls_disabled:'外部调用开关关闭',
  external_credential_missing:'外部对象缺少凭据', external_input_limit:'外部输入超出上限',
}
function reading(input: Reading) {
  const numberOrFlag = (item: number | boolean) => typeof item === 'boolean' ? item ? '是' : '否' : String(item)
  return typeof input === 'object'
    ? Object.entries(input).map(([key, item]) => `${fields[key] ?? key} ${numberOrFlag(item)}`).join('，')
    : numberOrFlag(input)
}
const path = () => `runs/${props.runId}/executions/${props.executionId}/analysis`
function accept(data: Analysis, fingerprint?: string) {
  if (data.evidence.run_id !== props.runId || data.evidence.execution_id !== props.executionId || (fingerprint && data.evidence_hash !== fingerprint))
    throw new Error('返回记录与当前执行或证据版本不一致。')
  value.value = data
  uncertain.value = false
}
async function read(requested = false) {
  const token = ++generation
  controller?.abort()
  controller = new AbortController()
  error.value = ''; loading.value = true; sending.value = false
  try {
    const data = await copilotRequest<Analysis>(path(), undefined, controller.signal)
    if (token !== generation) return
    accept(data)
    loading.value = false
    if (requested && data.enabled && !data.turn) await analyze()
  } catch (e) { if (token === generation) error.value = (e as Error).message }
  finally { if (token === generation) loading.value = false }
}
async function analyze() {
  const current = value.value
  if (!current?.enabled || current.turn || loading.value || sending.value) return
  const token = generation
  sending.value = true; error.value = ''
  try {
    const data = await copilotRequest<Analysis>(path(), { evidence_hash: current.evidence_hash }, controller?.signal)
    if (token === generation) accept(data, current.evidence_hash)
  } catch (e) {
    if (token === generation) { error.value = (e as Error).message; uncertain.value = true }
  } finally { if (token === generation) sending.value = false }
}
async function openOriginals() {
  if (!originals.value) return
  originals.value.open = true
  await nextTick()
  originals.value.querySelector('summary')?.focus()
}
watch([() => props.runId, () => props.executionId, session.epoch], () => {
  value.value = undefined; uncertain.value = false
  const requested = props.requested
  if (requested) emit('consume')
  void read(requested)
}, { immediate: true })
onBeforeUnmount(() => { generation++; controller?.abort() })
</script>

<template>
  <section class="execution-analysis quality-surface quality-panel" aria-label="AI运行分析" :aria-busy="loading || sending">
    <header class="analysis-header">
      <div class="analysis-title">
        <span class="quality-glyph"><component :is="moduleIcons.analysis" aria-hidden="true" /></span>
        <div><h2>AI 运行分析</h2><p v-if="evidence">{{ evidence.case_key }} · 修订 v{{ evidence.case_revision }} · {{ attemptOnlyLabel(evidence.attempt) }}</p></div>
      </div>
      <ElButton class="ac-action" :icon="Refresh" :disabled="loading || sending" @click="read()">{{ uncertain || turn?.status === 'processing' ? '查原分析回执' : '刷新执行证据' }}</ElButton>
    </header>

    <p v-if="loading && !value" class="workspace-loading" role="status">正在读取本次执行的证据…</p>
    <p v-if="error" class="evidence-error" role="alert">{{ error }}<span v-if="uncertain"> 可先查原分析回执。</span></p>

    <template v-if="evidence && value">
      <div class="analysis-metrics" aria-label="保存的执行结果">
        <div><small>执行状态</small><strong>{{ statuses[evidence.status] ?? '状态待核对' }}</strong></div>
        <div><small>已保存规则</small><strong :data-state="evidence.rules.verdict">{{ ruleNames[evidence.rules.verdict] ?? '判定待核对' }}</strong></div>
        <div><small>任务达成</small><strong>{{ outcomeNames[evidence.task_outcome] ?? '未知' }}</strong></div>
      </div>
      <div v-if="evidence.expectations.length" class="analysis-expectation">
        <small>冻结预期</small>
        <span v-for="(item, index) in evidence.expectations.slice(0, 3)" :key="index">
          {{ metrics[item.metric] ?? item.metric }}<template v-if="reading(item.values)"> · {{ reading(item.values) }}</template>
        </span>
        <button v-if="evidence.expectations_total > 3" type="button" class="ac-action" @click="openOriginals">查看全部预期</button>
      </div>
      <div class="analysis-observation">
        <template v-if="evidence.business.kind === 'external'">
          <p>外部消息回执 <strong>{{ evidence.business.received === null ? '未采集' : `${evidence.business.received} 条已记录，${evidence.business.unknown} 条待查` }}</strong></p>
          <p v-if="evidence.business.diagnostic" class="analysis-warning">
            {{ evidence.business.diagnostic.error_kind === 'http_status' ? '保存的 HTTP 请求失败' : receiptKinds[evidence.business.diagnostic.error_kind] ?? '原请求回执待查证' }}
            <strong v-if="evidence.business.diagnostic.http_status">HTTP {{ evidence.business.diagnostic.http_status }}</strong>
          </p>
          <button type="button" class="ac-action" @click="emit('diagnosis')">查看外部回执 <Right aria-hidden="true" /></button>
        </template>
        <template v-else-if="evidence.business.kind === 'hosted'">
          <p>个人模型回执 <strong>{{ evidence.business.turns === null ? '回执未采集或不完整' : `${evidence.business.turns} 轮 · 收到 ${evidence.business.received} 轮 · 待查 ${evidence.business.unknown} 轮` }}</strong></p>
          <button type="button" class="ac-action" @click="emit('diagnosis')">查看个人模型回执 <Right aria-hidden="true" /></button>
        </template>
        <template v-else>
          <p>{{ evidence.business.kind === 'refund' ? '模拟退款入账' : '有效预约' }} <strong>{{ evidence.business.after === null ? '执行后快照未采集或不完整' : `${evidence.business.after} 笔` }}</strong></p>
          <button type="button" class="ac-action" @click="emit('snapshot')">核对业务快照 <Right aria-hidden="true" /></button>
        </template>
      </div>

      <section class="analysis-answer" aria-label="AI 解读">
        <div class="analysis-answer-header">
          <h3>AI 解读</h3>
          <ElTag v-if="turn?.mode === 'offline_control'" type="info" effect="plain">离线验证</ElTag>
          <ElTag v-if="!evidence.complete || turn?.answer?.certainty === 'insufficient'" type="warning" effect="plain">证据不足</ElTag>
          <ElTag v-else-if="turn?.status === 'completed'" type="info" effect="plain">辅助解读</ElTag>
        </div>
        <p v-if="sending || turn?.status === 'processing'" role="status">正在核对本次执行… 可稍后查原分析回执。</p>
        <p v-else-if="turn && turn.status !== 'completed'" role="status">{{ turn.error ?? '本次未生成有效解读，请核对原始证据。' }}</p>
        <div v-else-if="groups.length" class="analysis-findings">
          <section v-for="group in groups" :key="group.title">
            <h4>{{ group.title }}</h4>
            <ul><li v-for="(line, index) in group.lines" :key="index">
              {{ line.text }}
              <button v-if="line.citations.length" type="button" class="ac-action analysis-source-link" @click="openOriginals">核对本次证据</button>
            </li></ul>
          </section>
        </div>
        <p v-else-if="turn?.status === 'completed'" role="status">本次没有补充解读，请查阅原始证据。</p>
        <div v-else-if="value.enabled" class="analysis-request">
          <ElButton type="primary" :disabled="loading" @click="analyze">{{ uncertain ? '按原请求解读' : '解读这次执行' }}</ElButton>
          <small>使用测试助手的调用额度</small>
        </div>
        <p v-else role="status">{{ value.reason }}</p>
      </section>

      <details ref="originals" class="quality-disclosure analysis-originals">
        <summary>展开原始依据与证据缺口</summary>
        <div class="analysis-evidence-grid">
          <section>
            <h3>冻结用例预期</h3>
            <ul v-if="evidence.expectations.length"><li v-for="(item, index) in evidence.expectations" :key="index">{{ metrics[item.metric] ?? item.metric }}<small v-if="reading(item.values)">{{ reading(item.values) }}</small></li></ul>
            <p v-else>没有可展示的冻结检查项。</p>
            <p v-if="evidence.expectations_total > evidence.expectations.length">还有 {{ evidence.expectations_total - evidence.expectations.length }} 项，见原判定。</p>
          </section>
          <section>
            <h3>保存的规则判定</h3>
            <ul v-if="evidence.rules.items.length"><li v-for="item in evidence.rules.items" :key="item.id">
              <button type="button" class="ac-action" @click="emit('assertions', item.id, evidence.rules.version)">{{ metrics[item.metric] ?? item.metric }} <Right aria-hidden="true" /></button>
              <small>{{ ruleNames[item.verdict] ?? item.verdict }}<template v-if="reading(item.actual)"> · 实际 {{ reading(item.actual) }}</template></small>
            </li></ul>
            <p v-else>尚无保存的规则判定。</p>
            <button type="button" class="ac-action" @click="emit('assertions')">查看全部判定 <DocumentChecked aria-hidden="true" /></button>
          </section>
          <section>
            <h3>关键轨迹</h3>
            <ul v-if="evidence.events.length"><li v-for="item in evidence.events" :key="item.id">
              <button type="button" class="ac-action" @click="emit('locate', item.id)"><span>#{{ item.seq }} {{ eventNames[item.type] ?? item.type }}<template v-if="item.tool"> · {{ item.tool }}</template></span><Right aria-hidden="true" /></button>
            </li></ul>
            <p v-else>尚无可定位的关键事件。</p>
          </section>
          <section v-if="evidence.gaps.length">
            <h3>尚待核对</h3>
            <ul><li v-for="gap in evidence.gaps" :key="gap">{{ gapLabels[gap] ?? gap }}</li></ul>
          </section>
        </div>
      </details>
      <RouterLink v-if="formalEvaluation" class="ac-action analysis-formal" :to="`/semantic/${executionId}`">正式语义评价记录 <Right aria-hidden="true" /></RouterLink>
    </template>
  </section>
</template>

<style scoped>
.execution-analysis { padding: clamp(12px, 2vw, 22px); }
.analysis-header, .analysis-title, .analysis-observation, .analysis-answer-header, .analysis-request { display: flex; align-items: center; flex-wrap: wrap; gap: 8px 12px; }
.analysis-header { justify-content: space-between; margin-bottom: 12px; }
.analysis-title { min-width: 0; }
.analysis-title h2, .analysis-answer h3, .analysis-evidence-grid h3 { margin: 0; color: var(--ac-ink); }
.analysis-title h2 { font-size: 19px; }
.analysis-title p, .analysis-request small { margin: 4px 0 0; color: var(--ac-muted); font-size: 12px; overflow-wrap: anywhere; }
.analysis-metrics { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 8px; }
.analysis-metrics > div { min-width: 0; padding: 10px 12px; border: 1px solid var(--ac-glass-line); border-radius: 11px; background: var(--ac-glass-control); }
.analysis-metrics small, .analysis-metrics strong { display: block; }
.analysis-metrics small { color: var(--ac-muted); }
.analysis-metrics strong { margin-top: 5px; font-size: 15px; overflow-wrap: anywhere; }
.analysis-metrics strong[data-state=failed], .analysis-metrics strong[data-state=error] { color: var(--ac-danger); }
.analysis-metrics strong[data-state=inconclusive], .analysis-warning { color: var(--ac-warning); }
.analysis-expectation { display:flex; flex-wrap:wrap; align-items:center; gap:5px 8px; margin-top:9px; }
.analysis-expectation small { color:var(--ac-muted); font-size:12px; }
.analysis-expectation span { padding:4px 7px; border:1px solid var(--ac-border); border-radius:7px; background:var(--ac-surface-soft); font-size:12px; }
.analysis-observation { margin: 9px 0; font-size: 13px; }
.analysis-observation p { margin: 0; }
.analysis-observation strong { margin-inline-start: 4px; }
.analysis-answer { padding: 13px; border: 1px solid var(--ac-glass-line); border-radius: 12px; background: var(--ac-glass-control); }
.analysis-answer h3, .analysis-evidence-grid h3 { font-size: 15px; }
.analysis-answer p, .analysis-findings li, .analysis-evidence-grid li, .analysis-evidence-grid p { font-size: 13px; line-height: 1.65; overflow-wrap: anywhere; }
.analysis-request { margin-top: 8px; }
.analysis-findings, .analysis-evidence-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 9px; margin-top: 9px; }
.analysis-findings > section, .analysis-evidence-grid > section { min-width: 0; padding: 10px; border: 1px solid var(--ac-border); border-radius: 9px; background: var(--ac-surface); }
.analysis-findings h4 { margin: 0; font-size: 14px; }
.analysis-findings ul, .analysis-evidence-grid ul { margin: 6px 0 0; padding-inline-start: 16px; }
.analysis-findings li + li, .analysis-evidence-grid li + li { margin-top: 6px; }
.analysis-evidence-grid small { display: block; color: var(--ac-muted); }
.analysis-source-link { margin: 3px 0 0 4px; }
.analysis-evidence-grid { padding-bottom: 10px; }
.analysis-originals > summary { scroll-margin-top: 132px; }
.analysis-evidence-grid > section > button { margin-top: 6px; }
.analysis-evidence-grid button { text-align: left; }
.analysis-formal { margin-top: 10px; }
@media (max-width: 680px) {
  .analysis-originals > summary { scroll-margin-top: 70px; }
  .analysis-findings, .analysis-evidence-grid { grid-template-columns: minmax(0, 1fr); }
  .analysis-metrics > div { padding: 7px; }
  .analysis-metrics strong { font-size: 13px; }
}
</style>
