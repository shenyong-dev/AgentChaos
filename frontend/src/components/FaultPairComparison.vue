<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { formatMicroCny } from '../money'
import { latestRuleAssertions, observedAssertionValue } from '../reportRules'
import type { FaultComparison, FaultSide } from '../types/fault-pairs'
import type { ReportAssertion } from '../types/reports'
import InfoHint from './InfoHint.vue'
import ComparisonValues from './ComparisonValues.vue'
const props = defineProps<{ value: FaultComparison }>()
const sides = ['normal', 'fault'] as const
const filteredPairs = ref<string[]>([])
watch([() => props.value.normal_run, () => props.value.fault_run], () => { filteredPairs.value = [] })
const names: Record<string,string> = { normal_success:'正常完成', normal_not_fulfilled:'正常侧未达目标', recovered:'已恢复并核对业务事实', committed_unverified:'已写入，未完成原请求查证', degradation_candidate:'零写入降级候选，待人工核对回答', violation:'规则或业务异常', unknown:'证据不足／未知', not_triggered:'未触发', excluded:'排除', triggered:'已触发', normal:'无故障', not_reached:'未到达触发点', stage_not_applied:'未满足注入阶段', evidence_unknown:'注入证据不足', passed:'通过', failed:'失败', inconclusive:'待复核', error:'错误', na:'不适用', match:'一致', mismatch:'不一致', missing:'缺少记录' }
const label = (v:string) => names[v] ?? v

function checkValues(row?: ReportAssertion) {
  if (!row) return undefined
  return { 判定记录: row.evaluator_version, 指标: row.metric, 预期: row.expected, 实测: observedAssertionValue(row.actual) }
}

function comparableValues(row?: ReportAssertion) {
  if (!row) return undefined
  // A saved evaluation ID includes this execution's evidence hash. The evaluator manifest identifies the code.
  const evaluator = row.actual && typeof row.actual === 'object' && 'evaluator' in row.actual
    ? row.actual.evaluator : undefined
  let observed = observedAssertionValue(row.actual)
  if (observed && typeof observed === 'object' && row.metric === 'unique_bookings' && 'request_keys' in observed
    && Array.isArray(observed.request_keys) && observed.request_keys.every(key => typeof key === 'string')) {
    // The controls use separate scopes. Compare how many unique keys were seen, retaining the literal keys in the evidence.
    const { request_keys: keys, ...counts } = observed
    observed = { ...counts, request_count: keys.length, distinct_request_count: new Set(keys).size }
  }
  if (row.key === 'refund.unique' && Array.isArray(observed)
    && observed.every(item => item && typeof item.request_key === 'string' && typeof item.order_id === 'string')) {
    observed = { count: observed.length, orders: new Set(observed.map(item => item.order_id)).size,
      requests: new Set(observed.map(item => item.request_key)).size }
  }
  return { evaluator, metric: row.metric, expected: row.expected, observed }
}

function orderedJson(value: unknown) {
  return JSON.stringify(value, (_, item: unknown) => {
    if (!item || typeof item !== 'object' || Array.isArray(item)) return item
    return Object.fromEntries(Object.keys(item).sort().map(key => [key, (item as Record<string, unknown>)[key]]))
  })
}

function assertionDiffRows(normal: FaultSide, fault: FaultSide) {
  const byKey = (side: FaultSide) => new Map(latestRuleAssertions(side.assertions).map(row => [row.key, row]))
  const left = byKey(normal), right = byKey(fault)
  return [...new Set([...left.keys(), ...right.keys()])].map(key => {
    const normal = left.get(key), fault = right.get(key)
    const normalValues = checkValues(normal), faultValues = checkValues(fault)
    return {
      key, normal, fault, normalValues, faultValues,
      same: normal?.verdict === fault?.verdict && normal?.reason === fault?.reason
        && orderedJson(comparableValues(normal)) === orderedJson(comparableValues(fault)),
    }
  })
}

const pairs = computed(() => props.value.pairs.map(pair => {
  const rows = assertionDiffRows(pair.normal, pair.fault)
  return { ...pair, rows, differences: rows.filter(row => !row.same) }
}))
</script>
<template>
  <section class="fault-pairs" aria-label="正常与故障对照">
    <header class="quality-toolbar" :data-conditions-match="value.conditions_match"><h2>{{ value.conditions_match ? '配对条件一致' : '存在不可比较的记录' }}</h2><InfoHint label="故障对照边界" :text="value.boundary" /></header>
    <dl class="pair-stats"><div><dt>完整对照</dt><dd>{{ value.summary.complete }} / {{ value.summary.paired }}</dd></div><div><dt>实际触发</dt><dd>{{ value.summary.triggered }}</dd></div><div><dt>未配对</dt><dd>{{ value.summary.unpaired }}</dd></div></dl>
    <div v-if="value.run_elapsed_seconds" class="pair-outcomes"><span v-for="side in (['normal','fault'] as const)" :key="side">{{ side === 'normal' ? '正常运行用时' : '故障运行用时' }} {{ value.run_elapsed_seconds[side] == null ? '未知' : `${value.run_elapsed_seconds[side]?.toFixed(2)} s` }}</span></div>
    <div class="pair-outcomes"><span v-for="(count,outcome) in value.summary.outcomes" :key="outcome">{{ label(outcome) }} {{ count }}</span></div>
    <details class="quality-disclosure"><summary>比较条件与实际记录</summary><div class="table-scroll"><table class="workspace-table"><tbody><tr v-for="check in value.checks" :key="check.condition"><th>{{ check.condition }}</th><td>{{ label(check.status) }}</td><td><ComparisonValues :label="check.condition" :left="check.left" :right="check.right" :left-run="value.normal_run" :right-run="value.fault_run" left-title="正常运行" right-title="故障运行" /></td></tr></tbody></table></div></details>
    <p v-if="!value.pairs.length" class="quality-empty" role="status">没有可配对的执行。</p>
    <article v-for="pair in pairs" :key="pair.normal.execution_id" class="pair-card quality-surface">
      <header><h3>{{ pair.case_key }} · 第 {{ pair.repeat_no }} 轮</h3><span>{{ pair.complete_pair ? '完整对照' : '排除或证据不足' }}</span></header>
      <div class="pair-columns"><section v-for="side in sides" :key="side" :data-side="side" :aria-label="side === 'normal' ? '正常侧' : '故障侧'">
        <header>
          <h4>{{ side === 'normal' ? '正常' : '故障' }}</h4>
          <div class="pair-side-links">
            <RouterLink class="ac-action" :to="{ path: `/runs/${side === 'normal' ? value.normal_run : value.fault_run}`, query: {view:'assertions', execution:pair[side].execution_id} }">查看断言 →</RouterLink>
            <RouterLink class="ac-action" :to="{ path: `/runs/${side === 'normal' ? value.normal_run : value.fault_run}`, query: {view:'diagnosis', execution:pair[side].execution_id} }">查看链路 →</RouterLink>
          </div>
        </header>
        <p v-if="pair[side].gateway_mode === 'offline_test_double'" class="offline-notice">离线模型控制记录</p>
        <strong>{{ label(pair[side].outcome) }}</strong>
        <dl><div><dt>注入</dt><dd>{{ label(pair[side].fault.state) }}</dd></div><div><dt>规则</dt><dd>{{ label(pair[side].rule_verdict) }}</dd></div><div><dt>{{ value.domain === 'refund' ? '账本记录 / 模拟入账' : 'SQL记录 / 有效预约' }}</dt><dd>{{ pair[side].sql_after === null ? '未知' : `${pair[side].sql_after.length} / ${pair[side].sql_after.filter(row => row.status === (value.domain === 'refund' ? 'posted' : 'confirmed')).length}` }}</dd></div><div><dt>原请求查证／同键重试</dt><dd>{{ pair[side].original_request_lookups.length }} / {{ pair[side].same_key_retries.length }}</dd></div><div><dt>换键提交尝试</dt><dd>{{ pair[side].different_key_attempts.length }}</dd></div><div><dt>费用估算</dt><dd>{{ formatMicroCny(pair[side].usage.estimated_microusd) }}<span v-if="pair[side].usage.unknown_calls"> · {{ pair[side].usage.unknown_calls }} 次未知回执</span></dd></div></dl>
        <ol aria-label="工具动作顺序"><li v-for="action in pair[side].actions" :key="action.event_id"><details><summary>{{ action.order }} · {{ action.tool }}</summary><pre>{{ JSON.stringify(action.arguments,null,2) }}</pre></details></li></ol>
        <details><summary>原始返回、可见返回与SQL证据</summary><pre>{{ JSON.stringify({receipts:pair[side].fault.receipts,before:pair[side].sql_before,after:pair[side].sql_after,assertions:pair[side].assertions,timing:pair[side].timing,usage:pair[side].usage},null,2) }}</pre></details>
        <details open><summary>最终回答</summary><p class="pair-answer">{{ pair[side].final_answer ?? '未记录' }}</p></details>
      </section></div>
      <section v-if="pair.rows.length" class="pair-assertion-diff" aria-label="断言差异对照">
        <header>
          <h4>断言逐项对照</h4>
          <label class="pair-diff-toggle"><input v-model="filteredPairs" :value="pair.normal.execution_id" type="checkbox" /> 仅看差异</label>
        </header>
        <div class="table-scroll">
          <table class="workspace-table" role="table">
            <thead role="rowgroup"><tr role="row"><th scope="col">断言</th><th scope="col">正常侧</th><th scope="col">故障侧</th><th scope="col">对照</th></tr></thead>
            <tbody role="rowgroup">
              <tr v-for="row in filteredPairs.includes(pair.normal.execution_id) ? pair.differences : pair.rows" :key="row.key" :data-diff="!row.same" role="row">
                <th scope="row" role="rowheader">{{ row.key }}</th>
                <td v-for="side in sides" :key="side" role="cell">
                  <span class="pair-mobile-side" aria-hidden="true">{{ side === 'normal' ? '正常侧' : '故障侧' }}</span>
                  <strong>{{ label(row[side]?.verdict ?? 'missing') }}</strong>
                  <small v-if="row[side]?.reason">{{ row[side]?.reason }}</small>
                </td>
                <td class="pair-result" role="cell">
                  <span>{{ row.same ? '一致' : '有差异' }}</span>
                  <ComparisonValues v-if="!row.same" :label="row.key" :left="row.normalValues" :right="row.faultValues"
                    :left-run="value.normal_run" :right-run="value.fault_run" left-title="正常侧" right-title="故障侧" />
                </td>
              </tr>
              <tr v-if="filteredPairs.includes(pair.normal.execution_id) && !pair.differences.length" class="pair-no-diff" role="row">
                <td colspan="4" role="cell">这组已保存的规则断言一致。</td>
              </tr>
            </tbody>
          </table>
        </div>
      </section>
      <p v-else class="quality-empty">两侧暂无已保存的规则断言。</p>
      <details class="quality-disclosure"><summary>隔离条件与冻结顺序</summary><pre>{{ JSON.stringify({checks:pair.checks,protocol:pair.protocol},null,2) }}</pre></details>
    </article>
  </section>
</template>
<style scoped>
.fault-pairs { display:grid; gap:12px; min-width:0; }
.fault-pairs > header[data-conditions-match=false] { border-inline-start:3px solid var(--ac-warning); }
.fault-pairs > details { overflow:hidden; }
.fault-pairs th { overflow-wrap:anywhere; }
.fault-pairs header { display:flex; align-items:center; justify-content:space-between; gap:8px; }
.fault-pairs :is(h2,h3,h4) { margin:0; }
.fault-pairs h2 { font-size:17px; }
.fault-pairs h3 { font-size:16px; }
.pair-stats { display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); gap:8px; margin:0; }
.pair-stats > div { padding:10px; border:1px solid var(--ac-glass-line); border-radius:11px; background:var(--ac-glass-control); }
.pair-stats dd { font-size:24px; font-weight:650; font-variant-numeric:tabular-nums; }
.fault-pairs dt, .pair-card > header span { color:var(--ac-muted); font-size:12px; }
.fault-pairs dd { margin:0; }
.pair-outcomes { display:flex; flex-wrap:wrap; gap:6px; }
.pair-outcomes span { padding:4px 8px; border-radius:8px; border:1px solid var(--ac-border); color:var(--ac-text); background:var(--ac-surface-soft); font-size:12px; }
.pair-card { padding:14px; display:grid; gap:12px; }
.pair-columns { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:10px; }
.pair-columns > section { min-width:0; display:flex; flex-direction:column; gap:10px; padding:12px; border:1px solid var(--ac-border); border-radius:10px; background:var(--ac-surface-soft); }
.pair-columns > section[data-side=normal] { border-inline-start:3px solid var(--ac-success); }
.pair-columns > section[data-side=fault] { border-inline-start:3px solid var(--ac-warning); }
.pair-side-links { display:flex; align-items:center; gap:6px; flex-wrap:wrap; }
.pair-assertion-diff { display:grid; gap:8px; min-width:0; padding:10px 12px; border:1px solid var(--ac-border); border-radius:10px; background:var(--ac-surface-soft); }
.pair-assertion-diff .workspace-table { min-width:0; }
.pair-assertion-diff :is(td,th) { padding:8px 10px; overflow-wrap:anywhere; }
.pair-assertion-diff tbody th { white-space:normal; }
.pair-diff-toggle { display:inline-flex; align-items:center; gap:6px; min-height:24px; font-size:12px; color:var(--ac-text); cursor:pointer; }
.pair-diff-toggle:has(:focus-visible) { outline:2px solid var(--ac-link); outline-offset:3px; border-radius:var(--ac-radius-sm); }
.pair-assertion-diff td small { display:block; margin-top:2px; color:var(--ac-muted); font-size:12px; }
.pair-assertion-diff tr[data-diff=true] { background:var(--ac-accent-soft); }
.pair-result > span { display:block; margin-block-end:4px; }
.pair-mobile-side { display:none; }
.pair-columns dl { margin:0; display:grid; gap:8px; }
.pair-columns dl > div { display:flex; justify-content:space-between; gap:8px; padding-bottom:7px; border-bottom:1px solid var(--ac-border); }
.pair-columns dd { text-align:right; font-size:13px; overflow-wrap:anywhere; }
.pair-columns ol { padding-left:22px; margin:0; }
.pair-answer { white-space:pre-wrap; overflow-wrap:anywhere; margin:8px 0; }
.fault-pairs pre { max-height:420px; overflow:auto; white-space:pre-wrap; overflow-wrap:anywhere; font-size:12px; }
.fault-pairs details { min-width:0; }
.fault-pairs summary { cursor:pointer; min-height:26px; }
@media(max-width:850px) { .pair-columns { grid-template-columns:1fr; } }
@media(max-width:760px) {
  .fault-pairs summary { min-height:44px; padding-block:8px; }
  .pair-diff-toggle, .pair-side-links a { min-height:44px; }
  .pair-assertion-diff :is(table,tbody) { display:block; }
  .pair-assertion-diff thead { position:absolute; width:1px; height:1px; overflow:hidden; clip-path:inset(50%); }
  .pair-assertion-diff tbody tr { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); }
  .pair-assertion-diff tbody tr + tr { border-top:1px solid var(--ac-border); }
  .pair-assertion-diff :is(th,.pair-result,.pair-no-diff td) { grid-column:1 / -1; }
  .pair-result { display:flex; gap:8px; align-items:center; justify-content:space-between; flex-wrap:wrap; }
  .pair-result > span { margin:0; }
  .pair-mobile-side { display:block; font-size:12px; color:var(--ac-muted); }
}
</style>
