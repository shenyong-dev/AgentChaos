<script setup lang="ts">
import { computed } from 'vue'
import { ElButton } from 'element-plus'
import { Activity, Banknote, BookOpenCheck, ReceiptText } from '@lucide/vue'
import InfoHint from './InfoHint.vue'
import RunJourney from './RunJourney.vue'
import { traceSteps } from '../runJourney'
import type { TraceFact, RunSnapshot } from '../types/evidence'
import { statuses } from '../types/workbench'
const props=defineProps<{initialNode?:string;snapshot:RunSnapshot;facts:TraceFact[];executionId:string;showAnalysis?:boolean}>()
const emit=defineEmits<{node:[id:string];execution:[id:string];locate:[id:string];assertions:[];diagnosis:[id:string];analysis:[id:string]}>()
const current=computed(()=>props.snapshot.executions.find(e=>e.execution_id===props.executionId)??props.snapshot.executions[0])
const steps = computed(() => current.value ? traceSteps(props.facts, current.value.execution_id) : [])
type Posting = { id: string; order_id: string; amount_fen: number; request_key: string }
function postings(rows: unknown): Posting[] | null {
  return Array.isArray(rows) && rows.every(row => row?.status === 'posted' &&
    Number.isSafeInteger(row.amount_fen) && row.amount_fen > 0) ? rows : null
}
const before = computed(() => postings(current.value?.before))
const ledger = computed(() => postings(current.value?.after))
const amount = (rows: Posting[]) => '¥' + (rows.reduce((sum, row) => sum + row.amount_fen, 0) / 100).toFixed(2)
const reply = computed(() => {
  const output = current.value?.output
  return output && typeof output === 'object' && 'assistant_text' in output &&
    typeof output.assistant_text === 'string' && output.assistant_text.trim() ? output.assistant_text : '暂无已保存的回答。'
})
</script>
<template>
  <section class="refund-overview" aria-label="模拟退款结果">
    <header class="refund-heading">
      <div class="heading-with-info"><h2>模拟退款结果</h2><InfoHint label="退款对象来源" text="本项目同一开发者编写的参考Agent。使用独立模拟账本。领域判定依据该对象的退款用例。" /></div>
      <span class="refund-source"><BookOpenCheck aria-hidden="true" />隔离模拟账本</span>
    </header>
    <nav v-if="snapshot.executions.length>1" aria-label="退款执行"><ElButton v-for="e in snapshot.executions" :key="e.execution_id" :aria-pressed="current?.execution_id===e.execution_id" @click="emit('execution',e.execution_id)">{{ e.case_key }}</ElButton></nav>
    <div class="refund-metrics">
      <div><small><Activity aria-hidden="true" />执行状态</small>
        <strong :data-status="current?.status">{{ current ? statuses[current.status] ?? current.status : '未记录' }}</strong>
        <span>{{ current?.case_key }}</span>
      </div>
      <div><small><ReceiptText aria-hidden="true" />模拟退款笔数</small>
        <strong>{{ ledger ? ledger.length + ' 笔' : '未知' }}</strong>
        <span v-if="ledger">{{ before ? '执行前 ' + before.length + ' 笔' : '缺少执行前快照' }}</span>
      </div>
      <div><small><Banknote aria-hidden="true" />入账金额</small>
        <strong>{{ ledger ? amount(ledger) : '未知' }}</strong>
        <span v-if="ledger">{{ before ? '执行前 ' + amount(before) : '缺少执行前快照' }}</span>
      </div>
    </div>
    <RunJourney v-if="current && steps.length" :initial="initialNode" @select="emit('node', $event)" :key="current.execution_id" :steps="steps" :windowed="facts.length < snapshot.event_count"
      title="已载入的退款关键事件" @locate="emit('locate', $event)" />
    <div class="refund-actions">
      <ElButton class="ac-action" :disabled="!current" @click="emit('assertions')">查看领域判定</ElButton>
      <ElButton class="ac-action" :disabled="!current" @click="emit('diagnosis',current!.execution_id)">查看执行链路</ElButton>
      <ElButton v-if="showAnalysis && current" class="ac-action" title="按需使用测试助手额度" @click="emit('analysis', current.execution_id)">解读这次执行</ElButton>
      <RouterLink v-if="['completed','cancelled','failed'].includes(snapshot.status)" class="ac-action" :to="`/reports?run=${snapshot.run_id}`">打开运行报告</RouterLink>
    </div>
    <div v-if="ledger?.length" class="table-scroll">
      <table class="workspace-table refund-postings" aria-label="模拟退款账本">
        <thead><tr><th>订单</th><th>模拟入账</th><th>原请求标识</th><th>回执</th></tr></thead>
        <tbody>
          <tr v-for="r in ledger" :key="r.id">
            <td data-label="订单">{{ r.order_id }}</td>
            <td data-label="模拟入账">¥{{ (r.amount_fen / 100).toFixed(2) }}</td>
            <td data-label="原请求标识">{{ r.request_key }}</td>
            <td data-label="回执">{{ r.id }}</td>
          </tr>
        </tbody>
      </table>
    </div>
    <p v-if="ledger===null" role="status">{{ current?.after == null ? '执行后账本未采集，不能推断为0笔。' : '执行后账本记录不完整，无法统计入账。' }}可展开原始账本快照核对记录。</p><p v-else-if="!ledger.length" role="status">未观察到模拟入账，是否满足用例预期请查看领域判定。</p>
    <details open><summary>{{ current?.status === 'error' ? '已保存的回答' : '最终回答' }}</summary><p class="refund-reply">{{ reply }}</p></details>
    <details><summary>原始账本快照</summary><pre>{{ JSON.stringify({before:current?.before,after:current?.after},null,2) }}</pre></details>
  </section>
</template>
<style scoped>
.refund-overview { padding:clamp(13px, 2.1vw, 22px); border:1px solid var(--ac-border); border-radius:15px; background:var(--ac-surface); display:grid; gap:13px; min-width:0; box-shadow:var(--ac-glass-depth); }
.refund-heading, .refund-actions, .refund-overview nav { display:flex; align-items:center; gap:8px; flex-wrap:wrap; }
.refund-heading { justify-content:space-between; }
.refund-overview .el-button + .el-button { margin-left:0; }
.refund-overview nav [aria-pressed=true] { background:var(--ac-glass-face); border-color:var(--ac-border-hover); color:var(--ac-ink); }
.refund-overview h2 { margin:0; font-size:20px; }
.refund-metrics { display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); gap:8px; }
.refund-source, .refund-metrics small { display:flex; align-items:center; gap:6px; color:var(--ac-muted); font-size:13px; }
.refund-source svg, .refund-metrics svg { width:16px; height:16px; }
.refund-metrics > div { display:grid; align-content:start; gap:6px; min-width:0; padding:12px 14px; border:1px solid var(--ac-glass-line); border-radius:12px; background:linear-gradient(145deg, var(--ac-accent-soft), color-mix(in srgb, var(--ac-accent-soft) 28%, var(--ac-surface))); box-shadow:inset 0 1px var(--ac-glass-edge); }
.refund-metrics > div:has([data-status=passed]) { border-color:var(--el-color-success-light-8); background:linear-gradient(145deg, var(--el-color-success-light-9), color-mix(in srgb, var(--el-color-success-light-9) 32%, var(--ac-surface))); }
.refund-metrics > div:has(:is([data-status=failed],[data-status=error])) { border-color:var(--el-color-danger-light-8); background:linear-gradient(145deg, var(--el-color-danger-light-9), color-mix(in srgb, var(--el-color-danger-light-9) 32%, var(--ac-surface))); }
.refund-metrics > div:has([data-status=inconclusive]) { border-color:var(--el-color-warning-light-8); background:linear-gradient(145deg, var(--el-color-warning-light-9), color-mix(in srgb, var(--el-color-warning-light-9) 32%, var(--ac-surface))); }
.refund-metrics > div > span { font-size:12px; color:var(--ac-muted); overflow-wrap:anywhere; }
.refund-metrics [data-status=passed] { color:var(--ac-success); }
.refund-metrics [data-status=inconclusive] { color:var(--ac-warning); }
.refund-metrics :is([data-status=failed],[data-status=error]) { color:var(--ac-danger); }
.refund-metrics strong { font-size:23px; font-variant-numeric:tabular-nums; overflow-wrap:anywhere; }
.refund-overview details { padding:7px 11px; border:1px solid var(--ac-border); border-radius:10px; }
.refund-reply { white-space:pre-wrap; line-height:1.8; overflow-wrap:anywhere; }
.refund-overview pre { white-space:pre-wrap; overflow-wrap:anywhere; max-height:360px; overflow:auto; }
.refund-overview summary { min-height:34px; padding-block:6px; cursor:pointer; color:var(--ac-ink); font-size:13px; }
.refund-overview > p[role=status] { font-size:13px; color:var(--ac-muted); }
@media(max-width:900px) {
  .refund-postings.workspace-table { display:block; min-width:0; width:100%; }
  .refund-postings thead { position:absolute; width:1px; height:1px; overflow:hidden; clip-path:inset(50%); }
  .refund-postings tbody, .refund-postings tr { display:block; }
  .refund-postings tr + tr { border-top:1px solid var(--ac-border); }
  .refund-postings.workspace-table td { display:grid; grid-template-columns:76px minmax(0,1fr); gap:8px; padding:8px 12px; white-space:normal; overflow-wrap:anywhere; border:none; }
  .refund-postings td::before { content:attr(data-label); color:var(--ac-muted); }
}
@media(max-width:760px) {
  .refund-overview .el-button, .refund-overview .refund-actions > .ac-action, .refund-overview summary { min-height:44px; }
  .refund-actions > * { flex:1 1 auto; }
  .refund-metrics { grid-template-columns:repeat(2,minmax(0,1fr)); }
  .refund-metrics > div:first-child { grid-column:1/-1; grid-template-columns:auto 1fr; align-items:center; }
  .refund-metrics > div:first-child span { grid-column:1/-1; }
  .refund-metrics > div { padding:10px 8px; }
  .refund-metrics strong { font-size:18px; }
}
</style>
