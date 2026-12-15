<script setup lang="ts">
import { computed, ref, shallowRef, watch } from 'vue'
import { ElButton, ElDialog } from 'element-plus'
import { ArrowRight, Refresh } from '@element-plus/icons-vue'
import { evidenceGet } from '../api/evidence'
import { workspace } from '../api/workspace'
import { executionRuleSummary, gapLabels, metrics, observedAssertionValue } from '../reportRules'
import { simulatedFaultLabels } from '../types/fault-pairs'
import type { ReportExecution, RunComparison, RunReport } from '../types/reports'

type Pair = RunComparison['paired_executions'][number]
type Side = 'left' | 'right'
const emit = defineEmits<{ recompare: [] }>()
const props = defineProps<{
  comparison: RunComparison
  report?: RunReport
  labels: Record<string, string>
}>()
const sides = { left: '左侧', right: '右侧' }
const open = ref(false)
const pair = shallowRef<Pair>()
const side = ref<Side>('left')
const runId = computed(() => props.comparison[`${side.value}_run`])
const executionId = computed(() => pair.value?.[`${side.value}_execution`])
const execution = shallowRef<ReportExecution>()
const failure = ref('')
const stale = ref(false)
const retry = ref(0)
const summary = computed(() => execution.value && executionRuleSummary(execution.value))
const gaps = computed(() => {
  const integrity = execution.value?.evidence_integrity
  if (!integrity) return
  return [...integrity.issues, ...integrity.errors].map(gap => gapLabels[gap] ?? gap).join('、')
})
const needsReview = (verdict: string) => ['failed', 'error', 'inconclusive'].includes(verdict)
const rules = computed(() => summary.value?.rules.slice().sort((a, b) =>
  Number(needsReview(b.verdict)) - Number(needsReview(a.verdict))
    || Number(a.metric === 'evidence_complete') - Number(b.metric === 'evidence_complete')))
const fault = computed(() => {
  const error = execution.value?.error
  if (error && typeof error === 'object' && 'code' in error && typeof error.code === 'string')
    return simulatedFaultLabels[error.code]
})
const format = (value: unknown) => value === undefined ? '未记录' : JSON.stringify(value, null, 2)
const fields: Record<string, string> = {
  contains: '应包含', excludes: '不应包含', missing: '缺少片段', forbidden_present: '命中禁用片段',
  text: '实际回复', equals: '等于', min: '至少', max: '至多', count: '数量', active_count: '有效数量',
  complete: '证据完整', sealed: '已封存', hashes_valid: '哈希有效', paired_tools: '工具调用已配对',
  issues: '证据缺口', integrity_errors: '完整性错误',
}
function display(value: unknown): string {
  if (value === null) return '无值（null）'
  if (typeof value === 'boolean') return value ? '是' : '否'
  if (typeof value === 'string' && value.trim()) return value
  if (Array.isArray(value) && value.every(v => typeof v === 'string' && v.trim()))
    return value.length ? value.map(v => `「${v}」`).join(' ') : '无（空列表）'
  if (value && typeof value === 'object' && !Array.isArray(value)) {
    const entries = Object.entries(value).filter(([key]) => key !== 'type')
    if (entries.length && entries.every(([key]) => Object.hasOwn(fields, key)))
      return entries.map(([key, v]) => `${fields[key]}  ${display(v)}`).join('\n')
  }
  return format(value)
}
const cached = new Map<string, RunReport>()

function show(row: Pair, initial: Side) {
  pair.value = row
  side.value = initial
  open.value = true
}
defineExpose({ show })

watch([open, pair, side, retry], async (_, __, onCleanup) => {
  execution.value = undefined
  failure.value = ''
  stale.value = false
  const row = pair.value
  if (!open.value || !row) { cached.clear(); return }
  const controller = new AbortController()
  onCleanup(() => controller.abort())
  const run = runId.value, id = executionId.value
  try {
    const verdict = row[`${side.value}_rule`]
    const existing = props.report?.run.run_id === run && props.report.executions.some(entry =>
      entry.execution_id === id && executionRuleSummary(entry).verdict === verdict)
    const report = existing && !retry.value && props.report ? props.report : cached.get(run)
      ?? await evidenceGet<RunReport>(`/reports/runs/${encodeURIComponent(run)}`, workspace.authorization.value,
        AbortSignal.any([controller.signal, AbortSignal.timeout(15000)]))
    if (controller.signal.aborted) return
    const item = report.executions.find(entry => entry.execution_id === id)
    if (report.run.run_id !== run || !item || item.case_key !== row.case_key || item.repeat_no !== row.repeat_no) {
      failure.value = '证据与当前配对不一致，请重新核对比较条件。'
      return
    }
    if (executionRuleSummary(item).verdict !== verdict) {
      stale.value = true
      failure.value = '当前规则判定与比较结果不一致，请重新比较。'
      return
    }
    cached.set(run, report)
    execution.value = item
  } catch (error) {
    if (!controller.signal.aborted) failure.value = (error as Error).message
  }
})
</script>

<template>
  <ElDialog v-model="open" title="执行证据" class="execution-control-dialog ac-inspect-dialog paired-evidence"
    modal-class="ac-inspect-overlay" width="min(820px,94vw)" append-to-body destroy-on-close>
    <template v-if="pair" #header="{ titleId, titleClass }">
      <span :id="titleId" :class="titleClass">执行证据</span>
      <span class="pair-case">{{ pair.case_key }} · 第 {{ pair.repeat_no }} 轮</span>
    </template>
    <template v-if="pair">
      <div class="pair-switch" role="group" aria-label="切换配对证据">
        <button v-for="(label, key) in sides" :key="key" type="button" class="ac-action"
          :aria-pressed="side === key" @click="side = key">
          {{ label }}证据
          <span :data-rule="pair[`${key}_rule`]">{{ labels[pair[`${key}_rule`]] ?? pair[`${key}_rule`] }}</span>
        </button>
      </div>
      <section :key="side" class="pair-content" :aria-label="sides[side] + '执行证据'" tabindex="0">
        <div v-if="failure" role="alert" class="pair-message">{{ failure }}
          <button v-if="stale" class="ac-action" type="button" @click="emit('recompare')"><Refresh aria-hidden="true" />重新比较</button>
          <button v-else class="ac-action" type="button" @click="retry++"><Refresh aria-hidden="true" />重试</button>
        </div>
        <p v-else-if="!execution || !summary" role="status">正在读取{{ sides[side] }}证据…</p>
        <template v-else>
          <div class="pair-meta">
            <span :title="runId">运行 {{ runId.slice(0, 8) }}</span>
            <span :title="execution.execution_id">执行 {{ execution.execution_id.slice(0, 8) }}</span>
            <span>第 {{ execution.attempt }} 次尝试</span>
            <strong>执行状态 · {{ labels[execution.status] ?? execution.status }}</strong>
          </div>
          <p v-if="!execution.evidence_integrity.complete" class="pair-warning">
            证据不完整 {{ gaps }}
          </p>
          <p v-if="fault" class="pair-warning">{{ fault }}</p>
          <pre v-else-if="execution.error" class="pair-warning">{{ format(execution.error) }}</pre>
          <h3>规则判定 <small>{{ summary.text }}</small></h3>
          <details v-for="(rule,index) in rules" :key="rule.id" :open="index === 0 || needsReview(rule.verdict)">
            <summary><span :data-rule="rule.verdict">{{ labels[rule.verdict] ?? rule.verdict }}</span>
              {{ metrics[rule.metric] ?? rule.metric }}
            </summary>
            <p v-if="rule.reason">{{ rule.reason }}</p>
            <div class="pair-values">
              <div>预期值<pre tabindex="0">{{ display(rule.expected) }}</pre></div>
              <div>实际值<pre tabindex="0">{{ display(observedAssertionValue(rule.actual)) }}</pre></div>
            </div>
            <p v-if="rule.evidence_refs.length" class="pair-refs">证据引用 · {{ rule.evidence_refs.join('、') }}</p>
            <details class="pair-raw"><summary>原始判定数据</summary><pre tabindex="0">{{ format(rule) }}</pre></details>
          </details>
          <h3>原始记录</h3>
          <details v-if="fault"><summary>执行异常</summary><pre tabindex="0">{{ format(execution.error) }}</pre></details>
          <details><summary>模型输出</summary><pre tabindex="0">{{ format(execution.output) }}</pre></details>
          <details><summary>执行前后业务快照</summary>
            <div class="pair-values">
              <div>执行前<pre tabindex="0">{{ format(execution.before) }}</pre></div>
              <div>执行后<pre tabindex="0">{{ format(execution.after) }}</pre></div>
            </div>
          </details>
        </template>
      </section>
    </template>
    <template #footer>
      <ElButton @click="open = false">关闭</ElButton>
      <RouterLink v-if="execution" class="ac-action" :to="{ path: '/runs/' + runId, query: { view: 'diagnosis', execution: execution.execution_id } }">
        查看完整链路<ArrowRight aria-hidden="true" />
      </RouterLink>
    </template>
  </ElDialog>
</template>

<style scoped>
.pair-case { margin-left: 12px; color: var(--ac-muted); font-size: 14px; overflow-wrap: anywhere; }
.pair-switch, .pair-values { display: grid; grid-template-columns: repeat(2,minmax(0,1fr)); gap: 10px; }
.pair-switch { padding: 16px 0 10px; }
.pair-switch .ac-action { padding: 9px; gap: 10px; flex-wrap: wrap; }
.pair-switch [aria-pressed=true] { border-color: var(--ac-border-hover); box-shadow: inset 0 -3px var(--ac-accent); background: var(--ac-glass-hover); }
.pair-content { color: var(--ac-ink); overflow-wrap: anywhere; line-height: 1.6; overflow-y: auto; max-height: 55dvh; overscroll-behavior: contain; }
.pair-content :is(summary,pre):focus-visible, .pair-content:focus-visible { outline: 2px solid var(--ac-accent); outline-offset: -2px; }
.pair-content h3 { margin: 16px 0 6px; font-size: 15px; }
.pair-content small { font-size: 13px; font-weight: 500; margin-left: 8px; color: var(--ac-muted); }
.pair-content details { border-top: 1px solid var(--ac-glass-line); }
.pair-content summary { color: var(--ac-ink); cursor: pointer; padding: 11px 2px; font-weight: 560; }
.pair-content [data-rule] { display: inline-block; min-width: 56px; margin-right: 6px; }
.pair-content .pair-raw { border: 0; font-size: 13px; }
.pair-values pre { font-family: inherit; line-height: 1.8; }
.pair-content p { margin: 0 0 10px; white-space: pre-wrap; }
.pair-meta, .pair-message { display: flex; align-items: center; justify-content: space-between; gap: 4px 12px; flex-wrap: wrap; }
.pair-meta, .pair-refs, .pair-values { font-size: 13px; color: var(--ac-muted); }
.pair-meta { justify-content: flex-start; }
.pair-meta strong { margin-left: auto; color: var(--ac-ink); }
.pair-content pre { margin: 4px 0 12px; padding: 10px 12px; border-radius: 9px; color: var(--ac-ink); background: var(--ac-surface-soft); white-space: pre-wrap; max-height: 28dvh; overflow: auto; font: 13px/1.65 var(--ac-mono); }
.pair-content .pair-warning, .pair-message { color: var(--ac-warning); }
@media (max-width: 580px) {
  .pair-case { display: block; margin: 4px 0 0; word-break: break-all; font-size: 12px; }
  .pair-switch .ac-action { flex-direction: column; gap: 2px; }
  .pair-values { grid-template-columns: 1fr; gap: 0; }
  .pair-content summary { min-height: 44px; }
}
</style>
