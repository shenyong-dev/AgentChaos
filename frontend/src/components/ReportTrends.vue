<script setup lang="ts">
import { computed, onBeforeUnmount, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ArrowRight, ChartNoAxesCombined, ChevronDown, GitCompareArrows } from '@lucide/vue'
import { evidenceGet } from '../api/evidence'
import { workspace } from '../api/workspace'
import { externalFaultNames } from '../types/workbench'
import type { Ratio, TrendPoint } from '../types/reports'

const props = defineProps<{ runId: string; targetId: number }>()
const router = useRouter(), route = useRoute()
const metrics = { reliability: '规则通过率', task_fulfilment: '任务达成率' }
const names: Record<string, string> = {
  F01: '调用前超时', F02: '提交前回滚', F03: '查询结果损坏', F04: '提交后回执丢失', ...externalFaultNames,
}
const rules: Record<string, string> = {
  passed: '通过', failed: '失败', error: '评价错误', excluded: '已排除', na: '不适用',
  not_evaluated: '未评价', inconclusive: '证据不足',
}
const date = new Intl.DateTimeFormat('zh-CN', { month: '2-digit', day: '2-digit' })
const metric = ref<keyof typeof metrics>(route.query.metric === 'task_fulfilment' ? 'task_fulfilment' : 'reliability')
const series = ref<TrendPoint[]>([])
const selected = ref(props.runId), fault = ref<string>()
const busy = ref(false), error = ref('')
const open = ref(typeof route.query.trend === 'string')
const controller = new AbortController()
const current = computed(() => series.value.find(row => row.run_id === selected.value))
const all = computed(() => series.value.flatMap(row => row.executions.map(item => ({ ...item, run: row.run_id }))))
const distribution = computed(() => {
  const counts = new Map<string, number>()
  for (const item of all.value) for (const key of Object.keys(item.faults)) counts.set(key, (counts.get(key) ?? 0) + 1)
  return [...counts].sort((a, b) => b[1] - a[1])
})
const detail = computed(() => {
  const kind = fault.value
  return all.value.filter(item => kind ? Object.hasOwn(item.faults, kind) : item.run === selected.value)
})
function valid(ratio: Ratio, total: number) {
  const { numerator: n, denominator: d, rate } = ratio
  return Number.isSafeInteger(n) && Number.isSafeInteger(d) && n >= 0 && n <= d && d <= total &&
    rate === (d ? n / d : null)
}
async function load() {
  if (busy.value || series.value.length) return
  busy.value = true
  error.value = ''
  try {
    const result = await evidenceGet<{ target_id: number; points: TrendPoint[] }>(
      '/reports/runs/' + props.runId + '/trends', workspace.authorization.value,
      AbortSignal.any([controller.signal, AbortSignal.timeout(20000)]),
    )
    const points = result.points
    if (result.target_id !== props.targetId || points.at(-1)?.run_id !== props.runId ||
        new Set(points.map(p => p.run_id)).size !== points.length ||
        points.some(p => !valid(p.reliability, p.executions.length) || !valid(p.task_fulfilment, p.executions.length) ||
          !Number.isFinite(Date.parse(p.created_at)) || p.executions.some(e => !e.execution_id || !e.faults))) {
      throw new Error('趋势记录与所选报告不一致，请刷新后核对。')
    }
    series.value = points
    if (points.some(p => p.run_id === route.query.trend)) selected.value = String(route.query.trend)
    if (typeof route.query.faultKind === 'string' && distribution.value.some(([k]) => k === route.query.faultKind)) {
      fault.value = route.query.faultKind
    }
  } catch (e) {
    if (!controller.signal.aborted) error.value = (e as Error).message
  } finally { busy.value = false }
}
function select(run: string, kind?: string) {
  selected.value = run
  fault.value = kind
  void router.replace({ query: { ...route.query, trend: open.value ? run : undefined, faultKind: kind,
    metric: open.value && metric.value === 'task_fulfilment' ? metric.value : undefined } })
}
function toggle() {
  open.value = !open.value
  select(selected.value)
  if (open.value) void load()
}
if (open.value) void load()
onBeforeUnmount(() => controller.abort())
</script>

<template>
  <section class="trends quality-surface" aria-label="运行趋势与故障分布">
    <button class="trend-toggle" type="button" :aria-expanded="open" @click="toggle">
      <strong><ChartNoAxesCombined aria-hidden="true" />运行趋势与故障分布</strong>
      <span class="ac-action">{{ open ? '收起' : '查看趋势' }}<ChevronDown aria-hidden="true" /></span>
    </button>
    <div v-if="open" class="trend-body">
      <p v-if="busy" role="status">正在核对同一对象的历史报告…</p>
      <p v-else-if="error" role="alert">{{ error }} <button type="button" class="ac-action" @click="load">重试</button></p>
      <template v-else-if="current">
        <p>截至所选运行，同一对象最近 {{ series.length }} 次已结束的运行，按创建顺序排列。各次用例与条件可能不同。</p>
        <div class="trend-charts">
          <div>
            <div class="trend-switch" role="group" aria-label="趋势指标">
              <button v-for="(title, key) in metrics" :key="key" type="button" :aria-pressed="metric === key" @click="metric = key; select(selected, fault)">{{ title }}</button>
            </div>
            <p class="axis">日期 · 修订<span>比例 · 符合 / 有效</span></p>
            <button v-for="p in series" :key="p.run_id" type="button" class="plot-row"
              :aria-pressed="!fault && selected === p.run_id" :title="p.run_id" @click="select(p.run_id)">
              <span>{{ date.format(new Date(p.created_at)) }} · {{ p.version_no }}<code>{{ p.run_id.slice(0, 8) }}</code></span>
              <i aria-hidden="true"><b v-if="p[metric].rate !== null" :style="{ width: p[metric].rate! * 100 + '%' }" /></i>
              <span v-if="p[metric].rate !== null">{{ (p[metric].rate! * 100).toFixed(1) }}% <small>{{ p[metric].numerator }}/{{ p[metric].denominator }}</small></span>
              <span v-else>无有效样本</span>
            </button>
          </div>
          <div>
            <h3>实际触发的故障</h3>
            <p>共 {{ all.length }} 条执行，同一执行内同类故障只计一次。</p>
            <button v-for="[key, count] in distribution" :key="key" type="button" class="plot-row fault-row" :aria-pressed="fault === key"
              @click="select(selected, fault === key ? undefined : key)">
              <span>{{ names[key] ?? key }}</span>
              <i aria-hidden="true"><b :style="{ width: count / all.length * 100 + '%' }" /></i><span>{{ count }} 条</span>
            </button>
            <p v-if="!distribution.length" class="no-fault">这些执行中没有记录到故障触发事件。</p>
          </div>
        </div>
        <div class="detail-title">
          <strong aria-live="polite">{{ fault ? (names[fault] ?? fault) : '运行 ' + selected.slice(0, 8) }} · {{ detail.length }} 条执行</strong>
          <RouterLink v-if="!fault && selected !== runId" class="ac-action" :to="{ path: '/reports', query: { tab: 'compare', mode: 'version', run: selected, peer: runId } }"><GitCompareArrows aria-hidden="true" />与当前运行比较</RouterLink>
        </div>
        <div class="detail-list">
          <RouterLink v-for="e in detail" :key="e.execution_id" :to="{ path: '/runs/' + e.run, query: fault ? { view: 'trace', execution: e.execution_id, event: e.faults[fault] } : { view: 'assertions', execution: e.execution_id } }">
            <span>{{ e.case_key }} · 第 {{ e.repeat_no }} 轮 · {{ e.execution_id.slice(0, 8) }}</span>
            <span>规则{{ rules[e.rule] ?? e.rule }}</span>
            <span class="ac-action">{{ fault ? '查看触发事件' : '查看断言' }}<ArrowRight aria-hidden="true" /></span>
          </RouterLink>
        </div>
      </template>
    </div>
  </section>
</template>

<style scoped>
.trends { margin-bottom: 12px; font-size: 13px; font-variant-numeric: tabular-nums; color: var(--ac-text); }
.trends button:not(.ac-action) { border: 0; color: var(--ac-text); background: transparent; font: inherit; cursor: pointer; border-radius: 8px; }
.trends :is(a,button):focus-visible { outline: 2px solid var(--ac-link); outline-offset: -2px; }
.trends button:active { transform: scale(.99); }
.trend-toggle, .detail-title, .axis { display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 4px 10px; }
.trends .trend-toggle { width: 100%; padding: 10px 14px; min-height: 48px; }
.trend-toggle strong { display: inline-flex; gap: 8px; align-items: center; }
.trend-toggle strong svg { width: 18px; height: 18px; }
.trend-toggle[aria-expanded=true] span svg { transform: rotate(180deg); }
.trend-toggle:hover .ac-action, .detail-list a:hover .ac-action { background: var(--ac-glass-hover); border-color: var(--ac-border-hover); }
.trend-toggle strong, h3, .detail-title strong { color: var(--ac-ink); font-size: 14px; }
.trend-body { padding: 0 14px 10px; }
.trend-body p { margin: 0 0 8px; font-size: 12px; line-height: 1.65; color: var(--ac-muted); }
.trend-charts { display: grid; gap: 12px; border-block: 1px solid var(--ac-border); padding: 10px 0; }
.trend-charts > div { min-width: 0; }
.trend-switch { display: inline-flex; gap: 3px; padding: 3px; margin-bottom: 8px; background: var(--ac-surface-soft); border: 1px solid var(--ac-border); border-radius: 11px; }
.trend-switch button { min-height: 34px; padding: 4px 14px; }
.trends .trend-switch button[aria-pressed=true] { background: var(--ac-surface); color: var(--ac-ink); font-weight: 600; box-shadow: 0 0 0 1px var(--ac-glass-line), 0 1px 3px #172b5014; }
h3 { margin: 0; line-height: 44px; }
.trends button.plot-row { display: grid; width: 100%; padding: 6px 9px; min-height: 44px; align-items: center; gap: 3px 8px; text-align: left; font-size: 12px; }
.trends .plot-row:hover, .trends .trend-switch button:hover { background: var(--ac-surface-soft); }
.trends .plot-row[aria-pressed=true] { background: var(--ac-surface-soft); color: var(--ac-ink); box-shadow: inset 3px 0 var(--ac-accent); font-weight: 600; }
.trends .fault-row[aria-pressed=true] { box-shadow: inset 3px 0 var(--ac-warning); }
.plot-row code { display: block; margin-top: 2px; color: var(--ac-muted); font-size: 11px; }
.plot-row i, .plot-row b { display: block; height: 9px; border-radius: 5px; background: var(--ac-border); }
.plot-row b { background: var(--ac-accent); }
.fault-row b { background: var(--ac-warning); }
.plot-row small { font-size: 12px; margin-left: 4px; }
.detail-list { max-height: 235px; overflow-y: auto; }
.trends .detail-list a { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1fr) auto; align-items: center; gap: 4px 12px; color: var(--ac-text); padding: 7px 4px; border-top: 1px solid var(--ac-border); overflow-wrap: anywhere; text-decoration: none; }
.detail-title { min-height: 52px; padding-block: 6px; }
@media (max-width: 760px) {
  .trend-switch { display: flex; }
  .trend-switch button { flex: 1; min-height: 44px; padding-inline: 4px; }
  .trends .detail-list a { grid-template-columns: minmax(0, 1fr) auto; }
  .detail-list .ac-action { grid-column: 2; grid-row: 1/3; }
  .detail-list a > span:nth-child(2) { font-size: 12px; color: var(--ac-muted); }
}
@media (max-width: 374px) {
  .trend-toggle strong svg { display: none; }
  .trends .trend-toggle { gap: 5px; padding-inline: 10px; }
  .trends .ac-action { padding-inline: 7px; gap: 4px; font-size: 12px; }
  .detail-list a > span:first-child { grid-column: 1/-1; }
  .detail-list .ac-action { grid-row: 2; }
}
@media (max-width: 899px) {
  .trends .plot-row { grid-template-columns: 76px minmax(20px, 1fr) 92px; gap: 3px 5px; }
  .trends .fault-row { grid-template-columns: 108px minmax(20px, 1fr) 45px; }
  .plot-row span:last-of-type { text-align: right; }
}
@media (min-width: 900px) {
  .trend-charts { grid-template-columns: minmax(0, 1.6fr) minmax(0, 1fr); gap: 24px; }
  .trends .plot-row { grid-template-columns: 82px minmax(40px,1fr) 104px; }
  .plot-row span:last-of-type { text-align: right; }
  .trends .fault-row { grid-template-columns: minmax(110px, 1.4fr) minmax(40px, 1fr) 50px; }
}
@media (prefers-reduced-motion: reduce) { .trends button:active { transform: none; } }
</style>
