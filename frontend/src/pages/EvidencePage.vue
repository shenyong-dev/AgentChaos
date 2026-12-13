<script setup lang="ts">
import ExternalRunOverview from '../components/ExternalRunOverview.vue'
import RefundRunOverview from '../components/RefundRunOverview.vue'
import HostedRunOverview from '../components/HostedRunOverview.vue'
import InfoHint from '../components/InfoHint.vue'
import { useGuideSelection } from '../guidance'
import { session } from '../api/session'
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElButton, ElInput, ElTag, ElSelect, ElOption } from 'element-plus'
import { ArrowLeft, Lightning, Right, Search } from '@element-plus/icons-vue'
import { BadgeCheck, ChartNoAxesCombined, GitFork, Waypoints } from '@lucide/vue'
import { moduleIcons } from '../icons'
import 'element-plus/theme-chalk/el-button.css'
import 'element-plus/theme-chalk/el-input.css'
import 'element-plus/theme-chalk/el-tag.css'
import 'element-plus/es/components/select/style/css'
import { sessionFetch } from '../api/session'
import { checkedFact, evidenceGet, streamEvidence } from '../api/evidence'
import { matchesFaultRequest } from '../diagnostics'
import type { EventPage, RunSnapshot, TraceFact } from '../types/evidence'
import AssertionsPanel from '../components/AssertionsPanel.vue'
import RelationsPanel from '../components/RelationsPanel.vue'
import ExecutionAnalysis from '../components/ExecutionAnalysis.vue'
import RunRetrospectiveCard from '../components/RunRetrospectiveCard.vue'
import RunBatchJudgeCard from '../components/RunBatchJudgeCard.vue'
import RunSearchSelect from '../components/RunSearchSelect.vue'
import ExecutionControls from '../components/ExecutionControls.vue'
import ChainDiagnostics from '../components/ChainDiagnostics.vue'
import ReliabilityOverview from '../components/ReliabilityOverview.vue'
import { workspace } from '../api/workspace'
import { externalFaultNames, statuses } from '../types/workbench'
import { interactiveReplayLocation, saveReplayDraft } from '../replayDraft'
import { attemptOnlyLabel, executionRoundLabel, faultStageLabel, observedModesLabel } from '../productCopy'
import { canOperate } from '../roles'

const route = useRoute(), router = useRouter()
const runId = ref(String(route.params.runId ?? ''))

const snapshot = ref<RunSnapshot>(), facts = ref<TraceFact[]>([]), selected = ref('')
const pairLink = computed(() => {
  const pair = snapshot.value?.manifest?.workflow?.fault_pair
  if (!snapshot.value || !pair) return
  const current = snapshot.value.run_id
  const [normal, fault] = pair.role === 'normal' ? [current, pair.peer_run_id] : [pair.peer_run_id, current]
  return { path: '/reports', query: { tab: 'compare', mode: 'fault', run: normal, peer: fault } }
})
const external = computed(() => snapshot.value?.manifest?.adapter_type?.startsWith('external_http:') ?? false)
const hosted = computed(() => snapshot.value?.manifest?.adapter_type?.startsWith('hosted_dialogue:') ?? false)
const booking = computed(() => !snapshot.value?.manifest?.adapter_type || snapshot.value.manifest.adapter_type === 'langgraph_booking')
const error = ref(''), state = ref('未连接'), filter = ref(''), after = ref(''), more = ref(false)
const busy = ref(false), live = ref(false)
const basic = computed(() => session.identity.value?.role === 'user')
const analysisAllowed = computed(() => canOperate(session.identity.value?.role))
function allowedTab(value: unknown) {
  const requested = value === 'semantic' ? 'analysis' : String(value)
  if (requested === 'analysis') return analysisAllowed.value ? 'analysis' : 'overview'
  const tabs = basic.value ? ['trace', 'diagnosis', 'assertions'] : ['trace', 'diagnosis', 'assertions', 'relations']
  return tabs.includes(requested) ? requested : 'overview'
}
const activeTab = ref(allowedTab(route.query.view))
const viewTabs = computed(() => [
  { value: 'overview', label: '结果概览', icon: ChartNoAxesCombined },
  { value: 'diagnosis', label: '链路诊断', icon: moduleIcons.diagnosis },
  { value: 'trace', label: '调用轨迹', icon: Waypoints },
  { value: 'assertions', label: '判定结果', icon: BadgeCheck },
  ...(!basic.value && snapshot.value?.manifest?.metamorphic ? [{ value: 'relations', label: '变形对照', icon: GitFork }] : []),
  ...(analysisAllowed.value ? [{ value: 'analysis', label: 'AI 运行分析', icon: moduleIcons.analysis }] : []),
])
const selectedViewTab = computed(() => viewTabs.value.find(tab => tab.value === activeTab.value))
const viewPanel = ref<HTMLElement>()
const analysisIntent = ref(''), analysisQuery = ref('')
const analysisOptions = computed(() => (snapshot.value?.executions ?? []).filter(item =>
  `${item.case_key ?? ''} ${item.execution_id} ${item.status} ${statuses[item.status] ?? ''}`.toLowerCase().includes(analysisQuery.value)))
function filterAnalysisExecutions(query: string) { analysisQuery.value = query.trim().toLowerCase() }
const focusedFact = ref<TraceFact>(), factsElement = ref<HTMLDetailsElement>()
const overviewNode = ref<string>()
const executionFilter = ref(''), pane = ref<'cases' | 'trace' | 'detail'>('trace'), unread = ref(0)
const detailElement = ref<HTMLElement>()
let authorization = '', controller: AbortController | undefined, generation = 0, readGeneration = 0
let snapshotRequest = 0, snapshotFocusRequest = 0, locateRequest = 0, viewContext = 0
const visible = computed(() => facts.value.filter(f => (!executionFilter.value || !f.event.execution_id || f.event.execution_id === executionFilter.value) && (!filter.value ||
  `${f.event.type} ${f.event.node ?? ''} ${f.event.execution_id ?? ''}`.includes(filter.value))))
const currentExecution = computed(() => snapshot.value?.executions.find(e => e.execution_id === executionFilter.value))
const replayTargetExecution = computed(() =>
  currentExecution.value
  ?? snapshot.value?.executions.find(e => e.status === 'failed' || e.status === 'error')
  ?? snapshot.value?.executions[0]
)
const replayBusy = ref(false)
const frozenReplayCase = computed(() => snapshot.value?.manifest?.cases?.find(
  item => item.case_revision_id === replayTargetExecution.value?.case_revision_id
    && item.content.dataset_split === 'dev',
)?.content)
async function openInInteractiveDebug() {
  const snap = snapshot.value, exec = replayTargetExecution.value
  const frozen = frozenReplayCase.value, identity = authorization, page = route.fullPath
  const identityEpoch = session.epoch.value
  if (!snap || !exec || !frozen || replayBusy.value) return
  const current = () => identityEpoch === session.epoch.value && page === route.fullPath
  replayBusy.value = true
  try {
    const observed: string[] = []
    let cursor = ''
    do {
      const params = new URLSearchParams({ limit: '100' })
      if (cursor) params.set('cursor', cursor)
      const result = await evidenceGet<EventPage>(`/executions/${exec.execution_id}/events?${params}`, identity)
      if (!current()) return
      for (const { event } of result.items) {
        const text = event.payload.text
        if (event.type === 'input.received' && event.execution_id === exec.execution_id
          && event.attempt === exec.attempt && typeof text === 'string' && text.trim()) observed.push(text)
      }
      if (result.has_more && (!result.next_cursor || result.next_cursor === cursor)) {
        throw new Error('执行轨迹游标不完整，请刷新后重试。')
      }
      cursor = result.has_more ? result.next_cursor : ''
    } while (cursor)
    const turns = observed.length ? observed : frozen.turns.map(t => t.user)
    if (!turns.length) throw new Error('当前执行没有可带回的用户输入。')
    const adapterType = snap.manifest?.adapter_type ?? 'langgraph_booking'
    const draft = {
      runId: snap.run_id,
      executionId: exec.execution_id,
      caseKey: exec.case_key ?? exec.execution_id.slice(0, 8),
      adapterType,
      versionId: snap.manifest?.target_version_id,
      registeredId: adapterType.startsWith('external_http:') ? adapterType.slice('external_http:'.length) : undefined,
      turns,
      source: observed.length ? 'observed' as const : 'frozen' as const,
    }
    const id = saveReplayDraft(draft)
    await router.push(interactiveReplayLocation(draft, id))
  } catch (e) {
    if (current()) error.value = (e as Error).message
  } finally {
    replayBusy.value = false
  }
}
const pendingExternalReceipt = ref<string>()
const activeRunStates = ['queued', 'running', 'cancelling']
const observedActiveRun = ref<string>()
watch(snapshot, value => { if (value && activeRunStates.includes(value.status)) observedActiveRun.value = value.run_id })
useGuideSelection(() => snapshot.value && (!route.params.runId || snapshot.value.run_id === String(route.params.runId)) ? executionFilter.value ? { kind: 'execution', id: executionFilter.value } : { kind: 'run', id: snapshot.value.run_id } : undefined,
() => {
  const run = snapshot.value, receipt = pendingExternalReceipt.value
  if (!run || (route.path !== '/runs' && !route.path.startsWith('/runs/')) || (route.params.runId && String(route.params.runId) !== run.run_id)) return
  if (external.value && receipt && activeTab.value === 'overview' && receipt === executionFilter.value) return {
    key: `external-receipt:${receipt}`, pose: 'inspect', message: '这条执行的外部回执还有待核对。',
    action: { label: '查看原请求', run: () => openDiagnosis(receipt) },
  }
  if (activeRunStates.includes(run.status)) return { key: `active:${run.run_id}`, pose: 'ready' }
  if (observedActiveRun.value === run.run_id && run.status === 'completed' && activeTab.value !== 'assertions') return {
    key: `completed:${run.run_id}`, pose: 'nod', message: '这次运行已结束，可以查看保存的判定。',
    action: { label: '查看判定', run: () => { setTab('assertions'); void focusView('assertions') } },
  }
})
const detail = computed(() => facts.value.find(f => f.event.event_id === selected.value) ?? focusedFact.value)
const references = computed(() => detail.value?.event.evidence_refs ?? [])
const profile = computed(() => snapshot.value?.manifest?.fault_profile)
const observedModes = computed(() => {
  const modes = snapshot.value?.executions.flatMap(item => item.timing?.gateway_mode ? [item.timing.gateway_mode] : [])
  return observedModesLabel([...new Set(modes)])
})
const offlineModel = computed(() => snapshot.value?.executions.some(e => e.timing?.gateway_mode === 'offline_test_double'))
const injectionSummary = computed(() => {
  const rows = snapshot.value?.executions
  if (!rows?.length) return '暂无注入记录'
  let total = 0
  let partial = false
  for (const row of rows) {
    const count = row.timing?.faults?.injected
    if (typeof count === 'number' && Number.isSafeInteger(count) && count >= 0) total += count
    else partial = true
  }
  if (partial) return total > 0 ? `已记录至少 ${total} 次注入` : '注入次数待核对'
  return `已注入 ${total} 次`
})
const executionStateNames: Record<string, string> = { ...statuses, failed: '未通过', inconclusive: '待核对' }
const executionSummary = computed(() => {
  const rows = snapshot.value?.executions ?? []
  if (!rows.length) return '暂无执行'
  const counts = new Map<string, number>()
  for (const row of rows) {
    const name = executionStateNames[row.status] ?? '状态待核对'
    counts.set(name, (counts.get(name) ?? 0) + 1)
  }
  return [...counts].map(([name, count]) => `${name} ${count}`).join(' · ')
})
const faultSummary = computed(() => {
  if (profile.value) return `${profile.value.config.fault_type} · ${injectionSummary.value}`
  const extFault = snapshot.value?.manifest?.external_fault
  const turn = snapshot.value?.manifest?.external_fault_turn
  return extFault ? `${externalFaultNames[extFault]} · ${turn == null ? '最后一轮' : `第 ${turn} 轮`}` : ''
})
const types: Record<string, string> = {
  'run.created': '运行创建', 'run.started': '运行开始', 'run.completed': '运行结束',
  'execution.started': '执行开始', 'execution.waiting_input': '等待输入',
  'execution.completed': '执行结束', 'execution.error': '执行错误', 'execution.cancelled': '执行取消',
  'node.started': '进入节点', 'node.completed': '离开节点', 'node.error': '节点错误',
  'model.started': '模型请求', 'model.completed': '模型返回', 'model.error': '模型错误',
  'tool.requested': '工具请求', 'tool.completed': '工具返回', 'tool.error': '工具错误',
  'retrieval.completed': '检索来源', 'confirmation.requested': '等待确认',
  'confirmation.resumed': '确认恢复', 'state.changed': '状态变化',
  'context.compacted': '上下文压缩', 'checkpoint.restored': '检查点恢复', 'input.received': '收到输入',
  'fault.scheduled': '故障触发已登记', 'fault.injected': '故障已注入', 'fault.not_applied': '故障条件未达成',
  'external.fault.injected': '外部故障已模拟',
  'hosted.fault.injected': '自建故障已模拟', 'hosted.fault.not_applied': '自建故障未触发',
  'assertion.completed': '断言判定', 'evaluation.completed': '评价完成',
}
function viewQuery(value: string) {
  return {
    ...route.query,
    view: value === 'overview' ? undefined : value,
    execution: executionFilter.value || undefined,
    event: undefined,
    assertion: value === 'assertions' ? route.query.assertion : undefined,
    evaluator: value === 'assertions' ? route.query.evaluator : undefined,
  }
}
function setTab(value: string) {
  if (allowedTab(value) !== value) return
  activeTab.value = value
  void router.replace({ query: viewQuery(value) })
}
function activateView(value: string) {
  if (value === 'diagnosis' && !executionFilter.value) {
    selectExecution(snapshot.value?.executions[0]?.execution_id ?? '')
  }
  if (value !== activeTab.value) setTab(value)
}
function navigateView(event: KeyboardEvent) {
  const tabs = Array.from((event.currentTarget as HTMLElement).querySelectorAll<HTMLButtonElement>('[data-view]'))
  const current = tabs.indexOf(event.target as HTMLButtonElement)
  if (current < 0) return
  const destinations: Record<string, number> = {
    ArrowLeft: (current - 1 + tabs.length) % tabs.length,
    ArrowRight: (current + 1) % tabs.length,
    Home: 0,
    End: tabs.length - 1,
  }
  const next = tabs[destinations[event.key] ?? -1]
  if (!next?.dataset.view) return
  event.preventDefault()
  activateView(next.dataset.view)
  next.focus()
}
async function focusView(value: string) {
  await nextTick()
  if (activeTab.value === value) viewPanel.value?.focus()
}
function openDiagnosis(id: string) {
  selectExecution(id)
  setTab('diagnosis')
  void focusView('diagnosis')
}
function openAnalysis(id: string, request = false) {
  if (!analysisAllowed.value || !id) return
  selectExecution(id)
  analysisIntent.value = request ? id : ''
  setTab('analysis')
  void focusView('analysis')
}
function analysisAssertions(id?: number, version?: string) {
  if (id !== undefined && version) showAssertion(executionFilter.value, id, version)
  else { setTab('assertions'); void focusView('assertions') }
}
function showAssertion(execution: string, id: number, version: string) {
  selectExecution(execution); activeTab.value = 'assertions'
  void router.replace({ query: { ...viewQuery('assertions'), assertion: String(id), evaluator: version } })
  void focusView('assertions')
}
async function showExecutionSnapshot(id: string) {
  selectExecution(id)
  const context = viewContext, request = ++snapshotFocusRequest
  await refreshSnapshot()
  await nextTick()
  if (context === viewContext && request === snapshotFocusRequest) showSnapshot()
}
async function readCurrentSnapshot(acceptSnapshot = () => true) {
  const run = snapshot.value?.run_id, ticket = readGeneration; if (!run) return
  const request = ++snapshotRequest
  const isCurrent = () => ticket === readGeneration && request === snapshotRequest && snapshot.value?.run_id === run && acceptSnapshot()
  try {
    const value = await evidenceGet<RunSnapshot>(`/runs/${run}/snapshot`, authorization)
    if (isCurrent()) snapshot.value = value
  } catch (e) { if (isCurrent()) throw e }
}
async function refreshSnapshot() {
  try { await readCurrentSnapshot() }
  catch (e) { error.value = (e as Error).message }
}
function selectExecution(id: string) { executionFilter.value = id; pane.value = 'trace'; filter.value = ''; focusedFact.value = undefined; selected.value = (id ? facts.value.find(f => f.event.execution_id === id) : facts.value[0])?.event.event_id ?? '' }
function selectOverviewExecution(id: string) {
  selectExecution(id)
  if (route.query.execution !== id) void router.replace({ query: { ...route.query, execution: id } })
}
async function selectEvent(id: string) { selected.value = id; pane.value = 'detail'; await nextTick(); detailElement.value?.focus({ preventScroll: true }) }
async function newEvents() { const last = visible.value.at(-1); if (last) { await selectEvent(last.event.event_id); document.getElementById(`trace-${last.event.event_id}`)?.scrollIntoView({ block: 'nearest' }) } unread.value = 0 }
async function locate(id: string, fault?: TraceFact, stillSelected?: () => boolean) {
  if (!/^[a-f0-9]{8}(-[a-f0-9]{4}){3}-[a-f0-9]{12}$/.test(id)) { error.value = '证据事件标识不合法。'; return }
  if (!fault && activeTab.value !== 'trace') setTab('trace')
  error.value = ''
  const ticket = readGeneration, run = snapshot.value?.run_id, context = viewContext, request = ++locateRequest
  if (!run) return
  const isCurrent = () => ticket === readGeneration && context === viewContext && request === locateRequest && (!stillSelected || stillSelected())
  try {
    const found = facts.value.find(f => f.event.event_id === id) ?? checkedFact(await evidenceGet<TraceFact>(`/runs/${run}/events/${id}`, authorization), run)
    if (!isCurrent()) return
    if (found.event.event_id !== id) throw new Error('证据事件与定位目标不匹配。')
    if (fault && !matchesFaultRequest(found, fault)) throw new Error('上游事件与该故障的工具请求不匹配。')
    if (activeTab.value !== 'trace') activeTab.value = 'trace'
    filter.value = ''
    focusedFact.value = found; selected.value = id
    executionFilter.value = focusedFact.value.event.execution_id ?? ''; pane.value = 'detail'
    void router.replace({ query: { ...viewQuery('trace'), event: id } })
    await nextTick()
    if (activeTab.value === 'trace' && selected.value === id) detailElement.value?.focus({ preventScroll: true })
  } catch (e) { if (isCurrent()) error.value = (e as Error).message }
}
function showSnapshot() {
  const details = factsElement.value
  if (!details) return
  details.open = true
  details.querySelector<HTMLElement>('summary')?.focus({ preventScroll: true })
  details.scrollIntoView({ behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth', block: 'nearest' })
}
function stop() { live.value = false; generation++; controller?.abort(); state.value = '已暂停' }
function accept(value: unknown) {
  const fact = checkedFact(value, snapshot.value!.run_id)
  const duplicate = facts.value.find(f => f.event.event_id === fact.event.event_id)
  if (duplicate) {
    if (duplicate.cursor !== fact.cursor) throw new Error('重复事件身份冲突。')
    return
  }
  const seq = Number(after.value.split(':')[2] ?? 0)
  if (fact.event.run_seq !== seq + 1) throw new Error('发现事件缺口，已停止推进游标，可从已读位置重连。')
  if (facts.value.length >= 500) {
    stop(); error.value = '本页已保留500条事件。请载入最近100条，或重新从头分段阅读。'
    throw new Error(error.value)
  }
  facts.value.push(fact); after.value = fact.cursor
  if (live.value) unread.value++
  if (live.value && ['execution.waiting_input','execution.completed','execution.error','execution.cancelled','evaluation.completed'].includes(fact.event.type)) void refreshSnapshot()
  if (!selected.value && (!executionFilter.value || !fact.event.execution_id || fact.event.execution_id === executionFilter.value)) selected.value = fact.event.event_id
}
async function page(replaceWindow = false) {
  const ticket = readGeneration, run = snapshot.value!.run_id
  const result = await evidenceGet<EventPage>(`/runs/${snapshot.value!.run_id}/events?cursor=${encodeURIComponent(after.value)}&limit=100`, authorization)
  if (ticket !== readGeneration || snapshot.value?.run_id !== run) return
  if (replaceWindow) { facts.value = []; selected.value = ''; focusedFact.value = undefined }
  result.items.forEach(accept); more.value = result.has_more
}
async function load(fromHead = false) {
  stop(); const ticket = ++readGeneration
  busy.value = true; error.value = ''; state.value = '读取快照'
  snapshot.value = undefined; facts.value = []; selected.value = ''; focusedFact.value = undefined
  try {
    if (!/^[a-f0-9]{8}(-[a-f0-9]{4}){3}-[a-f0-9]{12}$/.test(runId.value.trim()))
      throw new Error('请输入有效的运行 UUID。')
    authorization = workspace.authorization.value
    const next = await evidenceGet<RunSnapshot>(`/runs/${runId.value.trim()}/snapshot`, authorization)
    if (ticket !== readGeneration) return
    snapshot.value = next; facts.value = []; selected.value = ''; filter.value = ''; focusedFact.value = undefined
    const sameRun = route.params.runId === next.run_id
    const linkedExecution = sameRun ? String(route.query.execution ?? '') : ''
    executionFilter.value = next.executions.find(item => item.execution_id === linkedExecution)?.execution_id ?? next.executions[0]?.execution_id ?? ''; unread.value = 0
    after.value = fromHead ? `v1:${next.run_id}:0:0` : next.tail_cursor
    const path = `/runs/${next.run_id}`
    if (route.path !== path) {
      await router.replace({ path })
    }
    if (ticket !== readGeneration) return
    await page(); if (ticket !== readGeneration) return; state.value = fromHead ? '历史阅读' : '快照已载入'
    if (route.query.event && (!route.query.view || activeTab.value === 'trace') && !fromHead) await locate(String(route.query.event))
    if (!fromHead && !more.value) void connect()
  } catch (e) { if (ticket === readGeneration) { error.value = (e as Error).message; state.value = '读取失败' } }
  finally { if (ticket === readGeneration) busy.value = false }
}
async function nextPage(replaceWindow = false) {
  const ticket = readGeneration
  busy.value = true; error.value = ''
  try { await page(replaceWindow) } catch (e) { if (ticket === readGeneration) error.value = (e as Error).message }
  finally { if (ticket === readGeneration) busy.value = false }
}
async function connect() {
  if (!snapshot.value || more.value) return
  stop(); live.value = true
  const current = generation
  const targetRun = snapshot.value.run_id
  let retries = 0
  while (live.value && current === generation) {
    if (!navigator.onLine) {
      state.value = '网络离线'
      await new Promise(resolve => setTimeout(resolve, 1000)); continue
    }
    controller = new AbortController(); state.value = retries ? '断线重连中' : '连接中'
    let ended = false, reset = false
    try {
      await streamEvidence(snapshot.value.run_id, after.value, authorization, controller, frame => {
        if (current !== generation) return
        if (frame.event === 'trace') {
          const body = JSON.parse(frame.data)
          if (frame.id !== body.cursor) throw new Error('SSE标识与事件游标不一致。')
          accept(body); retries = 0
        }
        if (frame.event === 'stream.ready') state.value = '实时连接'
        if (frame.event === 'stream.error') throw new Error('服务端事件暂不可读，正在保留游标重连。')
        if (frame.event === 'stream.end') ended = true
        if (frame.event === 'stream.reset') { reset = true; throw new Error('游标已不可续传，请重新载入快照。') }
      })
      if (ended) {
        await readCurrentSnapshot(() => current === generation && live.value)
        if (current !== generation || !live.value || snapshot.value?.run_id !== targetRun) return
        live.value = false; state.value = '事件已同步'; break
      }
    } catch (e) {
      if (current !== generation || !live.value) break
      error.value = (e as Error).message
      if (reset || (navigator.onLine && ++retries >= 5)) { live.value = false; state.value = '连接中断'; break }
    }
    if (live.value && current === generation) {
      state.value = navigator.onLine ? '等待重连' : '网络离线'
      await new Promise(resolve => setTimeout(resolve, 1000))
    }
  }
}
async function download(reference: string) {
  const ticket = readGeneration
  try {
    const [, id] = reference.split(':')
    const response = await sessionFetch(`/api/v1/runs/${snapshot.value!.run_id}/artifacts/${id}`, {
      headers: { Authorization: authorization }, cache: 'no-store', signal: AbortSignal.timeout(15000),
    })
    if (!response.ok) throw new Error(`证据下载失败（HTTP ${response.status}）。`)
    const blob = await response.blob()
    if (ticket !== readGeneration) return
    const url = URL.createObjectURL(blob), anchor = document.createElement('a')
    anchor.href = url; anchor.download = `evidence-${id}.json`; anchor.click(); URL.revokeObjectURL(url)
  } catch (e) { if (ticket === readGeneration) error.value = (e as Error).message }
}
function offline() { if (live.value) { state.value = '网络离线'; controller?.abort('offline') } }
function online() { if (live.value) { state.value = '等待重连'; error.value = '' } }
onMounted(() => { window.addEventListener('offline', offline); window.addEventListener('online', online); if (workspace.authorization.value && runId.value) void load() })
watch(() => route.params.runId, value => {
  runId.value = String(value ?? '')
  if (runId.value === snapshot.value?.run_id) return
  if (runId.value && workspace.authorization.value) { void load(); return }
  stop(); readGeneration++; snapshot.value = undefined; facts.value = []; busy.value = false; error.value = ''; state.value = '未连接'
})
watch(workspace.authorization, (value, old) => { if (value !== old) { stop(); readGeneration++; authorization = ''; snapshot.value = undefined; facts.value = []; focusedFact.value = undefined; selected.value = ''; error.value = ''; busy.value = false } })
watch([() => route.query.view, analysisAllowed, basic], ([value]) => { activeTab.value = allowedTab(value) })
watch([() => snapshot.value?.run_id, executionFilter, () => currentExecution.value?.attempt], () => {
  overviewNode.value = undefined
}, { flush: 'sync' })
watch([activeTab, executionFilter], () => {
  if (activeTab.value !== 'analysis' || analysisIntent.value !== executionFilter.value) analysisIntent.value = ''
}, { flush: 'sync' })
watch(() => route.query.execution, value => {
  if (typeof value === 'string' && value !== executionFilter.value && snapshot.value?.run_id === runId.value &&
    snapshot.value?.executions.some(e => e.execution_id === value)) selectExecution(value)
})
watch(() => route.query.event, value => {
  if (typeof value === 'string' && route.query.view === 'trace' && snapshot.value?.run_id === String(route.params.runId) &&
    (selected.value !== value || pane.value !== 'detail')) void locate(value)
})
watch([() => snapshot.value?.run_id, executionFilter, activeTab], () => { viewContext++ }, { flush: 'sync' })
onBeforeUnmount(() => {
  stop(); readGeneration++; authorization = ''
  window.removeEventListener('offline', offline); window.removeEventListener('online', online)
})
</script>

<template>
  <section class="evidence-page">
    <div class="evidence-hub" :class="{ 'ac-material-card': snapshot }">
    <header class="evidence-heading">
      <div class="evidence-title">
        <span class="evidence-heading-icon"><component :is="moduleIcons.evidence" aria-hidden="true" /></span>
        <h1>运行证据</h1>
        <ElTag :type="state === '实时连接' ? 'success' : state === '连接中断' || state === '读取失败' ? 'danger' : 'info'" role="status">{{ state }}</ElTag>
      </div>
      <nav class="evidence-actions" aria-label="运行复现">
        <RouterLink class="ac-action" to="/workbench"><ArrowLeft aria-hidden="true" />返回运行列表</RouterLink>
        <template v-if="snapshot">
          <RouterLink class="ac-action" :to="`/workbench?source=${snapshot.run_id}&action=copy`">复制并修改</RouterLink>
          <RouterLink class="ac-action" :to="`/workbench?source=${snapshot.run_id}&action=rerun`">按原配置再次运行</RouterLink>
          <RouterLink v-if="!pairLink" class="ac-action" :to="{ path: '/workbench', query: { source: snapshot.run_id, action: 'copy', pair: '1' } }">复用条件做故障对照</RouterLink>
          <template v-if="snapshot.manifest?.workflow?.fault_pair && pairLink">
            <RouterLink class="ac-action" :to="`/runs/${snapshot.manifest.workflow.fault_pair.peer_run_id}`">
              {{ snapshot.manifest.workflow.fault_pair.role === 'fault' ? '查看配对正常组' : '查看配对故障组' }}
            </RouterLink>
            <RouterLink class="ac-action" :to="pairLink">进入故障对照</RouterLink>
          </template>
          <button v-if="frozenReplayCase" type="button" class="ac-action" :disabled="replayBusy" @click="openInInteractiveDebug">在交互测试中复现调试 →</button>
        </template>
      </nav>
    </header>
    <div :class="{ 'loaded-run-tools': snapshot }">
      <details class="connection-panel" :open="!snapshot">
        <summary>{{ snapshot ? '切换运行' : '选择运行' }}<span>{{ snapshot?.run_id.slice(0, 8) ?? '载入一个已有运行' }}</span></summary>
        <form class="evidence-access evidence-run-picker" @submit.prevent="load()">
          <div class="evidence-run-search"><span>已有运行</span><RunSearchSelect v-model="runId" label="搜索已有运行" :disabled="busy" /></div>
          <label class="run-field">运行 UUID<ElInput v-model="runId" placeholder="粘贴运行标识" aria-label="运行 UUID" /></label>
          <ElButton type="primary" native-type="submit" :loading="busy">载入最近事件</ElButton>
          <small v-if="snapshot">实际来源 {{ observedModes }}</small>
        </form>
      </details>
      <template v-if="snapshot">
        <dl class="run-context-bar" aria-label="运行快照">
          <div><dt>版本 ID</dt><dd>{{ snapshot.manifest?.target_version_id ?? '未记录' }}</dd></div>
          <div><dt>运行状态</dt><dd>{{ statuses[snapshot.status] ?? snapshot.status }}</dd></div>
          <div><dt>保存的执行状态</dt><dd>{{ executionSummary }}</dd></div>
          <div v-if="faultSummary"><dt>故障配置</dt><dd>{{ faultSummary }}</dd></div>
          <div><dt>轨迹事件</dt><dd>{{ snapshot.event_count }}</dd></div>
          <div><dt>执行数量</dt><dd>{{ snapshot.executions.length }}</dd></div>
          <div v-if="snapshot.pending_model_observations"><dt>待返回模型观察</dt><dd>{{ snapshot.pending_model_observations }}</dd></div>
        </dl>
        <RouterLink v-if="!basic || ['completed','cancelled','failed'].includes(snapshot.status)" class="ac-action" :to="`/reports?run=${snapshot.run_id}`">{{ basic ? '查看报告' : '缺陷与报告' }}<Right aria-hidden="true" /></RouterLink>
        <small v-else>运行结束后可导出报告</small>
        <ExecutionControls :snapshot="snapshot" :authorization="authorization" :execution="executionFilter" :facts="facts" @refresh="refreshSnapshot" />
      </template>
    </div>
    </div>
    <p v-if="error" class="evidence-error" role="alert">{{ error }}</p>
    <template v-if="snapshot">
      <p v-if="offlineModel" class="offline-notice" role="note">离线模型复验：真实数据库、Redis和领域工具；本次不调用DeepSeek，不代表真实模型验收。</p>
      <div class="evidence-tabs run-view-tabs" role="tablist" aria-label="运行视图" @keydown="navigateView">
        <button v-for="tab in viewTabs" :id="'run-view-' + tab.value" :key="tab.value" type="button"
          role="tab" :data-view="tab.value" :aria-selected="activeTab === tab.value" aria-controls="run-evidence-panel"
          :tabindex="(selectedViewTab?.value ?? 'overview') === tab.value ? 0 : -1" @click="activateView(tab.value)">
          <span class="run-tab-icon"><component :is="tab.icon" aria-hidden="true" /></span>{{ tab.label }}
        </button>
      </div>
      <div id="run-evidence-panel" ref="viewPanel" class="run-view-panel" role="tabpanel" tabindex="-1"
        :aria-labelledby="selectedViewTab ? 'run-view-' + selectedViewTab.value : undefined"
        :aria-label="selectedViewTab ? undefined : '运行证据'">
      <aside v-if="profile && !['diagnosis','overview'].includes(activeTab)" class="evidence-fault-strip" aria-label="冻结故障配置">
        <Lightning aria-hidden="true" />
        <details>
          <summary>故障 {{ profile.config.fault_type }} · {{ faultStageLabel(profile.config.trigger_stage) }} <span>{{ injectionSummary }}</span></summary>
          <p>{{ profile.config.profile_key }} / 修订 {{ profile.config.revision }} · 阶段 {{ profile.config.trigger_stage }}</p>
          <p>目标 {{ profile.config.target_tool }} · 种子 {{ profile.config.seed }} · 每执行最多 {{ profile.config.max_triggers }} 次</p>
          <small>结合断言和实际副作用核对故障是否生效。</small>
        </details>
        <ElButton class="ac-action" @click="setTab('trace'); filter = 'fault.'">只看故障</ElButton>
      </aside>
      <ExternalRunOverview :facts="facts" @locate="locate" v-if="external && ['overview','diagnosis'].includes(activeTab)" :snapshot="snapshot" :execution-id="executionFilter" :diagnosis="activeTab === 'diagnosis'" :refresh="refreshSnapshot" :show-analysis="analysisAllowed" @execution="selectOverviewExecution" @assertions="setTab('assertions'); focusView('assertions')" @trace="setTab('trace'); focusView('trace')" @diagnose="openDiagnosis" @analysis="id => openAnalysis(id, true)" @receipt-pending="pendingExternalReceipt = $event" />
      <HostedRunOverview :facts="facts" @locate="locate" v-else-if="hosted && ['overview','diagnosis'].includes(activeTab)" :snapshot="snapshot" :execution-id="executionFilter" :diagnosis="activeTab === 'diagnosis'" @execution="selectOverviewExecution" @assertions="setTab('assertions'); focusView('assertions')" @trace="setTab('trace'); focusView('trace')" @diagnose="openDiagnosis" />
      <RefundRunOverview :initial-node="overviewNode" @node="overviewNode = $event" :facts="facts" @locate="locate" v-else-if="activeTab === 'overview' && snapshot.manifest?.adapter_type === 'reference_refund'" :snapshot="snapshot" :execution-id="executionFilter" :show-analysis="analysisAllowed" @execution="selectOverviewExecution" @assertions="setTab('assertions'); focusView('assertions')" @diagnosis="openDiagnosis" @analysis="id => openAnalysis(id, true)" />
      <ReliabilityOverview :initial-node="overviewNode" @node="overviewNode = $event" :facts="facts" v-else-if="activeTab === 'overview'" :show-analysis="analysisAllowed" :run-id="snapshot.run_id" :authorization="authorization" :execution-id="executionFilter" :revision="`${snapshot.cursor}:${snapshot.status}:${snapshot.executions.map(e=>`${e.status}:${e.timing?.evaluation?.verdict ?? ''}`).join(',')}`" @execution="selectOverviewExecution" @locate="locate" @snapshot="showExecutionSnapshot" @assertion="showAssertion" @diagnosis="openDiagnosis" @analysis="id => openAnalysis(id, true)" />
      <ChainDiagnostics :initial-node="overviewNode" @node="overviewNode = $event" v-if="activeTab === 'diagnosis' && !external && !hosted" :show-analysis="analysisAllowed" :snapshot="snapshot" :facts="facts" :execution-id="executionFilter" :authorization="authorization" :more="more" :busy="busy" @execution="selectExecution" @locate="locate" @head="load(true)" @next="nextPage(facts.length >= 500)" @assertions="analysisAssertions" @analysis="openAnalysis(executionFilter)" @download="download" />
      <AssertionsPanel v-if="activeTab === 'assertions'" :run-id="snapshot.run_id" :authorization="authorization" :execution-id="executionFilter" :executions="snapshot.executions" :assertion-id="Number(route.query.assertion) || undefined" :evaluator-version="String(route.query.evaluator ?? '')" @locate="locate" @snapshot="showSnapshot" />
      <RelationsPanel v-if="activeTab === 'relations'" :run-id="snapshot.run_id" :authorization="authorization" @locate="locate" @snapshot="showSnapshot" />
      <div v-if="activeTab === 'analysis' && analysisAllowed">
        <RunBatchJudgeCard
          v-if="['completed', 'failed', 'cancelled'].includes(snapshot.status)"
          :run-id="snapshot.run_id"
        />
        <RunRetrospectiveCard
          v-if="['completed', 'failed', 'cancelled'].includes(snapshot.status)"
          scope="run"
          :run-id="snapshot.run_id"
        />
        <div v-if="snapshot.executions.length > 1" class="semantic-execution-picker ac-material-card">
          <div class="semantic-picker-heading"><span class="run-tab-icon"><component :is="moduleIcons.analysis" aria-hidden="true" /></span><div><label for="analysis-execution-select">选择要解读的执行</label><p>按用例、执行标识或状态查找</p></div></div>
          <ElSelect id="analysis-execution-select" :model-value="executionFilter" class="semantic-execution-select" aria-label="选择要解读的执行" placeholder="请选择执行" filterable :filter-method="filterAnalysisExecutions" :fit-input-width="true" popper-class="semantic-execution-dropdown" :no-data-text="analysisQuery ? '未找到匹配的执行' : '暂无可选执行'" no-match-text="未找到匹配的执行" @change="selectOverviewExecution" @visible-change="open => { if (!open) analysisQuery = '' }">
            <ElOption v-for="item in analysisOptions" :key="item.execution_id" :value="item.execution_id" :label="`${item.case_key ?? '执行'} · ${item.execution_id.slice(0,8)} · ${statuses[item.status] ?? item.status}`">
              <div class="semantic-option-heading"><strong :title="item.case_key">{{ item.case_key ?? '执行记录' }}</strong><ElTag size="small" :type="item.status === 'passed' ? 'success' : ['failed','error'].includes(item.status) ? 'danger' : 'info'">{{ statuses[item.status] ?? item.status }}</ElTag></div>
              <span class="semantic-option-id">{{ item.execution_id }}</span>
            </ElOption>
          </ElSelect>
        </div>
        <ExecutionAnalysis v-if="currentExecution" :key="snapshot.run_id" :run-id="snapshot.run_id"
          :execution-id="currentExecution.execution_id" :requested="analysisIntent === currentExecution.execution_id" :formal-evaluation="booking"
          @consume="analysisIntent = ''" @assertions="analysisAssertions" @locate="locate"
          @snapshot="showExecutionSnapshot(executionFilter)" @diagnosis="openDiagnosis(executionFilter)" />
        <p v-else class="quality-empty" role="status">{{ snapshot.executions.length ? '选择一条执行以查看分析。' : '尚无可分析的执行。' }}</p>
      </div>
      <div v-show="activeTab === 'trace'">
      <div class="evidence-controls">
        <ElInput v-model="filter" placeholder="筛选事件、节点或执行标识" aria-label="筛选事件" clearable><template #prefix><Search aria-hidden="true" /></template></ElInput>
        <ElButton :disabled="busy" @click="load(true)">从头阅读</ElButton>
        <ElButton v-if="more && facts.length < 500" :disabled="busy" @click="nextPage()">下一段</ElButton>
        <ElButton v-else-if="more" :disabled="busy" @click="nextPage(true)">下一窗口</ElButton>
        <ElButton v-else :disabled="busy || facts.length >= 500" @click="live ? stop() : connect()">{{ live ? '暂停实时' : '继续同步' }}</ElButton>
        <ElButton v-if="unread" class="new-events" @click="newEvents">查看 {{ unread }} 条新事件</ElButton>
      </div>
      <div class="mobile-panes" role="group" aria-label="工作台分栏"><button :aria-pressed="pane === 'cases'" @click="pane = 'cases'">用例</button><button :aria-pressed="pane === 'trace'" @click="pane = 'trace'">轨迹</button><button :aria-pressed="pane === 'detail'" @click="pane = 'detail'">证据</button></div>
      <div class="evidence-workspace execution-workspace" :data-pane="pane">
        <aside class="execution-rail" aria-label="运行用例"><div class="evidence-pane-title"><h2>运行用例</h2><span>{{ snapshot.executions.length }}</span></div><button :class="{active: !executionFilter}" :aria-pressed="!executionFilter" @click="selectExecution('')">全部执行</button><button v-for="(item,index) in snapshot.executions" :key="item.execution_id" :class="{active: executionFilter === item.execution_id}" :aria-pressed="executionFilter === item.execution_id" @click="selectExecution(item.execution_id)"><strong>{{ item.case_key ?? `执行 ${index + 1}` }}</strong><span>{{ statuses[item.status] ?? item.status }}</span><small>{{ executionRoundLabel(item.repeat_no, item.attempt) }}</small></button></aside>
        <section class="event-list" aria-label="持久事件列表">
          <div class="evidence-pane-title"><h2>事件时间线</h2><span>{{ visible.length }} / {{ facts.length }} 条已载入</span></div>
          <p v-if="!visible.length" class="evidence-empty">{{ facts.length ? '没有匹配的事件。' : '尚无已记录事件。' }}</p>
          <ol>
            <li v-for="fact in visible" :key="fact.event.event_id">
              <button :id="`trace-${fact.event.event_id}`" :class="{ selected: selected === fact.event.event_id }" :aria-pressed="selected === fact.event.event_id"
                :data-family="fact.event.type.split('.')[0]" :data-error="fact.event.type.endsWith('.error')" @click="selectEvent(fact.event.event_id)">
                <span class="event-order">{{ String(fact.event.run_seq).padStart(3, '0') }}</span>
                <span class="event-copy"><strong>{{ types[fact.event.type] ?? fact.event.type }}</strong>
                  <small>{{ fact.event.node ?? (fact.event.scope === 'run' ? '运行' : '执行') }}<template v-if="fact.event.node_visit"> · 第{{ fact.event.node_visit }}次访问</template></small>
                </span><span class="event-time">{{ new Date(fact.event.timestamp).toLocaleTimeString('zh-CN', { hour12: false }) }}<small v-if="fact.event.scope === 'execution'">{{ attemptOnlyLabel(fact.event.attempt) }}</small></span>
              </button>
            </li>
          </ol>
        </section>
        <section ref="detailElement" class="event-detail" tabindex="-1" aria-label="事件详情">
          <div class="evidence-pane-title"><h2>证据详情</h2><span>只读 · 原始记录</span></div>
          <template v-if="detail">
            <h3>{{ detail.event.type }}</h3>
            <p v-if="types[detail.event.type]" class="evidence-hint">{{ types[detail.event.type] }}</p>
            <p v-if="focusedFact && !facts.some(f => f.event.event_id === focusedFact!.event.event_id)" class="focused-event-note">已按断言引用定位到对应轨迹事件；当前列表分页和同步游标保持不变。</p>
            <details class="event-identity"><summary>技术与审计详情（事件身份与序号）</summary>
            <dl><dt>事件标识</dt><dd>{{ detail.event.event_id }}</dd>
              <dt>归属执行</dt><dd>{{ detail.event.execution_id ?? '运行级事件' }}</dd>
              <dt>工具调用</dt><dd>{{ detail.event.tool_call_id ?? '—' }}</dd>
              <dt>父事件</dt><dd><button v-if="detail.event.parent_event_id" class="event-parent ac-action" @click="locate(detail!.event.parent_event_id!)">{{ detail.event.parent_event_id }}</button><template v-else>—</template></dd>
              <dt>协议版本 (schema)</dt><dd>{{ detail.event.schema_version }}</dd>
              <dt>运行 / 执行序号</dt><dd>run_seq {{ detail.event.run_seq }} · seq {{ detail.event.seq }}</dd>
            </dl>
            </details>
            <ElButton v-for="reference in references" :key="reference" size="small" @click="download(reference)">下载完整证据与哈希</ElButton>
            <div v-if="detail.event.type === 'fault.injected'" class="fault-comparison">
              <div><h4>工具实际观察</h4><pre aria-label="工具实际观察">{{ JSON.stringify(detail.event.payload.raw_result, null, 2) }}</pre></div>
              <div><h4>模型可见结果</h4><pre aria-label="模型可见结果">{{ typeof detail.event.payload.visible_result === 'string' ? detail.event.payload.visible_result : JSON.stringify(detail.event.payload.visible_result, null, 2) }}</pre></div>
            </div>
            <div v-if="detail.event.type === 'state.changed'" class="fault-comparison"><div><h4>变更前</h4><pre>{{ JSON.stringify(detail.event.payload.before ?? detail.event.payload.previous ?? '请展开完整事件查看字段来源', null, 2) }}</pre></div><div><h4>变更后</h4><pre>{{ JSON.stringify(detail.event.payload.after ?? detail.event.payload.changes ?? detail.event.payload, null, 2) }}</pre></div></div>
            <details class="event-raw"><summary>原始事件 JSON</summary><pre tabindex="0" aria-label="事件原始数据">{{ JSON.stringify(detail.event.payload, null, 2) }}</pre></details>
          </template><p v-else class="evidence-empty">选择一条事件，查看调用参数、返回结果和状态差异。</p>
        </section>
      </div>
      </div>
      <details ref="factsElement" class="evidence-facts"><summary>执行快照与预算</summary><div class="heading-with-info"><h3>{{ external ? '外部执行记录' : '业务查证' }}</h3><InfoHint v-if="!external" label="SQL快照" text="执行时记录的SQL快照；证据不足不能作为确定结论。任务达成与可靠性判定分别核对。" /></div><template v-if="currentExecution && !external"><div class="business-comparison"><section><h4>执行前</h4><pre aria-label="业务执行前快照">{{ JSON.stringify(currentExecution.before, null, 2) }}</pre></section><section><h4>执行后</h4><pre aria-label="业务执行后快照">{{ JSON.stringify(currentExecution.after, null, 2) }}</pre></section></div><ElButton v-for="fact in facts.filter(f => f.event.execution_id === executionFilter && ['execution.completed','execution.error','execution.cancelled'].includes(f.event.type))" :key="fact.event.event_id" size="small" @click="locate(fact.event.event_id)">定位执行结束事件</ElButton></template><details><summary>技术与审计详情（全部执行、预算与版本指纹）</summary><pre>{{ JSON.stringify({ executions: snapshot.executions, budget: snapshot.budget, manifest_hash: snapshot.manifest_hash }, null, 2) }}</pre></details></details>
      <p v-if="activeTab === 'trace'" class="evidence-hint">每个阅读窗口最多 500 条事件，可继续向后读取其余轨迹。</p>
      </div>
    </template>
    <div v-else class="empty-state"><h3>从一个真实运行开始</h3><p>输入运行标识，使用当前平台身份读取快照和持久事件流。</p></div>
  </section>
</template>

<style scoped>
.evidence-hub { margin-bottom: 12px; }
.evidence-hub.ac-material-card { padding: 16px; border: 1px solid var(--ac-glass-line); border-radius: 17px; }
.evidence-heading { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 10px 18px; margin-bottom: 12px; }
.evidence-title, .evidence-actions { display: flex; align-items: center; gap: 7px; flex-wrap: wrap; }
.evidence-title h1 { margin: 0 4px 0 1px; }
.evidence-heading-icon, .run-tab-icon {
  display: grid;
  place-items: center;
  flex: none;
  border: 1px solid var(--ac-glass-line);
  border-radius: 11px;
  background: var(--ac-glass-control);
  color: var(--ac-ink);
}
.evidence-heading-icon { width: 42px; height: 42px; box-shadow: inset 0 1px var(--ac-glass-edge), var(--ac-glass-depth); }
.evidence-heading-icon svg { width: 22px; height: 22px; }
.connection-panel > summary:focus-visible { outline: 2px solid var(--ac-link); outline-offset: 2px; }
.loaded-run-tools {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  padding-top: 10px;
  border-top: 1px solid var(--ac-glass-line);
}
.loaded-run-tools .connection-panel { border: 0; margin: 0; background: transparent; min-width: 0; }
.loaded-run-tools .connection-panel[open] { flex-basis: 100%; }
.loaded-run-tools .connection-panel > summary {
  gap: 6px;
  padding: 6px 9px;
  min-height: 34px;
  border: 1px solid var(--ac-glass-line);
  border-radius: 9px;
  background: var(--ac-glass-control);
  font-size: 12px;
}
.loaded-run-tools .connection-panel > summary:hover { background: var(--ac-glass-hover); }
.loaded-run-tools .connection-panel > summary > span { margin-inline-start: 4px; font: 12px var(--ac-mono); }
.loaded-run-tools .connection-panel .evidence-access { margin-top: 6px; background: var(--ac-surface); }
.connection-panel .evidence-run-picker { grid-template-columns: minmax(0, 1fr) auto; }
.evidence-run-search { display: grid; gap: 7px; grid-column: 1 / -1; color: var(--ac-text); font-size: 13px; }
.evidence-run-picker .run-field, .evidence-run-picker > .el-button { grid-column: auto; align-self: end; }
@media (max-width: 540px) {
  .connection-panel .evidence-run-picker { grid-template-columns: minmax(0, 1fr); }
}
.loaded-run-tools .run-context-bar {
  flex: 1;
  gap: 6px clamp(10px, 1.55vw, 23px);
  margin: 0;
  padding-inline: 8px;
  padding-block: 0;
  border: 0;
  font-variant-numeric: tabular-nums;
}
.run-context-bar > div { display: grid; gap: 2px; }
.run-context-bar dt { font-size: 11px; color: var(--ac-muted); }
.run-context-bar dd { margin: 0; font-size: 14px; font-weight: 630; color: var(--ac-ink); }
.loaded-run-tools :deep(.execution-controls) { margin: 0; justify-content: flex-end; scroll-margin-block-start: 76px; }
.run-view-tabs {
  display: grid;
  grid-auto-flow: column;
  grid-auto-columns: minmax(0, 1fr);
  gap: 5px;
  padding: 5px;
  background: var(--ac-glass-face);
  border: 1px solid var(--ac-glass-line);
  border-radius: 13px;
  box-shadow: inset 0 1px var(--ac-glass-edge), var(--ac-glass-depth);
}
.run-view-tabs button {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-height: 44px;
  gap: 7px;
  padding: 6px 5px;
  border: 1px solid transparent;
  border-radius: 9px;
  color: var(--ac-text);
  white-space: nowrap;
  transition: transform 150ms var(--ac-ease);
}
.run-tab-icon { width: 26px; height: 26px; border-radius: 7px; }
.run-tab-icon svg { width: 16px; height: 16px; }
.run-view-tabs button:hover { background: var(--ac-glass-hover); }
.run-view-tabs button[aria-selected=true] {
  background: var(--ac-glass-control);
  border: 1px solid var(--ac-glass-line);
  color: var(--ac-ink);
  box-shadow: inset 0 -2px var(--ac-link), 0 2px 6px #16335f12;
  font-weight: 650;
}
.run-view-tabs [aria-selected=true] .run-tab-icon { background: var(--ac-glass-hover); color: var(--ac-link); }
.run-view-tabs button:focus-visible, .run-view-panel:focus-visible { outline: 2px solid var(--ac-link); outline-offset: -2px; }
.run-view-tabs button:active { transform: scale(.98); }
.run-view-panel { min-width: 0; scroll-margin-top: 132px; }
.evidence-fault-strip {
  display: flex;
  gap: 8px;
  align-items: start;
  padding: 8px 11px;
  margin-bottom: 12px;
  border: 1px solid color-mix(in srgb, var(--ac-warning) 28%, var(--ac-border));
  border-radius: 11px;
  background: color-mix(in srgb, var(--ac-warning) 7%, var(--ac-surface));
  color: var(--ac-text);
  font-size: 12px;
  overflow-wrap: anywhere;
}
.evidence-fault-strip > svg { flex: none; width: 16px; height: 16px; margin-top: 10px; color: var(--ac-warning); }
.evidence-fault-strip > details { flex: 1; min-width: 0; }
.evidence-fault-strip summary { cursor: pointer; min-height: 36px; padding-block: 9px; color: var(--ac-ink); font-weight: 620; }
.evidence-fault-strip summary span, .evidence-fault-strip small { margin-inline-start: 5px; color: var(--ac-muted); font-weight: 400; }
.evidence-fault-strip p, .evidence-fault-strip small { margin: 0 0 6px; }
.evidence-controls {
  padding: 9px;
  border: 1px solid var(--ac-glass-line);
  border-radius: 12px;
  background: var(--ac-glass-control);
}
.evidence-controls :deep(.el-input__prefix svg) { width: 17px; height: 17px; }
.execution-workspace { border-radius: 15px; background: var(--ac-surface); box-shadow: var(--ac-glass-depth); }
.evidence-pane-title { min-height: 48px; padding-block: 9px; border-bottom: 1px solid var(--ac-border); background: var(--ac-glass-control); }
.execution-rail > button, .event-list button { transition: transform 150ms var(--ac-ease); }
.execution-rail > button { min-height: 42px; border-radius: 8px; }
.execution-rail > button:hover { background: var(--ac-glass-face); }
.execution-rail > button.active { border-color: var(--ac-glass-line); background: var(--ac-glass-control); box-shadow: inset 2px 0 var(--ac-link); color: var(--ac-ink); }
.execution-rail > button:active, .event-list button:active { transform: scale(.987); }
.event-list ol { padding: 5px; }
.execution-workspace .event-list button {
  --event-color: var(--ac-muted);
  grid-template-columns: 31px minmax(0, 1fr) auto;
  gap: 8px;
  padding: 9px 8px;
  border: 1px solid transparent;
  border-bottom-color: var(--ac-border);
  border-radius: 9px;
  background: var(--ac-surface);
}
.event-list button:is([data-family=model], [data-family=tool], [data-family=retrieval]) { --event-color: var(--ac-link); }
.event-list button:is([data-family=fault], [data-family=confirmation]) { --event-color: var(--ac-warning); }
.event-list button[data-error=true] { --event-color: var(--ac-danger); }
.event-list button:is(:hover, .selected) { border-color: var(--ac-glass-line); background: var(--ac-glass-face); }
.event-list button.selected { box-shadow: inset 2px 0 var(--ac-link); }
.event-list button:focus-visible, .execution-rail > button:focus-visible { outline-offset: -2px; }
.execution-workspace .event-order {
  display: grid;
  place-items: center;
  width: 30px;
  min-height: 25px;
  color: var(--event-color);
  background: color-mix(in srgb, var(--event-color) 9%, var(--ac-surface));
  border-radius: 7px;
}
.execution-workspace .event-time { grid-column: auto; display: block; }
.event-detail > h3 {
  margin: 12px 14px;
  padding: 10px 12px;
  border: 1px solid var(--ac-glass-line);
  border-radius: 9px;
  background: var(--ac-glass-face);
  overflow-wrap: anywhere;
}
.event-detail > details { margin: 0 14px 8px; }
.event-detail summary { min-height: 34px; padding: 7px 8px; border-radius: 8px; background: var(--ac-glass-control); cursor: pointer; }
.event-detail summary:hover { background: var(--ac-glass-hover); }
.event-detail :is(details, .fault-comparison) pre { border-radius: 9px; }
.semantic-picker-heading { display: flex; align-items: center; gap: 11px; }
.semantic-picker-heading .run-tab-icon { width: 38px; height: 38px; border-radius: 11px; }
.semantic-picker-heading svg { width: 19px; height: 19px; }
.semantic-execution-picker { border-radius: 14px; }
.evidence-facts { border-radius: 12px; }
@media (min-width: 1001px) {
  .run-view-tabs { position: sticky; z-index: 2; top: 66px; }
}
@media (min-width: 1001px) and (max-width: 1280px) {
  .execution-workspace .event-list button { grid-template-columns: 31px minmax(0, 1fr); }
  .execution-workspace .event-time { grid-column: 2; }
}
@media (max-width: 900px) {
  .run-view-panel { scroll-margin-top: 70px; }
  .run-view-tabs { grid-template-columns: repeat(3, minmax(0, 1fr)); grid-auto-flow: row; }
}
@media (max-width: 760px) {
  .evidence-hub.ac-material-card { padding: 11px; border-radius: 13px; }
  .evidence-actions .ac-action { font-size: 12px; padding-inline: 7px; }
  .evidence-actions { gap: 5px; }
  .loaded-run-tools .run-context-bar { flex-basis: 100%; order: -1; display: grid; grid-template-columns: repeat(4, auto); padding: 0 0 4px; }
  .loaded-run-tools .connection-panel > summary, .evidence-fault-strip summary, .evidence-controls .el-button, .event-detail summary { min-height: 44px; }
  .loaded-run-tools :deep(.el-button), .evidence-controls :deep(.el-input__wrapper), .semantic-execution-picker :deep(.el-select__wrapper) { min-height: 44px; }
  .evidence-controls :deep(.el-input__inner), .evidence-access :deep(.el-input__inner),
  .semantic-execution-picker :deep(.el-select__selected-item) { font-size: 16px; }
  .run-view-tabs button { gap: 4px; font-size: 12px; }
  .run-tab-icon { width: 21px; height: 21px; }
  .run-tab-icon svg { width: 14px; height: 14px; }
  .mobile-panes { min-height: 52px; border: 1px solid var(--ac-glass-line); border-radius: 11px; }
  .mobile-panes button[aria-pressed=true] { background: var(--ac-glass-control); color: var(--ac-ink); box-shadow: inset 0 -2px var(--ac-link); }
}
@media(prefers-reduced-motion: reduce) {
  .run-view-tabs button, .execution-rail > button, .event-list button { transition: none; }
  .run-view-tabs button:active, .execution-rail > button:active, .event-list button:active { transform: none; }
}
</style>
