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

const props = defineProps<{ modelValue: boolean; sourceRunId?: string; action?: 'new' | 'rerun' | 'copy'; initialTargetVersionId?: number; initialCase?: { id: number; adapterType: string }; initialExternalFault?: ExternalFault }>()
const emit = defineEmits<{ 'update:modelValue': [value: boolean]; closed: [] }>()
const router = useRouter()
const visible = computed({ get: () => props.modelValue, set: value => emit('update:modelValue', value) })
interface Config { request_id: string; target_version_id: number; case_revision_ids: number[]; repetitions: number; seed: number; limits: { concurrency: number; timeout_seconds: number; max_steps: number; max_model_calls: number; max_tokens: number }; budgets: { agent_microusd: number; case_generator_microusd: 0; judge_microusd: 0 }; fault_profile_id: number | null; external_fault?: ExternalFault | null }
interface Source { target_id?: number; source_run_id: string; source_manifest_hash: string; configuration: Config; cases: { case_revision_id: number; content: { case_key: string; revision: number; category: string } }[]; gateway_modes: string[]; boundary: string }
interface Plan { plan_id: string | null; request_id: string; expires_at: string; queue_deadline: string; ready: boolean; blockers: string[]; checks: { id: string; label: string; message: string; next_step: string }[]; configuration: Config; effective_limits: Config['limits']; workflow: { dispatch: 'ready' | 'queue_only'; differences: { field: string; before: unknown; after: unknown }[] }; mode_label: string; boundary: string }
const config = ref<Config>(), source = ref<Source>(), plan = ref<Plan>(), options = ref<CaseRow[]>([]), versions = ref<VersionRow[]>([]), faults = ref<FaultRow[]>([])
const busy = ref(false), committing = ref(false), error = ref(''), step = ref(1), query = ref(''), dispatch = ref<'ready' | 'queue_only'>('ready'), now = ref(Date.now())
const stages = ['选择用例', '配置条件', '预检与确认']
const stageHeading = ref<HTMLElement>()
const budgetField = ref<HTMLInputElement>()
let generation = 0
let platformBudget = 100_000
const timer = setInterval(() => { now.value = Date.now() }, 1000)
const action = computed(() => props.action ?? 'new')
const exact = computed(() => action.value === 'rerun')
const basic = computed(() => session.identity.value?.role === 'user')
const pendingContext = ref(false)
const pending = computed(() => Boolean(workspace.pendingRun.value))
const stale = computed(() => !plan.value || now.value >= Date.parse(plan.value.expires_at))
const readyToConfirm = computed(() => plan.value?.ready && !pending.value && !stale.value)
const title = computed(() => pendingContext.value ? '查证原创建回执' : exact.value ? '按原配置再次运行' : action.value === 'copy' ? '复制并修改运行' : '新建运行')
const missingCaseIds = computed(() => config.value?.case_revision_ids.filter(id => !options.value.some(c => c.id === id)) ?? [])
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
    config.value.case_revision_ids = []
    config.value.fault_profile_id = null
    delete config.value.external_fault
  },
})
const isExternal = computed(() => domain.value.startsWith('external_http:'))
const isHosted = computed(() => domain.value.startsWith('hosted_dialogue:'))
const supportsHttpFaults = computed(() => version.value?.capabilities?.http_faults === true)
const externalFaults = computed<ExternalFault[]>(() => !supportsHttpFaults.value ? [] :
  version.value?.capabilities?.tool_faults === true ? ['response_timeout', 'tool_error'] : ['response_timeout'])
const dialogueDomains = computed(() => [...new Map(versions.value.filter(v => v.adapter_type.startsWith('external_http:') || v.adapter_type.startsWith('hosted_dialogue:')).map(v => [v.adapter_type, v])).values()])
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
  if (config.value?.external_fault === 'response_timeout') return '最后一轮发送一次，模拟平台未收到回执，保留原请求用于只读查证。'
  if (config.value?.external_fault === 'tool_error') return '最后一轮请求测试工具触发故障，通过实际轨迹确认是否发生。'
  return config.value?.fault_profile_id ? faultOptions.value.find(fault => fault.id === config.value?.fault_profile_id)?.hint || '' : '正常运行。'
})
const faultSelection = computed({
  get: () => config.value?.external_fault ?? String(config.value?.fault_profile_id ?? 'none'),
  set: value => {
    if (!config.value) return
    if (externalFaults.value.includes(value as ExternalFault)) {
      config.value.external_fault = value as ExternalFault
      config.value.fault_profile_id = null
    } else {
      delete config.value.external_fault
      config.value.fault_profile_id = value === 'none' ? null : Number(value)
    }
  },
})
const amount = computed({ get: () => (config.value?.budgets.agent_microusd ?? 0) / 1e6 * CNY_PER_USD, set: value => { if (config.value) config.value.budgets.agent_microusd = cnyToMicroUsd(Number(value)) } })
const budgetValid = computed(() => Boolean(config.value && Number.isInteger(config.value.budgets.agent_microusd) &&
  (isHosted.value ? config.value.budgets.agent_microusd === 0 : config.value.budgets.agent_microusd > 0)))
const blockers = computed(() => plan.value?.blockers.map(id => plan.value!.checks.find(c => c.id === id)).filter((x): x is Plan['checks'][number] => Boolean(x)) ?? [])
const workerHint = computed(() => assistantHintsEnabled.value && !stale.value && blockers.value.some(check => check.id === 'worker'))
function resetPlan() { if (!pending.value) { plan.value = undefined; if (step.value === 3) step.value = 2 } }
function toggle(row: CaseRow) { if (!config.value || exact.value || pending.value || !row.default_knowledge_compatible) return; const ids = config.value.case_revision_ids; config.value.case_revision_ids = ids.includes(row.id) ? ids.filter(id => id !== row.id) : [...ids, row.id].sort((a,b) => a-b) }
async function load() {
  const token = ++generation, identity = workspace.authorization.value
  busy.value = true; pendingContext.value = Boolean(workspace.pendingRun.value); error.value = ''; config.value = undefined; plan.value = undefined; source.value = undefined; step.value = 1; dispatch.value = 'ready'; options.value = []; versions.value = []; faults.value = []; query.value = ''
  platformBudget = 100_000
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
        && row.adapter_type === props.initialCase.adapterType && (row.runnable || row.review_status === 'approved')
        && row.default_knowledge_compatible)
      if (!picked) throw new Error('该用例当前不可运行，请刷新后重新选择。')
      selected = [picked]
    }
    const preselected = !original && props.initialTargetVersionId
      ? versions.value.find(v => v.id === props.initialTargetVersionId && v.compatible) : undefined
    const matchingVersion = preselected ?? versions.value.find(v => v.compatible && v.adapter_type === (selected[0]?.adapter_type ?? 'langgraph_booking'))
    if (!original && props.initialCase && !matchingVersion) throw new Error('该外部对象暂无可执行版本，请先检查连接并登记版本。')
    config.value = original ? clone(original.configuration) : { request_id: crypto.randomUUID(), target_version_id: matchingVersion?.id ?? versions.value.find(v=>v.compatible)?.id ?? 0, case_revision_ids: selected.map(c => c.id), repetitions: 1, seed: 13029, limits: { concurrency: 1, timeout_seconds: 300, max_steps: 100, max_model_calls: 20, max_tokens: 500000 }, budgets: { agent_microusd: 100_000, case_generator_microusd: 0, judge_microusd: 0 }, fault_profile_id: null }
    if (!original && isHosted.value) config.value.budgets.agent_microusd = 0
    if (original && action.value === 'copy' && props.initialExternalFault && externalFaults.value.includes(props.initialExternalFault)) {
      faultSelection.value = props.initialExternalFault
    }
    if (props.initialTargetVersionId && original && action.value === 'copy') {
      const candidate = versions.value.find(v => v.id === props.initialTargetVersionId && v.compatible && v.target_id === original.target_id)
      if (!candidate) throw new Error('关联修复版本当前不可执行，未替换来源配置。请核对源码登记与对象后再选择版本。')
      config.value.target_version_id = candidate.id
    }
    if (workspace.pendingRun.value) { const saved = workspace.pendingRun.value as unknown as { configuration: Config; plan: Plan }; config.value = clone(saved.configuration); plan.value = saved.plan; step.value = 3 }
  } catch (e) { if (token === generation) error.value = (e as Error).message }
  finally { if (token === generation) busy.value = false }
}
async function preview() {
  if (!config.value || busy.value || pending.value) return
  if (!versions.value.some(v => v.id === config.value!.target_version_id && v.compatible)) { error.value = '所选版本当前不可执行，请核对版本登记；要更换来源版本请使用复制并修改。'; return }
  if (!config.value.case_revision_ids.length) { error.value = '请至少选择一条用例。'; return }
  if (!budgetValid.value) { budgetField.value?.focus(); return }
  const token = generation, identity = workspace.authorization.value
  busy.value = true; error.value = ''
  try {
    const value = await workspacePost<Plan>('/workbench/run-plans', { configuration: config.value, action: action.value, source_run_id: props.sourceRunId ?? null, dispatch: dispatch.value }, identity)
    if (token === generation && identity === workspace.authorization.value) { plan.value = value; step.value = 3 }
  } catch (e) { if (token === generation) error.value = (e as Error).message }
  finally { if (token === generation) busy.value = false }
}
async function commit() {
  if (!config.value || !plan.value?.plan_id || committing.value || (!pending.value && stale.value)) return
  const identity = workspace.authorization.value, token = generation
  const value = clone(plan.value), configuration = clone(config.value)
  committing.value = true; error.value = ''
  workspace.pendingRun.value = { configuration, plan: value }
  try {
    const result = await workspacePost<{ run_id: string }>('/workbench/run-plans/commit', { request_id: value.request_id, plan_id: value.plan_id }, identity)
    if (identity !== workspace.authorization.value) return
    workspace.pendingRun.value = undefined
    if (token === generation) { visible.value = false; await router.push(`/runs/${result.run_id}`) }
  } catch (e) {
    if (identity !== workspace.authorization.value || token !== generation) return
    if (e instanceof WorkspaceHttpError && [400,401,403,404,409,422].includes(e.status)) { workspace.pendingRun.value = undefined; error.value = `${e.message}。未接受新的创建，请重新检查配置。` }
    else error.value = '创建结果尚未查明，原请求已保留。请点击“查证原创建回执”，不要另建请求。'
  } finally { if (token === generation) committing.value = false }
}
watch([() => props.modelValue, () => props.sourceRunId, () => props.action, () => props.initialTargetVersionId, () => props.initialCase], ([open]) => { if (open && workspace.authorization.value) void load(); else generation++ }, { immediate: true })
watch(workspace.authorization, () => { generation++; visible.value = false; config.value = undefined; source.value = undefined; plan.value = undefined; error.value = ''; committing.value = false; busy.value = false })
watch(config, resetPlan, { deep: true }); watch(dispatch, resetPlan)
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
            <p v-if="missingCaseIds.length" class="workspace-note">有 {{ missingCaseIds.length }} 条来源修订不在当前开发列表。请清空后重新选择。</p>
            <div v-if="candidates.length" class="run-case-picker" role="group" aria-label="待运行用例">
              <label v-for="row in candidates" :key="row.id">
                <input type="checkbox" :aria-label="'运行用例 ' + row.case_key" :checked="config.case_revision_ids.includes(row.id)" :disabled="!row.default_knowledge_compatible || pending" @change="toggle(row)" />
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
          <p v-if="exact" class="workspace-note">如需更改版本、费用或条件，请从原运行选择「复制并修改」。</p>
          <p v-if="!versions.some(v => v.compatible)" class="evidence-error">当前没有与源码匹配的可执行版本，请由维护者核对版本登记。</p>
          <section class="wizard-setting-card">
            <h4>对象与故障</h4>
            <div class="run-form">
              <label>对象版本<ElSelect v-model="config.target_version_id" aria-label="对象版本" :disabled="exact || pending"><ElOption v-for="v in versions" :key="v.id" :value="v.id" :disabled="!v.compatible || v.adapter_type !== domain" :label="targetDisplayName(v.target) + ' · V' + v.version_no + ' · ' + (v.compatible ? '当前可执行' : '历史源码不可用')" /></ElSelect></label>
              <label v-if="!isHosted">故障配置
                <ElSelect v-model="faultSelection" aria-label="故障配置" :aria-describedby="faultHint ? faultHintId : undefined" :disabled="exact || pending">
                  <ElOption value="none" label="无故障控制组" />
                  <ElOption v-for="fault in externalFaults" :key="fault" :value="fault" :label="externalFaultNames[fault] + ' · 故障组'" />
                  <ElOption v-for="fault in faultOptions" :key="fault.id" :value="String(fault.id)" :label="fault.label" :title="fault.reference" />
                </ElSelect>
                <small v-if="faultHint" :id="faultHintId" aria-live="polite">{{ faultHint }}</small>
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
              <label>并发上限<input v-model.number="config.limits.concurrency" aria-label="并发上限" type="number" min="1" max="5" :disabled="exact || pending || isHosted" /></label>
            </div>
            <p v-if="isHosted" class="workspace-note">由个人模型账户计费。本次单路执行，受调用、Token 和时限保护。</p>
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
            <div><dt>费用来源</dt><dd>{{ isHosted ? '个人模型账户' : formatMicroCny(config.budgets.agent_microusd) }}</dd></div>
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
            <ul v-if="plan.workflow.differences.length"><li v-for="diff in plan.workflow.differences" :key="diff.field">{{ diff.field }}：{{ diff.before }} → {{ diff.after }}</li></ul>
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
      <ElButton v-if="step === 1" type="primary" :disabled="!config?.case_revision_ids.length || busy" @click="step = 2">下一步：运行条件</ElButton>
      <ElButton v-else-if="step === 2 || (step === 3 && !pending && (stale || !plan?.ready))" type="primary" :loading="busy" @click="preview">检查环境与配置</ElButton>
      <ElButton v-else type="primary" :loading="committing" :disabled="!pending && (!plan?.ready || stale)" @click="commit">{{ pending ? '查证原创建回执' : dispatch === 'queue_only' ? '确认仅保存并排队' : '确认并创建运行' }}</ElButton>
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
.wizard-stage h3:focus { outline-offset: 2px; }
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
.wizard-plan-facts { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 7px; margin: 10px 0; }
.wizard-plan-facts > div, .wizard-blockers > li { padding: 9px 12px; border: 1px solid var(--ac-border); border-radius: 10px; background: var(--ac-surface-soft); }
.wizard-blockers { list-style: none; padding: 0; display: grid; gap: 7px; }
.wizard-blockers li { border-inline-start: 3px solid var(--ac-warning); }
.wizard-blockers p { margin: 5px 0; line-height: 1.6; }
.wizard-environment-action { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; }
.wizard-environment-action[data-worker-hint=true] { padding: 5px 9px; border: 1px solid var(--ac-glass-line); border-radius: 10px; background: var(--ac-glass-control); }
.wizard-environment-action > span { display: flex; align-items: center; gap: 4px; color: var(--ac-ink); font-weight: 600; --fox-size: 34px; }
.wizard-review h4 { margin-top: 12px; }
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
  .wizard-plan-facts > div { padding-inline: 6px; }
}
@media (prefers-reduced-motion: reduce) {
  .wizard-stage { animation: none; }
  .wizard-disclosure summary svg, .run-case-picker label, .wizard-dispatch label { transition: none; }
  .run-case-picker label:active:not(:has(input:disabled)), .wizard-dispatch label:active { transform: none; }
}
</style>
