<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, shallowRef, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElButton, ElInput, ElTag } from 'element-plus'
import { ArrowDown, Clock, Collection, CopyDocument, Plus, Right } from '@element-plus/icons-vue'
import { ArrowUp, ArrowUpRight, Bell, ChevronDown, CircleAlert, Clock3, Info, LocateFixed, Sparkles } from '@lucide/vue'
import { session, sessionFetch } from '../api/session'
import { sendOnCommandEnter } from '../chatInput'
import { permitsAny } from '../roles'
import { catalog, catalogHash, checkedRoute, guidanceGet, assistantOpen, openGuide, useCurrentGuide, type GuideDecision } from '../guidance'
import { CopilotRequestError, copilotRequest, copilotStreamTurn, useCurrentComparison, type CopilotAccess, type CopilotActivity, type CopilotAlert, type CopilotSession, type CopilotStreamEvent, type CopilotTurn, type DurableDiscussionSummary, type Source } from '../copilot'
import { activateDiscussion, archiveDiscussion, clearPendingReceipt, copilotRouteKey, discussions, discussionTitles, loadDiscussions, mergeRemoteDiscussions, nameDiscussion, rememberReceipt, sameCopilotScope, type CopilotScope, type DiscussionLink } from '../copilotHistory'
import InfoHint from './InfoHint.vue'
import AssistantFox from './AssistantFox.vue'
import AgentReplyPending from './AgentReplyPending.vue'
import CopilotHome from './CopilotHome.vue'
import CopilotCitedText from './CopilotCitedText.vue'
import CopilotSourceContent from './CopilotSourceContent.vue'
import ModelSourceBar from './ModelSourceBar.vue'
import { formatCny } from '../money'
import { formatBillingTag, formatRouteBadge, modelSourceVersion, requestPersonalModelSetup, useModelSourceSelection, type ModelRouteRequest } from '../modelSource'
import { statuses } from '../types/workbench'

const route = useRoute(), router = useRouter(), { page, selected: pageSelection } = useCurrentGuide()
const pageComparison = useCurrentComparison()
const selected = computed(() => {
  const role = session.identity.value?.role
  if (role && permitsAny(role, catalog.pages[page.value].roles)) return pageSelection.value
})
const comparison = computed(() => selected.value ? pageComparison.value : undefined)
const props = defineProps<{ suspended?: boolean }>()
const emit = defineEmits<{ activity: [value: CopilotActivity] }>()
const access = shallowRef<CopilotAccess>(), conversation = shallowRef<CopilotSession>(), turns = ref<CopilotTurn[]>([])
const modelSource = useModelSourceSelection('copilot', computed(() => access.value?.model_options))
const modelPicker = ref<InstanceType<typeof ModelSourceBar>>()
const alerts = ref<CopilotAlert[]>([]), dismissedAlerts = ref<string[]>([])
const visibleAlerts = computed(() => alerts.value.filter(a => !dismissedAlerts.value.includes(a.id)))
async function loadAlerts(epoch: number, signal: AbortSignal) {
  const current = () => !signal.aborted && epoch === session.epoch.value && !protectedPage.value
  try {
    const res = await copilotRequest<{ items: CopilotAlert[] }>('alerts', undefined, signal)
    if (current()) alerts.value = res.items
  } catch { if (current()) alerts.value = [] }
}
const alertSummary = ref<HTMLElement>()
async function dismissAlert(id: string) {
  if (!dismissedAlerts.value.includes(id)) dismissedAlerts.value = [...dismissedAlerts.value, id]
  await nextTick()
  const target = alertSummary.value ?? thread.value
  target?.focus()
}
const question = ref(''), error = ref(''), notice = ref(''), busy = ref(false), loading = ref(false), acting = ref('')
const activity = ref<CopilotActivity>('idle')
const liveStage = ref('')
const liveTools = ref<{ tool: string; label: string; status: 'running' | 'done' }[]>([])
let activityTimer: ReturnType<typeof setTimeout> | undefined
type SubmittedContext = { scope: CopilotScope; routeKey: string; hostedSession?: string; confirmationId?: string }
const source = shallowRef<Source>(), sourceScope = shallowRef<CopilotScope>()
const pending = shallowRef<{ id: string; question?: string; context?: SubmittedContext; modelRoute?: ModelRouteRequest }>()
const sourceRoute = computed(() => {
  const value = source.value, id = value?.locator?.id
  if (id && value?.tool === 'read_development_case' && /^[1-9]\d*$/.test(id)) return { path:'/library', query:{ guide_case:id } }
  const uuid = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i
  if (!id || !uuid.test(id)) return
  if (['read_my_run', 'read_run_evidence', 'analyze_run_failures'].includes(value?.tool ?? '')) return { path:`/runs/${id}` }
  const leftId = sourceScope.value?.object_id
  if (value?.tool === 'read_comparison' && sourceScope.value?.object_kind === 'run' && leftId && uuid.test(leftId)) {
    return { path:'/reports', query:{ tab:'compare', mode:'version', run:leftId, peer:id } }
  }
  const rightId = value?.locator?.right_id
  if (value?.tool === 'compare_two_runs' && rightId && uuid.test(rightId)) {
    return { path:'/reports', query:{ tab:'compare', mode:'version', run:id, peer:rightId } }
  }
  const runId = value?.locator?.run_id
  if (runId && uuid.test(runId) && value?.tool === 'read_execution_full_trace') {
    return { path:`/runs/${runId}`, query:{ view:'diagnosis', execution:id } }
  }
  if (value?.tool === 'read_interaction_turns') return { path:`/interactive/${id}` }
})
const receiptMissing = ref(false)
const now = ref(Date.now())
const accessReceivedAt = ref<number>()
const historyView = shallowRef<DiscussionLink>(), historyTurns = ref<CopilotTurn[]>([])
const historyTarget = shallowRef<DiscussionLink>()
const historyLoading = ref(false), historyError = ref(''), historyPartial = ref(false), currentPartial = ref(false)
const historyPicker = ref(false)
const copyMessage = ref(''), copied = ref('')
const composerField = ref<InstanceType<typeof ElInput>>()
const displayTurns = computed(() => protectedPage.value ? [] : historyView.value ? historyTurns.value : turns.value)
const historyBlocked = computed(() => busy.value || historyLoading.value || !!acting.value)
const locked = computed(() => historyBlocked.value || !!pending.value)
const canSend = computed(() => {
  if (modelSource.source.value === 'personal') return modelSource.personalReady.value
  return !!(access.value?.enabled || access.value?.tasks_enabled || access.value?.web_search)
})
const submitText = computed(() => {
  if (!busy.value) return access.value?.tasks_enabled || access.value?.web_search ? '发送给小狐狸' : '询问AI'
  if (activity.value === 'checking') return '查证中'
  return activity.value === 'sending' ? '发送中' : '等待答复'
})
const waitingLabel = computed(() => {
  if (!busy.value) return

  if (activity.value === 'checking') return '正在读取原问题回执'
  if (liveStage.value) return liveStage.value
  if (activity.value === 'sending') return '正在发送给小狐狸'
  if (activity.value === 'thinking') return '等待小狐狸回复'

})
const waitingQuestion = computed(() => {
  if (!waitingLabel.value || activity.value === 'checking') return
  if (pending.value && turns.value.some(turn => turn.request_id === pending.value?.id)) return
  return pending.value?.question ?? question.value.trim()
})
const composerText = computed({ get: () => waitingQuestion.value ? '' : question.value, set: value => { question.value = value } })
const accessFresh = computed(() => !!accessReceivedAt.value && now.value - accessReceivedAt.value < 30000)
function discussionLabel(link: DiscussionLink) {
  if (link.scope.page === 'interactive') {
    if (link.routeKey.startsWith('/interactive/hosted')) return '我的 Agent'
    return link.routeKey.startsWith('/interactive/refund/') ? '模拟订单与退款' : '场地预约'
  }
  if (link.routeKey === '/reports/research') return '案例与实证'
  return catalog.pages[link.scope.page].title
}
const recent = computed(() => discussions.value.map(link => {
  const label = discussionLabel(link)
  return {
    id: link.id, title: discussionTitles.value.get(link.id) || label,
    scopeLabel: label, count: link.receipts.length, recordedAt: link.updatedAt,
    hasPending: !!link.pendingId, current: link.id === conversation.value?.session_id,
  }
}))
const scope = computed<CopilotScope>(() => ({
  page: page.value, object_kind: selected.value?.kind ?? null, object_id: selected.value?.id ?? null,
  comparison_run_id: comparison.value ?? null,
}))
const routeKey = computed(() => copilotRouteKey(route.matched.at(-1)?.path ?? `/${page.value}`, Object.values(route.params)))
const activeLink = computed(() => discussions.value.find(link => link.active))
const historyScopeLabel = computed(() => historyView.value && discussionLabel(historyView.value))
const discussionTime = new Intl.DateTimeFormat('zh-CN', { month:'numeric', day:'numeric', hour:'2-digit', minute:'2-digit', hour12:false })
const quickActions = computed(() => entry.value.actions.filter(id => {
  const action = catalog.actions[id], identity = session.identity.value
  if (!action || !identity || !permitsAny(identity.role, action.roles)) return false
  return !action.object_kind || (!!selected.value && (action.object_kind === 'run_or_execution' ? ['run','execution'].includes(selected.value.kind) : action.object_kind === selected.value.kind))
}).slice(0,3))
const entry = computed(() => catalog.pages[page.value]), protectedPage = computed(() => ['judging','semantic'].includes(page.value))
const pageCaption = computed(() => {
  if (page.value !== 'interactive') return entry.value.title
  if (route.path.startsWith('/interactive/hosted')) return '我的 Agent'
  return route.path.startsWith('/interactive/refund') ? '平台 Agent · 模拟订单与退款' : '平台 Agent · 场地预约'
})
const active = computed(() => assistantOpen.value && !props.suspended)
const contextLabel = computed(() => selected.value && `${({case:'开发用例',run:'运行',execution:'执行',version:'对象版本',generation:'生成批次',calibration:'校准批次',interaction:'预约会话'} as const)[selected.value.kind]} · ${selected.value.id.slice(0,8)}`)
const prompts = computed(() => {
  if (page.value === 'external-agents') return ['Dify 分享链接能直接接入吗？','登记后怎么验证？']
  if (page.value === 'environment') return ['为何不能立即运行？','下一步检查什么？']
  if (comparison.value) return ['这两次运行能直接比较吗？','哪些条件还缺证据？']
  if (access.value?.tasks_enabled && route.params.hostedSessionId) return ['把这段对话保存为用例，期望包含「」','帮我推荐这个版本的用例']
  if (access.value?.tasks_enabled && selected.value?.kind === 'case') return ['帮我运行当前用例','这条用例测什么？']
  if (access.value?.tasks_enabled && page.value === 'workbench') return ['帮我推荐场地预约用例','帮我推荐退款用例']
  if (selected.value?.kind === 'case') return ['这条用例测什么？','怎样新建这条用例的运行？']
  if (['run','execution'].includes(selected.value?.kind ?? '')) return ['失败在哪里？','哪些结论还缺证据？']
  return ['这页怎么用？','我下一步应该做什么？']
})
const mainSections = [{ key:'facts', title:'当前情况' }, { key:'next_steps', title:'下一步' }] as const
const causeSection = { key:'possible_causes', title:'可能原因' } as const
const sections = [mainSections[0], causeSection, mainSections[1]] as const
const proposals = {
  run: { confirm: '确认运行', decline: '暂不运行', steps: ['已核对版本和用例', '确认后创建运行', '到运行证据页查看结果'] },
  cancel: { confirm: '确认取消', decline: '暂不取消', steps: ['已核对运行状态', '确认后请求取消', '保留已产生的证据'] },
  save_case: { confirm: '确认保存', decline: '暂不保存', steps: ['已核对对话回执', '确认后保存用例', '在用例库核对检查项'] },
}
const proposal = computed(() => {
  const last = turns.value.at(-1), task = last?.task
  if (!last?.context || !task || task.state !== 'confirm' || historyView.value || !sameCopilotScope(last.context, scope.value)) return
  if (task.kind === 'run' || task.kind === 'cancel' || task.kind === 'save_case') return proposals[task.kind]
})
const followups = computed(() => {
  const last = turns.value.at(-1)
  const task = last?.task
  if (task?.state === 'needs_input' || task?.state === 'confirm' || task?.candidates?.length || last?.answer_scope) return []
  if (last?.context && !sameCopilotScope(last.context, scope.value)) return prompts.value
  if (last?.sources.some(s => s.tool === 'compare_two_runs' || s.tool === 'read_comparison')) return ['哪些条件会影响这次对比？', '下一步怎么验证退化？']
  if (last?.sources.some(s => s.tool === 'analyze_run_failures')) return ['哪些断言最值得先查？', '下一步怎么验证修复？']
  if (last?.guidance?.ambiguous) return ['先帮我确认当前问题应该从哪里查','需要我补充哪一项信息？']
  const items = last?.status === 'completed' ? last.guidance?.followups : undefined
  return items?.length ? items.slice(0,2) : ['核对这条结论的依据','还有哪些信息不足？','下一步先做哪一项？']
})
function citedSources(turn: CopilotTurn) {
  if (!turn.answer) return []
  const ids = new Set([
    ...sections.flatMap(group => turn.answer![group.key].flatMap(line => line.citations)),
    ...turn.answer.missing_evidence.flatMap(line => typeof line === 'string' ? [] : line.citations),
  ])
  const sources = new Map(turn.sources.map(item => [item.source_id, item]))
  return [...ids].map(id => sources.get(id)).filter((item): item is Source => !!item)
}
function sourceNumber(turn: CopilotTurn, id: string) {
  const index = citedSources(turn).findIndex(item => item.source_id === id)
  return index < 0 ? '?' : String(index + 1)
}
const platformCost = computed(() => turns.value
  .filter(t => t.model_route?.billing !== 'personal')
  .reduce((sum, t) => sum + t.calls.reduce((value, call) => value + (call.estimated_peak_microusd ?? 0), 0), 0) / 1e6)
let sequence = 0, controller: AbortController | undefined, accessController: AbortController | undefined, navigationController: AbortController | undefined, accessSequence = 0, copySequence = 0
let historyController: AbortController | undefined
function showActivity(value: CopilotActivity, resetAfter = 0) {
  clearTimeout(activityTimer)
  activity.value = value
  if (resetAfter) activityTimer = setTimeout(() => { activity.value = 'idle' }, resetAfter)
}
watch(activity, value => emit('activity', value), { immediate: true })
function noteTyping(value: string) {
  if (locked.value) return
  if (value.trim()) showActivity('typing', 1200)
  else if (activity.value === 'typing') showActivity('idle')
}
function noteComposition() {
  if (!locked.value) showActivity('typing', 1200)
}
function invalidateCopy() { copySequence++; copyMessage.value = ''; copied.value = '' }
function cancelHistory() {
  historyController?.abort()
  historyTarget.value = undefined
  historyLoading.value = false; historyError.value = ''; historyPartial.value = false
}
function resetContext() {
  sequence++; controller?.abort(); accessSequence++; accessController?.abort(); navigationController?.abort(); acting.value = ''
  notice.value = ''
  alerts.value = []; dismissedAlerts.value = []
  conversation.value = undefined; turns.value = []; pending.value = undefined; receiptMissing.value = false; question.value = ''; source.value = undefined; error.value = ''; busy.value = false; access.value = undefined; loading.value = false; liveStage.value = ''; liveTools.value = []
  cancelHistory()
  currentPartial.value = false; historyView.value = undefined; historyTurns.value = []; historyPicker.value = false; accessReceivedAt.value = undefined
  showActivity('idle')
  invalidateCopy()
}
async function loadAccess() {
  if (!active.value || !session.identity.value) return
  const token = ++accessSequence, epoch = session.epoch.value
  accessController?.abort(); accessController = new AbortController(); loading.value = true
  try {
    const value = await copilotRequest<CopilotAccess>('access', undefined, accessController.signal)
    if (token === accessSequence && epoch === session.epoch.value) {
      access.value = value; accessReceivedAt.value = Date.now(); now.value = Date.now()
      if (!protectedPage.value) void loadAlerts(epoch, accessController.signal)
      if (value.durable_sessions && !protectedPage.value) {
        void syncDurableDiscussions(epoch, accessController.signal)
      }
    }
  }
  catch (e) { if (token === accessSequence && epoch === session.epoch.value) { error.value = (e as Error).message; access.value = undefined; accessReceivedAt.value = undefined } }
  finally { if (token === accessSequence && epoch === session.epoch.value) loading.value = false }
}
watch(session.epoch, () => {
  resetContext()
  if (active.value) { void loadAccess(); resumeCurrent() }
})
watch(() => route.fullPath, () => {
  navigationController?.abort(); acting.value = ''
  source.value = undefined
  if (protectedPage.value) { historyPicker.value = false; alerts.value = [] }
  else if (active.value) { resumeCurrent(); void loadAccess() }
})
watch(modelSourceVersion, () => {
  if (active.value && session.identity.value) void loadAccess()
})
watch(protectedPage, value => {
  if (!value && active.value && access.value && accessController) {
    void loadAlerts(session.epoch.value, accessController.signal)
  }
})
watch(active, value => {
  if (value) return
  if (!busy.value && !pending.value) showActivity('idle')
})
watch([active, () => !!session.identity.value], ([value], _, cleanup) => {
  if (value) {
    now.value = Date.now()
    const clock = setInterval(() => { now.value = Date.now() }, 1000)
    cleanup(() => clearInterval(clock))
    void loadAccess(); resumeCurrent()
  }
}, { immediate: true })
onBeforeUnmount(() => { sequence++; copySequence++; controller?.abort(); accessSequence++; accessController?.abort(); navigationController?.abort(); cancelHistory(); clearTimeout(activityTimer); emit('activity', 'idle') })
function addTurn(value: CopilotTurn) { const old = turns.value.findIndex(t => t.request_id === value.request_id); if(old >= 0) turns.value[old] = value; else turns.value.push(value) }
const taskStates: Record<string, string> = { ...statuses, checking: '正在查证', confirm: '待确认', needs_input: '待补充', blocked: '未启动', saved: '已保存', suggested: '用例建议', unknown: '回执待核对', dismissed: '已结束' }
async function syncDurableDiscussions(epoch: number, signal: AbortSignal) {
  try {
    const listed = await copilotRequest<{ items: DurableDiscussionSummary[] }>('sessions?limit=20', undefined, signal)
    if (signal.aborted || epoch !== session.epoch.value || !Array.isArray(listed?.items)) return
    mergeRemoteDiscussions(listed.items)
  } catch { /* Keep local sessionStorage index if durable list is unavailable. */ }
}
function answerLabel(turn: CopilotTurn) {
  if (turn.task) return '操作回执'
  if (turn.answer_scope === 'web') return '联网查询'
  if (turn.answer_scope === 'general') return '日常问答'
  return turn.mode === 'deterministic' ? '基础指引' : turn.mode === 'offline_control' ? '离线控制' : 'AI解释'
}
watch([active, () => conversation.value?.session_id, historyView, protectedPage, session.epoch], ([open, id, historical, protectedView], _, cleanup) => {
  if (!open || !id || historical || protectedView) return
  const controller = new AbortController()
  const expired = new Set<string>()
  let reading = false
  const interval = setInterval(async () => {
    if (reading || busy.value) return
    const pendingTasks = turns.value.filter(turn => turn.task?.active && !expired.has(turn.request_id))
    if (!pendingTasks.length) return
    reading = true
    try {
      const replies = await Promise.allSettled(pendingTasks.map(turn =>
        copilotRequest<CopilotTurn>(`sessions/${id}/messages/${turn.request_id}`, undefined,
          AbortSignal.any([controller.signal, AbortSignal.timeout(10000)]))))
      if (controller.signal.aborted || conversation.value?.session_id !== id) return
      replies.forEach((entry, index) => {
        if (entry.status !== 'fulfilled') {
          if (entry.reason instanceof CopilotRequestError && [404, 409].includes(entry.reason.status)) {
            expired.add(pendingTasks[index].request_id)
            notice.value = '对话进度暂不可更新。可打开已有的运行证据或到开发用例库核对原记录。'
          }
          return
        }
        const turn = entry.value, original = pendingTasks[index]
        if (turn.session_id === id && turn.context_hash === original.context_hash && turn.request_id === original.request_id) {
          addTurn({ ...turn, context: turn.context ?? original.context })
          if (pending.value?.id === turn.request_id && turn.status !== 'processing') {
            const link = activeLink.value
            if (link?.id === id) rememberReceipt(link.scope, link.routeKey, id, turn.context_hash, turn.request_id, true)
            pending.value = undefined; question.value = ''; notice.value = ''
          }
        }
      })
    } finally { reading = false }
  }, 4000)
  cleanup(() => { clearInterval(interval); controller.abort() })
})
async function readDiscussion(link: DiscussionLink) {
  cancelHistory()
  const request = new AbortController(), epoch = session.epoch.value
  historyController = request
  historyTarget.value = link
  const valid = () => !request.signal.aborted && epoch === session.epoch.value
  const endpoint = `sessions/${link.id}`
  function signal() { return AbortSignal.any([request.signal, AbortSignal.timeout(15000)]) }
  historyLoading.value = true
  try {
    const value = await copilotRequest<CopilotSession>(endpoint, undefined, signal())
    if (!valid()) return
    if (value.session_id !== link.id || value.context_hash !== link.contextHash || !value.context || !sameCopilotScope(value.context, link.scope)) {
      throw new Error('原回执与保存的页面或对象不匹配。')
    }
    const archived = value.history_only === true
    const knownReceipts = [...new Set([...(value.receipt_ids ?? []), ...link.receipts])]
    const pendingId = value.pending_id ?? link.pendingId
    const receiptIds = pendingId && (archived || !link.active) && !value.pending_id
      ? [...new Set([...knownReceipts, pendingId])] : knownReceipts
    const loaded: CopilotTurn[] = []
    for (let index = 0; index < receiptIds.length; index += 4) {
      const batch = await Promise.allSettled(receiptIds.slice(index, index + 4).map(async id => {
        const turn = await copilotRequest<CopilotTurn>(`${endpoint}/messages/${id}`, undefined, signal())
        if (turn.session_id === link.id && turn.request_id === id && turn.context_hash === link.contextHash) return { ...turn, context: turn.context ?? value.context }
        throw new Error('读取到的回执与原问题不匹配。')
      }))
      if (!valid()) return
      for (const result of batch) if (result.status === 'fulfilled') loaded.push(result.value)
    }
    if (value.title || loaded[0]) nameDiscussion(link.id, value.title || loaded[0].question)
    const partial = loaded.length !== receiptIds.length
    if (archived) {
      historyTurns.value = loaded; historyPartial.value = partial
      if (link.active) archiveDiscussion(link.id)
      historyView.value = link
    }
    else {
      const switching = conversation.value?.session_id !== link.id
      const recovered = loaded.find(turn => turn.request_id === pendingId && turn.status !== 'processing')
      const latestProcessing = loaded.filter(turn => turn.status === 'processing').at(-1)
      const outstanding = value.pending_id ?? latestProcessing?.request_id ??
        (recovered ? undefined : pendingId)
      if (outstanding) rememberReceipt(link.scope, link.routeKey, link.id, link.contextHash, outstanding, false, value.durable)
      else if (recovered) rememberReceipt(link.scope, link.routeKey, link.id, link.contextHash, recovered.request_id, true, value.durable)
      else activateDiscussion(link.id)
      historyView.value = undefined; historyTurns.value = []; source.value = undefined
      conversation.value = value; turns.value = loaded; currentPartial.value = partial
      if (switching) { question.value = ''; error.value = ''; receiptMissing.value = false }
      const pendingTurn = outstanding ? loaded.find(turn => turn.request_id === outstanding) : undefined
      pending.value = outstanding
        ? {
            id: outstanding,
            question: pendingTurn?.question,
            modelRoute: pendingTurn?.model_route?.source === 'personal'
              ? { source: 'personal', provider: pendingTurn.model_route.provider, model: pendingTurn.model_route.model }
              : undefined,
          }
        : undefined
      notice.value = pending.value ? '原问题的状态待确认，可直接查询原回执。' : '已恢复原对话。'
      if (pending.value) showActivity('uncertain')
    }
    historyTarget.value = undefined
  } catch (cause) {
    if (valid()) historyError.value = (cause as Error).message
  } finally { if (valid()) historyLoading.value = false }
}
function resumeCurrent() {
  if (!session.identity.value || protectedPage.value) return
  loadDiscussions()
  if (activeLink.value && !conversation.value && !historyView.value && !historyLoading.value) {
    void readDiscussion(activeLink.value)
  }
}
async function draft(text: string) {
  if (locked.value || historyError.value || historyView.value || protectedPage.value) return
  question.value = text; await nextTick(); composerField.value?.focus()
}
function newDiscussion() {
  if (locked.value || protectedPage.value) return
  if (activeLink.value) activateDiscussion()
  cancelHistory()
  sequence++; controller?.abort(); navigationController?.abort()
  conversation.value = undefined; turns.value = []; currentPartial.value = false; source.value = undefined; historyView.value = undefined; historyTurns.value = []; historyPicker.value = false; error.value = ''; notice.value = ''
  showActivity('idle')
  invalidateCopy()
}
function stopWaiting() {
  if (!receiptMissing.value || historyBlocked.value || !pending.value) return
  pending.value = undefined; receiptMissing.value = false; question.value = ''
  newDiscussion()
  notice.value = '原请求已留在最近讨论。你可以在这里发起新对话。'
}
function viewDiscussion(id: string) {
  if (historyBlocked.value || protectedPage.value) return
  const link = discussions.value.find(item => item.id === id)
  if (!link) return
  if (conversation.value?.session_id === id) { historyPicker.value = false; returnToCurrent(); return }
  showActivity('idle')
  historyPicker.value = false; source.value = undefined
  invalidateCopy()
  void readDiscussion(link)
}
function returnToCurrent() {
  cancelHistory(); historyView.value = undefined; historyTurns.value = []; source.value = undefined; invalidateCopy()
  if (pending.value) showActivity('uncertain')
  resumeCurrent()
}
async function toggleHistory() {
  historyPicker.value = !historyPicker.value
  if (!historyPicker.value) return
  source.value = undefined
  await nextTick()
  if (thread.value) thread.value.scrollTop = 0
}
function retryHistory() {
  if (historyTarget.value) void readDiscussion(historyTarget.value)
  else if (historyView.value) void readDiscussion(historyView.value)
  else resumeCurrent()
}
async function copyTurn(turn: CopilotTurn) {
  if (!turn.answer) return
  const token = ++copySequence, contextToken = sequence, epoch = session.epoch.value
  copyMessage.value = ''; copied.value = ''
  const text = [
    ...sections.flatMap(group => turn.answer![group.key].length ? [group.title,...turn.answer![group.key].map(line => line.text)] : []),
    ...(turn.answer.missing_evidence.length ? ['尚缺证据',...turn.answer.missing_evidence.map(line => typeof line === 'string' ? line : line.text)] : []),
    ...(turn.sources.length ? ['引用来源', ...turn.sources.map(s => `${s.title} · ${s.source_id}`)] : []),
    ...(!turn.answer_scope ? ['AI解释待核对，不能替代原SQL与规则结论。'] : []),
  ].join('\n')
  try {
    if (!navigator.clipboard?.writeText) throw new Error('clipboard_unavailable')
    await navigator.clipboard.writeText(text)
    if (token === copySequence && contextToken === sequence && epoch === session.epoch.value) { copied.value = turn.request_id; copyMessage.value = '已复制回答及来源标识。' }
  } catch { if (token === copySequence && contextToken === sequence && epoch === session.epoch.value) copyMessage.value = '复制失败，请选择文本手动复制。' }
}
async function ask(receiptOnly = false) {
  if (busy.value || historyLoading.value || historyError.value || acting.value || !session.identity.value || protectedPage.value || historyView.value) return
  if (receiptOnly && !pending.value) return
  const text = pending.value ? pending.value.question : question.value.trim()
  if (!receiptOnly && (!text || !canSend.value)) return
  const token = ++sequence, epoch = session.epoch.value
  const hostedSession = route.params.hostedSessionId
  const resuming = !!pending.value
  const lastTurn = turns.value.at(-1)
  const submitted = pending.value?.context ?? {
    scope: scope.value, routeKey: routeKey.value,
    hostedSession: access.value?.tasks_enabled && typeof hostedSession === 'string' && /^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/i.test(hostedSession) ? hostedSession : undefined,
    confirmationId: proposal.value ? lastTurn?.request_id : undefined,
  }
  const valid = () => token === sequence && epoch === session.epoch.value
  controller?.abort()
  const requestController = new AbortController()
  controller = requestController
  busy.value = true; error.value = ''; receiptMissing.value = false; source.value = undefined; liveStage.value = ''; liveTools.value = []
  const sendingAt = performance.now()
  showActivity(receiptOnly ? 'checking' : 'sending')
  try {
    const hash = await catalogHash
    if (!valid()) return
    if (!conversation.value) {
      const created = await copilotRequest<CopilotSession>('sessions', { request_id: crypto.randomUUID(), catalog_hash: hash, ...submitted.scope }, requestController.signal)
      if (!valid()) return
      conversation.value = created
    }
    const current = conversation.value
    if (!pending.value) pending.value = { id: crypto.randomUUID(), question: text, context: submitted, modelRoute: modelSource.routeRequest.value }
    const request = pending.value
    if (!receiptOnly) rememberReceipt(submitted.scope, submitted.routeKey, current.session_id, current.context_hash, request.id, false, current.durable)
    const endpoint = `sessions/${current.session_id}/messages`
    const payload = {
      request_id: request.id, context_hash: current.context_hash, question: request.question,
      context: { ...submitted.scope, catalog_hash: hash }, hosted_session_id: submitted.hostedSession,
      confirmation_id: submitted.confirmationId,
      ...(request.modelRoute?.source === 'personal' ? { model_route: request.modelRoute } : {}),
    }
    const onStreamEvent = (event: CopilotStreamEvent) => {
      if (!valid()) return
      if (event.type === 'stage' || event.type === 'progress') {
        if (event.label) liveStage.value = event.label
        if (activity.value === 'sending') showActivity('thinking')
      } else if (event.type === 'tool') {
        const existing = liveTools.value.find(item => item.tool === event.tool)
        if (existing) { existing.status = event.status; existing.label = event.label }
        else liveTools.value.push({ tool: event.tool, label: event.label, status: event.status })
        liveStage.value = event.status === 'running' ? `正在调用：${event.label}` : `已读取：${event.label}`
        if (activity.value === 'sending') showActivity('thinking')
      }
    }
    const response = receiptOnly
      ? copilotRequest<CopilotTurn>(`${endpoint}/${request.id}`, undefined, requestController.signal)
      : access.value?.stream
        ? copilotStreamTurn(current.session_id, payload, onStreamEvent, requestController.signal)
        : copilotRequest<CopilotTurn>(endpoint, payload, requestController.signal)
    if (!receiptOnly) {
      // Give the standing pose time to register without delaying the actual request.
      activityTimer = setTimeout(() => {
        if (valid() && activity.value === 'sending') showActivity('thinking')
      }, Math.max(0, 180 - (performance.now() - sendingAt)))
    }
    const value = await response
    if (!valid()) return
    if (value.session_id !== current.session_id || value.context_hash !== current.context_hash || value.request_id !== request.id ||
        request.context && value.context && !sameCopilotScope(request.context.scope, value.context)) {
      throw new Error('返回回执与当前问题不匹配。')
    }
    addTurn({ ...value, context: value.context ?? request.context?.scope ?? current.context })
    nameDiscussion(current.session_id, value.question)
    if (value.status === 'processing') {
      notice.value = '原问题仍在处理，请稍后查询原回执。'
      showActivity('uncertain')
    } else {
      rememberReceipt(submitted.scope, submitted.routeKey, current.session_id, current.context_hash, request.id, true, current.durable)
      pending.value = undefined; question.value = ''
      notice.value = ''
      showActivity(value.status === 'completed' && (value.answer || value.task) ? 'answered' : 'failed', 2200)
    }
    void loadAccess()
  } catch (e) {
    if (!valid()) return
    error.value = (e as Error).message
    const rejected = e instanceof CopilotRequestError && (
      e.code === 'copilot_turn_rejected'
      || (e.code === 'copilot_stream_busy' && !resuming)
      || ['hosted_key_missing', 'hosted_key_changed', 'hosted_key_unavailable', 'model_source_incompatible', 'hosted_model_missing'].includes(e.code ?? '')
    )
    if (!receiptOnly && rejected && pending.value && conversation.value) {
      clearPendingReceipt(conversation.value.session_id, pending.value.id)
      question.value = pending.value.question ?? question.value
      pending.value = undefined
      showActivity('failed', 2200)
      return
    }
    if (pending.value) {
      showActivity('uncertain')
      receiptMissing.value = receiptOnly && e instanceof CopilotRequestError &&
        e.status === 404 && ['copilot_turn_missing', 'copilot_session_missing'].includes(e.code ?? '')
      error.value += receiptMissing.value ? ' 可以稍后再查，或结束等待并保留原请求。' : ' 请查询原问题回执，勿另建请求重复计费。'
    } else showActivity('failed', 2200)
  }
  finally { if (valid()) { busy.value = false; liveStage.value = ''; liveTools.value = [] } }
}
async function navigate(id: string, locate?: Source, original = scope.value) {
  if (acting.value || busy.value || historyView.value || historyLoading.value || protectedPage.value) return
  const token = sequence, epoch = session.epoch.value, path = route.fullPath
  const target = original.object_kind && original.object_id ? { kind: original.object_kind, id: original.object_id } : undefined
  acting.value = id; error.value = ''
  navigationController?.abort(); navigationController = new AbortController()
  try {
    const decision = await guidanceGet<GuideDecision>('actions', original.page, target, id, navigationController.signal)
    if (token !== sequence || epoch !== session.epoch.value || path !== route.fullPath) return
    if (decision.page !== original.page || decision.catalog_hash !== await catalogHash) throw new Error('来源版本已变化，请重新核对。')
    const destination = checkedRoute(id,decision,target)
    if (locate) {
      const run = decision.selection?.run_id, event = locate.locator?.first_error_event_id ?? locate.locator?.event_ids?.[0]
      const uuid = /^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/
      if (id !== 'run.trace' || !run || locate.locator?.id !== run || !event || !uuid.test(event) || !locate.locator.event_ids?.includes(event)) throw new Error('事件来源与当前运行不匹配。')
      const response = await sessionFetch(`/api/v1/runs/${run}/events/${event}`, { signal: navigationController.signal })
      const fact = await response.json()
      if (!response.ok || fact.data?.event?.run_id !== run || fact.data?.event?.event_id !== event) throw new Error('原始事件不可核对，未跳转。')
      if (token !== sequence || epoch !== session.epoch.value || path !== route.fullPath) return
      destination.query = { ...destination.query, event }
    }
    assistantOpen.value = false; await router.push(destination)
  } catch (e) { if(token === sequence && epoch === session.epoch.value) error.value = (e as Error).message }
  finally { if(token === sequence) acting.value = '' }
}
let citationTrigger: HTMLElement | undefined
function cite(turn: CopilotTurn, id: string, event: MouseEvent) {
  citationTrigger = event.currentTarget instanceof HTMLElement ? event.currentTarget : undefined
  sourceScope.value = turn.context
  source.value = turn.sources.find(s => s.source_id === id)
}
async function closeSource() {
  const trigger = citationTrigger
  citationTrigger = undefined
  source.value = undefined
  await nextTick()
  if (!active.value || source.value) return
  if (trigger?.isConnected) trigger.focus({ preventScroll: true })
  if (!trigger || document.activeElement !== trigger) thread.value?.focus({ preventScroll: true })
}
const sourcePane = ref<HTMLElement>()
watch(source, async value => {
  await nextTick()
  if (value && source.value === value && active.value) sourcePane.value?.focus({ preventScroll: true })
})
const thread = ref<HTMLElement>()
watch([() => turns.value.at(-1), busy], async () => {
  await nextTick()
  const viewport = thread.value
  if (!active.value || !viewport || historyView.value) return
  const latest = Array.from(viewport.querySelectorAll('.copilot-turn')).at(-1)
  if (busy.value || !latest) viewport.scrollTop = viewport.scrollHeight
  else viewport.scrollTop += latest.getBoundingClientRect().top - viewport.getBoundingClientRect().top - 14
})
watch(historyView, async () => { await nextTick(); if (thread.value) thread.value.scrollTop = historyView.value ? 0 : thread.value.scrollHeight })
</script>
<template>
  <section class="copilot-panel" :class="{ 'copilot-has-source': !!source }" aria-label="平台测试助手">
    <header class="copilot-context">
      <div class="copilot-context-name"><LocateFixed aria-hidden="true" /><div><strong>{{ historyScopeLabel ?? pageCaption }}</strong><span v-if="selected && !historyView">{{ contextLabel }}</span><small v-if="comparison && !historyView">对比 {{ comparison.slice(0,8) }}</small></div></div>
      <div class="copilot-context-actions"><ElButton v-if="!protectedPage && recent.length" text :disabled="historyBlocked" :aria-expanded="historyPicker" aria-controls="copilot-recent" @click="toggleHistory"><Clock aria-hidden="true" />最近讨论</ElButton><ElButton v-if="!protectedPage" text :disabled="locked" @click="newDiscussion"><Plus aria-hidden="true" />新建对话</ElButton><ElButton text @click="openGuide('page')">使用指引</ElButton><ElButton text @click="openGuide('terms')">查术语</ElButton><InfoHint label="测试助手职责" :text="access?.tasks_enabled ? '发消息可以请小狐狸推荐用例、保存自建 Agent 对话或预检并运行指定用例。预约、退款等业务确认仍由你在运行证据页处理。' : '可以向小狐狸询问平台用法或日常问题。'" /></div>
    </header>
    <div ref="thread" class="copilot-thread" role="region" aria-label="助手对话记录" tabindex="0">
      <p v-if="notice && !historyView && !protectedPage" class="copilot-notice" role="status">{{ notice }}</p>
      <section v-if="historyPicker && !protectedPage" id="copilot-recent" class="copilot-recent-picker" aria-label="切换最近讨论">
        <h3>最近讨论</h3>
        <button v-for="item in recent" :key="item.id" type="button" :disabled="historyBlocked" @click="viewDiscussion(item.id)">
          <Clock aria-hidden="true" />
          <span><strong>{{ item.title }}</strong><small>{{ item.scopeLabel }} · {{ discussionTime.format(item.recordedAt) }}</small></span>
          <small>{{ item.current ? '当前' : item.hasPending ? '回执待查' : `${item.count} 轮` }}</small>
        </button>
      </section>
      <section v-if="!protectedPage && !historyView && visibleAlerts.length" class="copilot-alerts" aria-label="主动异常提醒">
        <details open>
          <summary ref="alertSummary"><Bell aria-hidden="true" />运行提醒<span>{{ visibleAlerts.length }}</span><ChevronDown aria-hidden="true" /></summary>
          <article v-for="item in visibleAlerts" :key="item.id" class="copilot-alert-item" :data-severity="item.severity" :aria-label="item.title">
            <div class="copilot-alert-copy">
              <strong>
                <CircleAlert v-if="item.severity === 'danger'" aria-hidden="true" />
                <Clock3 v-else-if="item.severity === 'warning'" aria-hidden="true" />
                <Info v-else aria-hidden="true" />
                {{ item.title }}
              </strong>
              <p>{{ item.detail }}</p>
            </div>
            <div class="copilot-alert-actions">
              <ElButton type="primary" :disabled="locked" @click="draft(item.suggested_question)"><Sparkles aria-hidden="true" />让小狐狸分析</ElButton>
              <RouterLink class="ac-action" :to="item.route" @click="assistantOpen = false">前往处理<ArrowUpRight aria-hidden="true" /></RouterLink>
              <ElButton text @click="dismissAlert(item.id)">忽略</ElButton>
            </div>
          </article>
        </details>
      </section>
      <p v-if="historyView && !protectedPage" class="copilot-history-notice" role="status">历史讨论 · 只读快照</p>
      <div v-if="!protectedPage && (historyView ? historyPartial : currentPartial)" class="copilot-notice" role="status">部分原回执暂不可读取，已显示可核对的记录。<ElButton v-if="historyView && !historyLoading" text @click="retryHistory">再次查证</ElButton></div>
      <div v-if="historyLoading && !protectedPage" class="copilot-history-feedback" role="status">正在读取原对话和引用…</div>
      <div v-else-if="historyError && !protectedPage" class="copilot-history-feedback"><p role="alert" class="copilot-error">{{ historyError }}</p><ElButton @click="retryHistory">重试读取原对话</ElButton><ElButton v-if="conversation" text @click="returnToCurrent">返回当前对话</ElButton></div>
      <div v-else-if="!session.identity.value" class="copilot-empty"><h3>登录后询问当前对象</h3><ElButton @click="openGuide('page')">阅读基础指引</ElButton></div>
      <template v-else>
        <div v-if="protectedPage && !displayTurns.length" class="copilot-empty"><h3>独立标注保持独立</h3><p>只提供通用指引，不读取待标样本或推荐标签。</p></div>
        <p v-else-if="historyView && !displayTurns.length" class="copilot-notice">这段对话暂无可显示的回执。<template v-if="historyView.pendingId">原问题标识 <code>{{ historyView.pendingId }}</code></template></p>
        <CopilotHome v-else-if="!displayTurns.length && !waitingLabel" :page="page" :activity="activity" :selected="selected" :comparison="comparison" :access="access" :checking="loading" :fresh="accessFresh" :locked="locked" :prompts="prompts" :quick-actions="quickActions" :recent="historyPicker ? [] : recent.slice(0,4)" @draft="draft" @navigate="navigate" @review="viewDiscussion" />
        <article v-for="turn in displayTurns" :key="turn.request_id" class="copilot-turn" :data-status="turn.status">
          <div class="copilot-question">{{ turn.question }}</div>
          <div class="copilot-result" :data-scope="turn.answer_scope ?? 'platform'">
            <div class="copilot-result-heading">
              <div class="copilot-answer-author"><AssistantFox :pose="turn.status === 'processing' ? 'inspect' : 'awake'" /><div><strong>小狐狸</strong><small>{{ answerLabel(turn) }}</small></div></div>
              <div class="copilot-result-tools"><ElTag v-if="!turn.answer_scope || turn.status !== 'completed'" size="small" :type="turn.status === 'completed' ? 'info' : 'warning'">{{ turn.task ? (taskStates[turn.task.state] ?? '待核对') : turn.status === 'completed' ? '待核对' : turn.status === 'processing' ? '处理中' : '未生成有效回答' }}</ElTag><ElButton v-if="!historyView && !protectedPage && turn.retryable_question && (turn.status === 'failed' || turn.status === 'unavailable')" text size="small" class="copilot-retry" :disabled="locked || !canSend" @click="draft(turn.question)">重新提问</ElButton><ElButton v-if="turn.answer" text size="small" class="copilot-copy" @click="copyTurn(turn)"><CopyDocument aria-hidden="true" />{{ copied === turn.request_id ? '已复制' : '复制回答' }}</ElButton></div>
            </div>
            <p v-if="turn.error" role="status">{{ turn.error }} <ElButton v-if="access?.model_options?.personal.setup_route && turn.model_route?.source === 'personal' && turn.status === 'failed'" size="small" aria-haspopup="dialog" @click="modelPicker ? modelPicker.openConfiguration(turn.model_route.provider) : requestPersonalModelSetup(turn.model_route.provider)">配置个人模型</ElButton></p>
            <template v-if="turn.task">
              <p role="status">{{ turn.task.summary }}</p>
              <section v-if="proposal && turn.request_id === turns.at(-1)?.request_id" class="copilot-proposal" aria-label="执行前核对">
                <ol><li v-for="step in proposal.steps" :key="step">{{ step }}</li></ol>
                <div class="copilot-actions">
                  <ElButton :disabled="locked || !!question.trim()" type="primary" @click="draft(proposal.confirm)">填入确认指令</ElButton>
                  <ElButton :disabled="locked || !!question.trim()" @click="draft(proposal.decline)">填入暂缓指令</ElButton>
                </div>
                <small>发送后生效，可在输入框中修改</small>
              </section>
              <ul v-if="turn.task.candidates?.length" class="copilot-answer-group">
                <li v-for="item in turn.task.candidates" :key="item.id" class="copilot-candidate">
                  <RouterLink class="ac-action" :to="{ path:'/library', query:{ guide_case:item.id } }">{{ item.key }} · {{ item.title }}</RouterLink>
                  <ElButton v-if="!historyView && turn.request_id === turns.at(-1)?.request_id" size="small" :disabled="locked" :aria-label="`选用 ${item.key}`" @click="draft(item.key)">选用</ElButton>
                </li>
              </ul>
              <ul v-if="turn.task.items?.length" class="copilot-answer-group">
                <li v-for="item in turn.task.items" :key="item.id">{{ item.key }} · {{ item.status === 'failed' ? '规则未通过' : statuses[item.status] ?? '待核对' }}</li>
              </ul>
              <div v-if="turn.task.run_id || turn.task.case_id" class="copilot-actions">
                <RouterLink v-if="turn.task.run_id" class="ac-action" :to="'/runs/' + turn.task.run_id">查看运行证据<Right aria-hidden="true" /></RouterLink>
                <RouterLink v-else class="ac-action" :to="{ path:'/library', query:{ guide_case:turn.task.case_id } }">{{ turn.task.kind === 'save_case' ? '查看已保存的用例' : '查看用例' }}<Right aria-hidden="true" /></RouterLink>
              </div>
            </template>
            <template v-if="turn.answer">
              <p v-if="turn.answer_scope === 'web' && !turn.answer.facts.length" role="status">{{ turn.answer.missing_evidence[0] }}</p>
              <section v-for="group in mainSections" :key="group.key" class="copilot-answer-group" :data-section="group.key" v-show="turn.answer[group.key].length">
                <h3 v-if="turn.answer_scope !== 'general'">{{ turn.answer_scope === 'web' ? '搜索结果' : group.title }}</h3>
                <div v-for="(line,index) in turn.answer[group.key]" :key="index" class="copilot-statement">
                  <div class="copilot-statement-body"><CopilotCitedText :line="line" :sources="citedSources(turn)" @cite="(id, event) => cite(turn, id, event)" /></div>
                </div>
              </section>
              <div v-if="!historyView && turn.answer.action_ids.length" class="copilot-actions"><ElButton v-for="(id, index) in turn.answer.action_ids" :key="id" size="small" :type="index === 0 ? 'primary' : 'default'" :disabled="!!acting" @click="navigate(id, undefined, turn.context)">{{ catalog.actions[id]?.label ?? '不可用动作' }}<Right aria-hidden="true" /></ElButton></div>
              <details v-if="!turn.answer_scope && (turn.answer.possible_causes.length || turn.answer.missing_evidence.length)" class="copilot-evidence copilot-uncertainty" :open="turn.answer.possible_causes.length + turn.answer.missing_evidence.length <= 4">
                <summary>可能原因与待核对项 <ArrowDown aria-hidden="true" /></summary>
                <div class="copilot-uncertainty-grid">
                  <section v-if="turn.answer.possible_causes.length" class="copilot-answer-group copilot-causes-card">
                    <h3>可能原因</h3>
                    <div v-for="(line,index) in turn.answer.possible_causes" :key="index" class="copilot-statement">
                      <div class="copilot-statement-body"><CopilotCitedText :line="line" :sources="citedSources(turn)" @cite="(id, event) => cite(turn, id, event)" /></div>
                    </div>
                  </section>
                  <section v-if="turn.answer.missing_evidence.length" class="copilot-missing copilot-missing-card">
                    <h3>尚缺证据</h3>
                    <ul><li v-for="(line,index) in turn.answer.missing_evidence" :key="index">
                      <CopilotCitedText :line="line" :sources="citedSources(turn)" @cite="(id, event) => cite(turn, id, event)" />
                    </li></ul>
                  </section>
                </div>
              </details>
            </template>
            <div v-if="turn.sources.length || turn.calls.length || turn.embedding" class="copilot-meta-bar">
              <details v-if="turn.sources.length" class="copilot-evidence"><summary><Collection aria-hidden="true" />取证过程与来源 · {{ turn.sources.length }}项 <ArrowDown aria-hidden="true" /></summary>
                <div v-if="citedSources(turn).length" class="copilot-source-list" aria-label="回答引用来源"><button v-for="item in citedSources(turn)" :key="item.source_id" type="button" class="copilot-source-link" :aria-label="`查看来源 ${sourceNumber(turn,item.source_id)}：${item.title}`" @click="cite(turn,item.source_id,$event)">[{{ sourceNumber(turn,item.source_id) }}] {{ item.title }}</button></div>
                <ol><li v-for="(step,index) in turn.trace" :key="index"><button type="button" @click="cite(turn,step.source_id,$event)">{{ step.label }}</button><span>只读</span></li></ol>
              </details>
              <details v-if="turn.calls.length" class="copilot-evidence"><summary>调用明细 · {{ turn.calls.length }}次 · {{ formatBillingTag(turn.model_route) }}</summary><p v-if="turn.model_route">{{ formatRouteBadge(turn.model_route) }}</p><div v-for="call in turn.calls" :key="call.call_id"><p>{{ call.provider_label ? `${call.provider_label} / ` : '' }}{{ call.model_requested }} · {{ call.status }}</p><p v-if="call.usage">输入 {{ call.usage.input_tokens }} / 输出 {{ call.usage.output_tokens }} token</p><p v-else>用量未知，预留保留。</p></div><small>{{ turn.model_route?.billing === 'personal' ? '本次调用由你的个人模型账户计费，不占用平台 DeepSeek 额度。' : '费用为平台峰值估算，不是供应商账单。' }}</small></details>
              <details v-if="turn.embedding" class="copilot-evidence"><summary>语义检索用量</summary><p>文本向量 · {{ turn.embedding.status }}</p><p v-if="turn.embedding.usage">输入 {{ turn.embedding.usage.total_tokens }} token，独立于对话费用计量。</p><p v-else-if="turn.embedding.status === 'paused'">已暂停新向量请求，请核对原请求。</p><p v-else-if="turn.embedding.status === 'unavailable'">向量服务不可用，本轮没有可确认的向量用量。</p><p v-else>用量未知，未自动重复发送。</p></details>
            </div>
          </div>
        </article>
        <div v-if="waitingLabel && !historyView && !protectedPage" class="copilot-waiting">
          <div v-if="waitingQuestion" class="copilot-pending-question">{{ waitingQuestion }}</div>
          <AgentReplyPending :label="waitingLabel" tone="assistant"><template #icon><AssistantFox :activity="activity" /></template></AgentReplyPending>
          <ul v-if="liveTools.length" class="copilot-live-tools" aria-label="本轮只读取证进度">
            <li v-for="item in liveTools" :key="item.tool" :data-status="item.status">
              <span>{{ item.label }}</span>
              <small>{{ item.status === 'done' ? '已读取' : '查询中…' }}</small>
            </li>
          </ul>
        </div>
        <div v-if="turns.length && followups.length && !historyView && !protectedPage && !waitingLabel" class="copilot-followups" aria-label="继续追问"><button v-for="text in followups" :key="text" type="button" :disabled="locked" @click="draft(text)">{{ text }}</button></div>
      </template>
      <p v-if="copyMessage && !protectedPage" class="copilot-copy-message" role="status">{{ copyMessage }}</p>
      <p v-if="error && !historyView && !protectedPage" class="copilot-error" role="alert">{{ error }}</p>
    </div>
    <section v-if="source" ref="sourcePane" class="copilot-source" aria-label="引用证据" tabindex="-1" @keydown.esc.stop.prevent="closeSource">
      <div class="copilot-source-heading"><h3>{{ source.title }}</h3><ElButton size="small" @click="closeSource">收起证据</ElButton></div>
      <p>采集 {{ new Date(source.observed_at).toLocaleString('zh-CN', { hour12: false }) }} · {{ historyView || Date.parse(source.expires_at) < now ? '历史快照，状态需重新核对' : '本轮快照' }}</p>
      <CopilotSourceContent :key="source.source_id" :tool="source.tool" :content="source.content" />
      <details><summary>来源标识与校验值</summary><code>{{ source.source_id }}<br />{{ source.content_hash }}</code></details>
      <RouterLink v-if="!historyView && sourceRoute" class="ac-action" :to="sourceRoute" @click="assistantOpen = false">打开原记录<Right aria-hidden="true" /></RouterLink>
      <div v-if="!historyView && source.action_id" class="copilot-actions"><ElButton size="small" @click="navigate(source.action_id, undefined, sourceScope)">打开原页面</ElButton><ElButton v-if="source.action_id === 'run.trace' && source.locator?.event_ids?.length" size="small" @click="navigate('run.trace', source, sourceScope)">定位证据事件</ElButton></div>
      <InfoHint label="来源校验边界" text="校验仅确认来源与完整性，不保证AI解释正确。" />
    </section>
    <footer v-if="historyView && !protectedPage" class="copilot-composer copilot-history-footer"><span>历史讨论 · 只读</span><ElButton @click="returnToCurrent">返回当前对话</ElButton></footer>
    <footer v-else-if="session.identity.value && !protectedPage" class="copilot-composer">
      <form @submit.prevent="ask()">
        <div class="copilot-input-shell">
          <label for="copilot-question" class="copilot-input-label">询问测试助手</label>
          <ElInput id="copilot-question" ref="composerField" v-model="composerText" type="textarea" resize="none" :autosize="{ minRows:1, maxRows:5 }" :maxlength="1500" :disabled="locked || !!historyError" :placeholder="access?.tasks_enabled ? '询问平台、交代测试任务，或聊点日常…' : '输入你的问题…'" @input="noteTyping" @compositionstart="noteComposition" @compositionupdate="noteComposition" @keydown.enter="sendOnCommandEnter($event, ask)" />
          <div class="copilot-composer-actions" :class="{ 'is-recovering': pending && !busy }">
            <ModelSourceBar
              v-if="active && access?.model_options"
              ref="modelPicker"
              :options="access.model_options"
              :source="modelSource.source.value"
              :provider="modelSource.provider.value"
              :model="modelSource.model.value"
              :disabled="locked || loading"
              @update:source="modelSource.setSource"
              @update:provider="modelSource.setProvider"
              @update:model="modelSource.setModel"
            />
            <div class="copilot-send-actions">
              <template v-if="pending && !busy"><ElButton :disabled="!!acting" @click="ask(true)">查询原问题回执</ElButton><ElButton v-if="pending.question" :disabled="!!acting || !canSend" @click="ask(false)">按原标识重试</ElButton><ElButton v-if="receiptMissing" :disabled="!!acting" @click="stopWaiting">结束等待</ElButton></template>
              <template v-else>
                <ElButton type="primary" native-type="submit" :icon="ArrowUp" :aria-label="submitText" :disabled="locked || loading || !!historyError || !canSend || !question.trim()"><span class="copilot-send-label">{{ submitText }}</span></ElButton>
              </template>
            </div>
          </div>
        </div>
        <p v-if="access && !access.model_options && !access.enabled" class="copilot-disabled" role="status">{{ access.reason }}</p>
        <p v-if="access?.tasks_enabled" class="copilot-disabled">通过预检并确认后才会创建运行。被测模型可能计费。</p>
        <div class="copilot-budget">
          <span v-if="platformCost || modelSource.source.value === 'platform'">平台对话估算 {{ formatCny(platformCost) }}</span>
          <span v-if="modelSource.source.value === 'platform' && access?.enabled && access.limits.session_microusd !== null">会话费用上限 {{ formatCny((access.limits.session_microusd ?? 100000) / 1000000) }}</span>
          <ElButton text size="small" :disabled="busy" @click="loadAccess">刷新调用状态</ElButton>
        </div>
      </form>
    </footer>
  </section>
</template>
<style scoped>
.copilot-panel {
  display: grid; grid-template: "context" auto "thread" minmax(0, 1fr) "composer" auto / minmax(0, 1fr);
  width: 100%; min-height: 0; min-width: 0; color: var(--ac-text); background: var(--ac-surface);
}
.copilot-context {
  grid-area: context; display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 5px 12px;
  padding: 7px 15px; border-bottom: 1px solid color-mix(in srgb, var(--ac-glass-line) 75%, var(--ac-border));
  background: linear-gradient(180deg, color-mix(in srgb, var(--ac-surface-soft) 88%, var(--ac-surface)), var(--ac-surface));
}
.copilot-context-name { display: flex; align-items: center; min-width: 0; gap: 7px; }
.copilot-context-name > svg { width: 15px; height: 15px; flex: none; color: var(--ac-link); }
.copilot-context-name > div { display: flex; align-items: center; flex-wrap: wrap; min-width: 0; gap: 3px 7px; }
.copilot-context strong { color: var(--ac-ink); font-size: 13px; }
.copilot-context span, .copilot-context small { font-size: 12px; color: var(--ac-muted); overflow-wrap: anywhere; }
.copilot-context-actions, .copilot-result-tools { display: flex; flex-wrap: wrap; align-items: center; gap: 2px 5px; }
.copilot-context-actions { margin-left: auto; justify-content: flex-end; }
.copilot-context-actions .el-button, .copilot-result-tools .el-button { margin: 0; padding-inline: 7px; border-radius: 8px; font-size: 12px; }
.copilot-context-actions svg, .copilot-result-tools svg { width: 14px; height: 14px; flex: none; margin-right: 4px; }

.copilot-thread {
  grid-area: thread; min-height: 0; overflow: auto; overscroll-behavior: contain; scrollbar-gutter: stable;
  padding: 18px max(16px, calc((100% - 788px) / 2));
  background:
    radial-gradient(ellipse at 95% 0%, color-mix(in srgb, var(--ac-glass-sky) 22%, transparent), transparent 54%),
    radial-gradient(ellipse at 4% 100%, color-mix(in srgb, var(--ac-glass-lilac) 16%, transparent), transparent 52%),
    var(--ac-surface);
}
.copilot-thread:focus-visible { outline: 2px solid var(--ac-link); outline-offset: -2px; }
.copilot-empty { display: grid; min-height: 100%; place-content: center; gap: 8px; text-align: center; }
.copilot-empty h3 { margin: 0; color: var(--ac-ink); font-size: 18px; }
.copilot-empty p { margin: 0; color: var(--ac-muted); font-size: 14px; line-height: 1.65; }
.copilot-turn, .copilot-waiting { max-width: 788px; margin: 0 auto 21px; }
.copilot-question, .copilot-pending-question {
  width: fit-content; max-width: 90%; margin: 0 0 11px auto; padding: 10px 15px;
  border: 1px solid var(--ac-glass-line); border-radius: 18px 18px 5px 18px;
  background: linear-gradient(145deg, color-mix(in srgb, var(--ac-glass-sky) 48%, var(--ac-surface)), color-mix(in srgb, var(--ac-accent-soft) 86%, var(--ac-surface)));
  box-shadow: inset 0 1px var(--ac-glass-edge), 0 1px 3px rgb(20 38 70 / 4%);
  color: var(--ac-ink); font-size: 14px; line-height: 1.65; white-space: pre-wrap; overflow-wrap: anywhere;
}
.copilot-result {
  padding: 14px 16px; border: 1px solid var(--ac-glass-line); border-radius: 18px;
  background: linear-gradient(155deg, color-mix(in srgb, var(--ac-glass-lilac) 24%, var(--ac-surface)), var(--ac-surface) 48%);
  box-shadow: inset 0 1px var(--ac-glass-edge), var(--ac-shadow); font-size: 14px; line-height: 1.7;
}
.copilot-result-heading {
  display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 6px 10px;
  margin-bottom: 11px; padding-bottom: 9px;
  border-bottom: 1px solid color-mix(in srgb, var(--ac-glass-line) 52%, transparent);
}
.copilot-answer-author { display: flex; align-items: center; gap: 9px; --fox-size: 38px; }
.copilot-answer-author > .assistant-fox {
  border-radius: 11px; border: 1px solid var(--ac-glass-line);
  background: var(--ac-glass-control); box-shadow: inset 0 1px var(--ac-glass-edge);
}
.copilot-answer-author strong { display: block; color: var(--ac-ink); font-size: 14px; font-weight: 680; line-height: 1.25; }
.copilot-answer-author small {
  display: inline-block; margin-top: 2px; padding: 1px 7px; border-radius: 999px;
  background: color-mix(in srgb, var(--ac-accent-soft) 60%, var(--ac-surface-soft));
  color: var(--ac-muted); font-size: 10.5px; font-weight: 560; line-height: 1.45;
}
.copilot-result-tools :deep(.el-button) { color: var(--ac-muted); }
.copilot-answer-group h3, .copilot-missing h3 {
  display: flex; align-items: center; gap: 6px; margin: 0 0 7px;
  color: var(--ac-muted); font-size: 11.5px; font-weight: 680; letter-spacing: .03em;
}
.copilot-answer-group > h3::before {
  content: ''; width: 3px; height: 11px; border-radius: 99px; background: var(--ac-link); opacity: .75;
}
.copilot-result[data-scope=general] .copilot-statement-body {
  color: var(--ac-ink); font-size: 14.5px; line-height: 1.74;
}
.copilot-result:not([data-scope=general]) .copilot-answer-group[data-section=facts] > .copilot-statement:first-of-type {
  padding: 10px 13px;
  border: 1px solid color-mix(in srgb, var(--ac-glass-line) 88%, transparent);
  border-inline-start: 3px solid var(--ac-link);
  border-radius: 12px;
  background: linear-gradient(145deg, color-mix(in srgb, var(--ac-accent-soft) 68%, var(--ac-surface)), color-mix(in srgb, var(--ac-surface-soft) 60%, var(--ac-surface)));
  box-shadow: inset 0 1px var(--ac-glass-edge);
}
.copilot-result:not([data-scope=general]) .copilot-answer-group[data-section=facts] > .copilot-statement:first-of-type .copilot-statement-body {
  color: var(--ac-ink); font-weight: 600; line-height: 1.65;
}
.copilot-result:not([data-scope=general]) .copilot-answer-group[data-section=facts] > .copilot-statement + .copilot-statement {
  position: relative; margin-top: 7px; padding: 3px 4px 3px 16px;
}
.copilot-result:not([data-scope=general]) .copilot-answer-group[data-section=facts] > .copilot-statement + .copilot-statement::before {
  content: ''; position: absolute; inset-inline-start: 4px; top: 11px;
  width: 5px; height: 5px; border-radius: 50%;
  background: color-mix(in srgb, var(--ac-link) 62%, var(--ac-muted));
}
.copilot-answer-group[data-section=next_steps] {
  margin: 13px 0 4px; padding-top: 11px;
  border-top: 1px dashed color-mix(in srgb, var(--ac-glass-line) 72%, transparent);
  counter-reset: step;
}
.copilot-answer-group[data-section=next_steps] > h3::before { background: var(--ac-success); }
.copilot-answer-group[data-section=next_steps] > .copilot-statement {
  padding: 8px 11px; margin-bottom: 6px;
  border: 1px solid color-mix(in srgb, var(--ac-glass-line) 72%, transparent);
  border-radius: 11px;
  background: linear-gradient(145deg, color-mix(in srgb, var(--el-color-success-light-9) 55%, var(--ac-surface)), var(--ac-surface-soft));
}
.copilot-answer-group :last-child { margin-bottom: 0; }
.copilot-statement-body { margin: 0; white-space: pre-wrap; overflow-wrap: anywhere; line-height: 1.68; }
.copilot-proposal { margin-block: 10px; padding: 12px; border: 1px solid var(--ac-glass-line); background: var(--ac-surface-soft); border-radius: 12px; }
.copilot-proposal ol { display: grid; gap: 5px; margin: 0; padding-inline-start: 22px; }
.copilot-proposal li::marker { color: var(--ac-link); font-weight: 650; }
.copilot-proposal small { color: var(--ac-muted); }
.copilot-answer-group[data-section=next_steps]:has(.copilot-statement + .copilot-statement) .copilot-statement {
  display: grid; grid-template-columns: 22px minmax(0, 1fr); align-items: start; gap: 9px;
}
.copilot-answer-group[data-section=next_steps]:has(.copilot-statement + .copilot-statement) .copilot-statement::before {
  counter-increment: step; content: counter(step); display: grid; place-items: center;
  height: 22px; margin-top: 1px; border-radius: 50%;
  background: var(--el-color-success-light-9); border: 1px solid var(--el-color-success-light-8);
  color: var(--ac-success); font-size: 11.5px; font-weight: 700;
}
.copilot-alerts {
  container: alerts / inline-size; max-width: 788px; margin: 0 auto 14px;
  border: 1px solid var(--ac-glass-line); border-radius: 14px; background: var(--ac-surface);
}
.copilot-alerts summary {
  display: flex; align-items: center; gap: 7px; min-height: 44px; padding: 0 14px;
  background: var(--ac-glass-control); border-radius: 14px; color: var(--ac-ink);
  font-size: 13px; font-weight: 650; list-style: none; cursor: pointer;
}
.copilot-alerts summary::-webkit-details-marker { display: none; }
.copilot-alerts details[open] summary { border-radius: 14px 14px 0 0; }
.copilot-alerts summary span {
  min-width: 20px; border-radius: 10px; text-align: center; font-size: 12px; line-height: 20px;
  background: var(--ac-glass-hover); color: var(--ac-text);
}
.copilot-alerts svg { width: 16px; height: 16px; flex: none; }
.copilot-alerts summary svg:last-child { margin-inline-start: auto; color: var(--ac-muted); }
.copilot-alerts details[open] summary svg:last-child { transform: rotate(180deg); }
.copilot-alert-item { display: grid; align-items: center; gap: 10px; padding: 12px 14px; border-top: 1px solid var(--ac-border); }
.copilot-alert-copy { min-width: 0; overflow-wrap: anywhere; }
.copilot-alert-copy strong { display: flex; align-items: center; gap: 7px; font-size: 14px; color: var(--ac-ink); line-height: 1.5; }
.copilot-alert-copy svg { color: var(--ac-muted); }
[data-severity='danger'] .copilot-alert-copy svg { color: var(--ac-danger); }
[data-severity='warning'] .copilot-alert-copy svg { color: var(--ac-warning); }
.copilot-alert-copy p { margin: 4px 0 0; font-size: 12px; line-height: 1.55; color: var(--ac-muted); text-wrap: balance; }
.copilot-alert-actions { display: grid; grid-template-columns: auto auto 1fr; gap: 8px; }
.copilot-alert-actions :is(.el-button, .ac-action) {
  margin: 0; min-height: 44px; height: auto; padding-inline: 12px; gap: 5px; font-size: 13px; line-height: 1.4;
}
.copilot-alert-actions .el-button svg { margin-inline-end: 5px; }
.copilot-alert-actions .is-text { justify-self: end; padding-inline: 8px; min-width: 44px; color: var(--ac-muted); }
@container alerts (max-width: 340px) {
  .copilot-alert-item { padding-inline: 10px; }
  .copilot-alert-actions { gap: 6px; }
  .copilot-alert-actions :is(.el-button, .ac-action) { padding-inline: 8px; }
  .copilot-alert-actions svg { display: none; }
}
@container alerts (min-width: 660px) {
  .copilot-alert-item { grid-template-columns: 1fr auto; gap: 18px; }
}
.copilot-source-link:hover, .copilot-evidence ol button:hover { background: var(--ac-glass-hover); color: var(--ac-ink); }
.copilot-actions { display: flex; flex-wrap: wrap; gap: 7px; margin: 10px 0 6px; }
.copilot-actions .el-button { margin: 0; min-height: 30px; max-width: 100%; border-radius: 999px; padding-inline: 13px; font-weight: 560; }
.copilot-actions svg { width: 13px; height: 13px; flex: none; margin-left: 4px; }
.copilot-uncertainty { margin-top: 11px; }
.copilot-uncertainty-grid { display: grid; gap: 8px; margin-top: 7px; }
.copilot-causes-card {
  padding: 9px 12px; border: 1px solid var(--el-color-warning-light-8); border-radius: 11px;
  background: linear-gradient(145deg, var(--el-color-warning-light-9), color-mix(in srgb, var(--el-color-warning-light-9) 25%, var(--ac-surface)));
  color: var(--ac-text); font-size: 13px;
}
.copilot-causes-card > h3 { color: var(--ac-warning); margin-bottom: 5px; }
.copilot-causes-card > h3::before { background: var(--ac-warning); }
.copilot-causes-card .copilot-statement + .copilot-statement { margin-top: 5px; }
.copilot-missing-card {
  margin: 0; padding: 8px 12px; border: 1px dashed var(--ac-glass-line); border-radius: 11px;
  background: color-mix(in srgb, var(--ac-surface-soft) 80%, var(--ac-surface));
  color: var(--ac-text); font-size: 12.5px;
}
.copilot-missing-card > h3 { margin-bottom: 4px; }
.copilot-missing-card > h3::before { content: ''; width: 3px; height: 11px; border-radius: 99px; background: var(--ac-muted); opacity: .7; }
.copilot-missing ul { display: grid; gap: 3px; margin: 0; padding-left: 16px; }
.copilot-meta-bar {
  display: flex; flex-wrap: wrap; align-items: flex-start; gap: 6px;
  margin-top: 12px; padding-top: 10px;
  border-top: 1px solid color-mix(in srgb, var(--ac-glass-line) 55%, transparent);
}
.copilot-meta-bar > .copilot-evidence { margin-top: 0; }
.copilot-meta-bar > .copilot-evidence[open] {
  flex: 1 0 100%; padding: 8px 11px;
  border: 1px solid var(--ac-glass-line); border-radius: 12px;
  background: color-mix(in srgb, var(--ac-surface-soft) 88%, var(--ac-surface));
}
.copilot-meta-bar > .copilot-evidence[open] > summary { margin-bottom: 4px; }
.copilot-evidence { margin-top: 7px; color: var(--ac-muted); font-size: 12px; line-height: 1.6; }
.copilot-evidence summary {
  display: inline-flex; align-items: center; gap: 5px; width: fit-content; min-height: 26px; padding: 2px 10px;
  border: 1px solid var(--ac-glass-line); border-radius: 999px;
  background: color-mix(in srgb, var(--ac-surface-soft) 82%, var(--ac-surface));
  color: var(--ac-text); font-size: 11.5px; font-weight: 550; cursor: pointer; list-style: none;
}
.copilot-evidence summary:hover { border-color: var(--ac-border-hover); background: var(--ac-glass-hover); color: var(--ac-ink); }
.copilot-evidence summary::-webkit-details-marker { display: none; }
.copilot-evidence summary svg { width: 12px; height: 12px; }
.copilot-evidence summary svg:last-child { transition: transform 150ms var(--ac-ease); }
.copilot-evidence[open] summary svg:last-child { transform: rotate(180deg); }
.copilot-evidence > section, .copilot-evidence ol, .copilot-evidence > div:not(.copilot-source-list):not(.copilot-uncertainty-grid) { margin: 6px 0; }
.copilot-evidence p { margin: 4px 0; }
.copilot-evidence ol { list-style: none; padding: 0; }
.copilot-evidence ol li { display: flex; align-items: center; justify-content: space-between; gap: 6px; padding: 4px 7px; border-bottom: 1px solid var(--ac-border); }
.copilot-evidence ol button, .copilot-source-link {
  padding: 3px 8px; min-height: 24px; border: 0; border-radius: 999px; background: transparent;
  color: var(--ac-text); text-align: start; font: inherit; overflow-wrap: anywhere; cursor: pointer;
}
.copilot-source-list { display: flex; flex-wrap: wrap; align-items: center; gap: 5px 7px; margin-top: 7px; }
.copilot-source-link { border: 1px solid var(--ac-glass-line); background: var(--ac-surface); font-size: 11.5px; }
.copilot-followups { display: flex; flex-wrap: wrap; gap: 7px; max-width: 788px; margin: 0 auto 10px; }
.copilot-candidate { display: flex; flex-wrap: wrap; align-items: center; gap: 6px 10px; }
.copilot-followups button {
  min-height: 30px; padding: 5px 13px; border: 1px solid var(--ac-glass-line); border-radius: 999px;
  background: linear-gradient(135deg, color-mix(in srgb, var(--ac-glass-lilac) 26%, var(--ac-surface)), color-mix(in srgb, var(--ac-accent-soft) 55%, var(--ac-surface)));
  box-shadow: inset 0 1px var(--ac-glass-edge); color: var(--ac-ink); font: inherit; font-size: 12px; font-weight: 530; cursor: pointer;
}
.copilot-followups button:hover:enabled { border-color: var(--ac-border-hover); background: var(--ac-glass-hover); color: var(--ac-link); }
.copilot-followups button:disabled { opacity: .55; cursor: not-allowed; }

.copilot-has-source { grid-template-areas: "context" "source" "composer"; }
.copilot-has-source .copilot-thread { display: none; }
.copilot-source {
  grid-area: source; z-index: 1; min-width: 0; min-height: 0; overflow: auto; outline: none;
  overscroll-behavior: contain; padding: 15px 17px; background: var(--ac-surface);
}
.copilot-source-heading { display: flex; align-items: flex-start; justify-content: space-between; gap: 9px; }
.copilot-source h3 { margin: 0; color: var(--ac-ink); font-size: 16px; line-height: 1.5; overflow-wrap: anywhere; }
.copilot-source p, .copilot-source summary { font-size: 12px; line-height: 1.65; color: var(--ac-muted); }
.copilot-source pre, .copilot-source code { font-size: 12px; overflow-wrap: anywhere; white-space: pre-wrap; }
.copilot-source summary { min-height: 24px; cursor: pointer; }

.copilot-composer {
  grid-area: composer; min-width: 0; max-height: calc(var(--assistant-viewport-height, 100dvh) * .49);
  overflow-y: auto; overscroll-behavior: contain; padding: 11px max(15px, calc((100% - 788px) / 2)) max(11px, env(safe-area-inset-bottom));
  border-top: 1px solid color-mix(in srgb, var(--ac-glass-line) 72%, transparent);
  background: linear-gradient(180deg, color-mix(in srgb, var(--ac-surface) 90%, var(--ac-surface-soft)), var(--ac-surface));
}
.copilot-input-label { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); white-space: nowrap; }
.copilot-input-shell {
  display: grid; gap: 4px; padding: 9px 11px 8px; border: 1px solid var(--ac-glass-line); border-radius: 17px;
  background: linear-gradient(165deg, var(--ac-surface), color-mix(in srgb, var(--ac-surface-soft) 72%, var(--ac-surface)));
  box-shadow: inset 0 1px var(--ac-glass-edge), 0 2px 10px rgb(20 38 70 / 5%);
  transition: border-color 160ms var(--ac-ease), box-shadow 160ms var(--ac-ease);
}
.copilot-input-shell:focus-within {
  border-color: var(--ac-link);
  box-shadow: 0 0 0 3px color-mix(in srgb, var(--ac-link) 14%, transparent), 0 4px 14px rgb(25 56 112 / 6%);
}
.copilot-composer :deep(.el-textarea__inner) {
  max-height: min(144px, calc(var(--assistant-viewport-height, 100dvh) * .21)) !important;
  resize: none; padding: 3px 4px; background: transparent; font-size: 16px; line-height: 1.55;
}
.copilot-input-shell :deep(.el-textarea__inner),
.copilot-input-shell :deep(.el-textarea__inner:focus),
.copilot-input-shell :deep(.el-textarea__inner:focus-visible) {
  background: transparent; box-shadow: none; outline: none;
}
.copilot-budget { display: flex; flex-wrap: wrap; align-items: center; gap: 0 9px; margin-top: 3px; color: var(--ac-muted); font-size: 11px; line-height: 1.5; }
.copilot-budget .el-button { min-height: 24px; margin: 0; padding: 0; color: var(--ac-text); font-size: 11px; }
.copilot-composer-actions { display: flex; align-items: center; gap: 6px; min-width: 0; }
.copilot-composer-actions.is-recovering { flex-wrap: wrap; }
.copilot-send-actions { display: flex; flex-wrap: wrap; justify-content: flex-end; gap: 4px; margin-inline-start: auto; }
.copilot-send-actions .el-button { margin: 0; min-height: 34px; border-radius: 999px; }
.copilot-send-actions .el-button[type=submit] { padding-inline: 14px; font-weight: 600; }
.copilot-history-footer { display: flex; align-items: center; justify-content: space-between; gap: 8px; color: var(--ac-muted); font-size: 12px; }
.copilot-history-notice, .copilot-copy-message, .copilot-notice, .copilot-disabled { margin: 5px 0; color: var(--ac-muted); font-size: 12px; line-height: 1.55; overflow-wrap: anywhere; }
.copilot-error { margin: 5px 0; color: var(--ac-danger); font-size: 13px; line-height: 1.6; overflow-wrap: anywhere; }
.copilot-recent-picker {
  display: grid; gap: 6px; margin-bottom: 13px; padding: 10px;
  border: 1px solid var(--ac-glass-line); border-radius: 14px;
  background: var(--ac-surface); box-shadow: var(--ac-shadow);
}
.copilot-recent-picker h3 { margin: 1px 5px 3px; color: var(--ac-muted); font-size: 12px; font-weight: 660; }
.copilot-recent-picker button {
  display: grid; grid-template-columns: auto minmax(0,1fr) auto; align-items: center; gap: 9px; width: 100%; min-height: 46px; padding: 7px 10px;
  border: 1px solid color-mix(in srgb, var(--ac-glass-line) 70%, transparent); border-radius: 11px;
  background: linear-gradient(145deg, color-mix(in srgb, var(--ac-accent-soft) 40%, var(--ac-surface)), var(--ac-surface-soft));
  color: var(--ac-ink); font: inherit; font-size: 12px; text-align: start; cursor: pointer;
}
.copilot-recent-picker button:hover:enabled { border-color: var(--ac-border-hover); background: var(--ac-glass-hover); }
.copilot-recent-picker button:disabled { cursor: not-allowed; }
.copilot-recent-picker svg { width: 15px; height: 15px; color: var(--ac-muted); }
.copilot-recent-picker strong { display: block; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.copilot-recent-picker small { display: block; color: var(--ac-muted); }
.copilot-history-feedback { display: grid; justify-items: start; gap: 8px; padding: 12px; color: var(--ac-muted); font-size: 13px; }
.copilot-live-tools { display: flex; flex-wrap: wrap; gap: 6px; margin: 7px 0 0; padding: 0; list-style: none; }
.copilot-live-tools li { display: inline-flex; align-items: center; gap: 6px; padding: 2px 9px; border: 1px solid var(--ac-border); border-radius: 999px; background: var(--ac-surface-soft); color: var(--ac-muted); font-size: 12px; }
.copilot-live-tools li[data-status=done] { color: var(--ac-text); }
.copilot-live-tools small { color: var(--ac-muted); font-size: 11px; }
button:focus-visible, summary:focus-visible { outline: 2px solid var(--ac-link); outline-offset: 2px; }

@container (min-width: 960px) {
  .copilot-has-source { grid-template-columns: minmax(0, 1fr) 340px; grid-template-areas: "context context" "thread source" "composer source"; }
  .copilot-has-source .copilot-thread { display: block; }
  .copilot-source { border-inline-start: 1px solid var(--ac-border); }
}
@container (max-width: 505px) {
  .copilot-context-actions { justify-content: flex-start; margin: 0; }
}
@media (max-width: 760px), (pointer: coarse) {
  .copilot-candidate .el-button { min-height: 44px; min-width: 44px; }
  .copilot-context-actions .el-button, .copilot-evidence summary, .copilot-actions .el-button, .copilot-copy, .copilot-retry, .copilot-followups button,
  .copilot-source-link, .copilot-evidence ol button, .copilot-source :deep(.el-button), .copilot-send-actions .el-button, .copilot-budget .el-button { min-height: 44px; }
}
@media (max-width: 760px) {
  .copilot-context { padding: 5px 9px; gap: 1px 7px; }
  .copilot-thread { padding: 12px 9px; }
  .copilot-result { padding: 8px 10px; }
  .copilot-source { padding: 11px; }
  .copilot-composer { padding: 7px 9px max(7px, env(safe-area-inset-bottom)); }
}
@media (max-width: 360px) {
  .copilot-context-actions { width: 100%; justify-content: space-between; column-gap: 1px; }
  .copilot-context-actions .el-button { padding-inline: 3px; }
  .copilot-context-actions .el-button svg { display: none; }
  .copilot-send-actions .el-button[type=submit] { min-width: 44px; padding-inline: 8px; }
  .copilot-send-label { display: none; }
}
@media (max-height: 460px) {
  .copilot-context { padding-block: 3px; }
  .copilot-composer :deep(.el-textarea__inner) { max-height: 55px !important; }
}
@media (prefers-reduced-motion: reduce) { .copilot-evidence summary svg, .copilot-input-shell { transition: none; } }
</style>
