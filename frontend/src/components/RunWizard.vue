<script setup lang="ts">
import { externalFaultNames, targetDisplayName, type ExternalFault } from '../types/workbench'
import { CNY_PER_USD, cnyToMicroUsd, formatMicroCny } from '../money'
import { computed, nextTick, onBeforeUnmount, ref, useId, watch } from 'vue'
import { useRouter } from 'vue-router'
import { ElButton, ElDialog, ElInput, ElOption, ElSelect } from 'element-plus'
import { ArrowDown, Check, CircleCheck, List, Search, Warning } from '@element-plus/icons-vue'
import { session } from '../api/session'
import { workspace, workspacePost, WorkspaceHttpError } from '../api/workspace'
import { evidenceGet } from '../api/evidence'
import InfoHint from './InfoHint.vue'
import AssistantFox from './AssistantFox.vue'
import { assistantHintsEnabled } from '../guidance'
import { categories, knowledgeNames } from '../types/workbench'
import type { CaseRow, FaultRow, Overview, Page, VersionRow } from '../types/workbench'

function clone<T>(value: T): T { return JSON.parse(JSON.stringify(value)) as T }

const props = defineProps<{ modelValue: boolean; fromLibrary?: boolean; startPair?: boolean; sourceRunId?: string; action?: 'new' | 'rerun' | 'copy'; initialTargetVersionId?: number; initialCase?: { id: number; adapterType: string }; initialExternalFault?: ExternalFault }>()
const emit = defineEmits<{ 'update:modelValue': [value: boolean]; closed: [] }>()
const router = useRouter()
const visible = computed({ get: () => props.modelValue, set: value => emit('update:modelValue', value) })
interface Config { request_id: string; target_version_id: number; case_revision_ids: number[]; repetitions: number; seed: number; limits: { concurrency: number; timeout_seconds: number; max_steps: number; max_model_calls: number; max_tokens: number }; budgets: { agent_microusd: number; case_generator_microusd: 0; judge_microusd: 0 }; fault_profile_id: number | null; external_fault?: ExternalFault | null; external_fault_turn?: number | null }
interface Source { target_id?: number; source_run_id: string; source_manifest_hash: string; configuration: Config; cases: { case_revision_id: number; content: { case_key: string; revision: number; category: string } }[]; gateway_modes: string[]; boundary: string }
interface Plan { plan_id: string | null; request_id: string; normal_request_id?: string; expires_at: string; queue_deadline: string; ready: boolean; blockers: string[]; checks: { id: string; label: string; message: string; next_step: string }[]; configuration: Config; effective_limits: Config['limits']; workflow: { dispatch: 'ready' | 'queue_only'; differences: { field: string; before: unknown; after: unknown }[] }; mode_label: string; boundary: string }
const config = ref<Config>(), source = ref<Source>(), plan = ref<Plan>(), options = ref<CaseRow[]>([]), versions = ref<VersionRow[]>([]), faults = ref<FaultRow[]>([])
const busy = ref(false), committing = ref(false), error = ref(''), step = ref(1), query = ref(''), dispatch = ref<'ready' | 'queue_only'>('ready'), now = ref(Date.now())
const pairEnabled = ref(false)
const stages = ['选择用例', '配置条件', '预检与确认']
const stageHeading = ref<HTMLElement>()
const budgetField = ref<HTMLInputElement>()
let generation = 0
let formRevision = 0
let platformBudget = 100_000
const timer = setInterval(() => { now.value = Date.now() }, 1000)
const action = computed(() => props.action ?? 'new')
const exact = computed(() => action.value === 'rerun')
const basic = computed(() => session.identity.value?.role === 'user')
const pendingContext = ref(false)
const pending = computed(() => Boolean(workspace.pendingRun.value))
const stale = computed(() => !(plan.value && now.value < Date.parse(plan.value.expires_at)))
const readyToConfirm = computed(() => plan.value?.ready && !pending.value && !stale.value)
const title = computed(() => pendingContext.value ? '查证原创建回执' : exact.value ? '按原配置再次运行' : props.startPair ? '复用条件做故障对照' : action.value === 'copy' ? '复制并修改运行' : '新建运行')
const caseById = computed(() => new Map(options.value.map(row => [row.id, row])))
const version = computed(() => versions.value.find(v => v.id === config.value?.target_version_id))
const domain = computed({
  get: () => version.value?.adapter_type ?? 'langgraph_booking',
  set: value => {
    if (!config.value) return
    const previousHosted = domain.value.startsWith('hosted_dialogue:')
    const nextHosted = value.startsWith('hosted_dialogue:')
    if (!previousHosted && nextHosted) {
      platformBudget = config.value.budgets.agent_microusd
      config.value.budgets.agent_microusd = 0
      config.value.limits.concurrency = 1
    } else if (previousHosted && !nextHosted) {
      config.value.budgets.agent_microusd = platformBudget
    }
    config.value.target_version_id = versions.value.find(v => v.compatible && v.adapter_type === value)?.id ?? 0
    pairEnabled.value = false
    config.value.case_revision_ids = []
    config.value.fault_profile_id = null
    delete config.value.external_fault
    delete config.value.external_fault_turn
  },
})
const isExternal = computed(() => domain.value.startsWith('external_http:'))
const isHosted = computed(() => domain.value.startsWith('hosted_dialogue:'))
const unavailableCaseIds = computed(() => config.value?.case_revision_ids.filter(id => {
  const row = caseById.value.get(id)
  return !row || (row.adapter_type ?? 'langgraph_booking') !== domain.value ||
    !row.default_knowledge_compatible || row.runnable === false
}) ?? [])
const supportsHttpFaults = computed(() => (isExternal.value && version.value?.capabilities?.http_faults === true) || isHosted.value)
const externalFaults = computed<ExternalFault[]>(() => {
  if (!supportsHttpFaults.value) return []
  const base: ExternalFault[] = [
    'response_timeout',
    'latency_spike',
    'http_429',
    'http_503',
    'truncated_response',
  ]
  const allowToolFault = isHosted.value
    ? version.value?.capabilities?.tools === true
    : version.value?.capabilities?.tool_faults === true
  return allowToolFault
    ? ['response_timeout', 'tool_error', 'latency_spike', 'http_429', 'http_503', 'truncated_response']
    : base
})
const unavailableFault = computed(() => {
  if (!config.value || exact.value) return false
  const { external_fault, fault_profile_id } = config.value
  return Boolean((external_fault && !externalFaults.value.includes(external_fault)) ||
    (fault_profile_id != null && !domainFaults.value.some(row => row.id === fault_profile_id)))
})
const dialogueDomains = computed(() => {
  const domains = new Map<string, VersionRow>()
  for (const version of versions.value) {
    if (!version.adapter_type.startsWith('external_http:') && !version.adapter_type.startsWith('hosted_dialogue:')) continue
    const current = domains.get(version.adapter_type)
    if (!current || (!current.compatible && version.compatible)) domains.set(version.adapter_type, version)
  }
  return [...domains.values()]
})
const domainFaults = computed(()=>isExternal.value || isHosted.value ? [] : faults.value.filter(f=>domain.value === 'reference_refund' ? ['query_order','check_refund','confirm_refund','lookup_refund_by_request'].includes(f.target_tool) : !['query_order','check_refund','confirm_refund','lookup_refund_by_request'].includes(f.target_tool)))
const candidates = computed(() => options.value.filter(row => (row.adapter_type??'langgraph_booking')===domain.value).filter(row => `${row.case_key} ${row.guidance?.title ?? ''}`.toLowerCase().includes(query.value.toLowerCase())).sort((a,b)=>b.id-a.id))
const faultHintId = useId()
const faultToolNames: Record<string, string> = {
  confirm_booking: '确认预约', confirm_refund: '确认退款', retrieve_rules: '规则查询',
  query_availability: '空闲时段查询', lookup_booking_by_request: '预约查证',
  query_order: '订单查询', check_refund: '退款资格查询', lookup_refund_by_request: '退款查证',
}
function describeFault(fault: FaultRow) {
  const tool = faultToolNames[fault.target_tool]
  const business = fault.target_tool === 'confirm_refund' ? '退款' : '预约'
  switch (fault.fault_type) {
    case 'F01':
      return {
        name: tool ? `${tool}超时` : '调用前超时',
        hint: fault.target_tool.startsWith('confirm_')
          ? `确认调用尚未发出，${business}没有提交。` : '查询尚未发出，Agent 会收到超时提示。',
      }
    case 'F02':
      return { name: '预约提交前回滚', hint: '预约写入在提交前被撤销，本次没有新增预约。' }
    case 'F03':
      return { name: `${tool ?? '查询'}结果损坏`, hint: '查询已执行，但 Agent 收到的结果无法解析。' }
    case 'F04':
      return { name: `${business}提交后回执丢失`, hint: `${business}已提交，但 Agent 收不到成功回执，需要查证原请求。` }
    default:
      return { name: fault.profile_key, hint: '' }
  }
}
const faultOptions = computed(() => {
  const annotated = domainFaults.value.map(row => {
    const { name, hint } = describeFault(row)
    return { id: row.id, label: `${row.fault_type} · ${name}`, hint, reference: `${row.profile_key} / ${row.revision}` }
  })
  return annotated.map(fault => ({
    ...fault,
    label: annotated.some(other => other.id !== fault.id && other.label === fault.label)
      ? `${fault.label}（${fault.reference}）` : fault.label,
  }))
})
const faultHint = computed(() => {
  if (unavailableFault.value) return '所选版本不支持原故障，请重新选择故障配置。'
  if (config.value?.external_fault === 'response_timeout') return isHosted.value
    ? '在指定轮次本地模拟响应超时，该轮不会调用模型。'
    : '指定轮次（默认最后一轮）发送一次，模拟平台未收到回执，保留原请求用于只读查证。'
  if (config.value?.external_fault === 'tool_error') return isHosted.value
    ? '模型调用已配置的 Mock 工具时返回模拟错误，并标记触发结果。'
    : '指定轮次请求测试工具触发故障，通过实际轨迹确认是否发生。'
  if (config.value?.external_fault === 'latency_spike') return '请求前注入最多 2 秒延迟，计入时限。'
  if (config.value?.external_fault === 'http_429') return '在指定轮次本地模拟 HTTP 429 限流，该轮不会发送请求。'
  if (config.value?.external_fault === 'http_503') return '在指定轮次本地模拟 HTTP 503 服务不可用，该轮不会发送请求。'
  if (config.value?.external_fault === 'truncated_response') return '收到一次回执后模拟响应截断，并保留已返回的用量和证据。'
  return config.value?.fault_profile_id ? faultOptions.value.find(fault => fault.id === config.value?.fault_profile_id)?.hint || '' : '正常运行。'
})
const faultSelection = computed({
  get: () => config.value?.external_fault ?? String(config.value?.fault_profile_id ?? 'none'),
  set: value => {
    if (!config.value) return
    if (value === 'none') pairEnabled.value = false
    if (externalFaults.value.includes(value as ExternalFault)) {
      config.value.external_fault = value as ExternalFault
      config.value.fault_profile_id = null
    } else {
      delete config.value.external_fault
      delete config.value.external_fault_turn
      config.value.fault_profile_id = value === 'none' ? null : Number(value)
    }
  },
})
function caseName(id: number) {
  return caseById.value.get(id)?.case_key ?? source.value?.cases.find(row => row.case_revision_id === id)?.content.case_key ?? ('修订 ID ' + id)
}
const selectedKeys = computed(() => config.value?.case_revision_ids.map(caseName) ?? [])
const copyPair = computed(() => props.startPair && action.value === 'copy' && !!source.value)
const canPair = computed(() => !exact.value && faultSelection.value !== 'none')
const missingPair = computed(() => copyPair.value && (!canPair.value || !pairEnabled.value))
const preferredFaultChoice = computed(() => {
  if (externalFaults.value.length) return externalFaults.value.includes('response_timeout') ? 'response_timeout' : externalFaults.value[0]!
  const f04 = domainFaults.value.find(f => f.fault_type === 'F04')
  const picked = f04 ?? domainFaults.value[0]
  return picked ? String(picked.id) : ''
})
const preferredFaultLabel = computed(() => {
  if (!preferredFaultChoice.value) return ''
  if (externalFaults.value.includes(preferredFaultChoice.value as ExternalFault)) {
    return externalFaultNames[preferredFaultChoice.value as ExternalFault]
  }
  const match = faultOptions.value.find(item => String(item.id) === preferredFaultChoice.value)
  return match ? match.label : '故障注入'
})
const stabilityAllowed = computed(() => {
  if (!isHosted.value) return true
  // Keep the shortcut within the hosted runtime's 120-call limit for the full run.
  let turns = 0
  for (const id of config.value?.case_revision_ids ?? []) {
    const count = caseById.value.get(id)?.turns
    if (typeof count !== 'number' || !Number.isSafeInteger(count) || count < 1) return false
    turns += count
  }
  const requestsPerTurn = version.value?.capabilities?.tools === true ? 3 : 1
  return turns > 0 && turns * requestsPerTurn * 3 <= 120
})
const presetValues = computed(() => ({
  baseline: { fault: 'none', repetitions: 1, timeoutSeconds: 180 },
  fault: preferredFaultChoice.value ? { fault: preferredFaultChoice.value, repetitions: 1, timeoutSeconds: 300 } : null,
  stability: stabilityAllowed.value ? { fault: 'none', repetitions: 3, timeoutSeconds: 300 } : null,
}))
const activePreset = computed(() => {
  const current = config.value
  if (!current) return
  if (source.value && pairEnabled.value && canPair.value) return 'fault'
  if (current.limits.concurrency !== 1) return
  return Object.entries(presetValues.value).find(([, preset]) => preset &&
    (preset === presetValues.value.fault) === pairEnabled.value && preset.fault === faultSelection.value && preset.repetitions === current.repetitions &&
    preset.timeoutSeconds === current.limits.timeout_seconds)?.[0]
})
function applyPreset(id: keyof typeof presetValues.value) {
  const preset = presetValues.value[id]
  if (!config.value || !preset || exact.value || pending.value || busy.value) return
  if (source.value && id === 'fault') {
    if (!canPair.value || unavailableFault.value) faultSelection.value = preset.fault
    pairEnabled.value = true
    return
  }
  faultSelection.value = preset.fault
  pairEnabled.value = id === 'fault'
  config.value.repetitions = preset.repetitions
  config.value.limits.concurrency = 1
  config.value.limits.timeout_seconds = preset.timeoutSeconds
}
const amount = computed({ get: () => (config.value?.budgets.agent_microusd ?? 0) / 1e6 * CNY_PER_USD, set: value => { if (config.value) config.value.budgets.agent_microusd = cnyToMicroUsd(Number(value)) } })
const budgetValid = computed(() => Boolean(config.value && Number.isInteger(config.value.budgets.agent_microusd) &&
  (isHosted.value ? config.value.budgets.agent_microusd === 0 : config.value.budgets.agent_microusd > 0)))
const blockers = computed(() => plan.value?.blockers.map(id => plan.value!.checks.find(c => c.id === id)).filter((x): x is Plan['checks'][number] => Boolean(x)) ?? [])
const workerHint = computed(() => assistantHintsEnabled.value && !stale.value && blockers.value.some(check => check.id === 'worker'))
function resetPlan() { if (!pending.value) { plan.value = undefined; if (step.value === 3) step.value = 2 } }
function toggle(row: CaseRow) { if (!config.value || exact.value || pending.value || !row.default_knowledge_compatible || row.runnable === false) return; const ids = config.value.case_revision_ids; config.value.case_revision_ids = ids.includes(row.id) ? ids.filter(id => id !== row.id) : [...ids, row.id].sort((a,b) => a-b) }
function removeUnavailableCases() {
  if (config.value) config.value.case_revision_ids = config.value.case_revision_ids.filter(id => !unavailableCaseIds.value.includes(id))
}
async function load() {
  const token = ++generation, identity = workspace.authorization.value
  busy.value = true; pendingContext.value = Boolean(workspace.pendingRun.value); error.value = ''; config.value = undefined; plan.value = undefined; source.value = undefined; step.value = 1; dispatch.value = 'ready'; options.value = []; versions.value = []; faults.value = []; query.value = ''
  platformBudget = 100_000
  pairEnabled.value = false
  try {
    if (workspace.pendingRun.value) { const saved = workspace.pendingRun.value as unknown as { configuration: Config; plan: Plan }; config.value = clone(saved.configuration); plan.value = saved.plan; dispatch.value = saved.plan.workflow.dispatch; step.value = 3; return }
    const [overview, profiles] = await Promise.all([evidenceGet<Overview>('/workbench/overview', identity), evidenceGet<Page<FaultRow>>('/fault-profiles?limit=100', identity)])
    let cursor = 0; const rows: CaseRow[] = []
    do { const data = await evidenceGet<Page<CaseRow>>(`/workbench/cases?limit=50&order=newest&cursor=${cursor}`, identity); rows.push(...data.items); cursor = data.has_more ? data.next_cursor! : 0; if (rows.length > 500) throw new Error('用例过多，请从用例库先筛选。') } while (cursor)
    const original = props.sourceRunId ? await evidenceGet<Source>(`/workbench/runs/${encodeURIComponent(props.sourceRunId)}/reproduction`, identity) : undefined
    if (token !== generation || identity !== workspace.authorization.value) return
    workspace.overview.value = overview; options.value = rows; versions.value = overview.versions.items; faults.value = profiles.items.filter(f => f.enabled_for_test); source.value = original
    let selected = workspace.selection.value
    if (!original && props.initialCase) {
      const picked = rows.find(row => row.id === props.initialCase?.id
        && (row.adapter_type ?? 'langgraph_booking') === props.initialCase.adapterType
        && (row.runnable ?? row.review_status === 'approved')
        && row.default_knowledge_compatible)
      if (!picked) throw new Error('该用例当前不可运行，请刷新后重新选择。')
      selected = [picked]
    }
    const adapter = selected[0]?.adapter_type ?? 'langgraph_booking'
    if (original || selected.length || props.initialTargetVersionId) {
      let page: Page<VersionRow> = overview.versions
      const wanted = props.initialTargetVersionId ?? original?.configuration.target_version_id
      const found = () => versions.value.some(v => wanted ? v.id === wanted : v.compatible && v.adapter_type === adapter)
      while (!found() && page.has_more) {
        if (!page.next_cursor) throw new Error('版本列表不完整，请刷新后重试。')
        const nextPage = await evidenceGet<Page<VersionRow>>(`/workbench/versions?limit=50&cursor=${page.next_cursor}`, identity)
        if (token !== generation || identity !== workspace.authorization.value) return
        if (nextPage.has_more && nextPage.next_cursor === page.next_cursor) throw new Error('版本列表未能翻页。')
        versions.value = [...versions.value, ...nextPage.items]
        page = nextPage
      }
    }
    const preselected = !original && props.initialTargetVersionId
      ? versions.value.find(v => v.id === props.initialTargetVersionId && v.compatible
        && (!props.initialCase || v.adapter_type === adapter)) : undefined
    if (!original && props.initialTargetVersionId && !preselected) {
      throw new Error('筛选版本已不可执行或与用例不匹配，请关闭后重新选择版本。')
    }
    const matchingVersion = preselected ?? versions.value.find(v => v.compatible && v.adapter_type === adapter)
    if (!original && props.initialCase && !matchingVersion) throw new Error('该用例所属对象暂无可执行版本，请核对对象与版本。')
    config.value = original ? clone(original.configuration) : { request_id: crypto.randomUUID(), target_version_id: matchingVersion?.id ?? versions.value.find(v=>v.compatible)?.id ?? 0, case_revision_ids: selected.map(c => c.id), repetitions: 1, seed: 13029, limits: { concurrency: 1, timeout_seconds: 300, max_steps: 100, max_model_calls: 20, max_tokens: 500000 }, budgets: { agent_microusd: 100_000, case_generator_microusd: 0, judge_microusd: 0 }, fault_profile_id: null }
    if (!original && isHosted.value) config.value.budgets.agent_microusd = 0
    if (props.initialTargetVersionId && original && action.value === 'copy') {
      const candidate = versions.value.find(v => v.id === props.initialTargetVersionId && v.compatible && v.target_id === original.target_id)
      if (!candidate) throw new Error('关联修复版本当前不可执行，未替换来源配置。请核对源码登记与对象后再选择版本。')
      config.value.target_version_id = candidate.id
    }
    if (original && action.value === 'copy' && props.initialExternalFault && externalFaults.value.includes(props.initialExternalFault)) {
      faultSelection.value = props.initialExternalFault
    }
    if (workspace.pendingRun.value) { const saved = workspace.pendingRun.value as unknown as { configuration: Config; plan: Plan }; config.value = clone(saved.configuration); plan.value = saved.plan; step.value = 3; return }
    if (copyPair.value) {
      if (!version.value) throw new Error('找不到来源版本，请在对象与版本中核对。')
      if (faultSelection.value === 'none' && preferredFaultChoice.value) faultSelection.value = preferredFaultChoice.value
      pairEnabled.value = canPair.value
    }
    if ((copyPair.value || props.fromLibrary || props.initialCase) &&
        config.value.case_revision_ids.length && !unavailableCaseIds.value.length && version.value) step.value = 2
  } catch (e) { if (token === generation) error.value = (e as Error).message }
  finally { if (token === generation) busy.value = false }
}
const changeLabels: Record<string, string> = {
  target_version_id: '版本 ID', seed: '随机种子', repetitions: '重复次数', case_revision_ids: '用例修订 ID',
  fault_profile_id: '故障配置', external_fault: '模拟故障', external_fault_turn: '故障触发轮次',
  'limits.concurrency': '并发数', 'limits.timeout_seconds': '时限（秒）', 'limits.max_steps': '最大步数',
  'limits.max_model_calls': '模型调用上限', 'limits.max_tokens': 'Token 上限', 'budgets.agent_microusd': '每组模型预算',
}
function changeValue(field: string, value: unknown) {
  if (value == null) return field === 'external_fault_turn' ? '未指定' : '无'
  if (field === 'fault_profile_id') return faultOptions.value.find(row => row.id === value)?.label ?? ('ID ' + value)
  if (field === 'external_fault') return externalFaultNames[value as ExternalFault] ?? value
  if (field === 'budgets.agent_microusd' && typeof value === 'number') return formatMicroCny(value)
  return Array.isArray(value) ? value.join('、') : value
}
async function preview() {
  if (!config.value || busy.value || pending.value || unavailableFault.value || missingPair.value) return
  if (!versions.value.some(v => v.id === config.value!.target_version_id && v.compatible)) { error.value = '所选版本当前不可执行，请核对版本登记；要更换来源版本请使用复制并修改。'; return }
  if (!config.value.case_revision_ids.length) { error.value = '请至少选择一条用例。'; return }
  if (!exact.value && unavailableCaseIds.value.length) { error.value = '请返回用例步骤，确认所选用例都可用于当前对象。'; return }
  if (pairEnabled.value && canPair.value && config.value.case_revision_ids.length * config.value.repetitions > 120) {
    error.value = '故障对照每组最多 120 条执行，请减少用例或重复次数。'; return
  }
  if (!budgetValid.value) { budgetField.value?.focus(); return }
  const token = generation, identity = workspace.authorization.value, revision = formRevision
  const configuration = clone(config.value), dispatchMode = dispatch.value
  const normalRequestId = pairEnabled.value && canPair.value ? crypto.randomUUID() : undefined
  const isCurrent = () => token === generation && identity === workspace.authorization.value && revision === formRevision
  busy.value = true; error.value = ''
  try {
    const value = await workspacePost<Plan>('/workbench/run-plans', {
      configuration, action: action.value, source_run_id: props.sourceRunId ?? null, dispatch: dispatchMode,
      ...(normalRequestId ? { normal_request_id: normalRequestId } : {}),
    }, identity)
    if (!isCurrent()) return
    if (value.request_id !== configuration.request_id || value.workflow.dispatch !== dispatchMode ||
      value.normal_request_id !== normalRequestId) throw new Error('预检回执与本次配置不匹配，请重新检查。')
    plan.value = value; step.value = 3
  } catch (e) { if (isCurrent()) error.value = (e as Error).message }
  finally { if (token === generation) busy.value = false }
}
async function commit() {
  if (!config.value || !plan.value?.plan_id || committing.value || (!pending.value && !readyToConfirm.value)) return
  const identity = workspace.authorization.value, token = generation
  const value = clone(plan.value), configuration = clone(config.value)
  committing.value = true; error.value = ''
  workspace.pendingRun.value = { configuration, plan: value }
  try {
    const result = await workspacePost<{ run_id: string; normal_run_id?: string }>('/workbench/run-plans/commit', { request_id: value.request_id, plan_id: value.plan_id }, identity)
    if (identity !== workspace.authorization.value) return
    if (value.normal_request_id && (
      result.run_id !== value.request_id || result.normal_run_id !== value.normal_request_id
    )) {
      throw new Error('创建回执与预检不一致。')
    }
    workspace.pendingRun.value = undefined
    if (token === generation) { visible.value = false; await router.push(`/runs/${result.run_id}`) }
  } catch (e) {
    if (identity !== workspace.authorization.value || token !== generation) return
    if (e instanceof WorkspaceHttpError && [400,401,403,404,409,422].includes(e.status)) { workspace.pendingRun.value = undefined; error.value = `${e.message}。未接受新的创建，请重新检查配置。` }
    else error.value = '创建结果尚未查明，原请求已保留。请点击“查证原创建回执”，不要另建请求。'
  } finally { if (token === generation) committing.value = false }
}
watch([() => props.modelValue, () => props.sourceRunId, () => props.action, () => props.initialTargetVersionId, () => props.initialCase, () => props.startPair], ([open]) => { if (open && workspace.authorization.value) void load(); else generation++ }, { immediate: true })
watch(workspace.authorization, () => { generation++; visible.value = false; config.value = undefined; source.value = undefined; plan.value = undefined; error.value = ''; committing.value = false; busy.value = false })
watch([config, dispatch, pairEnabled], () => { formRevision++; resetPlan() }, { deep: true, flush: 'sync' })
watch(step, async () => {
  await nextTick()
  if (!visible.value || pendingContext.value) return
  stageHeading.value?.closest('.el-dialog__body')?.scrollTo({ top: 0, behavior: 'instant' })
  stageHeading.value?.focus({ preventScroll: true })
})
onBeforeUnmount(() => { generation++; clearInterval(timer) })
</script>
<template>
  <ElDialog
    v-model="visible"
    class="run-wizard ac-inspect-dialog"
    modal-class="ac-inspect-overlay"
    :title="title"
    width="min(1060px, 94vw)"
    append-to-body
    :close-on-click-modal="false"
    :close-on-press-escape="!committing"
    :show-close="!committing"
    @closed="emit('closed')"
  >
    <ol v-if="config && !pendingContext" class="wizard-steps" aria-label="创建运行步骤">
      <li v-for="(stage, index) in stages" :key="stage" :data-state="step > index + 1 ? 'done' : step === index + 1 ? 'current' : 'upcoming'" :aria-current="step === index + 1 ? 'step' : undefined">
        <span class="wizard-step-number" aria-hidden="true"><Check v-if="step > index + 1" /><template v-else>{{ index + 1 }}</template></span>
        <span>{{ stage }}</span>
      </li>
    </ol>
    <p v-if="error" class="evidence-error" role="alert">{{ error }}</p>
    <p v-if="busy" class="wizard-status" role="status">{{ config ? '正在检查环境与配置…' : '正在读取实际配置与环境…' }}</p>
    <p v-if="pending" class="workspace-note">创建回执待查证。原请求及配置已保留，查明前不修改参数或另建请求。</p>
    <div v-if="config" class="wizard-layout">
      <div class="wizard-main">
        <details v-if="source" class="wizard-disclosure wizard-source">
          <summary><ArrowDown aria-hidden="true" />来源运行 <code>{{ source.source_run_id.slice(0, 8) }}</code></summary>
          <p>{{ source.boundary }}</p>
          <small>原执行来源：{{ source.gateway_modes.length ? source.gateway_modes.map(m => m === 'offline_test_double' ? '离线受控模型' : m === 'real_provider' ? '真实模型' : m).join('、') : '尚无执行观察' }}。人工追加输入须在新运行中重新确认。</small>
        </details>
        <section v-if="step === 1" class="wizard-stage" aria-labelledby="wizard-cases">
          <div class="wizard-case-heading">
            <h3 id="wizard-cases" ref="stageHeading" tabindex="-1">选择开发用例 · 已选 {{ config.case_revision_ids.length }} 条</h3>
            <ElButton v-if="!exact" class="ac-action" :disabled="pending || !config.case_revision_ids.length" @click="config.case_revision_ids = []">清空选择</ElButton>
          </div>
          <template v-if="exact">
            <p class="workspace-note">再次运行使用原用例修订。取不到原条件时将阻止创建。</p>
            <ul class="wizard-frozen-cases">
              <li v-for="row in source?.cases" :key="row.case_revision_id"><strong>{{ row.content.case_key }}</strong><span>修订 {{ row.content.revision }}</span></li>
            </ul>
          </template>
          <template v-else>
            <div class="wizard-case-controls">
              <div>
                <label for="run-target-domain">测试对象</label>
                <ElSelect id="run-target-domain" v-model="domain" aria-label="测试对象领域" :disabled="pending">
                  <ElOption value="langgraph_booking" label="场地预约" />
                  <ElOption value="reference_refund" label="订单售后与模拟退款" :disabled="!versions.some(v => v.compatible && v.adapter_type === 'reference_refund')" />
                  <ElOption v-for="item in dialogueDomains" :key="item.adapter_type" :value="item.adapter_type" :label="item.target" :disabled="!versions.some(v => v.adapter_type === item.adapter_type && v.compatible)" />
                </ElSelect>
              </div>
              <div>
                <span>筛选用例</span>
                <ElInput v-model="query" aria-label="筛选待运行用例" placeholder="按编号或测试目的筛选" clearable>
                  <template #prefix><Search aria-hidden="true" /></template>
                </ElInput>
              </div>
            </div>
            <div v-if="unavailableCaseIds.length" class="wizard-case-warning">
              <p class="workspace-note" role="status">已选用例中有 {{ unavailableCaseIds.length }} 条无法用于当前对象。<span v-if="source">来源用例 {{ unavailableCaseIds.slice(0, 3).map(caseName).join('、') }}{{ unavailableCaseIds.length > 3 ? ' 等' : '' }} 不在当前可运行列表中。请移除后选择可用修订。</span><span v-else>可以切换对象重新选择，或移除这些用例。</span></p>
              <ElButton class="ac-action" :disabled="pending" @click="removeUnavailableCases">移除不可用用例</ElButton>
            </div>
            <div v-if="candidates.length" class="run-case-picker" role="group" aria-label="待运行用例">
              <label v-for="row in candidates" :key="row.id">
                <input type="checkbox" :aria-label="'运行用例 ' + row.case_key" :checked="config.case_revision_ids.includes(row.id)" :disabled="!row.default_knowledge_compatible || row.runnable === false || pending" @change="toggle(row)" />
                <span><strong>{{ row.guidance?.title ?? row.case_key }}</strong>
                  <small class="wizard-case-id">{{ row.case_key }} · 修订 {{ row.revision }}</small>
                  <small>{{ categories[row.category] }} · {{ row.turns }} 轮 · {{ knowledgeNames[row.knowledge_profile] ?? row.knowledge_profile }}{{ !row.default_knowledge_compatible ? '（需匹配知识环境）' : '' }}</small>
                </span>
              </label>
            </div>
            <p v-else class="wizard-empty" role="status">{{ query ? '没有匹配的用例。' : '当前测试对象暂无可选用例。' }}</p>
          </template>
        </section>
        <section v-else-if="step === 2" class="wizard-stage wizard-settings" aria-labelledby="wizard-conditions">
          <h3 id="wizard-conditions" ref="stageHeading" tabindex="-1">核对版本、故障与运行限制</h3>
          <p v-if="!exact" class="wizard-selected" aria-label="已选用例摘要">
            <strong>已选 {{ selectedKeys.length }} 条</strong>
            <span>{{ selectedKeys.slice(0, 3).join('、') }}{{ selectedKeys.length > 3 ? ' 等' : '' }}</span>
          </p>
          <p v-if="version && !version.compatible" class="evidence-error">来源版本已不可执行，请在下方核对并选择可执行版本。</p>
          <p v-if="exact" class="workspace-note">如需更改版本、费用或条件，请从原运行选择「复制并修改」。</p>
          <p v-if="!versions.some(v => v.compatible)" class="evidence-error">当前没有与源码匹配的可执行版本，请由维护者核对版本登记。</p>
          <section v-if="!exact && !pending && !copyPair" class="wizard-setting-card wizard-presets" aria-label="运行场景预设">
            <h4>快捷场景预设</h4>
            <div class="wizard-preset-list" role="group" aria-label="快捷场景预设选项">
              <button type="button" :aria-pressed="activePreset === 'baseline'" :disabled="busy" @click="applyPreset('baseline')">
                <strong>快速基线</strong>
                <small>无故障 · 重复 1 次 · 时限 180s</small>
              </button>
              <button v-if="presetValues.fault" type="button" :aria-pressed="activePreset === 'fault'" :disabled="busy" @click="applyPreset('fault')">
                <strong>故障容错对照</strong>
                <small v-if="source">保留当前限制 · 两组各重复 {{ config.repetitions }} 次</small>
                <small v-else>{{ preferredFaultLabel }} · 正常和故障各运行 1 次</small>
              </button>
              <button v-if="presetValues.stability" type="button" :aria-pressed="activePreset === 'stability'" :disabled="busy" @click="applyPreset('stability')">
                <strong>稳定性复测（×3）</strong>
                <small>无故障 · 连续重复 3 次</small>
              </button>
            </div>
          </section>
          <section class="wizard-setting-card">
            <h4>对象与故障</h4>
            <div class="run-form">
              <label>对象版本<ElSelect v-model="config.target_version_id" aria-label="对象版本" :disabled="exact || pending"><ElOption v-for="v in versions" :key="v.id" :value="v.id" :disabled="!v.compatible || v.adapter_type !== domain" :label="targetDisplayName(v.target) + ' · V' + v.version_no + ' · ' + (v.compatible ? '当前可执行' : '历史源码不可用')" /></ElSelect></label>
              <label>故障配置
                <ElSelect v-model="faultSelection" aria-label="故障配置" :aria-invalid="unavailableFault" :aria-describedby="faultHint ? faultHintId : undefined" :disabled="exact || pending">
                  <ElOption value="none" label="无故障控制组" />
                  <ElOption v-for="fault in externalFaults" :key="fault" :value="fault" :label="externalFaultNames[fault] + ' · 故障组'" />
                  <ElOption v-for="fault in faultOptions" :key="fault.id" :value="String(fault.id)" :label="fault.label" :title="fault.reference" />
                </ElSelect>
                <small v-if="faultHint" :id="faultHintId" aria-live="polite">{{ faultHint }}</small>
              </label>
              <label v-if="canPair" class="wizard-pair-option">
                <input v-model="pairEnabled" type="checkbox" :disabled="pending" />同时创建正常组并配对
              </label>
              <p v-if="missingPair" class="wizard-pair-info" role="status">
                {{ canPair ? '请勾选「同时创建正常组并配对」以继续故障对照。' : '请先选择故障配置。只创建一组时，请从「复制并修改」进入。' }}
              </p>
              <p v-if="pairEnabled && canPair" class="wizard-pair-info" role="status">
                <strong>每组 {{ selectedKeys.length * config.repetitions }} 次执行，共 {{ 2 * selectedKeys.length * config.repetitions }} 次</strong>
                新建正常组和故障组，两组共用版本、用例、种子与限制。{{ isHosted ? '均使用个人模型账户。' : '预算按每组分别计算。' }}
              </p>
              <label v-if="(isExternal || isHosted) && config.external_fault">故障触发轮次（可选）
                <input
                  :value="config.external_fault_turn ?? ''"
                  type="number"
                  min="1"
                  max="50"
                  aria-label="故障触发轮次"
                  placeholder="默认最后一轮"
                  :disabled="exact || pending"
                  @input="config.external_fault_turn = ($event.target as HTMLInputElement).value ? Number(($event.target as HTMLInputElement).value) : undefined"
                />
              </label>
              <label>重复次数<input v-model.number="config.repetitions" aria-label="重复次数" type="number" min="1" max="5" :disabled="exact || pending" /></label>
              <label>随机种子<input v-model.number="config.seed" aria-label="随机种子" type="number" min="0" max="2000000000" :disabled="exact || pending" /></label>
            </div>
          </section>
          <section class="wizard-setting-card">
            <h4>可用预算与执行限制</h4>
            <div class="run-form">
              <label v-if="!isHosted">
                <span>{{ isExternal ? '远端声明预算（人民币）' : '运行金额上限（人民币）' }}
                  <InfoHint label="预算与峰值预留" :text="isExternal ? '按登记的请求上限保守记账。外部用量由服务自报，外部账单待核对。' : '每次调用先按峰值预留，余额不足时停止。按实际返回用量结算，未查明的调用保留预留。'" />
                </span>
                <input ref="budgetField" v-model.number="amount" aria-label="运行金额上限" :aria-invalid="!budgetValid" :aria-describedby="!budgetValid ? 'run-budget-error' : undefined" type="number" min="0.000001" :max="CNY_PER_USD" step="0.000001" :disabled="exact || pending" />
                <small v-if="!budgetValid" id="run-budget-error" role="alert">{{ exact ? '原配置预算为0，请选择复制并修改运行后设置预算。' : '本次运行预算必须大于0。0表示禁止模型调用。' }}</small>
              </label>
              <label>排队有效期 / 执行时限（秒）<input v-model.number="config.limits.timeout_seconds" aria-label="执行时限" type="number" min="10" max="900" :disabled="exact || pending" /></label>
              <label>{{ isExternal ? '每执行消息发送上限' : '每执行模型调用上限' }}<input v-model.number="config.limits.max_model_calls" aria-label="模型调用上限" type="number" min="1" max="100" :disabled="exact || pending" /></label>
              <label>并发上限<input v-model.number="config.limits.concurrency" aria-label="并发上限" type="number" min="1" :max="isHosted ? 3 : 5" :disabled="exact || pending" /></label>
            </div>
            <p v-if="isHosted" class="workspace-note">由个人模型账户计费。最多 3 路并发，每次运行最多 120 次模型请求。<span v-if="version?.capabilities?.tools">启用 Mock 工具时，每轮按最多 3 次请求预检。</span></p>
            <details class="wizard-disclosure">
              <summary><ArrowDown aria-hidden="true" />高级限制</summary>
              <div class="run-form">
                <label>步骤上限<input v-model.number="config.limits.max_steps" aria-label="步骤上限" type="number" min="1" max="500" :disabled="exact || pending" /></label>
                <label>Token上限<input v-model.number="config.limits.max_tokens" aria-label="Token上限" type="number" min="1" max="2000000" :disabled="exact || pending" /></label>
              </div>
            </details>
          </section>
          <fieldset class="wizard-dispatch" :disabled="pending">
            <legend>创建方式</legend>
            <div>
              <label><input v-model="dispatch" type="radio" value="ready" /> 检查执行条件后创建（推荐）</label>
              <label><input v-model="dispatch" type="radio" value="queue_only" /> 仅保存并排队</label>
            </div>
            <p>仅排队会保存任务。由 Worker 在有效期内领取，超期未领取则超时。</p>
          </fieldset>
        </section>
        <section v-else-if="plan" class="wizard-stage wizard-review" aria-labelledby="wizard-review">
          <div class="wizard-plan-banner" :data-ready="readyToConfirm">
            <span class="wizard-plan-icon"><CircleCheck v-if="readyToConfirm" aria-hidden="true" /><Warning v-else aria-hidden="true" /></span>
            <div>
              <h3 id="wizard-review" ref="stageHeading" tabindex="-1">{{ pending ? '等待查证创建回执' : stale ? '预检已过期' : plan.ready ? '预检完成，请最后核对' : '条件未就绪，尚未创建运行' }}</h3>
              <p>{{ plan.mode_label }} · {{ dispatch === 'queue_only' ? '仅排队' : '核对执行条件后创建' }}</p>
            </div>
          </div>
          <dl class="wizard-plan-facts">
            <div v-if="plan.normal_request_id"><dt>运行组</dt><dd>正常组和故障组各 {{ config.case_revision_ids.length * config.repetitions }} 条执行</dd></div>
            <div><dt>{{ plan.normal_request_id && !isHosted ? '两组合计预算' : '费用来源' }}</dt><dd>{{ isHosted ? '个人模型账户' : formatMicroCny(config.budgets.agent_microusd * (plan.normal_request_id ? 2 : 1)) }}</dd></div>
            <div><dt>排队有效至</dt><dd>{{ new Date(plan.queue_deadline).toLocaleTimeString('zh-CN', { hour12: false }) }}</dd></div>
            <div><dt>实际并发上限</dt><dd>{{ plan.effective_limits.concurrency }}</dd></div>
          </dl>
          <p v-if="isExternal" class="workspace-note" role="note">所选用例会发送至已登记的外部服务，外部账户可能产生费用。{{ supportsHttpFaults ? '按用例读取证据并计算断言。' : '按用例检查回答文本。' }}</p>
          <p class="wizard-status">{{ plan.boundary }}</p>
          <ul v-if="blockers.length" class="wizard-blockers">
            <li v-for="check in blockers" :key="check.id"><strong>{{ check.label }}</strong><p>{{ check.message }}</p><small>{{ check.next_step }}</small></li>
          </ul>
          <div v-if="blockers.length && !basic" class="wizard-environment-action" :data-worker-hint="workerHint">
            <span v-if="workerHint"><AssistantFox pose="alert" />先核对 Worker 状态</span>
            <RouterLink class="ac-action" :to="workerHint ? '/environment#worker-operations' : '/environment'">查看工程环境与启动指引</RouterLink>
          </div>
          <p v-else-if="blockers.length">可以返回修改配置，或请管理员检查环境。</p>
          <div v-if="action === 'copy'">
            <h4>与来源配置的差异</h4>
            <ul v-if="plan.workflow.differences.length"><li v-for="diff in plan.workflow.differences" :key="diff.field">{{ changeLabels[diff.field] ?? diff.field }}：{{ changeValue(diff.field, diff.before) }} → {{ changeValue(diff.field, diff.after) }}</li></ul>
            <p v-else>当前参数与来源运行一致。确认后会创建独立运行。</p>
          </div>
          <p v-if="stale && !pending" role="status">配置已保留，请重新检查。</p>
          <small v-else-if="!pending">预检有效至 {{ new Date(plan.expires_at).toLocaleTimeString('zh-CN', { hour12: false }) }}，提交时会再次检查。</small>
          <details class="wizard-disclosure">
            <summary><ArrowDown aria-hidden="true" />完整配置与原请求标识</summary>
            <pre class="workspace-json" tabindex="0">{{ JSON.stringify(plan.configuration, null, 2) }}</pre>
          </details>
        </section>
      </div>
      <aside class="wizard-summary" aria-label="本次配置">
        <h3><List aria-hidden="true" />本次配置</h3>
        <dl>
          <div><dt>用例</dt><dd>{{ config.case_revision_ids.length }} 条 × {{ config.repetitions }} 次</dd></div>
          <div>
            <dt>对象版本</dt>
            <dd v-if="version">{{ targetDisplayName(version.target) }} · V{{ version.version_no }}</dd>
            <dd v-else>{{ config.target_version_id ? '版本 ID ' + config.target_version_id : '待选择' }}</dd>
          </div>
          <div v-if="step < 3"><dt>预算</dt><dd>{{ isHosted ? '个人模型账户' : budgetValid ? formatMicroCny(config.budgets.agent_microusd) : '待修改' }}</dd></div>
          <div v-if="step === 2"><dt>创建方式</dt><dd>{{ dispatch === 'queue_only' ? '仅保存并排队' : '检查执行条件后创建' }}</dd></div>
        </dl>
      </aside>
    </div>
    <template #footer>
      <ElButton :disabled="committing" @click="visible = false">关闭</ElButton>
      <ElButton v-if="step > 1 && !pending" :disabled="busy || committing" @click="step--; plan = undefined">上一步</ElButton>
      <ElButton v-if="step === 1" type="primary" :disabled="!config?.case_revision_ids.length || busy || (!exact && unavailableCaseIds.length > 0)" @click="step = 2">下一步：运行条件</ElButton>
      <ElButton v-else-if="step === 2 || (step === 3 && !pending && (stale || !plan?.ready))" type="primary" :loading="busy" :disabled="unavailableFault || missingPair" @click="preview">检查环境与配置</ElButton>
      <ElButton v-else type="primary" :loading="committing" :disabled="!pending && (!plan?.ready || stale)" @click="commit">{{ pending ? '查证原创建回执' : plan?.normal_request_id ? '确认创建两组' : dispatch === 'queue_only' ? '确认仅保存并排队' : '确认并创建运行' }}</ElButton>
    </template>
  </ElDialog>
</template>

<style scoped>
.wizard-steps {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 6px;
  margin: 16px 0;
  padding: 5px;
  list-style: none;
  border: 1px solid var(--ac-glass-line);
  border-radius: 14px;
  background: var(--ac-glass-face);
}
.wizard-steps li {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
  padding: 9px 4px;
  border: 1px solid transparent;
  border-radius: 10px;
  color: var(--ac-muted);
  font-size: 13px;
  line-height: 1.4;
}
.wizard-steps li[data-state=current] {
  border-color: var(--ac-glass-line);
  background: var(--ac-glass-control);
  box-shadow: inset 0 1px var(--ac-glass-edge), var(--ac-glass-depth);
  color: var(--ac-ink);
  font-weight: 650;
}
.wizard-step-number {
  width: 24px;
  height: 24px;
  display: grid;
  place-items: center;
  flex: none;
  border: 1px solid var(--ac-glass-line);
  border-radius: 8px;
  background: var(--ac-surface);
  font: 12px var(--ac-mono);
}
.wizard-steps li[data-state=current] .wizard-step-number { color: var(--ac-surface); background: var(--ac-ink); border-color: var(--ac-ink); }
.wizard-steps li[data-state=done] .wizard-step-number { color: var(--ac-success); }
.wizard-step-number svg { width: 14px; height: 14px; }
.wizard-layout { display: grid; grid-template-columns: minmax(0, 1fr) minmax(180px, 25%); align-items: start; gap: 18px; }
.wizard-layout:first-child, .wizard-status:first-child, .evidence-error:first-child { margin-top: 16px; }
.wizard-main, .wizard-stage, .wizard-summary { min-width: 0; overflow-wrap: anywhere; }
.wizard-stage { animation: wizard-stage-in 180ms var(--ac-ease) both; }
@keyframes wizard-stage-in { from { opacity: .6; transform: translateY(5px); } }
.wizard-stage h3, .wizard-summary h3 { margin: 0; color: var(--ac-ink); font-size: 17px; line-height: 1.45; }
.wizard-stage h3:focus-visible { outline: 2px solid var(--ac-link); outline-offset: 2px; border-radius: 4px; }
.wizard-stage h4 { color: var(--ac-ink); margin: 0 0 9px; font-size: 14px; }
.wizard-stage small, .wizard-source small { display: block; color: var(--ac-muted); font-size: 12px; line-height: 1.55; }
.wizard-status { color: var(--ac-muted); line-height: 1.6; }
.wizard-summary {
  position: sticky;
  top: 12px;
  padding: 15px;
  border: 1px solid var(--ac-glass-line);
  border-radius: 14px;
  background: linear-gradient(155deg, var(--ac-glass-face), var(--ac-surface));
  box-shadow: inset 0 1px var(--ac-glass-edge), var(--ac-glass-depth);
}
.wizard-summary h3 { display: flex; align-items: center; gap: 8px; font-size: 15px; }
.wizard-summary svg { width: 16px; height: 16px; color: var(--ac-muted); }
.wizard-summary dl { display: grid; gap: 9px; margin: 10px 0 0; }
.wizard-summary dl > div { border-top: 1px solid var(--ac-glass-line); padding-top: 9px; }
.wizard-summary dt, .wizard-plan-facts dt { color: var(--ac-muted); font-size: 12px; }
.wizard-summary dd, .wizard-plan-facts dd { margin: 4px 0 0; font-weight: 620; color: var(--ac-ink); font-variant-numeric: tabular-nums; }
.wizard-case-heading { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 8px; margin: 0 0 12px; }
.wizard-case-heading .el-button { flex: none; }
.wizard-case-controls, .run-case-picker, .wizard-dispatch > div { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px; align-items: start; }
.wizard-case-controls > div > :is(label, span) { display: block; margin-bottom: 5px; color: var(--ac-muted); font-size: 12px; }
.wizard-case-controls .el-select { width: 100%; }
.wizard-case-controls :deep(svg) { width: 16px; height: 16px; }
.run-case-picker {
  max-height: 48dvh;
  overflow: auto;
  overscroll-behavior: contain;
  align-items: stretch;
  margin-top: 10px;
  padding: 3px;
  scrollbar-gutter: stable;
}
.run-case-picker label, .wizard-frozen-cases li, .wizard-dispatch label {
  display: flex;
  gap: 9px;
  align-items: flex-start;
  padding: 10px 12px;
  border: 1px solid var(--ac-border);
  border-radius: 12px;
  background: var(--ac-glass-control);
  line-height: 1.6;
}
.run-case-picker label, .wizard-dispatch label { cursor: pointer; transition: transform 140ms var(--ac-ease); }
.run-case-picker label:has(input:checked), .wizard-dispatch label:has(input:checked) {
  border-color: var(--ac-border-hover);
  background: var(--ac-glass-hover);
  box-shadow: inset 0 0 0 1px var(--ac-glass-line);
}
.run-case-picker label:has(input:focus-visible), .wizard-dispatch label:has(input:focus-visible) { outline: 2px solid var(--ac-link); outline-offset: 1px; }
.run-case-picker label:has(input:disabled) { cursor: not-allowed; background: var(--ac-surface-soft); }
.run-case-picker label:active:not(:has(input:disabled)), .wizard-dispatch label:active { transform: scale(.985); }
.run-case-picker input, .wizard-dispatch input { flex: none; width: 16px; height: 16px; margin: 3px 0 0; accent-color: var(--el-color-primary); }
.run-case-picker strong { color: var(--ac-ink); font-weight: 620; }
.wizard-case-id { margin-block: 3px; font: 11px var(--ac-mono); }
.wizard-empty { padding: 20px; border: 1px dashed var(--ac-glass-line); border-radius: 12px; color: var(--ac-muted); text-align: center; }
.wizard-frozen-cases { list-style: none; padding: 0; display: grid; gap: 6px; }
.wizard-frozen-cases li { justify-content: space-between; }
.wizard-frozen-cases span { font-size: 12px; color: var(--ac-muted); }
.wizard-setting-card, .wizard-dispatch {
  margin: 12px 0 0;
  padding: 13px;
  min-width: 0;
  border: 1px solid var(--ac-border);
  border-radius: 13px;
  background: var(--ac-surface-soft);
}
.wizard-setting-card .run-form { margin: 0; gap: 12px; align-items: start; }
.wizard-setting-card .run-form label { min-width: 0; }
.wizard-setting-card label small[role=alert] { color: var(--ac-danger); }
.wizard-setting-card .run-form input[type=number] { width: 100%; background: var(--ac-surface); }
.wizard-dispatch legend { color: var(--ac-ink); font-weight: 650; padding: 0 5px; }
.wizard-dispatch p { margin: 9px 0 0; color: var(--ac-muted); font-size: 12px; line-height: 1.6; }
.wizard-disclosure { margin-top: 10px; }
.wizard-disclosure[open] > summary svg { transform: rotate(0); }
.wizard-disclosure summary {
  display: flex;
  align-items: center;
  gap: 6px;
  width: fit-content;
  min-height: 34px;
  padding: 5px 8px;
  border: 1px solid var(--ac-border);
  border-radius: 8px;
  background: var(--ac-glass-control);
  color: var(--ac-ink);
  cursor: pointer;
  list-style: none;
}
.wizard-disclosure summary::-webkit-details-marker { display: none; }
.wizard-disclosure summary svg { width: 14px; height: 14px; flex: none; transform: rotate(-90deg); transition: transform 160ms var(--ac-ease); }
.wizard-disclosure summary:hover { background: var(--ac-glass-hover); }
.wizard-disclosure .run-form { margin-top: 12px; }
.wizard-disclosure .workspace-json { max-height: 300px; overflow: auto; }
.wizard-source { margin: 0 0 10px; }
.wizard-selected, .wizard-pair-info {
  margin: 0; color: var(--ac-muted); font-size: 13px; line-height: 1.6; overflow-wrap: anywhere;
}
.wizard-selected { margin-top: 6px; }
.wizard-selected strong, .wizard-pair-info strong { color: var(--ac-ink); margin-inline-end: 8px; }
.wizard-pair-info { grid-column: 1 / -1; }
.wizard-pair-info strong { display: block; color: var(--ac-link); }
.wizard-plan-banner {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 13px;
  border: 1px solid color-mix(in srgb, var(--ac-warning) 35%, var(--ac-border));
  border-radius: 13px;
  background: color-mix(in srgb, var(--ac-warning) 8%, var(--ac-surface));
}
.wizard-plan-banner[data-ready=true] { border-color: color-mix(in srgb, var(--ac-success) 35%, var(--ac-border)); background: color-mix(in srgb, var(--ac-success) 8%, var(--ac-surface)); }
.wizard-plan-icon { display: grid; place-items: center; flex: none; width: 36px; height: 36px; border-radius: 10px; background: var(--ac-glass-control); color: var(--ac-warning); }
.wizard-plan-banner[data-ready=true] .wizard-plan-icon { color: var(--ac-success); }
.wizard-plan-icon svg { width: 21px; height: 21px; }
.wizard-plan-banner p { margin: 4px 0 0; color: var(--ac-muted); }
.wizard-plan-facts { display: grid; grid-template-columns: repeat(auto-fit, minmax(128px, 1fr)); gap: 7px; margin: 10px 0; }
.wizard-plan-facts > div, .wizard-blockers > li { padding: 9px 12px; border: 1px solid var(--ac-border); border-radius: 10px; background: var(--ac-surface-soft); }
.wizard-blockers { list-style: none; padding: 0; display: grid; gap: 7px; }
.wizard-blockers li { border-inline-start: 3px solid var(--ac-warning); }
.wizard-blockers p { margin: 5px 0; line-height: 1.6; }
.wizard-environment-action { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; }
.wizard-environment-action[data-worker-hint=true] { padding: 5px 9px; border: 1px solid var(--ac-glass-line); border-radius: 10px; background: var(--ac-glass-control); }
.wizard-environment-action > span { display: flex; align-items: center; gap: 4px; color: var(--ac-ink); font-weight: 600; --fox-size: 34px; }
.wizard-review h4 { margin-top: 12px; }
.wizard-preset-list { display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 8px; }
.wizard-preset-list button {
  display: grid;
  gap: 3px;
  min-height: 44px;
  padding: 9px 11px;
  text-align: left;
  border: 1px solid var(--ac-border);
  border-radius: 10px;
  background: var(--ac-surface);
  color: var(--ac-ink);
  cursor: pointer;
  font: inherit;
  transition: transform 145ms var(--ac-ease);
}
.wizard-preset-list button:hover:not(:disabled) { border-color: var(--ac-border-hover); background: var(--ac-surface-soft); }
.wizard-preset-list button:active:not(:disabled) { transform: scale(.985); }
.wizard-preset-list button:focus-visible { outline: 2px solid var(--ac-link); outline-offset: 2px; }
.wizard-preset-list button:disabled { opacity: .6; cursor: not-allowed; }
.wizard-preset-list button[aria-pressed=true] { border-color: var(--ac-link); background: var(--ac-accent-soft); }
.wizard-preset-list strong { font-size: 13px; }
.wizard-preset-list small { font-size: 11px; color: var(--ac-muted); }
.run-form .wizard-pair-option { display: flex; flex-direction: row; align-items: center; gap: 8px; align-self: end; min-height: 40px; cursor: pointer; }
.run-form .wizard-pair-option input { width: 16px; height: 16px; min-height: 0; margin: 0; accent-color: var(--ac-link); }
@media (max-width: 760px) { .run-form .wizard-pair-option { min-height: 44px; } }
.wizard-case-warning { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; margin-block: 10px; }
.wizard-case-warning p { margin: 0; overflow-wrap: anywhere; }
@media (hover: hover) and (pointer: fine) {
  .run-case-picker label:hover:not(:has(input:disabled)), .wizard-dispatch label:hover { border-color: var(--ac-border-hover); }
}
@media (max-width: 760px) {
  .wizard-layout { grid-template-columns: minmax(0, 1fr); gap: 10px; }
  .wizard-summary { position: static; padding: 10px; }
  .wizard-summary dl { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .wizard-disclosure summary, .wizard-setting-card input[type=number] { min-height: 44px; }
  .wizard-steps li { gap: 4px; padding: 6px 2px; font-size: 12px; }
  .wizard-step-number { width: 20px; height: 20px; border-radius: 6px; }
}
@media (max-width: 530px) {
  .wizard-case-controls, .run-case-picker, .wizard-dispatch > div { grid-template-columns: minmax(0, 1fr); }
  .run-case-picker { max-height: 44dvh; }
  .wizard-dispatch label { min-height: 44px; }
  .wizard-plan-facts { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .wizard-plan-facts > div { padding-inline: 6px; overflow-wrap: anywhere; }
}
@media (max-width: 360px) {
  .wizard-steps { grid-template-columns: 1fr 1fr 1.2fr; gap: 2px; }
  .wizard-steps li { padding-inline: 0; gap: 2px; }
}
@media (prefers-reduced-motion: reduce) {
  .wizard-stage { animation: none; }
  .wizard-preset-list button { transition: none; }
  .wizard-preset-list button:active:not(:disabled) { transform: none; }
  .wizard-disclosure summary svg, .run-case-picker label, .wizard-dispatch label { transition: none; }
  .run-case-picker label:active:not(:has(input:disabled)), .wizard-dispatch label:active { transform: none; }
}
</style>
