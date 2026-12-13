<script setup lang="ts">
import InfoHint from '../components/InfoHint.vue'
import InteractionRecords from '../components/InteractionRecords.vue'
import ConversationStart from '../components/ConversationStart.vue'
import AgentMessage from '../components/AgentMessage.vue'
import AgentReplyPending from '../components/AgentReplyPending.vue'
import ReplayScriptBar from '../components/ReplayScriptBar.vue'
import InteractiveCaseDraftDialog, { type InteractiveSavedCase } from '../components/InteractiveCaseDraftDialog.vue'
import ModelSourceBar from '../components/ModelSourceBar.vue'
import { formatRouteBadge, modelSourceVersion, requestPersonalModelSetup, useModelSourceSelection, type ModelRouteRequest } from '../modelSource'
import { clearReplayDraft, loadReplayDraft, type ReplayDraft } from '../replayDraft'
import { BookmarkPlus } from '@lucide/vue'
import { session } from '../api/session'
import { moduleIcons } from '../icons'
import { sendOnCommandEnter } from '../chatInput'
import { formatMicroCny } from '../money'
import { useGuideSelection } from '../guidance'
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElButton, ElInput, ElDialog, ElTag } from 'element-plus'
import { Refresh, ArrowDown, ArrowRight, Promotion, Plus, Clock, Tickets, Search, Document } from '@element-plus/icons-vue'
import { workspace } from '../api/workspace'
import { interactionRequest, InteractionError, interactionPending, saveReceipt, receiptId, forgetReceipt } from '../api/interactive'
import type { InteractionAccess, InteractionView, InteractionMessage, InteractionReceipt, PendingInteraction } from '../types/interactive'

const props = defineProps<{ embedded?: boolean }>()
const emit = defineEmits<{ 'navigation-state': [value: { busy: boolean; dirty: boolean }] }>()

const route = useRoute(), router = useRouter()
const sessionId = computed(() => String(route.params.sessionId ?? ''))
type TextMessage = InteractionMessage & { content: string }
const access = ref<InteractionAccess>(), view = ref<InteractionView>(), messages = ref<TextMessage[]>([])
const lockedRoute = computed(() => view.value?.tool_chain_route ?? null)
const modelPicker = ref<InstanceType<typeof ModelSourceBar>>()
const modelSource = useModelSourceSelection(
  'booking',
  computed(() => access.value?.model_options),
  computed(() => view.value?.tool_chain_route ?? (sessionId.value ? view.value?.model_route : undefined)),
)
function outgoingRoute(): { model_route?: ModelRouteRequest } {
  const req = modelSource.routeRequest.value
  if (req.source === 'personal' || view.value?.model_route?.source === 'personal') {
    return { model_route: req }
  }
  return {}
}
const busy = ref(false), loading = ref(false), text = ref(''), error = ref(''), notice = ref(''), uncertain = ref(false)
const sendingPrompt = ref<symbol>()
const bookingExamples = [
  { label: '查询可用场地', hint: '按时间和人数查场地', icon: Search, prompt: '查询明天 14:00 到 15:00 可容纳 8 人的场地。' },
  { label: '测试预约草稿', hint: '查看确认前的预约内容', icon: Document, prompt: '帮我预约明天 14:00 到 15:00 的 A101，8 人。先给我看草稿，等我确认后再提交。' },
]
function fillExample(prompt: string) {
  text.value = prompt
  void nextTick(() => document.getElementById('interaction-input')?.focus())
}
const reviewOpen = ref(false), reviewedDraft = ref<InteractionView['pending_draft']>(null), reviewedRevision = ref(0), reviewedConfirmation = ref(0)
const receipt = ref<InteractionReceipt>(), selectedTurn = ref<number>(), selectedTab = ref('fields')
const waitingLabel = computed(() => sendingPrompt.value ? '等待预约 Agent 回复' : busy.value ? '正在处理预约操作'
  : view.value?.processing && (!uncertain.value || receipt.value?.status === 'processing') ? '原请求仍在处理中' : undefined)
const traceItems = ref<Record<string, unknown>[]>([]), traceCursor = ref<number | null>(0)
const tracePreviewSize = 4
const showAllRecentTrace = ref(false)
const recentTraceOffset = computed(() => Math.max(0, (view.value?.trace.length ?? 0) - tracePreviewSize))
const recentTraceExpanded = computed(() => showAllRecentTrace.value && recentTraceOffset.value > 0)
const visibleRecentTrace = computed(() => view.value?.trace.slice(recentTraceExpanded.value ? 0 : recentTraceOffset.value))
const messageList = ref<HTMLDivElement>()
watch(waitingLabel, async label => {
  if (!label) return
  await nextTick()
  if (messageList.value) messageList.value.scrollTop = messageList.value.scrollHeight
})
const evidenceToggle = ref<InstanceType<typeof ElButton>>()
const evidenceOpen = ref(true), recordsOpen = ref(false), newChatOpen = ref(false)
const upgradeOpen = ref(false)
const saveCaseOpen = ref(false), savedCase = ref<InteractiveSavedCase | null>(null)
const replay = ref<ReplayDraft | null>(null)
const userTurnTexts = computed(() => conversation.value.filter(m => m.role === 'human').map(m => m.content))
const lastAgentReply = computed(() => [...conversation.value].reverse().find(m => m.role !== 'human')?.content ?? '')
watch([() => route.query.replay, () => session.identity.value?.user_id], () => {
  replay.value = loadReplayDraft(route.query.replay)
}, { immediate: true })
function dismissReplay() { clearReplayDraft(route.query.replay); replay.value = null; void router.replace({ query: { ...route.query, replay: undefined } }) }
const basic = computed(() => session.identity.value?.role === 'user')
const tabs = computed(() => basic.value ? [['fields','当前字段'],['sql','业务查证']] : [['fields','当前字段'],['tools','工具与规则'],['sql','业务查证']])
let upgradeBinding: { id: string; identity: number; revision: number } | undefined
function openUpgrade() {
  if (!view.value || navigationBlocked.value) return
  upgradeBinding = { id:sessionId.value, identity:session.epoch.value, revision:view.value.revision }
  upgradeOpen.value = true
}
let adopted: { id: string; identity: number } | undefined
const navigationBlocked = computed(() => Boolean(sendingPrompt.value) || busy.value || loading.value || uncertain.value || Boolean(view.value?.processing))
watch([navigationBlocked, text], () => emit('navigation-state', { busy: navigationBlocked.value, dirty: Boolean(text.value.trim()) }), { immediate: true })
async function newChat(force = false) {
  if (navigationBlocked.value) return
  if (!force && text.value.trim()) { newChatOpen.value = true; return }
  newChatOpen.value = false
  if (sessionId.value) await router.push('/interactive')
  else { text.value = ''; await nextTick(); document.getElementById('interaction-input')?.focus() }
}
async function recordDeleted(id: string) {
  forgetReceipt(id)
  if (id !== sessionId.value) return
  recordsOpen.value = false
  text.value = ''
  await nextTick()
  await newChat(true)
}
async function openRecord(id: string) {
  if (navigationBlocked.value) return
  if (text.value.trim()) { notice.value = '请先发送或清空当前输入，再打开其他会话。'; return }
  await router.push('/interactive/' + id)
}
function blank(capabilities: InteractionAccess): InteractionView {
  return { session_id:'', revision:0, version_id:capabilities.version_id ?? 0, config_hash:capabilities.config_hash,
    reference_clock:'', kind:'booking_agent', scope_id:'', environment_id:capabilities.environment_id, observed_at:'',
    processing:false, mode:capabilities.mode, status:'ready', assistant_text:'', confirmation_state:'idle', confirmation_revision:0,
    fields:{}, pending_draft:null, business_result:null, unknown_submission:null, pending_request:null, last_error:null,
    next_nodes:[], trace:[], last_retrieval:null, usage:{}, sql_observation:{available:false, observed_at:'', booking_count:null} }
}
let compactQuery: MediaQueryList | undefined
async function setEvidence(open: boolean) {
  const restore = !open && document.getElementById('interaction-evidence')?.contains(document.activeElement)
  evidenceOpen.value = open
  if (restore) { await nextTick(); evidenceToggle.value?.$el.focus() }
}
function compactEvidence(event: MediaQueryListEvent) { if (event.matches) void setEvidence(false) }
let epoch = 0, createRequest: { request_id: string; version_id: number; model_route?: ModelRouteRequest } | undefined
const now = ref(Date.now())
let timer: ReturnType<typeof setInterval> | undefined
onMounted(() => {
  timer = setInterval(() => { now.value = Date.now() }, 1000)
  compactQuery = window.matchMedia('(max-width:1000px)')
  evidenceOpen.value = !compactQuery.matches && (!props.embedded || Boolean(sessionId.value))
  compactQuery.addEventListener('change', compactEvidence)
})
useGuideSelection(() => sessionId.value && view.value?.session_id === sessionId.value ? { kind: 'interaction', id: view.value.session_id } : undefined)
const draftExpired = computed(() => !view.value?.pending_draft || Date.parse(view.value.pending_draft.expires_at) <= now.value)
const mayAct = computed(() => {
  if (!access.value?.version_id || !view.value || view.value.read_only || view.value.processing || busy.value || loading.value || uncertain.value) return false
  if (modelSource.source.value === 'personal') {
    return modelSource.personalReady.value
  }
  return Boolean(access.value.model_actions_available
    && access.value.limits
    && (access.value.limits.session_calls === null || (view.value.usage.calls_started ?? 0) < access.value.limits.session_calls)
    && (access.value.limits.session_microusd === null || (view.value.usage.charged_estimate ?? 0) + (view.value.usage.held_upper ?? 0) < access.value.limits.session_microusd))
})
const fields = computed(() => ['date','start_time','end_time','duration_minutes','attendees','room_code'].map(key => ({ key, ...view.value?.fields[key] })))
const fieldNames: Record<string,string> = { date: '日期', start_time: '开始时间', end_time: '结束时间', duration_minutes: '时长（分钟）', attendees: '人数', room_code: '场地' }
const statusNames: Record<string,string> = { ready: '可继续输入', waiting_confirmation: '等待确认', error: '本轮未完成', pending: '待确认', confirmed: '已提交', rejected: '已拒绝', superseded: '已被新草稿替代', expired: '已过期', idle: '未确认', confirm: '已确认', completed: '已完成', failed: '未完成', processing: '处理中', not_registered: '未登记' }
function draftNote(draft: { operation?: string } | null) {
  if (draft?.operation === 'cancel') return '确认后释放占用时段，预约变为已取消，历史记录保留。确认前仍然有效。'
  if (draft?.operation === 'attendee_change') return '确认后替换原预约，旧记录保留并生成新预约号'
  return '确认后提交预约'
}
function confirmTitle(draft?: { operation?: string } | null) {
  if (draft?.operation === 'cancel') return '核对并授权撤销预约'
  if (draft?.operation === 'attendee_change') return '核对并授权人数变更'
  return '核对并授权本次预约'
}
function confirmBody(draft?: { operation?: string } | null) {
  if (draft?.operation === 'cancel') return '确认后将释放占用时段，该预约状态变为已取消，历史记录保留。此操作不能在本页自动恢复。确认前预约仍然有效。'
  if (draft?.operation === 'attendee_change') return '确认将原子替换原预约；旧记录保留并生成新预约号。失败时原预约保持不变。'
  return '确认将允许预约 Agent 通过原工具提交以下完整草稿。'
}
function confirmAction(draft?: { operation?: string } | null) {
  if (draft?.operation === 'cancel') return '确认撤销该预约'
  if (draft?.operation === 'attendee_change') return '确认修改人数'
  return '确认当前草稿并提交'
}
const pretty = (value: unknown) => JSON.stringify(value, null, 2)
function time(value?: string) { return value ? new Date(value).toLocaleString('zh-CN', { hour12: false }) : '未采集' }
function fail(e: unknown) { error.value = e instanceof InteractionError ? `${e.message}（${e.code}）` : '连接未完成，请先重新读取状态。' }

async function readHistory(id: string, ticket: number) {
  const all: InteractionMessage[] = []; let cursor: number | null = 0
  do {
    const page: { items: InteractionMessage[]; next_cursor: number | null } = await interactionRequest(`/sessions/${id}/history?cursor=${cursor}&limit=100`)
    if (ticket !== epoch) return
    all.push(...page.items); cursor = page.next_cursor
  } while (cursor !== null)
  messages.value = all.filter((m): m is TextMessage => typeof m.content === 'string' && Boolean(m.content.trim()))
}
async function checkReceipt(id: string, requestId: string, ticket: number) {
  const result = await interactionRequest<InteractionReceipt>(`/sessions/${id}/receipts/${requestId}`)
  if (ticket !== epoch) return
  receipt.value = result
  uncertain.value = !['completed','failed'].includes(result.status)
  if (!uncertain.value) {
    forgetReceipt(id); interactionPending.value = undefined
    notice.value = result.status === 'completed' ? '原请求已完成，已读取状态，没有再次提交。' : '原请求已结束，请检查本轮错误与工具记录。'
  } else notice.value = result.status === 'not_registered'
    ? '服务端尚未登记该标识；保留原输入重发，或继续查回执。刷新后输入正文不会保存在浏览器中。'
    : '原请求没有确定回执。先查证；不会自动重发或创建新预约。'
}
async function load() {
  if (!workspace.authorization.value) return
  const ticket = epoch, id = sessionId.value
  loading.value = true; error.value = ''
  try {
    const capabilities = await interactionRequest<InteractionAccess>('/access')
    if (ticket !== epoch) return
    access.value = capabilities
    if (!id) view.value = blank(capabilities)
    if (id) {
      const snapshot = await interactionRequest<InteractionView>(`/sessions/${id}`)
      if (ticket !== epoch) return
      view.value = snapshot; await readHistory(id, ticket)
      if (ticket !== epoch) return
      const requestId = receiptId(id) ?? snapshot.pending_request
      if (requestId) await checkReceipt(id, requestId, ticket)
    }
  } catch (e) {
    if (ticket === epoch) {
      uncertain.value = Boolean(id) && !(e instanceof InteractionError && e.status === 404)
      fail(e)
    }
  }
  finally { if (ticket === epoch) loading.value = false }
}
async function create(firstText: string) {
  if (busy.value || !access.value?.version_id) return
  const ticket = epoch, identity = session.epoch.value; busy.value = true; error.value = ''
  createRequest ??= { request_id: crypto.randomUUID(), version_id: access.value.version_id, ...outgoingRoute() }
  // Creation contains no conversation or credential. Persist its exact ID for a dropped reply.
  try { sessionStorage.setItem('agentchaos.interactive.create', JSON.stringify(createRequest)) } catch { /* memory fallback */ }
  try {
    const result = await interactionRequest<InteractionView>('/sessions', createRequest)
    if (ticket !== epoch) return
    try { sessionStorage.removeItem('agentchaos.interactive.create') } catch { /* optional */ }
    createRequest = undefined
    adopted = { id:result.session_id, identity }; view.value = result
    await router.push({ path: '/interactive/' + result.session_id, query: { replay: route.query.replay } })
    if (session.epoch.value !== identity || sessionId.value !== result.session_id || epoch !== ticket + 1) return
    busy.value = false
    if (!result.read_only && mayAct.value) await execute({ session:result.session_id, kind:'messages', body:{ request_id:crypto.randomUUID(), expected_revision:result.revision, text:firstText, ...outgoingRoute() } })
    else { text.value = firstText; notice.value = '会话已创建，本轮输入尚未发送。请检查调用条件。' }
  } catch (e) {
    if (ticket === epoch) {
      fail(e)
      if (e instanceof InteractionError && e.status < 500) {
        createRequest = undefined
        try { sessionStorage.removeItem('agentchaos.interactive.create') } catch { /* optional */ }
      }
    }
  }
  finally { if (ticket === epoch) busy.value = false }
}
async function execute(pending: PendingInteraction) {
  if (busy.value) return
  const ticket = epoch; busy.value = true; error.value = ''; reviewOpen.value = false
  interactionPending.value = pending; saveReceipt(pending.session, String(pending.body.request_id)); uncertain.value = true
  try {
    await interactionRequest<InteractionView>(`/sessions/${pending.session}/${pending.kind}`, pending.body)
    if (ticket !== epoch) return
    text.value = ''; await load(); await nextTick()
    messageList.value?.scrollTo({ top: messageList.value.scrollHeight, behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'instant' : 'smooth' })
  } catch (e) {
    if (ticket !== epoch) return
    fail(e)
    if (e instanceof InteractionError && [400,401,403,404,409,422,429].includes(e.status)) {
      // A definitive HTTP rejection can still follow a partial graph step; reload, never resend automatically.
      try {
        await checkReceipt(pending.session, String(pending.body.request_id), ticket)
        if (receipt.value?.status === 'not_registered') {
          forgetReceipt(pending.session); interactionPending.value = undefined; uncertain.value = false
          notice.value = '服务端拒绝本轮请求，已重新读取状态；未自动重发。'
        }
        await load()
      } catch { uncertain.value = true }
    }
  } finally { if (ticket === epoch) busy.value = false }
}
async function send() {
  if (sendingPrompt.value || !mayAct.value || !text.value.trim() || !view.value) return
  const prompt = text.value.trim(), request = Symbol()
  sendingPrompt.value = request
  try {
    if (!sessionId.value) await create(prompt)
    else await execute({ session: sessionId.value, kind: 'messages', body: { request_id: crypto.randomUUID(), expected_revision: view.value.revision, text: prompt, ...outgoingRoute() } })
  } finally {
    if (sendingPrompt.value === request) sendingPrompt.value = undefined
  }
}
function openReview() {
  if (!mayAct.value || !view.value?.pending_draft) return
  reviewedDraft.value = { ...view.value.pending_draft }; reviewedRevision.value = view.value.revision
  reviewedConfirmation.value = view.value.confirmation_revision; reviewOpen.value = true
}
async function upgradeSession() {
  if (!view.value || navigationBlocked.value || !access.value?.version_id || !upgradeBinding
    || upgradeBinding.id !== sessionId.value || upgradeBinding.identity !== session.epoch.value
    || upgradeBinding.revision !== view.value.revision) { upgradeOpen.value = false; return }
  const ticket = epoch, id = sessionId.value
  busy.value = true; error.value = ''
  try {
    const result = await interactionRequest<InteractionView>(`/sessions/${id}/upgrade`, {
      request_id:crypto.randomUUID(), expected_revision:upgradeBinding.revision,
    })
    if (ticket !== epoch) return
    view.value = result; upgradeOpen.value = false
    await readHistory(id, ticket)
  } catch (e) { if (ticket === epoch) fail(e) }
  finally { if (ticket === epoch) busy.value = false }
}
function decision(value: 'confirm' | 'reject') {
  const draft = value === 'confirm' ? reviewedDraft.value : view.value?.pending_draft
  if (!draft || !view.value || !mayAct.value) return
  void execute({ session: sessionId.value, kind: 'resume', body: {
    request_id: crypto.randomUUID(), expected_revision: value === 'confirm' ? reviewedRevision.value : view.value.revision,
    decision: value, draft_id: draft.draft_id, draft_hash: draft.draft_hash,
    confirmation_revision: value === 'confirm' ? reviewedConfirmation.value : view.value.confirmation_revision,
    ...outgoingRoute(),
  } })
}
function retry() {
  if (!mayAct.value || !view.value) return
  void execute({ session: sessionId.value, kind: 'retry', body: { request_id: crypto.randomUUID(), expected_revision: view.value.revision, ...outgoingRoute() } })
}
async function moreTrace() {
  if (traceCursor.value === null || loading.value) return
  const ticket = epoch, id = sessionId.value
  const result = await interactionRequest<{ items: Record<string, unknown>[]; next_cursor: number | null }>(`/sessions/${id}/trace?cursor=${traceCursor.value}&limit=50`).catch(e => { fail(e); return null })
  if (result && ticket === epoch) { traceItems.value.push(...result.items); traceCursor.value = result.next_cursor }
}
function sourceTurn(turn?: number) {
  if (!turn) return
  selectedTurn.value = turn
  document.getElementById('interaction-turn-' + turn)?.scrollIntoView({ block: 'nearest', behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'instant' : 'smooth' })
}
function tabKey(event: KeyboardEvent) {
  const keys = ['ArrowLeft', 'ArrowRight', 'Home', 'End']
  if (!keys.includes(event.key)) return
  event.preventDefault()
  const current = event.currentTarget as HTMLButtonElement
  const buttons = [...current.parentElement!.querySelectorAll<HTMLButtonElement>('button')]
  const index = buttons.indexOf(current)
  const next = event.key === 'Home' ? 0 : event.key === 'End' ? buttons.length - 1 : (index + (event.key === 'ArrowRight' ? 1 : -1) + buttons.length) % buttons.length
  buttons[next]?.click(); buttons[next]?.focus()
}
const cancelConfirmationInstruction = '确认撤销该预约。请调用cancel_booking，参数精确复用当前草稿的booking_id、draft_id、draft_hash和suggested_idempotency_key。'
const conversation = computed(() => {
  let turn = 0
  return messages.value.map(message => ({
    ...message,
    content: message.role === 'human' && message.content === cancelConfirmationInstruction
      ? '确认撤销该预约。'
      : message.content,
    turn: message.role === 'human' ? ++turn : turn,
  }))
})
watch([sessionId, workspace.authorization], () => {
  epoch++
  savedCase.value = null
  upgradeOpen.value = false; upgradeBinding = undefined
  if (adopted?.id === sessionId.value && adopted.identity === session.epoch.value) { adopted = undefined; busy.value = false; return }
  adopted = undefined; createRequest = undefined; recordsOpen.value = false; newChatOpen.value = false
  view.value = undefined; messages.value = []; access.value = undefined; reviewOpen.value = false
  traceItems.value = []; traceCursor.value = 0; showAllRecentTrace.value = false
  uncertain.value = false; receipt.value = undefined; notice.value = ''; error.value = ''; text.value = ''; busy.value = false; sendingPrompt.value = undefined
  interactionPending.value = interactionPending.value?.session === sessionId.value ? interactionPending.value : undefined
  if (!workspace.authorization.value) { interactionPending.value = undefined; return }
  try {
    const saved = JSON.parse(sessionStorage.getItem('agentchaos.interactive.create') ?? 'null')
    if (saved && typeof saved.request_id === 'string' && Number.isInteger(saved.version_id)) createRequest = saved
  } catch { /* Read-only use remains available when storage is restricted. */ }
  void load()
}, { immediate: true })
watch(modelSourceVersion, async () => {
  if (!workspace.authorization.value) return
  const ticket = epoch, version = modelSourceVersion.value
  try {
    const capabilities = await interactionRequest<InteractionAccess>('/access')
    if (ticket === epoch && version === modelSourceVersion.value) access.value = capabilities
  } catch (cause) {
    if (ticket === epoch && version === modelSourceVersion.value) fail(cause)
  }
})
onBeforeUnmount(() => { epoch++; if (timer) clearInterval(timer); compactQuery?.removeEventListener('change', compactEvidence) })
</script>

<template>
  <section class="interaction-page">
    <div v-if="!props.embedded" class="page-heading"><div><h1>场地预约</h1></div><RouterLink to="/environment" class="interaction-environment">检查环境 <ArrowRight aria-hidden="true" /></RouterLink></div>

    <p v-if="error" role="alert" class="evidence-error">{{ error }} <RouterLink v-if="sessionId && !view && !uncertain" to="/interactive">返回新会话</RouterLink></p>
    <p v-if="notice" role="status" class="interaction-notice">{{ notice }}</p>
    <template v-if="workspace.authorization.value">
      <div v-if="loading && !view" class="interaction-loading" role="status">正在读取会话与当前业务事实…</div>
      <div v-if="sessionId && !view && !loading" class="workspace-empty"><h2>会话暂不可读</h2><p>请核对身份、连接与源码版本；不会自动创建替代会话。</p><ElButton @click="load">重新读取</ElButton><RouterLink class="ac-action" to="/interactive">返回交互入口</RouterLink></div>
      <template v-if="view">
        <div v-if="sessionId" class="interaction-usage"><span>平台模型请求 {{ view.usage_available === false ? '未采集' : view.usage.calls_started ?? 0 }}<template v-if="access?.limits.session_calls !== null && access?.limits.session_calls !== undefined"> / {{ access.limits.session_calls }}</template></span><span v-if="view.personal_calls">个人模型请求 {{ view.personal_calls }} 次（个人账户计费）</span><span>平台峰值估算 {{ formatMicroCny(view.usage_available === false ? undefined : view.usage.charged_estimate ?? 0) }}</span><span v-if="view.usage.held_upper">未知／处理中预留 {{ formatMicroCny(view.usage.held_upper) }}</span></div>
        <div v-if="view.read_only" class="interaction-warning" role="status">此会话使用旧版本。<ElButton v-if="!basic" :disabled="navigationBlocked || !access?.version_id" @click="openUpgrade">保留对话并升级</ElButton></div>
        <p v-if="view.mode === 'offline_control'" class="interaction-warning" role="note">明确离线模型控制：SQL、Redis与工具真实运行，固定模型回复不代表 DeepSeek 效果。</p>
        <p v-if="!access?.version_id || (modelSource.source.value === 'platform' && !access.model_actions_available)" class="interaction-warning">{{ access?.reason }} <RouterLink v-if="!basic" to="/environment">查看就绪条件</RouterLink></p>
        <p v-if="(uncertain || view.processing) && !busy" class="interaction-warning" role="status">原请求处理中或回执未定。先读取状态，不使用新标识重复发送。<ElButton size="small" :disabled="!interactionPending" @click="interactionPending && execute(interactionPending)">重发同一请求</ElButton></p>
        <div class="interaction-layout" :class="{ 'evidence-collapsed': !evidenceOpen }">
          <section class="interaction-conversation agent-chat platform-chat" aria-label="预约Agent对话">
            <header class="agent-chat-header">
              <div class="agent-chat-identity">
                <span class="agent-chat-symbol"><component :is="moduleIcons.booking" aria-hidden="true" /></span>
                <div>
                  <h2>场地预约 Agent</h2>
                  <div class="agent-chat-meta">
                    <span v-if="view.mode === 'offline_control'">离线控制</span>
                    <span v-else-if="view.read_only || !access?.model_options">{{ formatRouteBadge(view.model_route) }}</span>
                    <span v-if="sessionId">版本 {{ view.version_id }} · 修订 {{ view.revision }}</span>
                    <ElTag v-if="!waitingLabel" size="small" :type="view.status === 'error' || uncertain ? 'warning' : 'info'">{{ view.read_only ? '历史只读' : uncertain ? '回执待查' : statusNames[view.status] ?? view.status }}</ElTag>
                  </div>
                </div>
              </div>
              <div class="agent-chat-tools" role="group" aria-label="对话操作">
                <ElButton :icon="Plus" aria-label="新建会话" title="新建会话" :disabled="navigationBlocked" @click="newChat()">新建</ElButton>
                <ElButton :icon="Clock" aria-label="预约测试记录" title="预约测试记录" :disabled="navigationBlocked" @click="recordsOpen = true">记录</ElButton>
                <ElButton v-if="!basic && userTurnTexts.length && lastAgentReply" :icon="BookmarkPlus" :disabled="navigationBlocked" @click="saveCaseOpen = true">存为用例</ElButton>
                <ElButton ref="evidenceToggle" :icon="Tickets" :aria-label="evidenceOpen ? '收起证据' : '查看证据'" :title="evidenceOpen ? '收起证据' : '查看证据'" :aria-expanded="evidenceOpen" aria-controls="interaction-evidence" @click="setEvidence(!evidenceOpen)">证据</ElButton>
                <ElButton class="agent-refresh" :icon="Refresh" aria-label="重新读取状态" title="重新读取状态" :loading="loading" :disabled="busy" @click="load" />
              </div>
            </header>
            <ReplayScriptBar v-if="replay" :draft="replay" :disabled="navigationBlocked" @fill="fillExample" @dismiss="dismissReplay" />
            <p v-if="savedCase" class="interaction-warning" role="status">
              用例「{{ savedCase.title }}」（{{ savedCase.case_key }}）已保存。
              <RouterLink v-if="savedCase.runnable" class="ac-action" :to="`/workbench?case_id=${savedCase.id}`">立即运行此用例 →</RouterLink>
              <RouterLink v-else-if="savedCase.batch_id" class="ac-action" :to="`/cases/${savedCase.batch_id}`">打开审核草稿 →</RouterLink>
            </p>
            <div ref="messageList" class="interaction-messages agent-thread" :class="{ 'is-empty': !conversation.length }" role="region" aria-label="对话记录" tabindex="0">
              <ConversationStart v-if="!conversation.length && !waitingLabel" title="输入预约条件" :examples="bookingExamples" :disabled="!mayAct" @fill="fillExample" />
              <div v-else class="agent-message-sequence">
                <div v-if="conversation.length" class="agent-message-list" role="log" aria-label="预约消息">
                  <AgentMessage v-for="(message,index) in conversation" :id="message.role === 'human' ? 'interaction-turn-' + message.turn : undefined"
                    :key="message.message_id ?? index" class="interaction-message" :class="{ 'source-highlight': selectedTurn === message.turn }"
                    :side="message.role === 'human' ? 'user' : 'agent'" :author="message.role === 'human' ? '你' : '预约 Agent'"
                    :icon="message.role === 'human' ? undefined : moduleIcons.booking" :turn="message.turn" :text="message.content" />
                </div>
                <AgentReplyPending v-if="waitingLabel" :label="waitingLabel"><template #icon><component :is="moduleIcons.booking" /></template></AgentReplyPending>
              </div>
            </div>
            <section v-if="view.pending_draft" class="interaction-draft" aria-label="待确认草稿"><div><ElTag type="warning">{{ statusNames[view.pending_draft.status] ?? view.pending_draft.status }}</ElTag></div><h3>{{ view.pending_draft.room_code }} <span><template v-if="view.pending_draft.operation === 'attendee_change'">{{ view.pending_draft.previous_attendees }} → </template>{{ view.pending_draft.attendees }} 人</span></h3><p>{{ time(view.pending_draft.start_at) }} — {{ time(view.pending_draft.end_at) }}</p><small>有效至 {{ time(view.pending_draft.expires_at) }} · {{ draftNote(view.pending_draft) }}</small><div class="interaction-draft-actions"><ElButton :disabled="!mayAct || view.status !== 'waiting_confirmation'" @click="decision('reject')">{{ view.pending_draft.operation === 'cancel' ? '保留原预约' : '拒绝此草稿' }}</ElButton><ElButton type="primary" :disabled="!mayAct || draftExpired || Boolean(view.unknown_submission) || view.status !== 'waiting_confirmation'" @click="openReview">核对并确认</ElButton></div></section>
            <form class="interaction-composer agent-composer" @submit.prevent="send">
              <label class="agent-composer-label" for="interaction-input">预约条件</label>
              <ElInput id="interaction-input" v-model="text" type="textarea" resize="none" :autosize="{ minRows: 1, maxRows: 5 }" :maxlength="12000" aria-label="预约条件" placeholder="描述预约条件，例如明天 14:00 到 15:00，8 人…" :disabled="!mayAct" @keydown.enter="sendOnCommandEnter($event, send)" />
              <div class="agent-composer-footer">
                <ModelSourceBar
                  v-if="access?.model_options && !view.read_only && view.mode !== 'offline_control'"
                  ref="modelPicker"
                  :options="access.model_options"
                  :source="modelSource.source.value"
                  :provider="modelSource.provider.value"
                  :model="modelSource.model.value"
                  :disabled="navigationBlocked"
                  :locked-route="lockedRoute"
                  @update:source="modelSource.setSource"
                  @update:provider="modelSource.setProvider"
                  @update:model="modelSource.setModel"
                />
                <ElButton type="primary" native-type="submit" :disabled="!mayAct || !text.trim()">
                  <span class="agent-composer-send-label">发送本轮输入</span><Promotion aria-hidden="true" />
                </ElButton>
              </div>
              <p v-if="view.read_only" class="agent-composer-status">历史会话仅供回看</p>
              <p v-else-if="view.processing" class="agent-composer-status" role="status">正在处理原请求</p>
              <p v-else-if="!access?.model_options && access?.model_actions_available" class="agent-composer-status">使用平台模型</p>
            </form>
            <div v-if="view.last_error" class="interaction-round-error">
              <strong>{{ view.last_error.code }}</strong><p>{{ view.last_error.message }}</p>
              <div class="interaction-round-error-actions">
                <ElButton v-if="view.next_nodes.length && view.status !== 'waiting_confirmation' && !['hosted_key_missing','hosted_key_changed','hosted_provider_credential','hosted_provider_funds','model_source_incompatible'].includes(view.last_error.code)" :disabled="!mayAct" @click="retry">显式恢复失败节点</ElButton>
                <ElButton v-if="access?.model_options?.personal.setup_route && ['hosted_key_missing','hosted_key_changed','hosted_provider_credential','hosted_provider_funds','hosted_provider_rejected','model_source_incompatible'].includes(view.last_error.code)"
                  aria-haspopup="dialog" @click="modelPicker ? modelPicker.openConfiguration(modelSource.provider.value) : requestPersonalModelSetup(modelSource.provider.value)">配置个人模型</ElButton>
                <ElButton v-if="view.last_error.code.startsWith('hosted_') || view.last_error.code === 'model_source_incompatible'" :disabled="busy || loading" @click="newChat(true)">新建会话（可切换来源）</ElButton>
              </div>
            </div>
          </section>
          <aside v-show="evidenceOpen" id="interaction-evidence" class="interaction-evidence agent-evidence ac-material-card" aria-label="会话字段与业务查证">
            <div class="interaction-tabs" role="tablist" aria-label="对话证据"><button v-for="tab in tabs" :key="tab[0]" role="tab" :aria-selected="selectedTab === tab[0]" :tabindex="selectedTab === tab[0] ? 0 : -1" @keydown="tabKey" @click="selectedTab = tab[0]!">{{ tab[1] }}</button></div>
            <section v-if="selectedTab === 'fields'" class="interaction-fields" role="tabpanel" aria-label="当前字段"><header><small>采集于 {{ time(view.observed_at) }}</small></header><dl><div v-for="field in fields" :key="field.key"><dt>{{ fieldNames[field.key] }}</dt><dd>{{ field.value ?? (field.key === 'duration_minutes' ? '未单独提供（可用起止时间）' : '待补充') }}<button v-if="field.source_turn" class="ac-action interaction-source" @click="sourceTurn(field.source_turn)">第 {{ field.source_turn }} 轮 · {{ field.source_quote }}</button></dd></div></dl></section>
            <section v-if="selectedTab === 'tools'" class="interaction-tools" role="tabpanel" aria-label="工具与规则">
              <header>
                <h2>实际调用记录</h2>
                <small v-if="view.trace.length">显示 {{ visibleRecentTrace?.length }} 条 · 近期记录共 {{ view.trace.length }} 条</small>
              </header>
              <p v-if="!view.trace.length" class="interaction-subtle">尚无工具或模型记录。</p>
              <template v-else>
                <div id="interaction-recent-trace" class="interaction-trace-list" :class="{ 'is-expanded': recentTraceExpanded }"
                  role="group" aria-label="近期调用记录" :tabindex="recentTraceExpanded ? 0 : undefined">
                  <details v-for="(entry, index) in visibleRecentTrace" :key="(recentTraceExpanded ? 0 : recentTraceOffset) + index">
                    <summary>{{ entry.type === 'tool' ? entry.name : entry.type }} <span>第 {{ entry.source_turn ?? '—' }} 轮</span></summary>
                    <pre>{{ pretty(entry) }}</pre>
                  </details>
                </div>
                <ElButton v-if="recentTraceOffset" class="ac-action interaction-trace-toggle" aria-controls="interaction-recent-trace"
                  :aria-expanded="recentTraceExpanded" @click="showAllRecentTrace = !showAllRecentTrace">
                  {{ recentTraceExpanded ? '收起记录' : '显示全部' }} <ArrowDown aria-hidden="true" />
                </ElButton>
              </template>
              <details v-if="view.last_retrieval"><summary>最近规则检索</summary><pre>{{ pretty(view.last_retrieval) }}</pre></details>
              <ElButton v-if="sessionId" :disabled="traceCursor === null" @click="moreTrace">{{ traceCursor === null ? '完整轨迹已读完' : '读取完整轨迹下一页' }}</ElButton>
              <details v-if="traceItems.length"><summary>已读取的完整轨迹（{{ traceItems.length }}）</summary><pre>{{ pretty(traceItems) }}</pre></details>
            </section>
            <section v-if="selectedTab === 'sql'" class="interaction-sql" role="tabpanel" aria-label="当前SQL事实"><header><h2>当前 SQL 查证</h2><small>{{ time(view.sql_observation.observed_at) }} · 仅本会话实验范围</small></header><div class="interaction-sql-count"><strong>{{ view.sql_observation.available ? view.sql_observation.booking_count : '未知' }}</strong><span>{{ view.sql_observation.available ? '笔实际预约记录' : '读取失败，不能推定为 0' }}</span></div><InfoHint label="业务事实" text="以当前SQL查证为准；草稿和模型回答不能作为预约成功的凭据。" /><details v-if="view.sql_observation.available"><summary>预约与草稿的当前状态</summary><pre>{{ pretty(view.sql_observation) }}</pre></details><div v-if="view.unknown_submission" class="interaction-warning">提交回执未定，保留原请求键。只读查证不会重新预约。<pre>{{ pretty(view.unknown_submission) }}</pre><details><summary>原键查证结果</summary><pre>{{ pretty(view.request_lookup ?? { status: 'unknown' }) }}</pre></details></div><details v-if="view.business_result"><summary>检查点记录的业务结果／原键复查</summary><pre>{{ pretty(view.business_result) }}</pre></details></section>

          </aside>
        </div>
        <details v-if="sessionId" class="interaction-session-details"><summary>会话与用量边界</summary><dl><div><dt>会话 ID</dt><dd>{{ view.session_id }}</dd></div><div><dt>独立范围</dt><dd>{{ view.scope_id }}</dd></div><div><dt>参考时钟</dt><dd>{{ time(view.reference_clock) }}</dd></div><div><dt>版本哈希</dt><dd>{{ view.config_hash }}</dd></div></dl><pre>{{ pretty(view.usage) }}</pre><p>人民币为参考换算估算，非实际账单；未知用量保留预留。</p></details>
      </template>
    </template>
    <InteractionRecords v-model="recordsOpen" @select="openRecord" @deleted="recordDeleted" />
    <InteractiveCaseDraftDialog
      v-model="saveCaseOpen"
      target-kind="booking"
      :source-session-id="sessionId || undefined"
      :initial-turns="userTurnTexts"
      :last-reply="lastAgentReply"
      :observed-count="view?.sql_observation?.booking_count ?? null"
      @saved="savedCase = $event"
    />
    <ElDialog v-model="newChatOpen" title="开始新会话？" width="min(420px, calc(100vw - 32px))" append-to-body><p>当前未发送的输入将清空，已有对话和预约记录会保留。</p><template #footer><ElButton @click="newChatOpen = false">继续编辑</ElButton><ElButton type="primary" @click="newChat(true)">清空输入并新建</ElButton></template></ElDialog>
    <ElDialog v-model="upgradeOpen" title="保留对话并升级？" width="min(480px, calc(100vw - 32px))" append-to-body><p>聊天和已提交预约会保留；未提交草稿及旧确认将失效。升级不会调用模型或自动修改预约。</p><template #footer><ElButton @click="upgradeOpen = false">返回</ElButton><ElButton type="primary" :disabled="navigationBlocked" @click="upgradeSession">升级并保留对话</ElButton></template></ElDialog>
    <ElDialog v-model="reviewOpen" :title="confirmTitle(reviewedDraft)" width="min(540px, calc(100vw - 32px))" append-to-body class="interaction-confirm-dialog"><template v-if="reviewedDraft"><p>{{ confirmBody(reviewedDraft) }}</p><dl><div v-if="reviewedDraft.booking_id"><dt>原预约</dt><dd>{{ reviewedDraft.booking_id }}</dd></div><div><dt>场地／人数</dt><dd>{{ reviewedDraft.room_code }} · <template v-if="reviewedDraft.operation === 'attendee_change'">{{ reviewedDraft.previous_attendees }} → </template>{{ reviewedDraft.attendees }} 人</dd></div><div><dt>时间</dt><dd>{{ time(reviewedDraft.start_at) }} — {{ time(reviewedDraft.end_at) }}</dd></div><div><dt>草稿版本</dt><dd>{{ reviewedConfirmation }} · revision {{ reviewedRevision }}</dd></div></dl></template><template #footer><ElButton @click="reviewOpen = false">返回修改</ElButton><ElButton :type="reviewedDraft?.operation === 'cancel' ? 'danger' : 'primary'" :disabled="!mayAct" @click="decision('confirm')">{{ confirmAction(reviewedDraft) }}</ElButton></template></ElDialog>
  </section>
</template>

<style scoped>
.interaction-page { --panel: var(--ac-surface, #fff); color: var(--ac-ink); }
.interaction-environment { display: inline-flex; gap: 8px; align-items: center; white-space: nowrap; font-size: 13px; color: var(--ac-link, #2563eb); }.interaction-environment svg { width: 16px; }
.interaction-conversation,.interaction-evidence,.interaction-session-details { background: var(--panel); border: 1px solid var(--ac-border); border-radius: 12px; box-shadow: var(--ac-shadow); min-width: 0; }
.interaction-start { display: flex; align-items: center; flex-wrap: wrap; gap: 16px; margin-top: 24px; }
dt { color: var(--ac-muted); }dd { margin: 7px 0 0; overflow-wrap: anywhere; }
.interaction-usage { display: flex; flex-wrap: wrap; gap: 5px 18px; margin: 0 0 10px; color: var(--ac-muted); font-size: 11px; }
.interaction-layout { display: grid; grid-template-columns: minmax(0,1fr) 304px; gap: 16px; align-items: start; }
.interaction-layout.evidence-collapsed { grid-template-columns: minmax(0,1fr); }
.interaction-evidence header { padding: 16px 22px; border-bottom: 1px solid var(--ac-border); }
.interaction-conversation h2 { font-size: 16px; }
.interaction-evidence h2 { font-size: 14px; }
.interaction-evidence header small { display: block; margin-top: 6px; font-size: 11px; color: var(--ac-muted); }
.interaction-tabs { display: flex; padding: 8px; gap: 4px; border-bottom: 1px solid var(--ac-border); }.interaction-tabs button { flex: 1; background: transparent; color: var(--ac-muted); border: 0; border-radius: 6px; cursor: pointer; padding: 10px 4px; font-size: 12px; }.interaction-tabs button[aria-selected=true] { color: var(--ac-ink); font-weight: 600; background: var(--ac-glass-control); box-shadow: inset 0 0 0 1px var(--ac-glass-line); }
.interaction-fields dl { margin: 0; padding: 0 22px 18px; }.interaction-fields dl > div { display: grid; grid-template-columns: 70px minmax(0,1fr); gap: 10px; padding: 12px 0; border-bottom: 1px solid var(--ac-border); font-size: 13px; }.interaction-fields dd { margin: 0; }.interaction-fields .interaction-source.ac-action { display: block; margin-top: 7px; font-size: 12px; text-align: left; overflow-wrap: anywhere; white-space: normal; }
.interaction-tools > :not(header),.interaction-sql > :not(header) { margin: 16px 22px; }.interaction-tools details,.interaction-sql details { font-size: 12px; padding: 12px 0; border-bottom: 1px solid var(--ac-border); }summary { cursor: pointer; font-size: 12px; }summary span { color: var(--ac-muted); margin-left: 8px; }pre { padding: 14px; font: 11px/1.8 Consolas,monospace; background: var(--ac-surface-soft); color: var(--ac-text); border: 1px solid var(--ac-border); border-radius: 6px; white-space: pre-wrap; overflow-wrap: anywhere; max-height: 350px; overflow: auto; }.interaction-sql-count strong { font-size: 32px; display: block; }.interaction-sql-count span,.interaction-sql p,.interaction-session-details p { font-size: 12px; color: var(--ac-muted); line-height: 1.8; }
.interaction-draft { padding: 18px 22px; border-top: 1px solid var(--ac-border); background: var(--ac-surface-soft); border-radius: 0; }.interaction-draft > div:first-child { display: flex; justify-content: space-between; align-items: center; }.interaction-draft h3 { font-size: 17px; margin: 10px 0 8px; }.interaction-draft h3 span { font-size: 14px; margin-left: 10px; color: var(--ac-text); }.interaction-draft p { color: var(--ac-text); line-height: 1.8; font-size: 13px; }.interaction-draft small { display: block; color: var(--ac-muted); font-size: 11px; margin-top: 8px; }.interaction-draft-actions { display: flex; gap: 10px; flex-wrap: wrap; margin: 14px 0 0; }.interaction-draft-actions .el-button + .el-button { margin-left: 0; }
.interaction-warning,.interaction-notice,.interaction-round-error { border: 1px solid var(--ac-border); border-left: 3px solid var(--ac-warning); padding: 14px 18px; margin-bottom: 16px; border-radius: 6px; background: var(--ac-surface-soft); color: var(--ac-text); font-size: 12px; line-height: 1.8; }.interaction-warning .el-button { margin: 8px 0 0 8px; }.interaction-notice { border-left-color: var(--ac-link); }.interaction-round-error { margin: 18px; }.interaction-round-error-actions { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; margin-top: 8px; }.interaction-loading,.interaction-subtle { font-size: 12px; color: var(--ac-muted); line-height: 1.8; }
.interaction-notice, .interaction-warning[role=note] { padding: 7px 12px; margin-block: 0 10px; }
.interaction-session-details { padding: 18px 22px; margin-top: 20px; }.interaction-session-details dl { font-size: 12px; }.interaction-session-details dl > div { margin: 14px 0; }.interaction-confirm-dialog dl { font-size: 13px; }.interaction-confirm-dialog dl > div { margin: 18px 0; }
@media (min-width: 761px) {
  .interaction-page:has(.interaction-usage) .platform-chat { --ac-thread-height: clamp(320px, calc(100dvh - 465px), 680px); }
}
@media(max-width:1000px) { .interaction-layout { grid-template-columns: minmax(0,1fr); }.interaction-evidence { order:2; } }
@media(max-width:760px) { .interaction-environment { font-size: 11px; }.interaction-confirm-dialog dl { overflow-wrap: anywhere; } }
.interaction-tools > :not(header) { margin: 10px 16px; }
.interaction-trace-list {
  border: 1px solid var(--ac-glass-line);
  border-radius: 10px;
  background: var(--ac-glass-control);
}
.interaction-trace-list.is-expanded { max-height: min(56dvh, 360px); overflow-y: auto; scrollbar-gutter: stable; }
.interaction-trace-list:focus-visible { outline: 2px solid var(--ac-link); outline-offset: 2px; }
.interaction-trace-list details { padding: 0; }
.interaction-trace-list details:last-child { border-bottom: 0; }
.interaction-trace-list summary { min-height: 36px; padding: 9px 11px; overflow-wrap: anywhere; }
.interaction-trace-list summary:hover { background: var(--ac-glass-hover); }
.interaction-trace-list summary:focus-visible { outline: 2px solid var(--ac-link); outline-offset: -2px; }
.interaction-trace-list pre { margin: 0 8px 8px; }
.interaction-tools .interaction-trace-toggle { width: calc(100% - 32px); margin-top: 0; }
.interaction-trace-toggle svg { transition: transform 150ms var(--ac-ease); }
.interaction-trace-toggle[aria-expanded=true] svg { transform: rotate(180deg); }
@media (max-width: 760px) {
  .interaction-composer .el-button, .interaction-tabs button, .interaction-tools .el-button, .interaction-tools summary { min-height: 44px; }
}
@media (prefers-reduced-motion: reduce) {
  .interaction-trace-toggle svg { transition: none; }
}
</style>
