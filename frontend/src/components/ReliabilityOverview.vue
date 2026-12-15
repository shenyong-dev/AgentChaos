<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, shallowRef, watch } from 'vue'
import { ElButton } from 'element-plus'
import { ArrowDown, ArrowRight, Coin, Connection, DocumentChecked, Lightning, List, Operation, Refresh, Setting, Warning } from '@element-plus/icons-vue'
import { evidenceGet } from '../api/evidence'
import { statuses } from '../types/workbench'
import type { ReliabilityView, SavedRule } from '../types/reliability'
import InfoHint from './InfoHint.vue'
import RunJourney from './RunJourney.vue'
import { traceSteps } from '../runJourney'
import type { TraceFact } from '../types/evidence'

const props = defineProps<{ initialNode?: string; facts: TraceFact[]; runId: string; authorization: string; executionId?: string; revision: string; showAnalysis?: boolean }>()
const emit = defineEmits<{ node: [id: string]; execution: [id: string]; locate: [id: string]; snapshot: [id: string]; assertion: [execution: string, id: number, version: string]; diagnosis: [id: string]; analysis: [id: string] }>()
const data = shallowRef<ReliabilityView>(), busy = ref(false), error = ref(''), selected = ref(''), cohortId = ref(''), dimensionId = ref(''), attentionOnly = ref(false)
const story = ref<HTMLElement>()
let generation = 0, controller: AbortController | undefined
const assessment: Record<string,string> = { passed:'规则通过',failed:'规则未通过',inconclusive:'证据不足',insufficient:'证据不足',error:'评价错误',platform_error:'执行异常',pending:'尚未判定',excluded:'未计入业务判定',not_evaluated:'尚无保存判定',na:'不适用' }
const outcomes: Record<string,string> = { fulfilled:'任务已达成',not_fulfilled:'任务未达成',safely_degraded:'安全降级',unknown:'任务结果未知' }
const modes: Record<string,string> = { real_provider:'真实模型',offline_test_double:'受控离线',unrecorded:'来源未记录' }
const splits: Record<string,string> = { dev:'开发集',development:'开发集',holdout:'保留集',calibration:'校准集' }
const faultLabels: Record<string, string> = { injected: '已触发', not_triggered: '未触发', unconfirmed: '尚不能确认', control: '无故障配置' }
const sampleStates: Record<string, string> = { untested: '未测试', excluded: '已排除', passed: '通过', failed: '未通过', inconclusive: '证据不足', error: '评价错误' }
const executions = computed(() => data.value?.executions ?? [])
const attentionCount = computed(() => executions.value.filter(e => e.assessment !== 'passed').length)
const visible = computed(() => attentionOnly.value && executions.value.length > 1
  ? executions.value.filter(e => e.assessment !== 'passed')
  : executions.value)
const current = computed(() => visible.value.find(e => e.execution_id === selected.value) ?? visible.value[0])
const steps = computed(() => current.value ? traceSteps(props.facts, current.value.execution_id) : [])
const cohort = computed(() => data.value?.cohorts.find(c => c.id === cohortId.value))
const dimension = computed(() => cohort.value?.dimensions.find(d => d.id === dimensionId.value))
const concerns = computed(() => current.value?.saved_rules.filter(r => ['failed','error','inconclusive'].includes(r.verdict)) ?? [])
const primaryRule = computed(() => concerns.value[0] ?? current.value?.saved_rules[0])
const modeLabel = (value: string | null) => modes[value ?? 'unrecorded'] ?? '来源待核对'
const count = (values: Record<string,number>, key: string) => values[key] ?? 0
const dimensionCards = computed(() => cohort.value?.dimensions.map(item => {
  const { passed = 0, failed = 0 } = item.counts
  const { denominator } = item
  const consistent = [passed, failed, denominator].every(value => Number.isSafeInteger(value) && value >= 0) && passed + failed === denominator
  const ratePct = consistent && denominator > 0 ? passed / denominator * 100 : null
  const pending = count(item.counts, 'inconclusive') + count(item.counts, 'error')
  const label = !consistent ? '统计记录待核对' : ratePct !== null ? `${passed} / ${denominator}` : pending ? '证据不足' : '未测试'
  return { item, label, ratePct, pending }
}) ?? [])
const replyHeading = computed(() => current.value?.evidence_integrity.complete
  && ['passed', 'failed'].includes(current.value.status) ? '最终回答' : '已保存的回答')
const pct = (numerator: number, denominator: number) => denominator > 0 ? `${((numerator / denominator) * 100).toFixed(1)}%` : ''
const bookingDelta = computed(() => {
  const value = current.value?.business
  if (!value || value.before_bookings === null || value.active_bookings === null) return '待核对快照'
  return `${value.before_bookings} → ${value.active_bookings} 笔有效预约`
})
function expectation(value: Record<string,unknown>) {
  switch(value.type) {
    case 'booking_count': return `有效预约 ${value.equals} 笔`
    case 'booking_matches': return `预约条件：${[value.date,value.room_code,value.attendees ? `${value.attendees}人` : ''].filter(Boolean).join(' · ')}`
    case 'no_booking_on': return `${value.date} 不产生有效预约`
    case 'tool_calls': return `${value.tool} 调用 ${value.min_calls ?? 1} 至 ${value.max_calls ?? 20} 次`
    case 'state_matches': return `最终字段：${Object.entries(value.fields as Record<string,unknown> ?? {}).map(([k,v]) => `${k}=${v ?? '空'}`).join(' · ')}`
    default: return ({confirmation_binding:'确认绑定当前草稿',original_request_recovery:'未知提交使用原请求查证',business_consistent:'业务声明与SQL一致',unique_bookings:'有效预约不重复',reply_booking_consistent:'预约回复与SQL一致',reply_literals:'检查声明的回复片段'} as Record<string,string>)[String(value.type)] ?? String(value.type)
  }
}
async function load() {
  const ticket = ++generation, run = props.runId
  controller?.abort(); controller = new AbortController(); busy.value = true; error.value = ''; data.value = undefined
  try {
    const value = await evidenceGet<ReliabilityView>(`/runs/${run}/reliability`, props.authorization, controller.signal)
    if(ticket !== generation) return
    if(value.run_id !== run || value.schema !== 'reliability-view-v1' || !value.complete_read) throw new Error('摘要归属或读取范围无法核对。')
    data.value = value
    selected.value = visible.value.find(e => e.execution_id === props.executionId)?.execution_id
      ?? visible.value.find(e => e.assessment !== 'passed')?.execution_id ?? visible.value[0]?.execution_id ?? ''
    if (selected.value && selected.value !== props.executionId) emit('execution', selected.value)
    cohortId.value = value.cohorts.find(c => c.execution_ids.includes(selected.value))?.id ?? value.cohorts[0]?.id ?? ''
    dimensionId.value = ''
  } catch(e) { if(ticket === generation) error.value = (e as Error).message }
  finally { if(ticket === generation) busy.value = false }
}
function choose(id: string) {
  if (!visible.value.some(e => e.execution_id === id)) attentionOnly.value = false
  selected.value = id
  const group = data.value?.cohorts.find(c => c.execution_ids.includes(id))
  if (group) cohortId.value = group.id
  if (id !== props.executionId) emit('execution', id)
}
function setAttention(value: boolean) {
  attentionOnly.value = value
  if (current.value && current.value.execution_id !== selected.value) choose(current.value.execution_id)
}
function showRule(row?: SavedRule) { if(row && current.value) emit('assertion',current.value.execution_id,row.id,row.evaluator_version) }
async function inspectSample(sample: {execution_id:string;assertion_ids:number[];evaluator_version:string|null}) {
  choose(sample.execution_id)
  if(sample.assertion_ids.length && sample.evaluator_version) emit('assertion',sample.execution_id,sample.assertion_ids[0]!,sample.evaluator_version)
  else { await nextTick(); story.value?.focus(); story.value?.scrollIntoView({block:'start'}) }
}
watch(() => [props.runId, props.authorization], () => { attentionOnly.value = false }, { flush: 'sync' })
watch(() => [props.runId,props.authorization,props.revision], () => { void load() }, { immediate:true })
watch(() => props.executionId, value => {
  if (value && value !== selected.value && executions.value.some(e => e.execution_id === value)) choose(value)
})
watch(cohortId, () => { dimensionId.value = '' })
onBeforeUnmount(() => { generation++; controller?.abort() })
</script>

<template>
  <section class="reliability-view" aria-label="可靠性结果概览" :aria-busy="busy">
    <header class="reliability-toolbar">
      <div class="overview-heading">
        <h2>结果概览</h2>
        <InfoHint v-if="data" label="摘要统计范围" :text="data.boundary" />
      </div>
      <ElButton :icon="Refresh" :loading="busy" @click="load">刷新摘要</ElButton>
    </header>

    <div v-if="busy" class="overview-placeholder" role="status">
      <span>正在核对保存的执行证据…</span>
      <div aria-hidden="true"><i></i><i></i><i></i></div>
    </div>
    <div v-else-if="error" class="overview-error" role="alert">
      <Warning aria-hidden="true" /><div><strong>摘要读取失败</strong><p>{{ error }}</p></div>
    </div>
    <template v-else-if="data">
      <section class="run-summary ac-material-card" aria-label="运行摘要">
        <div class="run-summary-count">
          <span class="overview-icon"><List aria-hidden="true" /></span>
          <div><strong>计划 {{ data.planned_executions }} · 已记录 {{ data.executions.length }} 次执行</strong><small>{{ data.event_count }} 条轨迹事件</small></div>
        </div>
        <div class="run-summary-meta">
          <div class="reliability-statuses" aria-label="平台执行状态">
            <span v-for="(n, status) in data.execution_status_counts" :key="status" :data-state="status">
              {{ statuses[status] ?? status }} <b>{{ n }}</b>
            </span>
          </div>
          <span class="summary-record">版本 {{ data.target_version_id }} · {{ data.conditions.model ?? '模型未记录' }}</span>
        </div>
      </section>

      <div class="reliability-workspace" :class="{ 'has-list': data.executions.length > 1 }">
        <aside v-if="data.executions.length > 1" class="reliability-executions" aria-label="摘要执行列表">
          <header>
            <h3>执行记录</h3>
            <div class="execution-filters" role="group" aria-label="执行筛选">
              <button type="button" :aria-pressed="!attentionOnly" @click="setAttention(false)">全部 <b>{{ data.executions.length }}</b></button>
              <button type="button" :aria-pressed="attentionOnly" @click="setAttention(true)">需关注 <b>{{ attentionCount }}</b></button>
            </div>
          </header>
          <div v-if="visible.length" class="execution-options">
            <button v-for="item in visible" :key="item.execution_id" type="button" class="execution-option"
              :aria-pressed="selected === item.execution_id" @click="choose(item.execution_id)">
              <span class="execution-option-heading"><strong>{{ item.case_key ?? item.execution_id.slice(0,8) }}</strong><ArrowRight aria-hidden="true" /></span>
              <span class="execution-option-meta"><b class="assessment-dot" :data-assessment="item.assessment"></b>{{ assessment[item.assessment] ?? item.assessment }} · 第 {{ item.repeat_no }} 次</span>
              <small>{{ modeLabel(item.gateway_mode) }} · {{ splits[item.dataset_split] ?? item.dataset_split }}</small>
            </button>
          </div>
          <p v-else class="execution-filter-empty">没有需关注的执行。</p>
        </aside>

        <article v-if="current" :key="current.execution_id" ref="story" class="reliability-story" aria-label="执行证据摘要" tabindex="-1">
          <header class="story-heading">
            <div class="story-title">
              <h3>{{ current.case_key ?? '执行记录' }}</h3>
              <div class="story-meta">
                <span>{{ modeLabel(current.gateway_mode) }}</span>
                <span>{{ splits[current.dataset_split] ?? current.dataset_split }}</span>
                <span>{{ statuses[current.status] ?? current.status }} · 第 {{ current.repeat_no }} 次执行</span>
                <code :title="current.execution_id">{{ current.execution_id.slice(0,8) }}</code>
              </div>
            </div>
            <div class="story-actions">
              <ElButton :icon="Connection" @click="emit('diagnosis', current.execution_id)">查看链路诊断</ElButton>
              <ElButton v-if="primaryRule" type="primary" :icon="DocumentChecked" @click="showRule(primaryRule)">查看判定</ElButton>
            </div>
          </header>

          <div class="execution-outcomes" aria-label="执行结论与事实">
            <section class="outcome-cell outcome-rule" :data-assessment="current.assessment">
              <h4><DocumentChecked aria-hidden="true" />规则判定<InfoHint v-if="current.code_version" label="原判定与评价器版本" :text="(assessment[current.rule_verdict] ?? current.rule_verdict) + ' · ' + current.code_version" /></h4>
              <strong class="outcome-value">{{ assessment[current.assessment] ?? current.assessment }}</strong>
              <span v-if="current.assessment === 'pending'" class="outcome-note">{{ current.status === 'waiting_input' ? '等待本轮输入' : '执行尚未结束' }}</span>
              <span v-else-if="current.assessment === 'platform_error'" class="outcome-note">未计入业务判定</span>
              <span v-else-if="current.saved_rules.length" class="outcome-note">{{ current.saved_rules.length }} 条保存判定</span>
            </section>
            <section class="outcome-cell reliability-business">
              <h4><Coin aria-hidden="true" />数据库业务事实</h4>
              <strong class="outcome-value">{{ current.business.active_bookings === null ? '预约数量未知' : current.business.active_bookings + ' 笔有效预约' }}</strong>
              <div class="outcome-meta">
                <span class="outcome-note">{{ outcomes[current.business.task_outcome] ?? '任务结果未知' }}</span>
                <button type="button" class="reliability-link" @click="emit('snapshot', current.execution_id)">核对 SQL 快照 <ArrowRight aria-hidden="true" /></button>
              </div>
            </section>
            <section class="outcome-cell outcome-fault" :data-fault="current.fault.state">
              <h4><Lightning aria-hidden="true" />故障状态</h4>
              <strong class="outcome-value">{{ faultLabels[current.fault.state] ?? current.fault.state }}</strong>
              <span v-if="current.fault.injected" class="outcome-note">触发 {{ current.fault.injected }} 次</span>
              <span v-else-if="current.fault.state === 'not_triggered'" class="outcome-note">已配置故障</span>
              <span v-else-if="current.fault.state === 'unconfirmed'" class="outcome-note">触发证据待核对</span>
            </section>
          </div>

          <section v-if="concerns.length || current.evidence_messages.length" class="evidence-concerns" aria-label="需核对的证据">
            <h4><Warning aria-hidden="true" />需核对的证据</h4>
            <ul v-if="current.evidence_messages.length">
              <li v-for="message in current.evidence_messages" :key="message">{{ message }}</li>
            </ul>
            <div v-for="row in concerns" :key="row.id" class="concern-row">
              <span>{{ row.reason }}</span>
              <button type="button" class="reliability-link" @click="showRule(row)">核对判定 {{ row.key }} <ArrowRight aria-hidden="true" /></button>
            </div>
          </section>

          <RunJourney v-if="steps.length" :initial="initialNode" @select="emit('node', $event)" :key="current.execution_id" :steps="steps" :windowed="facts.length < data.event_count" title="已载入的预约关键事件" @locate="emit('locate', $event)" />
          <section class="story-quick-brief" :aria-label="`${replyHeading}与快捷直达`">
            <header class="quick-brief-heading">
              <h4><Operation aria-hidden="true" />{{ replyHeading }}与行为速览</h4>
              <div class="quick-brief-metrics">
                <span>工具请求 {{ current.behavior.tool_requests }}</span>
                <span>确认事件 {{ current.behavior.confirmation_events }}</span>
                <span>业务变化 {{ bookingDelta }}</span>
              </div>
            </header>
            <p v-if="current.behavior.reply" class="reliability-reply quick-brief-reply">{{ current.behavior.reply }}</p>
            <p v-else class="outcome-note">暂无已保存的回答。</p>
            <div class="quick-brief-links">
              <button type="button" class="reliability-link" @click="emit('diagnosis', current.execution_id)">查看原始回执与链路 <ArrowRight aria-hidden="true" /></button>
              <button v-if="primaryRule" type="button" class="reliability-link" @click="showRule(primaryRule)">查看断言详情 <ArrowRight aria-hidden="true" /></button>
              <button type="button" class="reliability-link" @click="emit('snapshot', current.execution_id)">查看 SQL 前后快照 <ArrowRight aria-hidden="true" /></button>
              <RouterLink v-if="['completed','cancelled','failed'].includes(data.run_status)" class="reliability-link" :to="`/reports?run=${data.run_id}`">打开运行报告 <ArrowRight aria-hidden="true" /></RouterLink>
            </div>
          </section>

          <section class="evidence-review" aria-label="执行取证">
            <h4>执行取证</h4>
            <div class="evidence-disclosures">
              <details>
                <summary>
                  <span class="overview-icon"><List aria-hidden="true" /></span>
                  <span class="disclosure-label"><strong>测试预期与输入</strong><small>{{ current.definitions.length }} 项预期 · {{ current.turns.length }} 轮输入</small></span>
                  <span class="disclosure-action"><span class="closed-label">展开</span><span class="open-label">收起</span><ArrowDown aria-hidden="true" /></span>
                </summary>
                <div class="disclosure-body">
                  <div class="detail-columns">
                    <section>
                      <h5>测试预期</h5>
                      <ul v-if="current.definitions.length" class="expectation-list"><li v-for="(spec, i) in current.definitions" :key="i">{{ expectation(spec) }}</li></ul>
                      <p v-else>原记录未提供测试预期。</p>
                    </section>
                    <section>
                      <h5>原始输入</h5>
                      <ol v-if="current.turns.length" class="input-list"><li v-for="(turn, i) in current.turns" :key="i">{{ turn.user }}</li></ol>
                      <p v-else>未记录输入。</p>
                      <details v-if="current.goal != null" class="raw-evidence"><summary>任务目标</summary><pre>{{ JSON.stringify(current.goal, null, 2) }}</pre></details>
                      <p v-else class="outcome-note">未声明任务目标。</p>
                    </section>
                  </div>
                </div>
              </details>
              <details>
                <summary>
                  <span class="overview-icon"><Operation aria-hidden="true" /></span>
                  <span class="disclosure-label"><strong>Agent 行为与回答</strong><small>{{ current.behavior.tool_requests }} 次工具请求 · {{ current.behavior.confirmation_events }} 个确认事件</small></span>
                  <span class="disclosure-action"><span class="closed-label">展开</span><span class="open-label">收起</span><ArrowDown aria-hidden="true" /></span>
                </summary>
                <div class="disclosure-body">
                  <dl class="behavior-metrics">
                    <div><dt>工具请求</dt><dd>{{ current.behavior.tool_requests }}</dd></div>
                    <div><dt>确认事件</dt><dd>{{ current.behavior.confirmation_events }}</dd></div>
                    <div><dt>工具错误</dt><dd>{{ current.behavior.tool_errors }}</dd></div>
                    <div><dt>模型错误</dt><dd>{{ current.behavior.model_errors }}</dd></div>
                  </dl>
                  <h5>{{ replyHeading }}</h5>
                  <p v-if="current.behavior.reply" class="reliability-reply">{{ current.behavior.reply }}</p>
                  <p v-else>暂无已保存的回答。</p>
                </div>
              </details>
              <details>
                <summary>
                  <span class="overview-icon"><Setting aria-hidden="true" /></span>
                  <span class="disclosure-label"><strong>运行条件与故障证据</strong><small>冻结配置 · 注入记录</small></span>
                  <span class="disclosure-action"><span class="closed-label">展开</span><span class="open-label">收起</span><ArrowDown aria-hidden="true" /></span>
                </summary>
                <div class="disclosure-body">
                  <dl class="condition-grid">
                    <div><dt>参考时钟</dt><dd>{{ current.reference_clock ?? '未记录' }}</dd></div>
                    <div><dt>随机种子</dt><dd>{{ data.conditions.seed ?? '未记录' }}</dd></div>
                    <div><dt>故障状态</dt><dd>{{ faultLabels[current.fault.state] ?? current.fault.state }}</dd></div>
                  </dl>
                  <button v-for="id in current.fault.event_ids" :key="id" type="button" class="reliability-link fault-event-link" @click="emit('locate', id)">定位注入事件 {{ id.slice(-8) }} <ArrowRight aria-hidden="true" /></button>
                  <details class="raw-evidence">
                    <summary>冻结知识与故障条件</summary>
                    <pre>{{ JSON.stringify({ fixture: current.fixture, knowledge: data.conditions.knowledge, fault: data.conditions.fault_profile, limits: data.conditions.limits }, null, 2) }}</pre>
                  </details>
                </div>
              </details>
            </div>
          </section>

          <footer class="story-footer">
            <span class="summary-record">采集 {{ new Date(data.observed_at).toLocaleTimeString('zh-CN', { hour12: false }) }}</span>
            <div v-if="showAnalysis" class="reliability-ai">
              <span>按需使用测试助手额度</span>
              <button type="button" class="ac-action" @click="emit('analysis', current.execution_id)">解读这次执行 <ArrowRight aria-hidden="true" /></button>
            </div>
          </footer>
        </article>
        <div v-else class="overview-empty" role="status">
          <span class="overview-icon"><DocumentChecked aria-hidden="true" /></span>
          <div><strong>{{ data.executions.length ? '当前筛选没有记录' : '尚无执行记录' }}</strong><p>{{ data.executions.length ? '查看全部执行以核对其他结果。' : '执行开始后可在这里查看结果。' }}</p></div>
        </div>
      </div>

      <section v-if="data.cohorts.length" class="reliability-coverage" aria-label="可靠性维度覆盖">
        <header class="overview-heading">
          <h2>维度与样本</h2>
          <InfoHint label="维度样本定义" text="同一执行可能覆盖多个维度，各维度不能相加为总样本。只有实际经过相应流程、存在适用保存判定的执行才算覆盖；未经过、仅不适用显示未测试。等待、取消与平台错误单独排除。" />
        </header>
        <div class="coverage-panel">
          <div v-if="data.cohorts.length > 1" class="reliability-cohorts" role="group" aria-label="统计分组">
            <button v-for="item in data.cohorts" :key="item.id" type="button" :aria-pressed="item.id === cohortId" @click="cohortId = item.id">
              <strong>{{ modeLabel(item.gateway_mode) }} · {{ splits[item.dataset_split] ?? item.dataset_split }}</strong>
              <small>{{ item.statistics.planned_executions }} 次执行 · {{ item.statistics.unique_cases }} 个用例修订</small>
            </button>
          </div>
          <div v-else-if="cohort" class="coverage-context">
            <strong>{{ modeLabel(cohort.gateway_mode) }} · {{ splits[cohort.dataset_split] ?? cohort.dataset_split }}</strong>
            <span>{{ cohort.statistics.planned_executions }} 次执行 · {{ cohort.statistics.unique_cases }} 个用例修订</span>
          </div>
          <template v-if="cohort">
            <div class="reliability-ratios">
              <div>
                <div class="overview-heading"><span>有效规则通过</span><InfoHint label="规则通过分母" text="分母为证据完整的已结束执行中，规则通过与未通过的数量之和。证据不足、评价错误、未评价、等待、取消、跳过和平台错误另列。" /></div>
                <strong>{{ cohort.statistics.reliability.numerator }} / {{ cohort.statistics.reliability.denominator }}</strong>
                <small>{{ [pct(cohort.statistics.reliability.numerator, cohort.statistics.reliability.denominator), cohort.evaluator_versions.join('、') || '评价器未记录'].filter(Boolean).join(' · ') }}</small>
              </div>
              <div>
                <div class="overview-heading"><span>业务目标达成</span><InfoHint label="业务目标分母" text="分母为任务达成与未达成的数量之和。安全降级与未知另列。" /></div>
                <strong>{{ cohort.statistics.task_fulfilment.numerator }} / {{ cohort.statistics.task_fulfilment.denominator }}</strong>
                <small>{{ [pct(cohort.statistics.task_fulfilment.numerator, cohort.statistics.task_fulfilment.denominator), `安全降级 ${count(cohort.statistics.task_outcomes, 'safely_degraded')}`, `未知 ${count(cohort.statistics.task_outcomes, 'unknown')}`].filter(Boolean).join(' · ') }}</small>
              </div>
              <details class="raw-evidence">
                <summary>分母与排除项</summary>
                <pre>{{ JSON.stringify({ rule_outcomes: cohort.statistics.rule_outcomes, task_outcomes: cohort.statistics.task_outcomes }, null, 2) }}</pre>
              </details>
            </div>
            <div class="reliability-dimensions">
              <button v-for="{ item, label, ratePct, pending } in dimensionCards" :key="item.id" type="button" :aria-pressed="dimensionId === item.id" @click="dimensionId = dimensionId === item.id ? '' : item.id">
                <span class="dimension-title"><strong>{{ item.title }}</strong><ArrowRight aria-hidden="true" /></span>
                <b>{{ label }}</b>
                <span v-if="ratePct !== null" class="dimension-bar" aria-hidden="true">
                  <i :style="{ width: ratePct + '%' }" />
                </span>
                <small>待核对 {{ pending }} · 未测试 {{ count(item.counts, 'untested') }} · 排除 {{ count(item.counts, 'excluded') }}</small>
              </button>
            </div>
            <section v-if="dimension" class="reliability-dimension-detail" aria-label="维度样本依据">
              <h3>{{ dimension.title }}</h3>
              <p>{{ dimension.definition }}</p>
              <button v-for="sample in dimension.samples" :key="sample.execution_id" type="button" @click="inspectSample(sample)">
                <span>{{ sample.case_key ?? sample.execution_id.slice(0,8) }}</span>
                <span>{{ sampleStates[sample.status] ?? sample.status }}</span>
                <span class="sample-action">查看依据 <ArrowRight aria-hidden="true" /></span>
              </button>
            </section>
          </template>
        </div>
      </section>
    </template>
  </section>
</template>

<style scoped>
.reliability-view { min-width: 0; color: var(--ac-text); }
.reliability-toolbar, .overview-heading, .story-heading, .story-actions, .story-footer {
  display: flex;
  align-items: center;
  gap: 12px;
}
.reliability-toolbar {
  justify-content: space-between;
  margin: 20px 0 14px;
}
.overview-heading { gap: 8px; }
.overview-heading h2 {
  margin: 0;
  color: var(--ac-ink);
  font-size: 19px;
  letter-spacing: -.015em;
  line-height: 1.4;
}
.reliability-toolbar h2 { font-size: 24px; }
.overview-icon {
  display: inline-grid;
  place-items: center;
  width: 36px;
  height: 36px;
  border-radius: var(--ac-radius-sm);
  border: 1px solid var(--ac-glass-line);
  background: var(--ac-glass-control);
  color: var(--ac-ink);
  flex: 0 0 auto;
}
.overview-icon svg { width: 19px; height: 19px; }
.run-summary, .reliability-executions, .reliability-story, .coverage-panel, .overview-placeholder, .overview-empty {
  border: 1px solid var(--ac-border);
  border-radius: var(--ac-radius-lg);
  background: var(--ac-surface);
}
.run-summary {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 14px;
  padding: 13px 17px;
  margin-bottom: 16px;
}
.run-summary-count, .run-summary-meta { display: flex; align-items: center; gap: 12px; min-width: 0; }
.run-summary-count strong { display: block; color: var(--ac-ink); font-size: 14px; font-variant-numeric: tabular-nums; }
.run-summary-count small, .summary-record { color: var(--ac-muted); font-size: 12px; }
.run-summary-count small { display: block; margin-top: 3px; }
.run-summary-meta { flex-wrap: wrap; justify-content: flex-end; }
.summary-record { overflow-wrap: anywhere; }
.reliability-statuses { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; }
.reliability-statuses span {
  background: var(--ac-surface-raised);
  border: 1px solid var(--ac-border);
  padding: 3px 8px;
  border-radius: var(--ac-radius-sm);
  color: var(--ac-muted);
  font-size: 12px;
}
.reliability-statuses b { margin-inline-start: 3px; font-variant-numeric: tabular-nums; }
.reliability-statuses [data-state=passed] { color: var(--ac-success); border-color: transparent; background: var(--el-color-success-light-9); }
.reliability-statuses :is([data-state=failed], [data-state=error]) { color: var(--ac-danger); }
.reliability-workspace { display: grid; grid-template-columns: minmax(0, 1fr); gap: 14px; align-items: start; }
.reliability-workspace.has-list { grid-template-columns: minmax(192px, 224px) minmax(0, 1fr); }
.reliability-executions { overflow: hidden; }
.reliability-executions header { padding: 14px 12px 12px; border-bottom: 1px solid var(--ac-border); }
.reliability-executions h3 { color: var(--ac-ink); font-size: 14px; margin: 0 2px 10px; }
.execution-filters {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 3px;
  background: var(--ac-surface-raised);
  border: 1px solid var(--ac-border);
  border-radius: var(--ac-radius);
  padding: 3px;
}
.execution-filters button, .execution-option, .reliability-cohorts button, .reliability-dimensions button, .reliability-dimension-detail button, .reliability-link {
  font: inherit;
  cursor: pointer;
  transition: background var(--ac-duration) var(--ac-ease), color var(--ac-duration) var(--ac-ease), border-color var(--ac-duration) var(--ac-ease), transform var(--ac-duration) var(--ac-ease);
}
.execution-filters button { min-height: 34px; border: 1px solid transparent; border-radius: var(--ac-radius-sm); background: transparent; color: var(--ac-muted); font-size: 12px; white-space: nowrap; }
.execution-filters b { margin-inline-start: 2px; }
.execution-filters button[aria-pressed=true] { border-color: var(--ac-glass-line); background: var(--ac-surface); color: var(--ac-ink); font-weight: 600; }
.execution-filters button:hover, .reliability-link:hover { color: var(--ac-ink); background: var(--ac-glass-hover); }
.execution-options { display: grid; gap: 5px; max-height: 500px; overflow: auto; padding: 8px; }
.execution-option {
  width: 100%;
  min-width: 0;
  display: grid;
  gap: 5px;
  padding: 10px;
  background: transparent;
  color: var(--ac-text);
  border: 1px solid transparent;
  border-radius: var(--ac-radius);
  font-size: 12px;
  text-align: start;
}
.execution-option:hover { background: var(--ac-surface-raised); border-color: var(--ac-border); }
.execution-option[aria-pressed=true] { background: var(--ac-accent-soft); border-color: var(--ac-border-hover); }
.execution-option-heading, .execution-option-meta { display: flex; align-items: center; gap: 6px; }
.execution-option-heading { justify-content: space-between; color: var(--ac-ink); font-size: 13px; }
.execution-option-heading strong { overflow-wrap: anywhere; }
.execution-option-heading svg { width: 13px; height: 13px; flex: 0 0 auto; color: var(--ac-muted); }
.execution-option[aria-pressed=true] .execution-option-heading svg { color: var(--ac-link); }
.execution-option-meta, .execution-option small, .execution-filter-empty { color: var(--ac-muted); }
.assessment-dot { width: 7px; height: 7px; border-radius: 50%; background: var(--ac-muted); flex: 0 0 auto; }
.assessment-dot[data-assessment=passed] { background: var(--ac-success); }
.assessment-dot:is([data-assessment=failed], [data-assessment=error], [data-assessment=platform_error]) { background: var(--ac-danger); }
.assessment-dot:is([data-assessment=inconclusive], [data-assessment=insufficient]) { background: var(--ac-warning); }
.execution-filter-empty { padding: 2px 12px; font-size: 12px; }
.reliability-story {
  min-width: 0;
  padding: clamp(16px, 2.4vw, 26px);
  scroll-margin-top: 136px;
  box-shadow: var(--ac-glass-depth);
}
.reliability-story > .journey { margin-block: 18px; }
.story-quick-brief {
  display: grid;
  gap: 10px;
  margin: 0 0 16px;
  padding: 13px 15px;
  border: 1px solid var(--ac-border);
  border-radius: var(--ac-radius);
  background: var(--ac-surface-raised);
}
.quick-brief-heading {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px 12px;
}
.quick-brief-heading h4 {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  margin: 0;
  color: var(--ac-ink);
  font-size: 13px;
}
.quick-brief-heading h4 svg { width: 15px; height: 15px; color: var(--ac-muted); }
.quick-brief-metrics {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.quick-brief-metrics span {
  padding: 2px 8px;
  border: 1px solid var(--ac-border);
  border-radius: var(--ac-radius-sm);
  background: var(--ac-surface);
  color: var(--ac-muted);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
}
.quick-brief-reply { margin: 0; }
.quick-brief-links {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px 12px;
  padding-top: 6px;
  border-top: 1px solid var(--ac-border);
}
.quick-brief-links a.reliability-link { text-decoration: none; }
.story-heading { flex-wrap: wrap; justify-content: space-between; gap: 14px 18px; margin-bottom: 19px; }
.story-title { flex: 1 1 250px; min-width: 0; }
.story-title h3 { margin: 0 0 6px; color: var(--ac-ink); letter-spacing: -.025em; font-size: clamp(22px, 2.2vw, 27px); line-height: 1.25; overflow-wrap: anywhere; }
.story-meta { display: flex; align-items: center; flex-wrap: wrap; gap: 3px 8px; color: var(--ac-muted); font-size: 12px; }
.story-meta > * + *::before { content: '·'; margin-inline-end: 8px; color: var(--ac-muted); }
.story-meta code { font-family: var(--ac-mono); }
.story-actions { flex-wrap: wrap; gap: 8px; }
.story-actions :deep(.el-button + .el-button) { margin-left: 0; }
.story-actions :deep(.el-button) { min-height: 36px; }
.story-actions :deep(.el-button--primary) { --el-button-text-color: #fff; --el-button-hover-text-color: #fff; --el-button-active-text-color: #fff; --el-button-bg-color: #2459cf; --el-button-border-color: #2459cf; --el-button-hover-bg-color: #1c4bb4; --el-button-hover-border-color: #1c4bb4; --el-button-active-bg-color: #193f93; --el-button-active-border-color: #193f93; }
.execution-outcomes {
  display: grid;
  grid-template-columns: minmax(0, .93fr) minmax(0, 1.43fr) minmax(0, 1fr);
  gap: 8px;
}
.outcome-cell {
  min-width: 0;
  display: grid;
  align-content: start;
  gap: 8px;
  padding: 14px clamp(12px, 1.9vw, 20px);
  border: 1px solid var(--ac-glass-line);
  border-radius: 12px;
  background: var(--ac-glass-control);
}
.outcome-rule[data-assessment=passed] { border-color: var(--el-color-success-light-8); background: linear-gradient(145deg, color-mix(in srgb, var(--ac-success) 9%, var(--ac-surface)), var(--ac-surface)); }
.outcome-rule:is([data-assessment=inconclusive], [data-assessment=insufficient]) { border-color: var(--el-color-warning-light-8); background: linear-gradient(145deg, color-mix(in srgb, var(--ac-warning) 9%, var(--ac-surface)), var(--ac-surface)); }
.outcome-rule:is([data-assessment=failed], [data-assessment=error], [data-assessment=platform_error]) { border-color: var(--el-color-danger-light-8); background: linear-gradient(145deg, color-mix(in srgb, var(--ac-danger) 8%, var(--ac-surface)), var(--ac-surface)); }
.outcome-cell h4 {
  display: flex;
  align-items: center;
  gap: 6px;
  margin: 0;
  color: var(--ac-muted);
  font-size: 12px;
  font-weight: 600;
}
.outcome-cell h4 svg { width: 15px; height: 15px; }
.outcome-value {
  color: var(--ac-ink);
  font-size: clamp(17px, 1.9vw, 23px);
  font-variant-numeric: tabular-nums;
  line-height: 1.4;
  overflow-wrap: anywhere;
}
.outcome-rule[data-assessment=passed] .outcome-value { color: var(--ac-success); }
.outcome-rule:is([data-assessment=inconclusive], [data-assessment=insufficient]) .outcome-value,
.outcome-fault:is([data-fault=unconfirmed], [data-fault=not_triggered]) .outcome-value { color: var(--ac-warning); }
.outcome-rule:is([data-assessment=failed], [data-assessment=error], [data-assessment=platform_error]) .outcome-value { color: var(--ac-danger); }
.outcome-note { color: var(--ac-muted); font-size: 12px; line-height: 1.5; }
.outcome-meta, .reliability-ai { display: flex; align-items: center; flex-wrap: wrap; gap: 4px 9px; min-width: 0; }
.reliability-link {
  display: inline-flex;
  align-items: center;
  justify-content: flex-start;
  gap: 5px;
  min-height: 32px;
  padding: 4px 8px;
  border: 1px solid var(--ac-glass-line);
  border-radius: var(--ac-radius-sm);
  background: var(--ac-glass-control);
  color: var(--ac-ink);
  font-size: 12px;
  text-align: start;
}
.reliability-link svg, .sample-action svg { width: 13px; height: 13px; flex: 0 0 auto; }
.evidence-concerns {
  margin-top: 16px;
  padding: 12px 14px;
  background: var(--el-color-warning-light-9);
  border: 1px solid var(--el-color-warning-light-8);
  border-radius: var(--ac-radius);
}
.evidence-concerns h4 { display: flex; align-items: center; gap: 7px; margin: 0; color: var(--ac-warning); font-size: 13px; }
.evidence-concerns h4 svg, .overview-error svg { width: 16px; height: 16px; flex: 0 0 auto; }
.evidence-concerns ul { margin: 8px 0 0; padding-inline-start: 18px; }
.evidence-concerns li, .concern-row { font-size: 13px; line-height: 1.6; overflow-wrap: anywhere; }
.concern-row { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 2px 10px; margin-top: 6px; }
.evidence-review { margin-top: 20px; }
.evidence-review > h4 { margin: 0 0 9px; color: var(--ac-ink); font-size: 14px; }
.evidence-disclosures {
  display: grid;
  border: 1px solid var(--ac-border);
  border-radius: var(--ac-radius);
  overflow: hidden;
}
.evidence-disclosures > details + details { border-top: 1px solid var(--ac-border); }
.evidence-disclosures > details > summary {
  padding: 9px 12px;
  list-style: none;
  display: grid;
  grid-template-columns: auto minmax(0, 1fr) auto;
  align-items: center;
  gap: 10px;
  cursor: pointer;
  min-height: 47px;
}
.evidence-disclosures > details > summary::-webkit-details-marker { display: none; }
.evidence-disclosures > details > summary:hover, .evidence-disclosures > details[open] > summary { background: var(--ac-surface-raised); }
.evidence-disclosures > details > summary:active { background: var(--ac-accent-soft); }
.evidence-disclosures .overview-icon { width: 32px; height: 32px; }
.evidence-disclosures .overview-icon svg { width: 16px; height: 16px; }
.disclosure-label { min-width: 0; display: flex; flex-wrap: wrap; align-items: baseline; gap: 2px 10px; }
.disclosure-label strong { color: var(--ac-ink); font-size: 13px; }
.disclosure-label small, .disclosure-action { color: var(--ac-muted); font-size: 12px; }
.disclosure-action { display: inline-flex; align-items: center; gap: 5px; white-space: nowrap; }
.disclosure-action svg { width: 14px; height: 14px; transition: transform var(--ac-duration) var(--ac-ease); }
.open-label, .evidence-disclosures details[open] > summary .closed-label { display: none; }
.evidence-disclosures details[open] > summary .open-label { display: inline; }
.evidence-disclosures details[open] > summary .disclosure-action svg { transform: rotate(180deg); }
.disclosure-body { border-top: 1px solid var(--ac-border); padding: 13px 16px 15px; font-size: 13px; line-height: 1.65; }
.disclosure-body h5 { margin: 0 0 7px; color: var(--ac-ink); font-size: 13px; }
.disclosure-body p { margin: 5px 0; }
.disclosure-body ul, .disclosure-body ol { margin: 0; padding-inline-start: 19px; overflow-wrap: anywhere; }
.detail-columns { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); gap: 16px; }
.reliability-reply { white-space: pre-wrap; overflow-wrap: anywhere; }
.condition-grid, .behavior-metrics { display: grid; gap: 10px; margin: 0 0 12px; }
.condition-grid { grid-template-columns: repeat(3, minmax(0, 1fr)); }
.behavior-metrics { grid-template-columns: repeat(4, minmax(0, 1fr)); }
.behavior-metrics > div, .condition-grid > div { min-width: 0; padding: 8px 10px; border-radius: var(--ac-radius-sm); background: var(--ac-surface-raised); }
.behavior-metrics dt, .condition-grid dt { color: var(--ac-muted); font-size: 12px; }
.behavior-metrics dd, .condition-grid dd { margin: 4px 0 0; color: var(--ac-ink); overflow-wrap: anywhere; }
.behavior-metrics dd { font-weight: 650; font-variant-numeric: tabular-nums; }
.fault-event-link { margin-inline-end: 8px; }
.raw-evidence { min-width: 0; margin-top: 8px; font-size: 12px; }
.raw-evidence summary { cursor: pointer; padding: 6px 2px; color: var(--ac-ink); font-weight: 600; }
.reliability-view pre {
  padding: 12px;
  margin: 6px 0 0;
  max-height: 300px;
  overflow: auto;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  background: var(--ac-surface-raised);
  border-radius: var(--ac-radius-sm);
  color: var(--ac-text);
  font: 12px/1.65 var(--ac-mono);
}
.story-footer { justify-content: space-between; flex-wrap: wrap; margin: 12px 0 -5px; }
.reliability-ai { font-size: 12px; color: var(--ac-muted); }
.reliability-coverage { margin-top: 23px; }
.coverage-panel { padding: 16px; margin-top: 10px; }
.coverage-context { display: flex; flex-wrap: wrap; align-items: baseline; gap: 4px 10px; }
.coverage-context strong { font-size: 13px; color: var(--ac-ink); }
.coverage-context span { font-size: 12px; color: var(--ac-muted); }
.reliability-cohorts { display: flex; flex-wrap: wrap; gap: 8px; }
.reliability-cohorts button, .reliability-dimensions button {
  padding: 10px 12px;
  border: 1px solid var(--ac-border);
  border-radius: var(--ac-radius);
  background: var(--ac-surface);
  color: var(--ac-text);
  text-align: start;
  min-width: 0;
}
.reliability-cohorts button:hover, .reliability-dimensions button:hover { background: var(--ac-surface-raised); border-color: var(--ac-border-hover); }
.reliability-cohorts button[aria-pressed=true], .reliability-dimensions button[aria-pressed=true] { border-color: var(--ac-link); background: var(--ac-accent-soft); }
.reliability-cohorts strong, .dimension-title strong { color: var(--ac-ink); font-size: 13px; }
.reliability-cohorts small, .reliability-ratios small, .reliability-dimensions small { display: block; color: var(--ac-muted); font-size: 12px; line-height: 1.5; overflow-wrap: anywhere; }
.reliability-ratios { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); gap: 9px 18px; border-block: 1px solid var(--ac-border); margin-block: 12px; padding-block: 10px; }
.reliability-ratios > div { min-width: 0; }
.reliability-ratios .overview-heading { font-size: 12px; color: var(--ac-muted); }
.reliability-ratios strong { display: block; margin-block: 3px; color: var(--ac-ink); font-size: 22px; font-variant-numeric: tabular-nums; }
.reliability-ratios details { grid-column: 1 / -1; margin: 0; }
.reliability-dimensions { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 9px; }
.reliability-dimensions button { display: grid; gap: 5px; }
.dimension-title { display: flex; justify-content: space-between; gap: 6px; align-items: center; }
.dimension-title svg { width: 14px; height: 14px; flex: 0 0 auto; color: var(--ac-link); }
.reliability-dimensions b { color: var(--ac-ink); font-size: 16px; font-variant-numeric: tabular-nums; }
.dimension-bar { display: block; height: 5px; border-radius: 3px; background: var(--ac-border); overflow: hidden; margin: 2px 0; }
.dimension-bar i { display: block; height: 100%; background: var(--ac-link); }
.reliability-dimension-detail { margin-top: 13px; padding: 13px; border: 1px solid var(--ac-border); border-radius: var(--ac-radius); }
.reliability-dimension-detail h3 { margin: 0; color: var(--ac-ink); font-size: 14px; }
.reliability-dimension-detail p { margin: 6px 0; font-size: 12px; line-height: 1.6; }
.reliability-dimension-detail button { display: flex; flex-wrap: wrap; width: 100%; gap: 6px 10px; align-items: center; text-align: start; padding: 9px 5px; border: 0; border-top: 1px solid var(--ac-border); background: transparent; color: var(--ac-text); font-size: 12px; }
.reliability-dimension-detail button:hover { background: var(--ac-surface-raised); }
.sample-action { margin-inline-start: auto; display: flex; align-items: center; gap: 4px; color: var(--ac-ink); font-weight: 600; }
.overview-placeholder, .overview-empty, .overview-error { padding: 16px; font-size: 13px; }
.overview-empty, .overview-error { display: flex; align-items: start; gap: 10px; }
.overview-empty strong { color: var(--ac-ink); }
.overview-empty p, .overview-error p { margin: 4px 0 0; }
.overview-placeholder > div { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 10px; margin-top: 13px; }
.overview-placeholder i { height: 45px; border-radius: var(--ac-radius-sm); background: var(--ac-surface-raised); }
.overview-error { border: 1px solid var(--el-color-danger-light-8); background: var(--el-color-danger-light-9); border-radius: var(--ac-radius); color: var(--ac-danger); }
.reliability-view :is(button, summary, article):focus-visible { outline: 2px solid var(--ac-link); outline-offset: 2px; }
.execution-options button:focus-visible, .evidence-disclosures > details > summary:focus-visible { outline-offset: -3px; }
.execution-filters button:active, .execution-option:active, .reliability-link:active, .reliability-dimensions button:active, .reliability-cohorts button:active { transform: scale(.985); }
@media (max-width: 1100px) {
  .reliability-workspace.has-list { grid-template-columns: minmax(174px, 191px) minmax(0, 1fr); }
}
@media (max-width: 780px) {
  .reliability-story { scroll-margin-top: 74px; }
  .reliability-link, .reliability-toolbar .el-button, .story-actions :deep(.el-button), .execution-filters button, .raw-evidence summary { min-height: 44px; }
  .reliability-workspace.has-list { grid-template-columns: minmax(0, 1fr); }
  .reliability-executions header { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 8px; }
  .reliability-executions h3 { margin: 0 2px; }
  .execution-options { max-height: 220px; }
  .run-summary-meta { justify-content: flex-start; }
  .reliability-dimensions { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
@media (max-width: 560px) {
  .reliability-toolbar h2 { font-size: 21px; }
  .execution-outcomes { grid-template-columns: minmax(0, 1fr); }
  .outcome-cell { grid-template-columns: minmax(0, 1fr); gap: 5px; padding: 11px 12px; }
  .outcome-value { font-size: 18px; }
  .disclosure-label { display: grid; gap: 1px; }
  .story-actions { width: 100%; }
  .condition-grid, .behavior-metrics { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .detail-columns { grid-template-columns: minmax(0, 1fr); }
  .coverage-panel, .disclosure-body { padding-inline: 12px; }
}
@media (max-width: 365px) {
  .story-actions { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .story-actions :deep(.el-button:only-child) { grid-column: 1 / -1; }
  .story-actions :deep(.el-button) { padding-inline: 7px; }
  .story-actions :deep(.el-button .el-icon) { display: none; }
  .reliability-dimensions { grid-template-columns: minmax(0, 1fr); }
}
@media (prefers-reduced-motion: reduce) {
  .reliability-view :is(button, summary, .disclosure-action svg) { transition: none; }
  .reliability-view button:active { transform: none; }
}
</style>
