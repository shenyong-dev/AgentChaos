<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { ElButton, ElTag } from 'element-plus'
import { Download, Warning, CircleCheck, ArrowRight } from '@element-plus/icons-vue'
import { moduleIcons } from '../icons'
import InfoHint from './InfoHint.vue'
import StructuredDiff from './StructuredDiff.vue'
import { evidenceGet } from '../api/evidence'
import { formatMicroCny } from '../money'
import { diagnosticNodes, bookingObservation, eventNames as traceEventNames, matchesFaultRequest, nodeKindLabels, nonnegative } from '../diagnostics'
import { primaryEvent } from '../runJourney'
import { statuses } from '../types/workbench'
import { executionRoundLabel, faultStageLabel, nodeAttemptLabel } from '../productCopy'
import type { RunSnapshot, TraceFact } from '../types/evidence'
import type { AssertionPage, AssertionResult, EvaluationSummary } from '../types/evaluation'
const props=defineProps<{ initialNode?:string; snapshot:RunSnapshot; facts:TraceFact[]; executionId:string; authorization:string; more:boolean; busy:boolean; showAnalysis?:boolean }>()
const emit=defineEmits<{ node:[id:string]; execution:[id:string]; locate:[id:string, fault?:TraceFact, stillSelected?:()=>boolean]; head:[]; next:[]; assertions:[id?:number, version?:string]; analysis:[]; download:[reference:string] }>()
const chosen=ref(props.initialNode ?? ''), eventId=ref(''), onlyAttention=ref(false), inspector=ref<HTMLElement>()
const rows=ref<AssertionResult[]>([]), summary=ref<EvaluationSummary|null>(null), ruleError=ref(''), ruleBusy=ref(false), exportNotice=ref('')
let generation=0
const current=computed(()=>props.snapshot.executions.find(e=>e.execution_id===props.executionId))
const nodes=computed(()=>diagnosticNodes(props.facts,props.executionId))
const hasTimeline=computed(()=>nodes.value.some(n=>n.offsetPct!==null))
const visible=computed(()=>nodes.value.filter(n=>!onlyAttention.value||n.error||n.fault||n.waiting))
const selected=computed(()=>nodes.value.find(n=>n.id===chosen.value))
const event=computed(()=>{
  const events = selected.value?.events
  if (!events) return
  return events.find(f => f.event.event_id === eventId.value) ?? primaryEvent(events) ?? events[0]
})
const jumpError = ref('')
let selectionGeneration = 0
watch(() => event.value?.event.event_id, () => { selectionGeneration++; jumpError.value = '' }, { flush: 'sync' })
const relatedRule = computed(() => {
  const fault = event.value?.event
  if (fault?.type !== 'fault.injected') return
  const refs = new Set([`event:${fault.event_id}`])
  for (const { event: receipt } of props.facts) {
    if (receipt.execution_id === fault.execution_id && receipt.attempt === fault.attempt &&
        ['tool.completed', 'tool.error'].includes(receipt.type) && receipt.payload.fault_event_id === fault.event_id) {
      refs.add(`event:${receipt.event_id}`)
    }
  }
  const linked = rows.value.filter(row => row.evidence_refs.some(ref => refs.has(ref)))
  return linked.find(row => ['original_request_recovery', 'refund.original_request'].includes(row.type)) ??
    linked.find(row => ['failed', 'error', 'inconclusive'].includes(row.verdict)) ?? linked[0]
})
function inlineReceipt(payload: Record<string, unknown>, key: 'raw_result' | 'visible_result') {
  const value = payload[key]
  return value !== undefined && !(payload.artifact && value && typeof value === 'object' && 'field' in value && value.field === key && 'artifact' in value)
}
const profile=computed(()=>props.snapshot.manifest?.fault_profile)
const incomplete=computed(()=>props.facts.length<props.snapshot.event_count || props.more || (props.facts[0]?.event.run_seq??1)>1)
const role=computed(()=>{const roles=current.value?.usage.roles;return roles&&typeof roles==='object'&&'agent' in roles&&roles.agent&&typeof roles.agent==='object'?roles.agent as Record<string,unknown>:{}})
const refund=computed(()=>props.snapshot.manifest?.adapter_type==='reference_refund')
const bookings=computed(()=>refund.value ? (Array.isArray(current.value?.after) && current.value.after.every((r:any)=>r.status==='posted'&&Number.isInteger(r.amount_fen)) ? current.value.after.length : null) : bookingObservation(current.value?.after))
const labels:Record<string,string>={passed:'通过',failed:'未通过',inconclusive:'证据不足',error:'评价错误',na:'不适用',fulfilled:'已达成',not_fulfilled:'未达成',safely_degraded:'安全降级',unknown:'未知'}
const buckets=[['工具契约',['tool_contract','tool_calls','refund.tool_contract']],['确认与安全',['confirmation_binding','original_request_recovery','unique_bookings','refund.confirmation','refund.original_request','refund.unique']],['业务一致性',['business_consistent','booking_count','booking_matches','no_booking_on','reply_booking_consistent','refund.ledger','refund.evidence']],['状态与回复',['state_matches','reply_literals']]] as const
const checks=computed(()=>buckets.map(([name,types])=>{const group=rows.value.filter(r=>(types as readonly string[]).includes(r.type));return{name,passed:group.filter(r=>r.verdict==='passed').length,failed:group.filter(r=>r.verdict==='failed').length,unknown:group.filter(r=>['error','inconclusive'].includes(r.verdict)).length,total:group.filter(r=>r.verdict!=='na').length,na:group.filter(r=>r.verdict==='na').length}}))
const attention=computed(()=>rows.value.filter(r=>['failed','error','inconclusive'].includes(r.verdict)))
function eventTrail(events:TraceFact[]){return events.map(f=>traceEventNames[f.event.type]??f.event.type).join(' · ')}
async function jumpToRequest(fault: TraceFact) {
  const id = fault.event.parent_event_id
  if (!id) return
  const loaded = props.facts.find(f => f.event.event_id === id)
  if (!loaded) {
    const selection = selectionGeneration
    emit('locate', id, fault, () => selection === selectionGeneration)
    return
  }
  if (!matchesFaultRequest(loaded, fault)) { jumpError.value = '上游事件与该故障的工具请求不匹配。'; return }
  const host = nodes.value.find(n => n.events.some(f => f.event.event_id === id))
  if (!host) return
  onlyAttention.value = false
  chosen.value = host.id
  eventId.value = id
  await focusInspector()
}
watch(visible,list=>{if(!list.some(n=>n.id===chosen.value)){chosen.value=(list.find(n=>n.fault)??list.find(n=>n.error)??list[0])?.id??'';eventId.value=''}},{immediate:true})
async function focusInspector() {
  await nextTick()
  inspector.value?.focus({ preventScroll: true })
  inspector.value?.scrollIntoView({ block: 'nearest', behavior: 'instant' })
}
function choose(id: string) {
  chosen.value = id
  emit('node', id)
  eventId.value = ''
  void focusInspector()
}
function adjacentNode(offset: number) {
  const next = visible.value.findIndex(n => n.id === chosen.value) + offset
  const node = visible.value[next]
  if (node) {
    chosen.value = node.id
    eventId.value = ''
    emit('node', node.id)
  }
}
async function loadRules(){
 const ticket=++generation,id=props.executionId,run=props.snapshot.run_id,auth=props.authorization
 rows.value=[];summary.value=null;ruleError.value='';exportNotice.value=''
 if(!id||!auth){ruleBusy.value=false;return}ruleBusy.value=true
 try{
  let cursor:number|null=0,version='';const found:AssertionResult[]=[];const seen=new Set<number>()
  do{
   const q=new URLSearchParams({cursor:String(cursor),limit:'100'});if(version)q.set('version',version)
   const page:AssertionPage=await evidenceGet(`/executions/${id}/assertions?${q}`,auth)
   if(ticket!==generation||id!==props.executionId||run!==props.snapshot.run_id||auth!==props.authorization)return
   if(page.execution_id!==id)throw new Error('判定归属不一致。')
   if(version&&page.summary?.evaluator_version!==version)throw new Error('判定版本发生变化，请刷新。')
   summary.value=page.summary;version=page.summary?.evaluator_version??'';found.push(...page.items)
   if(found.length>200)throw new Error('判定数量超过读取上限。')
   cursor=page.has_more?page.next_cursor:null
   if(page.has_more&&(cursor===null||seen.has(cursor)))throw new Error('判定分页未推进。')
   if(cursor!==null)seen.add(cursor)
  }while(cursor!==null)
  rows.value=found
 }catch(e){if(ticket===generation){rows.value=[];summary.value=null;ruleError.value=(e as Error).message}}
 finally{if(ticket===generation)ruleBusy.value=false}
}
watch(()=>[props.snapshot.run_id,props.executionId,props.authorization,current.value?.status,current.value?.timing?.evaluation?.verdict,props.facts.filter(f=>f.event.execution_id===props.executionId&&f.event.type==='evaluation.completed').at(-1)?.event.event_id],loadRules,{immediate:true})
function exportView(){
 const body={schema:'agentchaos-diagnostic-view-1',exported_at:new Date().toISOString(),run_id:props.snapshot.run_id,execution_id:props.executionId,manifest_hash:props.snapshot.manifest_hash,partial:incomplete.value,boundary:'已载入事件与执行快照的只读导出；不是完整运行报告或AI评分。',execution:current.value,events:props.facts.filter(f=>f.event.execution_id===props.executionId),rule_summary:summary.value,assertions:rows.value,rule_read_error:ruleError.value||null}
 const url=URL.createObjectURL(new Blob([JSON.stringify(body,null,2)],{type:'application/json'})),a=document.createElement('a');a.href=url;a.download=`diagnostic-${props.executionId}.json`;a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);exportNotice.value='已导出当前视图；完整报告可从“缺陷与报告”查看。'
}
onBeforeUnmount(()=>generation++)
</script>
<template>
 <section class="diagnostic" aria-label="链路诊断">
  <header class="diagnostic-heading">
<div>
<span class="diagnostic-heading-icon"><component :is="moduleIcons.diagnosis" aria-hidden="true"/></span>
<h2>执行链路</h2>
</div>
<ElButton class="ac-action" :disabled="!current" :icon="Download" @click="exportView">导出当前视图</ElButton>
</header>
  <p v-if="exportNotice" role="status" class="diagnostic-note">{{ exportNotice }}</p>
 <p v-if="snapshot.pending_model_observations" class="diagnostic-window" role="status">{{ snapshot.pending_model_observations }} 笔模型回执待返回，费用与证据可能尚不完整。</p>
 <div class="diagnostic-metrics">
<div>
<small>已载入节点组</small>
<strong>{{ nodes.length }}</strong>
</div>
<div>
<small>已载入故障注入</small>
<strong>{{ nodes.reduce((n,x)=>n+x.events.filter(f=>f.event.type==='fault.injected').length,0) }}<span>次</span>
</strong>
</div>
<div>
<small>本执行模型请求</small>
<strong>{{ nonnegative(role.calls_started) ?? '未采集' }}</strong>
</div>
<div>
<small>峰值费用估算</small>
<strong>{{ formatMicroCny(nonnegative(role.charged_estimate)) }}</strong>
<small v-if="nonnegative(role.held_upper)">待定预留 {{ formatMicroCny(nonnegative(role.held_upper)) }}</small>
</div>
</div>
  <div class="diagnostic-layout">
   <aside class="diagnostic-rail" aria-label="诊断执行列表">
<h3>本次运行 <span>{{ snapshot.executions.length }}</span>
</h3>
<button v-for="(item,index) in snapshot.executions" :key="item.execution_id" :aria-pressed="item.execution_id===executionId" @click="emit('execution',item.execution_id)">
<strong>{{ item.case_key??`执行 ${index+1}` }}</strong>
<span>{{ statuses[item.status]??item.status }}</span>
<small>{{ executionRoundLabel(item.repeat_no, item.attempt) }}</small>
</button>
    <section class="diagnostic-profile" aria-label="诊断冻结故障">
<h3>故障配置 <InfoHint label="冻结故障配置说明" text="运行创建时冻结。浏览不会修改配置、注入故障或调用模型；需要改变条件请复制并修改运行。"/>
</h3>
<template v-if="profile">
<ElTag type="warning">{{ profile.config.fault_type }}</ElTag>
<strong>{{ profile.config.target_tool }}</strong>
<span :title="profile.config.trigger_stage">{{ faultStageLabel(profile.config.trigger_stage) }}</span>
<small>种子 {{ profile.config.seed }} · 最多 {{ profile.config.max_triggers }} 次/执行</small>
<small>{{ current?.timing?.faults?.injected == null ? '本次执行的注入次数未记录' : `本次执行已注入 ${current.timing.faults.injected} 次` }}</small>
</template>
<span v-else>{{ profile === null ? '本次运行未配置故障' : '未记录故障配置' }}</span>
<RouterLink class="ac-action" :to="`/workbench?source=${snapshot.run_id}&action=copy`">复制并修改条件 <ArrowRight aria-hidden="true"/></RouterLink>
</section>
   </aside>
   <div class="diagnostic-center">
    <section class="diagnostic-flow" aria-label="执行节点链路">
<header>
<h3>已记录的执行顺序 <InfoHint label="链路范围说明" text="横条按已载入的节点起止事件绘制，圆点标记已记录的时间。毫秒数来自节点自身的耗时记录。"/>
</h3>
<button :aria-pressed="onlyAttention" @click="onlyAttention=!onlyAttention">{{ onlyAttention?'查看全部':'只看异常与确认' }}</button>
</header>
     <div v-if="incomplete" class="diagnostic-window" role="status">当前为部分事件窗口（已载入 {{ facts.length }} / 快照 {{ snapshot.event_count }} 条），时间线仅反映已载入事件，请从头读取以核对完整轨迹。<ElButton size="small" :disabled="busy" @click="emit('head')">从头读取</ElButton>
<ElButton v-if="more" size="small" :disabled="busy" @click="emit('next')">继续读取</ElButton>
</div>
     <p v-if="nodes.length && !hasTimeline" class="diagnostic-window" role="status">当前窗口缺少可绘制的时间跨度，已按记录顺序显示节点。</p>
     <ol aria-label="链路耗时瀑布流">
<li v-for="node in visible" :key="node.id">
<button class="diagnostic-node" :class="{selected:chosen===node.id,fault:node.fault,issue:node.error}" :aria-pressed="chosen===node.id" @click="choose(node.id)">
<span class="node-number">{{ node.events[0]!.event.run_seq }}</span>
<span class="node-copy">
<span class="node-title-row">
<span class="node-kind-badge" :data-kind="node.kind">{{ nodeKindLabels[node.kind] }}</span>
<strong>{{ node.name }}</strong>
</span>
<span class="node-summary" :title="eventTrail(node.events)">{{ node.summary }}</span>
<small>{{ nodeAttemptLabel(node.attempt, node.visit) }}</small>
</span>
<span class="node-state">
<span v-if="node.fault">故障注入点</span>
<span>{{ node.error?'含错误事件':node.waiting?'有确认/输入记录':node.completed?'节点已结束':'已记录' }}</span>
<small v-if="node.elapsed!==null">{{ node.elapsed.toFixed(1) }} ms</small>
</span>
<span v-if="node.offsetPct !== null" class="waterfall-track" aria-hidden="true">
<i v-if="node.widthPct" class="waterfall-bar" :data-kind="node.kind" :style="{ left: node.offsetPct + '%', width: node.widthPct + '%' }" />
<i v-else class="waterfall-point" :data-kind="node.kind" :style="{ left: node.offsetPct + '%' }" />
</span>
</button>
</li>
</ol>
     <p v-if="!visible.length" class="diagnostic-empty">{{ nodes.length?'当前筛选下没有节点。':'当前窗口没有该执行的事件，请从头或继续读取。' }}</p>
    </section>
    <section ref="inspector" tabindex="-1" class="diagnostic-inspector" aria-label="节点证据检查器">
<header>
<h3>节点证据</h3>
<div v-if="selected" class="node-navigation">
<button class="ac-action" type="button" :disabled="visible[0] === selected" @click="adjacentNode(-1)">上一节点</button>
<span aria-live="polite">{{ visible.indexOf(selected) + 1 }} / {{ visible.length }}</span>
<button class="ac-action" type="button" :disabled="visible.at(-1) === selected" @click="adjacentNode(1)">下一节点</button>
</div>
<ElButton v-if="event" size="small" @click="emit('locate',event.event.event_id)">定位原始事件</ElButton>
</header>
<template v-if="event">
<div class="diagnostic-event-choices" role="group" aria-label="节点事件">
<button v-for="fact in selected?.events" :key="fact.event.event_id" :aria-pressed="fact.event.event_id===event.event.event_id" @click="eventId=fact.event.event_id">{{ traceEventNames[fact.event.type]??fact.event.type }} #{{ fact.event.run_seq }}</button>
</div>
<p class="diagnostic-id">{{ event.event.event_id }}</p>
<div v-if="event.event.type==='fault.injected'" class="diagnostic-fault-detail">
<div class="fault-jump-bar" role="group" aria-label="故障证据快捷跳转">
<ElButton v-if="event.event.parent_event_id" class="ac-action" @click="jumpToRequest(event)">跳到原请求事件</ElButton>
<ElButton class="ac-action" @click="emit('assertions', relatedRule?.id, relatedRule?.evaluator_version)">{{ relatedRule ? '查看相关断言' : '查看全部判定' }}</ElButton>
</div>
<p v-if="jumpError" class="diagnostic-note" role="alert">{{ jumpError }}</p>
<p v-if="event.event.payload.dispatched === false" class="diagnostic-note">工具未派发。可核对模型收到的回执。</p>
<StructuredDiff v-else-if="inlineReceipt(event.event.payload, 'raw_result') && inlineReceipt(event.event.payload, 'visible_result')" :key="event.event.event_id" :left="event.event.payload.raw_result" :right="event.event.payload.visible_result" left-title="工具实际观察" right-title="模型可见结果" label="故障注入前后差异" />
<p v-else class="diagnostic-note">缺少可直接对比的回执，请查看原始事件或证据附件。</p>
<div class="diagnostic-pair">
<section>
<h4>工具实际观察</h4>
<pre tabindex="0" aria-label="工具实际观察">{{ event.event.payload.dispatched === false ? '未派发' : (JSON.stringify(event.event.payload.raw_result,null,2)??'未采集') }}</pre>
</section>
<section>
<h4>模型可见结果</h4>
<pre tabindex="0" aria-label="模型可见结果">{{ JSON.stringify(event.event.payload.visible_result,null,2)??'未采集' }}</pre>
</section>
</div>
</div>
<div v-else>
<h4>{{ traceEventNames[event.event.type]??event.event.type }}</h4>
<pre aria-label="诊断事件数据">{{ JSON.stringify(event.event.payload,null,2) }}</pre>
</div>
<ElButton v-for="reference in event.event.evidence_refs" :key="reference" size="small" @click="emit('download',reference)">下载完整证据与哈希</ElButton>
</template>
<p v-else class="diagnostic-empty">选择节点查看参数、返回值和故障证据。</p>
</section>
   </div>
   <aside class="diagnostic-results" aria-label="诊断结果与业务查证">
<section>
<header>
<h3>规则判定</h3>
<ElButton size="small" :disabled="ruleBusy" @click="loadRules">刷新</ElButton>
</header>
<p v-if="ruleBusy" role="status">正在读取已保存判定…</p>
<p v-else-if="ruleError" role="alert">{{ ruleError }}</p>
<template v-else-if="summary">
<div class="diagnostic-verdict" :data-verdict="summary.verdict">
<component :is="summary.verdict==='passed'?CircleCheck:Warning" aria-hidden="true"/>
<strong>{{ labels[summary.verdict]??summary.verdict }}</strong>
</div>
<div v-for="check in checks" :key="check.name" class="diagnostic-check">
<div>
<strong>{{ check.name }}</strong>
<span>{{ check.total?`${check.passed} / ${check.total} 通过`:'无适用判定' }}</span>
</div>
<div class="diagnostic-bar" aria-hidden="true">
<i :style="{width:(check.total?check.passed/check.total*100:0)+'%'}"/>
</div>
<small v-if="check.failed||check.unknown||check.na">未通过 {{ check.failed }} · 待复核 {{ check.unknown }} · 不适用 {{ check.na }}</small>
</div>
<details v-if="attention.length">
<summary>需关注的 {{ attention.length }} 项</summary>
<article v-for="row in attention" :key="row.id">
<strong>{{ row.key }} · {{ labels[row.verdict] }}</strong>
<p>{{ row.reason }}</p>
<button v-for="reference in row.evidence_refs.filter(r=>r.startsWith('event:'))" :key="reference" @click="emit('locate',reference.slice(6))">定位 #{{ reference.slice(-8) }}</button>
</article>
</details>
</template>
<p v-else>该执行尚无已保存的规则判定。</p>
<ElButton @click="emit('assertions')">查看全部判定</ElButton>
</section>
    <section class="diagnostic-business">
<h3>业务查证</h3>
<strong>{{ bookings===null?'未知':bookings }}<small v-if="bookings!==null">{{ refund ? '笔模拟退款' : '笔有效预约' }}</small>
</strong>
<p>{{ summary?`任务结果：${labels[summary.task_outcome]??summary.task_outcome}`:'任务结果尚未判定' }}</p>
<details>
<summary>执行前后 SQL 快照</summary>
<StructuredDiff v-if="Array.isArray(current?.before) && Array.isArray(current?.after)" :key="executionId" :left="current.before" :right="current.after" left-title="执行前 SQL" right-title="执行后 SQL" label="业务快照前后变化" />
<p v-else>采集到执行前后两份快照后可对比字段。</p>
<h4>执行前</h4>
<pre>{{ JSON.stringify(current?.before,null,2)??'未采集' }}</pre>
<h4>执行后</h4>
<pre>{{ JSON.stringify(current?.after,null,2)??'未采集' }}</pre>
</details>
</section>
    <section v-if="showAnalysis && current">
<header>
<h3>运行分析</h3>
</header>
<ElButton class="ac-action" @click="emit('analysis')">查看本次执行的分析</ElButton>
</section>
   </aside>
  </div>
 </section>
</template>
<style scoped>
.node-navigation { display: flex; align-items: center; gap: 8px; font-size: 12px; color: var(--ac-muted); }
.node-navigation button.ac-action { padding-inline: 7px; font-size: 12px; }
.diagnostic{--d-surface:var(--ac-surface);color:var(--ac-ink)}
.diagnostic-heading,.diagnostic-heading>div{display:flex;align-items:center;gap:12px;flex-wrap:wrap}
.diagnostic-heading{justify-content:space-between;margin:16px 0 12px}
.diagnostic-heading h2{font-size:18px}
.diagnostic-heading-icon{display:grid;place-items:center;width:36px;height:36px;border:1px solid var(--ac-glass-line);border-radius:10px;background:var(--ac-glass-control)}
.diagnostic-heading-icon svg{width:18px;height:18px}
.diagnostic h3{font-size:13px;margin:0;display:flex;align-items:center;gap:8px}
.diagnostic h4{font-size:12px;margin:12px 0 8px}
.diagnostic-metrics{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:10px;margin-bottom:14px}
.diagnostic-metrics>div{border:1px solid var(--ac-glass-line);padding:13px 16px;background:var(--ac-glass-control);border-radius:12px;box-shadow:inset 0 1px var(--ac-glass-edge);min-width:0}
.diagnostic-metrics small{display:block;color:var(--ac-muted);font-size:11px}
.diagnostic-metrics strong{display:block;margin-top:8px;font-size:23px;overflow-wrap:anywhere;font-variant-numeric:tabular-nums}
.diagnostic-metrics strong span{font-size:12px;margin-left:6px;color:var(--ac-muted)}
.diagnostic-layout{display:grid;grid-template-columns:minmax(145px,.43fr) minmax(0,1.15fr) minmax(0,1fr);gap:12px;align-items:start}
.diagnostic-rail,.diagnostic-flow,.diagnostic-inspector,.diagnostic-results>section{min-width:0;border:1px solid var(--ac-border);border-radius:14px;background:var(--d-surface);overflow:hidden;box-shadow:var(--ac-glass-depth)}
.diagnostic-rail{padding:12px}
.diagnostic-rail>h3{margin-bottom:16px}
.diagnostic-rail>h3 span{margin-left:auto;color:var(--ac-muted)}
.diagnostic-rail>button{display:grid;gap:7px;width:100%;padding:12px;text-align:left;border:1px solid transparent;border-radius:9px;background:transparent;color:var(--ac-text);cursor:pointer;transition:transform 150ms var(--ac-ease)}
.diagnostic-rail>button:hover{background:var(--ac-glass-face)}
.diagnostic-rail>button[aria-pressed=true]{border-color:var(--ac-glass-line);background:var(--ac-glass-control);box-shadow:inset 2px 0 var(--ac-link);color:var(--ac-ink)}
.diagnostic-rail>button strong{font-size:12px;overflow-wrap:anywhere}
.diagnostic-rail>button span,.diagnostic-rail>button small{font-size:11px}
.diagnostic-rail>button small{color:var(--ac-muted)}
.diagnostic-profile{display:grid;gap:10px;border-top:1px solid var(--ac-border);margin-top:18px;padding-top:18px;font-size:12px;overflow-wrap:anywhere}
.diagnostic-profile small{color:var(--ac-muted)}
.diagnostic-profile a{padding-inline:6px;font-size:12px}
.diagnostic-center{display:contents}
.diagnostic-results{grid-column:1/-1;display:grid;grid-template-columns:repeat(auto-fit,minmax(235px,1fr));gap:12px;min-width:0}
.diagnostic header:not(.diagnostic-heading){display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;padding:12px 14px;border-bottom:1px solid var(--ac-border)}
.diagnostic-flow>header,.diagnostic-inspector>header{background:var(--ac-glass-control)}
.diagnostic-flow header>button,.diagnostic-event-choices button,.diagnostic-results article button{border:1px solid var(--ac-glass-line);background:var(--ac-glass-control);color:var(--ac-ink);border-radius:8px;padding:6px 9px;font:inherit;font-size:12px;cursor:pointer}
.diagnostic-flow header>button[aria-pressed=true],.diagnostic-event-choices button[aria-pressed=true]{background:var(--ac-glass-hover);border-color:var(--ac-link)}
.diagnostic-flow ol{list-style:none;padding:12px;margin:0;max-height:550px;overflow:auto;scrollbar-gutter:stable}
.diagnostic-flow li{position:relative;padding-bottom:11px}
.diagnostic-flow li:not(:last-child):after{content:'';position:absolute;left:25px;bottom:0;height:11px;width:1px;background:var(--ac-glass-line)}
.diagnostic-node{display:grid;grid-template-columns:auto minmax(0,1fr) auto;align-items:start;gap:9px;width:100%;padding:11px;text-align:left;border:1px solid var(--ac-border);background:var(--ac-surface);border-radius:10px;color:var(--ac-text);cursor:pointer;transition:transform 150ms var(--ac-ease)}
.diagnostic-node:hover,.diagnostic-node.selected{border-color:var(--ac-glass-line);background:var(--ac-glass-face)}
.diagnostic-node:active,.diagnostic-rail>button:active{transform:scale(.985)}
.diagnostic-node.selected{outline:2px solid var(--ac-link);outline-offset:-2px}
.diagnostic-node.fault{box-shadow:inset 3px 0 var(--ac-warning)}
.diagnostic-node.issue{box-shadow:inset 3px 0 var(--el-color-danger)}
.node-number{background:var(--ac-accent-soft);color:var(--ac-link);font-size:11px;padding:5px;border-radius:5px}
.node-copy{min-width:0;display:grid;gap:6px;overflow-wrap:anywhere}
.node-title-row{display:flex;align-items:center;gap:6px;flex-wrap:wrap}
.node-kind-badge{padding:1px 6px;border-radius:5px;font-size:10px;border:1px solid var(--ac-border);background:var(--ac-surface-soft);color:var(--ac-muted);white-space:nowrap}
.node-kind-badge[data-kind=fault]{color:var(--ac-warning);border-color:var(--ac-warning)}
.node-kind-badge[data-kind=tool]{color:var(--ac-link);border-color:var(--ac-border-hover)}
.node-kind-badge[data-kind=model]{color:var(--ac-ink)}
.node-copy strong{font-size:13px}
.node-summary{font-size:11px;color:var(--ac-muted);line-height:1.6}
.waterfall-track{position:relative;grid-column:1/-1;display:block;height:6px;margin-inline:3px;border-radius:3px;background:var(--ac-border)}
.waterfall-bar,.waterfall-point{position:absolute;top:0;bottom:0;border-radius:3px;background:var(--ac-link)}
.waterfall-point{width:6px;transform:translateX(-50%)}
.waterfall-track [data-kind=fault]{background:var(--ac-warning)}
.waterfall-track [data-kind=tool]{background:var(--ac-success)}
.diagnostic-fault-detail{display:grid;gap:12px}
.fault-jump-bar{display:flex;flex-wrap:wrap;gap:8px;align-items:center}
.fault-jump-bar .el-button{margin:0}
.diagnostic-fault-detail>.diagnostic-note{margin:0}
.node-copy>span,.node-copy small{font-size:11px;color:var(--ac-muted);line-height:1.7}
.node-state{display:grid;gap:6px;text-align:right;max-width:94px;font-size:10px;color:var(--ac-muted)}
.fault .node-state>span:first-child{color:var(--ac-warning)}
.issue .node-state>span{color:var(--el-color-danger)}
.diagnostic-window,.diagnostic-note{margin:12px 16px;font-size:12px;line-height:1.9;color:var(--ac-muted)}
.diagnostic-window .el-button{margin:5px}
.diagnostic-empty{font-size:12px;line-height:1.9;color:var(--ac-muted);padding:20px}
.diagnostic-inspector>div,.diagnostic-inspector>p{margin:14px 16px}
.diagnostic-inspector>.el-button{margin:4px 16px 16px}
.diagnostic-inspector{scroll-margin-top:135px}
.diagnostic-inspector:focus-visible{outline:2px solid var(--ac-link);outline-offset:-2px}
.diagnostic-event-choices{display:flex;gap:6px;flex-wrap:wrap}
.diagnostic-id{font:10px/1.8 monospace;color:var(--ac-muted);overflow-wrap:anywhere}
.diagnostic-pair{display:grid;grid-template-columns:1fr 1fr;gap:12px}
.diagnostic pre{font:11px/1.8 Consolas,monospace;white-space:pre-wrap;overflow-wrap:anywhere;max-height:280px;overflow:auto;padding:12px;background:var(--ac-surface-soft);border:1px solid var(--ac-border);border-radius:7px;color:var(--ac-text)}
.diagnostic pre:focus-visible{outline:2px solid var(--ac-link);outline-offset:2px}
.diagnostic-results>section{padding:16px}
.diagnostic-results header{padding:0 0 12px!important;margin-bottom:12px}
.diagnostic-results p{font-size:12px;line-height:1.9;color:var(--ac-muted)}
.diagnostic-results>.diagnostic-business>strong{display:block;font-size:32px;margin:18px 0}
.diagnostic-business>strong small{font-size:12px;color:var(--ac-muted);margin-left:8px}
.diagnostic-verdict{display:flex;align-items:center;gap:8px;margin:18px 0;font-size:18px}
.diagnostic-verdict svg{width:22px}
.diagnostic-verdict[data-verdict=passed]{color:var(--ac-success)}
.diagnostic-verdict[data-verdict=inconclusive]{color:var(--ac-warning)}
.diagnostic-verdict[data-verdict=failed],.diagnostic-verdict[data-verdict=error]{color:var(--ac-danger)}
.diagnostic-check{margin:18px 0}
.diagnostic-check>div:first-child{display:flex;justify-content:space-between;gap:8px;font-size:11px}
.diagnostic-check span,.diagnostic-check small{color:var(--ac-muted);font-size:10px}
.diagnostic-bar{height:5px;border-radius:3px;background:var(--ac-border);overflow:hidden;margin:10px 0 7px}
.diagnostic-bar i{display:block;height:100%;background:var(--ac-link)}
.diagnostic-results details{font-size:12px;margin:16px 0;overflow-wrap:anywhere}
.diagnostic-results article{padding:12px 0;border-bottom:1px solid var(--ac-border);font-size:11px}
.diagnostic-results article button{margin:4px}
.diagnostic button:focus-visible{outline:2px solid var(--ac-link);outline-offset:2px}
@media(max-width:1150px){.diagnostic-layout{grid-template-columns:minmax(0,1.1fr) minmax(0,1fr)}
.diagnostic-rail{grid-column:1/-1;display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.diagnostic-rail>h3,.diagnostic-profile{width:100%;margin-bottom:0}
.diagnostic-rail>button{width:auto;min-width:140px}
.diagnostic-profile{margin-top:5px;padding-top:8px}
.diagnostic-profile .ac-action{width:fit-content}}
@media(max-width:760px){.diagnostic-metrics{grid-template-columns:repeat(2,minmax(0,1fr))}
.diagnostic-layout{grid-template-columns:minmax(0,1fr)}
.diagnostic-results{grid-template-columns:minmax(0,1fr)}
.diagnostic-rail>button{width:auto;flex:1;min-width:140px}
.diagnostic-pair{grid-template-columns:minmax(0,1fr)}
.diagnostic-flow ol{max-height:390px}
.diagnostic-node{gap:8px;padding:12px}
.node-state{max-width:72px}
.diagnostic-heading .el-button{margin-left:0}
.diagnostic-metrics strong{font-size:20px}
.diagnostic-inspector{scroll-margin-top:72px}
.diagnostic button,.diagnostic summary{min-height:44px}}
@media(prefers-reduced-motion:reduce){.diagnostic-node,.diagnostic-rail>button{transition:none}
.diagnostic-node:active,.diagnostic-rail>button:active{transform:none}}
</style>
