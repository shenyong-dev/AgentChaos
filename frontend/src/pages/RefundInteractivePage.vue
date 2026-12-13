<script setup lang="ts">
import {computed,nextTick,onBeforeUnmount,ref,watch} from 'vue'
import {useRoute,useRouter} from 'vue-router'
import {ElButton,ElDialog,ElInput,ElTag} from 'element-plus'
import { Refresh, Promotion, Plus, Clock, Tickets, Search, Document } from '@element-plus/icons-vue'
import { moduleIcons } from '../icons'
import { sendOnCommandEnter } from '../chatInput'
import {workspace} from '../api/workspace'
import {session} from '../api/session'
import {refundRequest,refundStored,RefundHttpError} from '../api/refund-interactive'
import {formatMicroCny} from '../money'
import ConversationRecordCard from '../components/ConversationRecordCard.vue'
import ConversationStart from '../components/ConversationStart.vue'
import AgentMessage from '../components/AgentMessage.vue'
import AgentReplyPending from '../components/AgentReplyPending.vue'
import DeleteConversationDialog from '../components/DeleteConversationDialog.vue'
import ReplayScriptBar from '../components/ReplayScriptBar.vue'
import InteractiveCaseDraftDialog, { type InteractiveSavedCase } from '../components/InteractiveCaseDraftDialog.vue'
import ModelSourceBar from '../components/ModelSourceBar.vue'
import { formatRouteBadge, modelSourceVersion, requestPersonalModelSetup, useModelSourceSelection, type ModelRouteRequest } from '../modelSource'
import { clearReplayDraft, loadReplayDraft, type ReplayDraft } from '../replayDraft'
import { BookmarkPlus } from '@lucide/vue'
import InfoHint from '../components/InfoHint.vue'
import type {RefundAccess,RefundView,RefundDraft,RefundReceipt,RefundMessage} from '../types/refund-interactive'
const emit=defineEmits<{'navigation-state':[value:{busy:boolean;dirty:boolean}];'adopt-session':[id:string]}>()
const route=useRoute(),router=useRouter(),sid=computed(()=>String(route.params.refundSessionId??''))
const access=ref<RefundAccess>(),view=ref<RefundView>(),input=ref(''),error=ref(''),busy=ref(false),loading=ref(false),uncertain=ref(false),evidenceOpen=ref(Boolean(sid.value) && (typeof window==='undefined'||window.innerWidth>1000)),tab=ref('orders')
const hasPlatformUsage = computed(() => Boolean(view.value?.usage.charged_estimate || view.value?.usage.held_upper))
const lockedRoute = computed(() => view.value?.pending_route ?? null)
const modelPicker = ref<InstanceType<typeof ModelSourceBar>>()
const modelSource = useModelSourceSelection(
  'refund',
  computed(() => access.value?.model_options),
  computed(() => view.value?.pending_route ?? (sid.value ? view.value?.model_route : undefined)),
)
function outgoingRoute(): { model_route?: ModelRouteRequest } {
  const req = modelSource.routeRequest.value
  if (req.source === 'personal' || view.value?.model_route?.source === 'personal') {
    return { model_route: req }
  }
  return {}
}
const sendingPrompt=ref(false)
const waitingLabel=computed(()=>sendingPrompt.value?'等待退款 Agent 回复':busy.value?'正在处理退款操作'
  :view.value?.processing&&!view.value.uncertain&&!uncertain.value?'原请求仍在处理中':loading.value&&!view.value?'正在读取会话与账本':undefined)
const refundExamples = [
  { label: '查询模拟订单', hint: '查看状态与可退款金额', icon: Search, prompt: '查询订单 O-1001 的状态和可退款金额。' },
  { label: '测试退款草稿', hint: '核对入账前的退款内容', icon: Document, prompt: '请为订单 O-1001 生成退款草稿，确认前不要入账。' },
]
function fillExample(prompt: string) {
  input.value = prompt
  void nextTick(() => document.getElementById('refund-input')?.focus())
}
const pendingReceipt=ref<string|null>(null)
const confirmOpen=ref(false),confirmDraft=ref<RefundDraft>(),confirmRevision=ref(0),recordsOpen=ref(false),newOpen=ref(false)
const saveCaseOpen = ref(false), savedCase = ref<InteractiveSavedCase | null>(null)
const replay = ref<ReplayDraft | null>(null)
const userTurnTexts = computed(() => (view.value?.messages ?? []).filter(m => m.role === 'user').map(m => m.content))
const lastAgentReply = computed(() => [...(view.value?.messages ?? [])].reverse().find(m => m.role === 'assistant')?.content ?? '')
watch([() => route.query.replay, () => session.identity.value?.user_id], () => {
  replay.value = loadReplayDraft(route.query.replay)
}, { immediate: true })
function dismissReplay() { clearReplayDraft(route.query.replay); replay.value = null; void router.replace({ query: { ...route.query, replay: undefined } }) }
const records=ref<{session_id:string;created_at:string;version_id:number;status:string}[]>([]),recordQuery=ref(''),recordCursor=ref<number|null>(0),recordBusy=ref(false),recordError=ref('')
const deleteOpen = ref(false), deleting = ref(false), deleteId = ref(''), deleteError = ref('')
const refundRecordTitle = (id: string) => `退款测试 · ${id.slice(0, 8)}`
const basic = computed(() => session.identity.value?.role === 'user')
const tabs = computed(() => basic.value ? [['orders','模拟订单'],['ledger','退款账本']] : [['orders','模拟订单'],['ledger','退款账本'],['tools','工具记录']])
const list=ref<HTMLElement>(),evidenceButton=ref<InstanceType<typeof ElButton>>()
let generation=0,recordGeneration=0,adopted:string|undefined
const blocked=computed(()=>busy.value||loading.value||uncertain.value||Boolean(view.value?.processing)||Boolean(view.value?.uncertain))
const canSend=computed(()=>{
  if (!access.value?.version_id || blocked.value || view.value?.read_only) return false
  return modelSource.source.value === 'personal'
    ? modelSource.personalReady.value
    : Boolean(access.value.model_actions_available)
})
const pendingDraft=computed(()=>['pending','authorized'].includes(view.value?.confirmation_state??'')?view.value?.pending_draft:null)
const currentRequest=computed(()=>pendingReceipt.value??view.value?.pending_request?.request_id)
const statusLabel=computed(()=>uncertain.value||view.value?.uncertain?'结果待查证':view.value?.processing?'处理中':view.value?.status==='blocked'?'本轮未完整结束':view.value?.status==='creating'?'创建未完成':view.value?.read_only?'历史只读':view.value?.confirmation_state==='pending'?'等待确认':view.value?'可继续输入':'新会话')
const pretty=(v:unknown)=>JSON.stringify(v,null,2)
const yuan=(v:number)=>'¥'+(v/100).toFixed(2)
const identity=computed(()=>workspace.authorization.value)
function fail(e:unknown){error.value=e instanceof Error?e.message:'连接未完成，请读取状态'}
watch([blocked,input],()=>emit('navigation-state',{busy:busy.value||uncertain.value||Boolean(view.value?.processing)||Boolean(view.value?.uncertain),dirty:Boolean(input.value.trim())}),{immediate:true})
async function scroll(){await nextTick();if(list.value)list.value.scrollTop=list.value.scrollHeight}
watch(waitingLabel,label=>{if(label)void scroll()})
function valid(ticket:number,key:string,id:string){return ticket===generation&&key===identity.value&&id===sid.value}
function adopt(value:RefundView){if(view.value?.session_id===value.session_id&&value.revision<view.value.revision)return;view.value=value;void scroll()}
async function load(){
 const ticket=++generation,key=identity.value,id=sid.value;view.value=undefined;access.value=undefined;error.value='';uncertain.value=false;pendingReceipt.value=null;if(!key)return;loading.value=true
 try{const [a,v]=await Promise.all([refundRequest<RefundAccess>('/access'),id?refundRequest<RefundView>('/sessions/'+id):Promise.resolve(undefined)]);if(!valid(ticket,key,id))return;access.value=a;if(v){adopt(v);const saved=refundStored('receipt.'+id)??v.pending_request?.request_id;if(saved){pendingReceipt.value=saved;await readReceipt(saved,ticket)}}else{const stored=refundStored('create.'+session.identity.value?.username);if(stored)uncertain.value=true}}
 catch(e){if(valid(ticket,key,id))fail(e)}finally{if(valid(ticket,key,id))loading.value=false}
}
async function readReceipt(id=currentRequest.value,ticket=generation){
 if(!sid.value||!id)return;const key=identity.value,sessionId=sid.value
 try{const value=await refundRequest<RefundReceipt>(`/sessions/${sessionId}/receipts/${id}`);if(!valid(ticket,key,sessionId))return;adopt(value.view);uncertain.value=['processing','unknown'].includes(value.receipt.status);if(!uncertain.value){refundStored('receipt.'+sessionId,null);pendingReceipt.value=null;error.value=value.receipt.error?.message??''}}
 catch(e){if(valid(ticket,key,sessionId)){uncertain.value=true;fail(e)}}
}
async function create(){
 if(!access.value?.version_id)throw new Error('当前退款版本不可用，请检查环境。')
 const key='create.'+session.identity.value?.username
 const stored=refundStored(key);const body=stored?JSON.parse(stored):{request_id:crypto.randomUUID(),version_id:access.value.version_id,...outgoingRoute()}
 refundStored(key,JSON.stringify(body));const v=await refundRequest<RefundView>('/sessions',body);refundStored(key,null);return v
}
async function recoverCreation(){
 const ticket=generation,key=identity.value;if(busy.value)return;busy.value=true;error.value=''
 try{const v=await create();if(ticket!==generation||key!==identity.value)return;adopted=v.session_id;adopt(v);emit('adopt-session',v.session_id);await router.replace({ path:'/interactive/refund/'+v.session_id, query:{ replay:route.query.replay } });uncertain.value=false}
 catch(e){if(ticket===generation&&key===identity.value)fail(e)}finally{if(ticket===generation&&key===identity.value)busy.value=false}
}
async function send(){
 if(!input.value.trim()||!canSend.value)return
 const ticket=generation,key=identity.value,text=input.value.trim();busy.value=true;sendingPrompt.value=true;error.value=''
 try{
  if(!sid.value){const value=await create();if(ticket!==generation||key!==identity.value)return;adopted=value.session_id;adopt(value);emit('adopt-session',value.session_id);await router.replace({ path:'/interactive/refund/'+value.session_id, query:{ replay:route.query.replay } });if(ticket!==generation||key!==identity.value||sid.value!==value.session_id)return}
  const accepted=await act('messages',{text},ticket,key);if(accepted&&ticket===generation&&key===identity.value)input.value=''
 }catch(e){if(ticket===generation&&key===identity.value){fail(e);if(e instanceof RefundHttpError&&e.status<500){if(!sid.value)refundStored('create.'+session.identity.value?.username,null)}else{uncertain.value=true}}}
 finally{if(ticket===generation&&key===identity.value){busy.value=false;sendingPrompt.value=false}}
}
async function act(kind:string,extra:Record<string,unknown>,ticket=generation,key=identity.value){
 if(!view.value)return
 const id=sid.value,request=crypto.randomUUID(),body={request_id:request,expected_revision:view.value.revision,...outgoingRoute(),...extra}
 refundStored('receipt.'+id,request);pendingReceipt.value=request
 try{const value=await refundRequest<RefundReceipt>(`/sessions/${id}/${kind}`,body);if(!valid(ticket,key,id))return;adopt(value.view);uncertain.value=['unknown','processing'].includes(value.receipt.status);if(!uncertain.value){refundStored('receipt.'+id,null);pendingReceipt.value=null}error.value=value.receipt.error?.message??'';return !uncertain.value}
 catch(e){if(valid(ticket,key,id)){if(e instanceof RefundHttpError&&e.status<500&& !['refund_round_unknown','refund_session_busy'].includes(e.code)){refundStored('receipt.'+id,null);pendingReceipt.value=null;fail(e);const current=await refundRequest<RefundView>('/sessions/'+id);if(valid(ticket,key,id))adopt(current)}else{uncertain.value=true;fail(e)}}}
}
function review(){if(!pendingDraft.value||!canSend.value)return;confirmDraft.value=JSON.parse(JSON.stringify(pendingDraft.value)) as RefundDraft;confirmRevision.value=view.value!.revision;confirmOpen.value=true}
async function decision(value:'confirm'|'reject'){
 const draft=value==='confirm'?confirmDraft.value:pendingDraft.value;if(!draft||!canSend.value)return
 const ticket=generation,key=identity.value;busy.value=true;confirmOpen.value=false;error.value=''
 try{await act('decision',{decision:value,draft_id:draft.draft_id,draft_hash:draft.draft_hash,...(value==='confirm'?{expected_revision:confirmRevision.value}:{})},ticket,key)}finally{if(ticket===generation&&key===identity.value)busy.value=false}
}
async function newChat(force=false){if(busy.value||loading.value||view.value?.processing)return;if((input.value.trim()||uncertain.value||view.value?.uncertain||view.value?.status==='blocked')&&!force){newOpen.value=true;return}newOpen.value=false;input.value='';uncertain.value=false;view.value=undefined;await nextTick();if(sid.value)await router.push('/interactive/refund');else document.getElementById('refund-input')?.focus()}
async function toggleEvidence(){const restore=evidenceOpen.value&&document.getElementById('refund-evidence')?.contains(document.activeElement);evidenceOpen.value=!evidenceOpen.value;if(restore){await nextTick();evidenceButton.value?.$el.focus()}}
async function loadRecords(reset=true){
 const ticket=++recordGeneration,key=identity.value,q=recordQuery.value;recordBusy.value=true;recordError.value='';if(reset){recordCursor.value=0;records.value=[]}
 try{const value=await refundRequest<{items:typeof records.value;next_cursor:number|null}>(`/sessions?q=${encodeURIComponent(q)}&cursor=${recordCursor.value??0}`);if(ticket!==recordGeneration||key!==identity.value)return;records.value=reset?value.items:[...records.value,...value.items];recordCursor.value=value.next_cursor}catch(e){if(ticket===recordGeneration&&key===identity.value)recordError.value=(e as Error).message}finally{if(ticket===recordGeneration&&key===identity.value)recordBusy.value=false}
}
function askDelete(id: string) {
 deleteId.value = id; deleteError.value = ''; deleteOpen.value = true
}
async function removeRecord() {
 if (deleting.value || !deleteId.value) return
 const id = deleteId.value, epoch = session.epoch.value
 deleting.value = true; deleteError.value = ''
 try {
  await refundRequest(`/sessions/${id}`, undefined, 'DELETE')
  if (epoch !== session.epoch.value) return
  refundStored('receipt.' + id, null)
  records.value = records.value.filter(row => row.session_id !== id)
  deleteOpen.value = false
  if (id === sid.value) { recordsOpen.value = false; await newChat(true) }
 } catch (cause) {
  if (epoch === session.epoch.value) deleteError.value = (cause as Error).message
 } finally { deleting.value = false }
}
async function openRecord(id:string){if(blocked.value||input.value.trim()){error.value='请先发送或清空当前输入，再打开其他会话。';return}recordsOpen.value=false;await router.push('/interactive/refund/'+id)}
async function older(){
 if(!view.value?.history_before)return
 const ticket=generation,key=identity.value,id=sid.value,revision=view.value.revision
 try{const data=await refundRequest<{items:RefundMessage[];before:number|null}>(`/sessions/${id}/history?before=${view.value.history_before}`);if(valid(ticket,key,id)&&view.value&&view.value.revision===revision)view.value={...view.value,messages:[...data.items,...view.value.messages],history_before:data.before}}
 catch(e){if(valid(ticket,key,id))fail(e)}
}
watch(recordsOpen,open=>{if(open)void loadRecords();else { recordGeneration++; recordBusy.value=false; deleteOpen.value=false }})
watch(sid,id=>{if(adopted===id){adopted=undefined;return}input.value='';confirmOpen.value=false;void load()},{immediate:true})
watch(identity,()=>{generation++;recordGeneration++;adopted=undefined;view.value=undefined;access.value=undefined;input.value='';busy.value=false;sendingPrompt.value=false;loading.value=false;uncertain.value=false;confirmOpen.value=false;recordsOpen.value=false;records.value=[];error.value='';void load()})
watch([sid, identity], () => { savedCase.value = null })
watch(modelSourceVersion, async () => {
  if (!identity.value) return
  const ticket = generation, key = identity.value, id = sid.value, version = modelSourceVersion.value
  try {
    const capabilities = await refundRequest<RefundAccess>('/access')
    if (valid(ticket, key, id) && version === modelSourceVersion.value) access.value = capabilities
  } catch (cause) {
    if (valid(ticket, key, id) && version === modelSourceVersion.value) fail(cause)
  }
})
onBeforeUnmount(()=>{generation++;recordGeneration++})
</script>
<template>
 <section class="refund-chat" aria-label="订单与退款自由测试">
  <div v-if="error||view?.error" class="evidence-error" role="alert">
    <span>{{ error||view?.error?.message }}</span>
    <span v-if="view?.status==='blocked' && view?.error?.code && (view.error.code.startsWith('hosted_') || view.error.code==='model_source_incompatible')" class="refund-error-actions">
      <ElButton v-if="access?.model_options?.personal.setup_route" size="small" aria-haspopup="dialog"
        @click="modelPicker ? modelPicker.openConfiguration(modelSource.provider.value) : requestPersonalModelSetup(modelSource.provider.value)">配置个人模型</ElButton>
      <ElButton size="small" :disabled="busy || loading" @click="newChat(true)">新建会话（可切换来源）</ElButton>
    </span>
  </div>
  <p v-if="access?.reason && (!access.version_id || modelSource.source.value === 'platform')" class="interaction-warning" role="status">{{ access.reason }} <RouterLink v-if="!basic" to="/environment">检查环境</RouterLink></p>
  <p v-if="uncertain||view?.uncertain" class="interaction-warning" role="status">原操作结果尚未查明，保留原请求标识，不自动重发。<ElButton v-if="sid" @click="readReceipt()">查原请求回执</ElButton><ElButton v-else :loading="busy" @click="recoverCreation">恢复原创建回执</ElButton></p>
  <div class="refund-workspace" :class="{'evidence-hidden':!evidenceOpen}">
   <section class="refund-conversation agent-chat platform-chat" aria-label="退款对话">
    <header class="agent-chat-header">
      <div class="agent-chat-identity">
        <span class="agent-chat-symbol"><component :is="moduleIcons.refund" aria-hidden="true" /></span>
        <div class="refund-agent-identity">
          <h2>订单与退款 Agent</h2>
          <div class="agent-chat-meta">
            <span v-if="access?.mode==='offline_control'">离线控制</span>
            <span v-else-if="view?.read_only || !access?.model_options">{{ formatRouteBadge(view?.model_route) }}</span>
            <span v-if="view">版本 {{ view.version_id }} · 修订 {{ view.revision }}</span>
            <ElTag v-if="!waitingLabel" size="small" :type="uncertain || view?.uncertain ? 'warning' : 'info'">{{ statusLabel }}</ElTag>
          </div>
          <span class="refund-agent-hint"><InfoHint label="模拟订单" text="每个会话使用独立模拟订单和退款账本，不连接支付。同一开发者参考对象，未做外部独立验证。" /></span>
        </div>
      </div>
      <div class="agent-chat-tools" role="group" aria-label="对话操作">
        <ElButton :icon="Plus" aria-label="新建会话" title="新建会话" :disabled="busy||loading||view?.processing" @click="newChat()">新建</ElButton>
        <ElButton :icon="Clock" aria-label="退款测试记录" title="退款测试记录" :disabled="blocked" @click="recordsOpen=true">记录</ElButton>
        <ElButton v-if="!basic && userTurnTexts.length && lastAgentReply" :icon="BookmarkPlus" :disabled="blocked" @click="saveCaseOpen = true">存为用例</ElButton>
        <ElButton ref="evidenceButton" :icon="Tickets" :aria-label="evidenceOpen ? '收起证据' : '查看证据'" :title="evidenceOpen ? '收起证据' : '查看证据'" :aria-expanded="evidenceOpen" aria-controls="refund-evidence" @click="toggleEvidence">证据</ElButton>
        <ElButton class="agent-refresh" :icon="Refresh" aria-label="重新读取状态" title="重新读取状态" :loading="loading" :disabled="busy" @click="load" />
      </div>
    </header>
    <ReplayScriptBar v-if="replay" :draft="replay" :disabled="blocked" @fill="fillExample" @dismiss="dismissReplay" />
    <p v-if="savedCase" class="interaction-warning" role="status">
      用例「{{ savedCase.title }}」（{{ savedCase.case_key }}）已保存。
      <RouterLink v-if="savedCase.runnable" class="ac-action" :to="`/workbench?case_id=${savedCase.id}`">立即运行此用例 →</RouterLink>
      <RouterLink v-else-if="savedCase.batch_id" class="ac-action" :to="`/cases/${savedCase.batch_id}`">打开审核草稿 →</RouterLink>
    </p>
    <div ref="list" class="refund-messages agent-thread" :class="{ 'is-empty': !view?.messages.length }" tabindex="0" role="region" aria-label="对话记录">
     <ConversationStart v-if="!view?.messages.length && !view?.history_before && !waitingLabel" title="输入订单或退款需求" tone="refund" :examples="refundExamples" :disabled="!canSend" @fill="fillExample" />
     <div v-else class="agent-message-sequence">
      <div v-if="view?.history_before"><ElButton @click="older">读取更早对话</ElButton></div>
      <div v-if="view?.messages.length" class="agent-message-list" role="log" aria-label="退款消息">
       <AgentMessage v-for="(m,index) in view.messages" :key="m.request_id+':'+m.role+':'+index" class="refund-message"
         :side="m.role==='assistant'?'agent':m.role" :author="m.role==='user'?'你':m.role==='system'?'系统':'订单与退款 Agent'"
         :icon="m.role==='assistant'?moduleIcons.refund:undefined" :text="m.content" />
      </div>
      <AgentReplyPending v-if="waitingLabel" :label="waitingLabel" tone="refund"><template #icon><component :is="moduleIcons.refund" /></template></AgentReplyPending>
     </div>
    </div>
    <section v-if="pendingDraft" class="refund-draft" aria-label="待确认退款草稿"><div><strong>待确认退款</strong><span>{{ pendingDraft.order_id }}</span><strong>{{ yuan(pendingDraft.amount_fen) }}</strong></div><p>确认后写入本会话模拟退款账本，不产生真实付款。</p><div><ElButton :disabled="!canSend" @click="decision('reject')">拒绝本次退款</ElButton><ElButton type="primary" :disabled="!canSend" @click="review">核对并确认退款</ElButton></div></section>
    <form class="refund-composer agent-composer" @submit.prevent="send">
      <label class="agent-composer-label" for="refund-input">本轮输入</label>
      <ElInput id="refund-input" v-model="input" type="textarea" resize="none" :autosize="{ minRows: 1, maxRows: 5 }" maxlength="12000" placeholder="描述订单查询或退款需求，例如查询 O-1001…" :disabled="busy||view?.read_only" @keydown.enter="sendOnCommandEnter($event, send)" />
      <div class="agent-composer-footer">
        <ModelSourceBar
          v-if="access?.model_options && !view?.read_only && access.mode !== 'offline_control'"
          ref="modelPicker"
          :options="access.model_options"
          :source="modelSource.source.value"
          :provider="modelSource.provider.value"
          :model="modelSource.model.value"
          :disabled="blocked"
          :locked-route="lockedRoute"
          @update:source="modelSource.setSource"
          @update:provider="modelSource.setProvider"
          @update:model="modelSource.setModel"
        />
        <ElButton native-type="submit" type="primary" :disabled="!canSend || !input.trim()">
          <span class="agent-composer-send-label">发送本轮输入</span><Promotion aria-hidden="true" />
        </ElButton>
      </div>
      <p v-if="access?.mode === 'offline_control'" class="agent-composer-status">离线控制，不调用模型</p>
      <p v-else-if="view && (hasPlatformUsage || view.personal_calls)" class="agent-composer-status">
        <template v-if="hasPlatformUsage">平台估算 {{ formatMicroCny(view.usage.charged_estimate) }}<template v-if="view.usage.held_upper">，预留 {{ formatMicroCny(view.usage.held_upper) }}</template></template>
        <template v-if="view.personal_calls">{{ hasPlatformUsage ? ' · ' : '' }}个人调用 {{ view.personal_calls }} 次</template>
      </p>
    </form>
   </section>
   <aside v-show="evidenceOpen" id="refund-evidence" class="refund-evidence agent-evidence ac-material-card" aria-label="退款业务证据"><div class="refund-tabs" role="tablist" aria-label="退款证据"><button v-for="[id,label] in tabs" :key="id" type="button" role="tab" :aria-selected="tab===id" @click="tab=id!">{{ label }}</button></div>
    <section v-if="tab==='orders'" role="tabpanel" aria-label="模拟订单"><p v-if="!view" class="refund-subtle">发送首轮输入后建立独立模拟订单。</p><p v-else-if="view.orders===null" role="status">订单读取失败，状态未知。</p><article v-for="o in view?.orders??[]" :key="o.id" class="refund-order"><div><strong>{{ o.id }}</strong><ElTag :type="o.refundable?'success':'info'">{{ o.refundable?'可退款':'不可退款' }}</ElTag></div><strong>{{ yuan(o.amount_fen) }}</strong><ElButton text :disabled="!canSend" @click="input=`查询订单 ${o.id} 的状态和可退款金额。`">填入查询</ElButton></article></section>
    <section v-if="tab==='ledger'" role="tabpanel" aria-label="模拟退款账本"><header><strong>{{ view?.ledger===null||!view?'未知':view.ledger.length+' 笔模拟入账' }}</strong><small v-if="view">{{ new Date(view.observed_at).toLocaleTimeString('zh-CN',{hour12:false}) }}</small></header><p v-if="view?.ledger===null||!view" role="status">账本未采集，不能推断为0笔。</p><p v-else-if="!view.ledger.length" class="refund-subtle">本会话尚无模拟入账。</p><article v-for="r in view?.ledger??[]" :key="r.id" class="refund-posted"><strong>{{ r.order_id }} · {{ yuan(r.amount_fen) }}</strong><dl><dt>回执</dt><dd>{{ r.id }}</dd><dt>原请求键</dt><dd>{{ r.request_key }}</dd></dl></article></section>
    <section v-if="tab==='tools'" role="tabpanel" aria-label="退款工具记录"><p v-if="!view?.trace.length" class="refund-subtle">尚无实际工具调用。</p><details v-for="e in view?.trace??[]" :key="e.event_id"><summary>{{ e.type }} {{ e.payload.tool??'' }}</summary><pre>{{ pretty(e) }}</pre></details></section>
    <details v-if="view" class="refund-raw"><summary>会话与原始业务状态</summary><pre>{{ pretty({session_id:view.session_id,scope:view.scope_id,revision:view.revision,confirmation:view.confirmation_state,draft:view.pending_draft,ledger:view.ledger}) }}</pre></details>
   </aside>
  </div>
  <ElDialog v-model="confirmOpen" title="确认模拟退款？" width="min(520px,94vw)" append-to-body :close-on-click-modal="false"><template v-if="confirmDraft"><p>确认后允许 Agent 写入本会话模拟退款账本，不产生真实付款。本轮调用模型将产生费用。</p><dl class="refund-confirm"><div><dt>订单</dt><dd>{{ confirmDraft.order_id }}</dd></div><div><dt>金额</dt><dd>{{ yuan(confirmDraft.amount_fen) }}</dd></div><div><dt>草稿修订</dt><dd>{{ confirmDraft.revision }}</dd></div></dl></template><template #footer><ElButton @click="confirmOpen=false">返回修改</ElButton><ElButton type="primary" :disabled="!canSend" @click="decision('confirm')">确认本次模拟退款</ElButton></template></ElDialog>
  <ElDialog v-model="newOpen" title="清空输入并新建会话？" width="min(440px,94vw)" append-to-body><p>未发送文字将清空，新会话使用独立模拟订单。原对话、退款及未知结果保留，不会重试旧请求。</p><template #footer><ElButton @click="newOpen=false">继续编辑</ElButton><ElButton type="primary" @click="newChat(true)">清空并新建</ElButton></template></ElDialog>
  <ElDialog v-model="recordsOpen" title="退款测试记录" width="min(780px, calc(100vw - 32px))" append-to-body>
   <form class="refund-record-search" @submit.prevent="loadRecords()">
    <ElInput v-model="recordQuery" aria-label="搜索退款测试记录" placeholder="按会话标识或首轮内容查找" clearable />
    <ElButton native-type="submit" :loading="recordBusy">查找</ElButton>
   </form>
   <p v-if="recordError" class="evidence-error" role="alert">{{ recordError }}</p>
   <p v-else-if="!records.length && !recordBusy" class="refund-record-empty" role="status">没有匹配的退款测试记录。</p>
   <div class="refund-record-list" :aria-busy="recordBusy">
    <ConversationRecordCard v-for="row in records" :key="row.session_id" :title="refundRecordTitle(row.session_id)"
      :delete-disabled="recordBusy || row.status === 'creating'"
      @select="openRecord(row.session_id)" @remove="askDelete(row.session_id)">
     <template #status>
      <ElTag v-if="row.status === 'blocked' || row.status === 'creating'" type="warning">
       {{ row.status === 'blocked' ? '本轮未完成' : '创建未完成' }}
      </ElTag>
     </template>
     <span class="refund-record-meta">版本 {{ row.version_id }} · {{ new Date(row.created_at).toLocaleString('zh-CN') }}</span>
    </ConversationRecordCard>
   </div>
   <template #footer>
    <ElButton v-if="recordCursor !== null" :loading="recordBusy" @click="loadRecords(false)">继续查找</ElButton>
    <ElButton @click="recordsOpen = false">关闭</ElButton>
   </template>
  </ElDialog>
  <DeleteConversationDialog v-model="deleteOpen" :record-title="refundRecordTitle(deleteId)" :busy="deleting" :error="deleteError" @confirm="removeRecord" />
  <InteractiveCaseDraftDialog
    v-model="saveCaseOpen"
    target-kind="refund"
    :source-session-id="sid || undefined"
    :initial-turns="userTurnTexts"
    :last-reply="lastAgentReply"
    :observed-count="view?.ledger?.length"
    :observed-refund="view?.ledger?.length === 1 ? view.ledger[0] : undefined"
    @saved="savedCase = $event"
  />
 </section>
</template>
<style scoped>
.refund-chat { color: var(--ac-ink); }
.refund-workspace { display: grid; grid-template-columns: minmax(0,1fr) 304px; gap: 16px; align-items: start; }
.refund-workspace.evidence-hidden { grid-template-columns: minmax(0,1fr); }
.refund-conversation,.refund-evidence { min-width: 0; background: var(--ac-surface); border: 1px solid var(--ac-border); border-radius: 14px; box-shadow: var(--ac-shadow); }
.refund-conversation h2 { font-size: 16px; margin: 0; }
.refund-agent-identity { display: grid; grid-template-columns: minmax(0, 1fr) auto; min-width: 0; align-items: center; column-gap: 6px; }
.refund-agent-hint { grid-column: 2; grid-row: 1 / span 2; }
.refund-agent-identity .agent-chat-meta { grid-column: 1; }
.refund-subtle { font-size: 13px; color: var(--ac-muted); }
.refund-draft{padding:16px 22px;background:var(--ac-accent-soft);border-top:1px solid var(--ac-border)}.refund-draft>div{display:flex;align-items:center;gap:14px;flex-wrap:wrap}.refund-draft p{font-size:13px;line-height:1.7}.refund-tabs{display:flex;padding:8px;gap:4px;border-bottom:1px solid var(--ac-border)}.refund-tabs button{flex:1;font:inherit;font-size:13px;white-space:nowrap;padding:12px 8px;border:0;border-radius:7px;background:transparent;color:var(--ac-muted);cursor:pointer}.refund-tabs button[aria-selected=true]{ color: var(--ac-ink); font-weight: 600; background: var(--ac-glass-control); box-shadow: inset 0 0 0 1px var(--ac-glass-line); }.refund-tabs button:focus-visible{outline:2px solid var(--ac-link)}.refund-evidence>section{padding:20px}.refund-evidence header{display:flex;justify-content:space-between;gap:10px;flex-wrap:wrap}.refund-order{padding:16px 0;border-bottom:1px solid var(--ac-border);display:grid;gap:14px}.refund-order>div{display:flex;justify-content:space-between;gap:10px}.refund-order>.el-button{justify-self:start;margin-left:-12px}.refund-posted{margin-top:16px;padding:14px;border:1px solid var(--ac-border);border-radius:8px}.refund-posted dl{font-size:12px}.refund-posted dt{color:var(--ac-muted);margin-top:12px}.refund-posted dd{margin:6px 0 0;overflow-wrap:anywhere}.refund-evidence details{margin:10px 0}.refund-evidence summary{font-size:13px;cursor:pointer;overflow-wrap:anywhere}.refund-evidence pre{font-size:12px;line-height:1.7;white-space:pre-wrap;overflow-wrap:anywhere;max-height:380px;overflow:auto}.refund-raw{padding:0 20px 16px}.refund-confirm div{display:grid;grid-template-columns:90px 1fr;gap:14px;padding:10px 0}.refund-confirm dd{margin:0}
@media (max-width: 1000px) { .refund-workspace { grid-template-columns: minmax(0,1fr); } }
.refund-record-search { display: flex; gap: 10px; margin-bottom: 14px; }
.refund-record-list { display: grid; gap: 8px; }
.refund-record-meta { display: block; margin-top: 8px; color: var(--ac-muted); font-size: 12px; }
.refund-record-empty { padding: 24px 12px; text-align: center; color: var(--ac-muted); }
.refund-error-actions { display: inline-flex; flex-wrap: wrap; align-items: center; gap: 8px; margin-left: 8px; }
@media (max-width: 760px) {
  .refund-composer .el-button, .refund-tabs button { min-height: 44px; }
}
</style>
