<script setup lang="ts">
import InfoHint from '../components/InfoHint.vue'
import DefectWorkflow from '../components/DefectWorkflow.vue'
import ReductionPanel from '../components/ReductionPanel.vue'
import FaultPairComparison from '../components/FaultPairComparison.vue'
import ExternalFaultComparison from '../components/ExternalFaultComparison.vue'
import ComparisonValues from '../components/ComparisonValues.vue'
import PairedEvidence from '../components/PairedEvidence.vue'
import SampleBreakdownBar from '../components/SampleBreakdownBar.vue'
import ReportTrends from '../components/ReportTrends.vue'
import VersionChanges from '../components/VersionChanges.vue'
import RunRetrospectiveCard from '../components/RunRetrospectiveCard.vue'
import { canOperate } from '../roles'
import { comparisonBreakdowns, ruleBreakdown, taskBreakdown } from '../reportMetrics'
import { downloadRunReportHtml } from '../runReportHtml'
import { executionRuleSummary, observedAssertionValue as observed } from '../reportRules'
import { externalConditionLabel, type ExternalFaultPair, type FaultComparison } from '../types/fault-pairs'
import { useGuideSelection } from '../guidance'
import { useCopilotComparison } from '../copilot'
import { session, sessionFetch } from '../api/session'
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { resumedView, useSectionView } from '../sectionMemory'
import { useRoute, useRouter } from 'vue-router'
import { ElButton, ElCheckbox, ElDialog, ElInput, ElOption, ElSelect, ElTag } from 'element-plus'
import { Download, Refresh, Right } from '@element-plus/icons-vue'
import { moduleIcons } from '../icons'
import 'element-plus/es/components/select/style/css'
import 'element-plus/es/components/checkbox/style/css'
import { workspace, workspacePost } from '../api/workspace'
import { evidenceGet } from '../api/evidence'
import { runReadableTitle, statuses, targetDisplayName } from '../types/workbench'
import RunSearchSelect from '../components/RunSearchSelect.vue'
import { auditHints, executionRoundLabel, noRateLabel } from '../productCopy'
import { reportViews } from '../navigation'
import type { Page, RunRow, VersionRow } from '../types/workbench'
import type { Defect, ReportExport, RunComparison, RunReport, VerificationAssessment } from '../types/reports'

const route = useRoute(), router = useRouter()
const basic = computed(() => session.identity.value?.role === 'user')
const retroAllowed = computed(() => canOperate(session.identity.value?.role))
const view = computed(() => {
  const requested = route.query.tab ?? (route.query.defect ? 'defects' : 'report')
  return requested === 'compare' || (requested === 'defects' && !basic.value) ? requested : 'report'
})
const tabs = computed(() => basic.value ? reportViews.filter(item => item.id === 'report' || item.id === 'compare') : reportViews)
const focusedTab = ref('')
const previousComparison = resumedView(route.path)?.comparison
const selectedRun = ref(String(route.query.run ?? '')), rightRun = ref(String(route.query.peer ?? ''))
const comparisonMode = ref<'version' | 'fault'>(route.query.mode === 'fault' ? 'fault' : 'version'), faultComparison = ref<FaultComparison>(), externalFaultComparison = ref<ExternalFaultPair>()
const faultPair = computed(() => faultComparison.value ?? externalFaultComparison.value)
const runs = ref<RunRow[]>([]), versions = ref<VersionRow[]>([])
const report = ref<RunReport>(), comparison = ref<RunComparison>(), exports = ref<ReportExport[]>([])
const pairedEvidence = ref<InstanceType<typeof PairedEvidence>>()
useGuideSelection(() => view.value === 'report' && report.value ? { kind: 'run', id: report.value.run.run_id } : view.value === 'compare' && selectedRun.value ? { kind: 'run', id: selectedRun.value } : undefined)
useCopilotComparison(() => view.value === 'compare' && selectedRun.value && rightRun.value ? rightRun.value : undefined)
const defects = ref<Defect[]>([]), defectCursor = ref<number | null>(null), defectStatus = ref('')
const selectedDefect = ref<Defect>(), busy = ref(false), error = ref(''), notice = ref('')
watch([view, workspace.authorization], () => { error.value = ''; notice.value = '' })
watch(error, message => { if (message) notice.value = '' })
const reviewOpen = ref(false), decision = ref('confirmed'), severity = ref('medium'), note = ref(''), attestation = ref(false)
const fixedVersion = ref<number>(), verificationRun = ref(''), verificationReport = ref<RunReport>(), verificationExecution = ref('')
const previewReview = ref<Record<string, unknown>>(), expiresHours = ref(24)
const assessment = ref<VerificationAssessment>(), assessmentBusy = ref(false), assessmentError = ref('')
let assessmentSequence = 0, defectSequence = 0, verificationSequence = 0
let defectTrigger: HTMLElement | undefined
const exportPending = ref(false)
const exportRequests = new Map<string, { request_id: string; expires_hours: number }>()
let epoch = 0, searchSequence = 0
const names: Record<string, string> = { ...statuses, open: '待人工确认', confirmed: '已确认', fixed: '已关联修复', verified: '已验证', rejected: '已拒绝', rule_violation: '规则失败候选', ai_signal: 'AI辅助信号', low: '低', medium: '中', high: '高', critical: '严重', report_json: 'JSON 报告', report_markdown: 'Markdown 报告', report_bundle: '完整证据 ZIP', match: '一致', mismatch: '不一致', missing: '缺少记录', not_evaluated: '未评价', na: '不适用', fulfilled: '已达成', not_fulfilled: '未达成', unknown: '未知' }
const conditions: Record<string, string> = { target_id: '测试对象', case_hashes: '用例与预期', repetitions: '计划重复次数', seed: '随机种子', fault: '故障条件', limits: '执行限额', run_budgets: '单次运行预算', model: '模型与SDK配置', knowledge_documents: '知识修订', tool_contracts: '工具契约', trace_schema: '轨迹协议', rule_evaluator: '冻结规则评价器', observed_rule_evaluators: '实际规则评价器', relation_comparator: '关系比较器', gateway_modes: '模型调用方式', external_user_inputs: '运行中额外人工输入', frozen_target: '冻结对象版本', frozen_roles: '冻结角色配置', frozen_evaluation: '冻结评价配置', only_declared_fault: '正常组和故障组' }
const offline = computed(() => report.value?.executions.some(item => item.gateway_mode === 'offline_test_double'))
const missingKnowledge = computed(() => report.value?.knowledge.some(item => !item.available))
const metricNames: Record<string,string> = { booking_count:'有效预约数量', booking_matches:'预约字段匹配', tool_called:'工具调用', result_agrees:'回复与业务结果一致' }
const executionRows = computed(() => report.value?.executions.map(item => ({ item, rule: executionRuleSummary(item) })) ?? [])
const fixOptions = computed(() => versions.value.filter(item => item.target_id === selectedDefect.value?.target_id && item.id !== (selectedDefect.value?.origin?.version_id ?? selectedDefect.value?.occurrences?.[0]?.target_version_id)))
const regressionQuery = computed(() => {
  const defect = selectedDefect.value
  if (!defect) return {}
  const adapter = versions.value.find(item => item.target_id === defect.target_id)?.adapter_type
  const domain = adapter === 'reference_refund' ? 'refund' : adapter === 'langgraph_booking' ? 'booking' : undefined
  return { defect: defect.defect_key, target_id: String(defect.target_id), target: domain }
})
const nextDecisions = computed(() => ({ open: ['confirmed', 'rejected'], confirmed: ['fixed', 'rejected'], rejected: ['confirmed'], fixed: ['verified', 'confirmed'], verified: ['confirmed'] }[selectedDefect.value?.status ?? 'open'] ?? []))
const reportRules = computed(() => ruleBreakdown(report.value?.statistics))
const reportGoals = computed(() => taskBreakdown(report.value?.statistics))
useSectionView(() => ({
  comparison: {
    peer: rightRun.value, mode: comparisonMode.value, opened: Boolean(comparison.value || faultPair.value),
  },
}))
const comparisonMetrics = computed(() => comparison.value && comparisonBreakdowns(comparison.value))

async function perform(action: (auth: string, valid: () => boolean) => Promise<void>) {
  const generation = epoch, auth = workspace.authorization.value
  const valid = () => epoch === generation && workspace.authorization.value === auth
  busy.value = true; error.value = ''
  try { await action(auth, valid) } catch (e) { if (valid()) error.value = (e as Error).message }
  finally { if (valid()) busy.value = false }
}
async function searchRuns(query = '') {
  const sequence = ++searchSequence, auth = workspace.authorization.value
  if (!auth) return
  try {
    const value = await evidenceGet<Page<RunRow>>(`/workbench/runs?limit=50&q=${encodeURIComponent(query.slice(0,80))}`, auth)
    if (sequence === searchSequence && auth === workspace.authorization.value) runs.value = value.items
  }
  catch (e) { if (sequence === searchSequence && auth === workspace.authorization.value) error.value = (e as Error).message }
}
async function loadDefects(append = false) {
  await perform(async (auth, valid) => {
    const value = await evidenceGet<Page<Defect>>(`/defects?limit=100&cursor=${append ? defectCursor.value ?? 0 : 0}${defectStatus.value ? '&status=' + defectStatus.value : ''}`, auth)
    if (valid()) { defects.value = append ? [...defects.value, ...value.items] : value.items; defectCursor.value = value.next_cursor }
  })
}
async function loadReport() {
  const identifier = selectedRun.value
  if (!identifier) { report.value = undefined; return }
  report.value = undefined; exports.value = []; exportPending.value = exportRequests.has(identifier)
  await perform(async (auth, valid) => {
    const value = await evidenceGet<RunReport>(`/reports/runs/${identifier}`, auth)
    if (!valid() || selectedRun.value !== identifier) return
    if (route.query.run !== identifier) {
      await router.replace({ query: { ...route.query, run: identifier,
        trend: route.query.trend ? identifier : undefined, faultKind: undefined } })
    }
    if (valid() && selectedRun.value === identifier) report.value = value
  })
}
async function collect() {
  const generation = epoch
  const identifier = selectedRun.value
  await perform(async (auth, valid) => {
    const result = await workspacePost<{ items: Defect[] }>(`/reports/runs/${identifier}/defects`, {}, auth)
    if (valid()) notice.value = `已归并 ${result.items.length} 个候选；候选和默认严重度均需人工核对。`
  })
  if (epoch === generation && workspace.authorization.value) { await loadReport(); await loadDefects() }
}
async function generate() {
  const identifier = selectedRun.value
  const body = exportRequests.get(identifier) ?? { request_id: crypto.randomUUID(), expires_hours: expiresHours.value }
  exportRequests.set(identifier, body); exportPending.value = true
  await perform(async (auth, valid) => {
    const result = await workspacePost<{ items: ReportExport[] }>(`/reports/runs/${identifier}/exports`, body, auth)
    if (valid() && selectedRun.value === identifier) { exports.value = result.items; exportRequests.delete(identifier); exportPending.value = false; notice.value = '报告已冻结。后续复核不会改写这份报告；下载仍会校验权限、有效期和文件哈希。' }
  })
}
async function download(item: ReportExport) {
  await perform(async (auth, valid) => {
    const response = await sessionFetch(item.download, { headers: { Authorization: auth }, cache: 'no-store' })
    if (!response.ok) { const body = await response.json(); throw new Error(`${body.error?.message ?? '下载失败'}（HTTP ${response.status}）`) }
    const bytes = await response.arrayBuffer()
    const digest = [...new Uint8Array(await crypto.subtle.digest('SHA-256', bytes))].map(value => value.toString(16).padStart(2,'0')).join('')
    if (digest !== item.sha256 || response.headers.get('X-Content-SHA256') !== digest) throw new Error('下载字节与报告哈希不一致，已停止保存。')
    if (!valid()) return
    const url = URL.createObjectURL(new Blob([bytes], { type: response.headers.get('Content-Type') ?? '' }))
    const anchor = document.createElement('a'); anchor.href = url; anchor.download = `agentchaos-${item.artifact_id}.${item.kind === 'report_bundle' ? 'zip' : item.kind === 'report_json' ? 'json' : 'md'}`; anchor.click(); URL.revokeObjectURL(url)
  })
}
type Comparison = RunComparison | FaultComparison | ExternalFaultPair
async function fetchComparison(auth: string, mode: 'fault' | 'version', left: string, right: string) {
  const path = mode === 'fault'
    ? '/reports/fault-compare?' + new URLSearchParams({ normal: left, fault: right })
    : '/reports/compare?' + new URLSearchParams({ left, right })
  const result = await evidenceGet<Comparison>(path, auth)
  const matches = 'left_run' in result
    ? mode === 'version' && result.left_run === left && result.right_run === right
    : mode === 'fault' && result.normal_run === left && result.fault_run === right
  if (!matches) throw new Error('比较记录与所选运行不符，请重新核对。')
  return result
}
function conditionIssues(result: Comparison) {
  if ('differences' in result) return result.differences.map(externalConditionLabel)
  return result.checks.filter(check => check.status !== 'match').map(check =>
    (conditions[check.condition] ?? check.condition) + ' · ' + (names[check.status] ?? check.status))
}
const issues = ref<string[]>()
const previewFailed = ref(false)
let previewRequest: Promise<Comparison> | undefined
// Only pre-read the comparison. Reveal the report and AI controls after explicit confirmation.
watch([selectedRun, rightRun, comparisonMode, view, workspace.authorization], ([left, right, mode, tab, auth]) => {
  comparison.value = undefined; faultComparison.value = undefined; externalFaultComparison.value = undefined
  issues.value = undefined; previewFailed.value = false; previewRequest = undefined
  if (!auth || tab !== 'compare' || !left || !right || left === right) return
  const request = fetchComparison(auth, mode, left, right)
  previewRequest = request
  void request.then(result => {
    if (previewRequest !== request) return
    const changes = conditionIssues(result)
    if (!changes.length && (!result.conditions_match || ('checks' in result && !result.checks.length))) {
      changes.push('记录不足，无法确认条件一致')
    }
    issues.value = changes
  }).catch(() => {
    if (previewRequest === request) { previewFailed.value = true; previewRequest = undefined }
  })
}, { immediate: true })
async function compareRuns() {
  const left = selectedRun.value, right = rightRun.value, mode = comparisonMode.value
  if (!left || !right || left === right) return
  comparison.value = undefined; faultComparison.value = undefined; externalFaultComparison.value = undefined
  await perform(async (auth, valid) => {
    const request = previewRequest ?? fetchComparison(auth, mode, left, right)
    previewRequest = undefined
    const result = await request
    if (!valid() || view.value !== 'compare' || selectedRun.value !== left || rightRun.value !== right || comparisonMode.value !== mode) return
    if ('left_run' in result) comparison.value = result
    else if ('differences' in result) externalFaultComparison.value = result
    else faultComparison.value = result
  })
}
async function openDefect(value: Pick<Defect, 'defect_key'>, event?: MouseEvent) {
  notice.value = ''
  defectTrigger = event?.currentTarget instanceof HTMLElement ? event.currentTarget : undefined
  const sequence = ++defectSequence
  assessmentSequence++; assessment.value = undefined; assessmentError.value = ''
  reviewOpen.value = false
  await perform(async (auth, valid) => {
    const result = await evidenceGet<Defect>(`/defects/${value.defect_key}`, auth)
    if (valid() && sequence === defectSequence) { selectedDefect.value = result; decision.value = ({ open: 'confirmed', confirmed: 'fixed', rejected: 'confirmed', fixed: 'verified', verified: 'confirmed' } as Record<string,string>)[result.status] ?? 'confirmed'; severity.value = result.severity; note.value = ''; attestation.value = false; previewReview.value = undefined; fixedVersion.value = result.fixed_version_id ?? undefined; verificationRun.value = ''; verificationExecution.value = ''; verificationReport.value = undefined; reviewOpen.value = true }
  })
}
async function loadVerification() {
  const sequence = ++verificationSequence, run = verificationRun.value, key = selectedDefect.value?.defect_key
  verificationReport.value = undefined; verificationExecution.value = ''; assessment.value = undefined
  if (!run) return
  await perform(async (auth, valid) => {
    const result = await evidenceGet<RunReport>(`/reports/runs/${run}`, auth)
    if (valid() && sequence === verificationSequence && run === verificationRun.value && key === selectedDefect.value?.defect_key && reviewOpen.value) verificationReport.value = result
  })
}
async function checkVerification() {
  const sequence = ++assessmentSequence, key = selectedDefect.value?.defect_key, revision = selectedDefect.value?.revision_hash
  const execution = verificationExecution.value, version = fixedVersion.value, auth = workspace.authorization.value, generation = epoch
  assessment.value = undefined; assessmentError.value = ''; assessmentBusy.value = false
  if (!reviewOpen.value || !key || !execution || !version || decision.value !== 'verified') return
  const valid = () => sequence === assessmentSequence && generation === epoch && auth === workspace.authorization.value && reviewOpen.value && selectedDefect.value?.defect_key === key && verificationExecution.value === execution && fixedVersion.value === version && decision.value === 'verified'
  assessmentBusy.value = true
  try {
    const result = await evidenceGet<VerificationAssessment>(`/defects/${encodeURIComponent(key)}/verification?execution_id=${execution}&fixed_version_id=${version}`, auth)
    if (valid()) { if (result.defect_revision_hash !== revision) assessmentError.value = '缺陷已更新，请关闭后重新读取。'; else assessment.value = result }
  } catch (e) { if (valid()) assessmentError.value = (e as Error).message }
  finally { if (valid()) assessmentBusy.value = false }
}
watch([verificationExecution, fixedVersion, decision, reviewOpen], () => { void checkVerification() })
watch(fixedVersion, () => { verificationSequence++; verificationRun.value = ''; verificationReport.value = undefined; verificationExecution.value = ''; previewReview.value = undefined })
watch(reviewOpen, open => { if (!open) { verificationSequence++; assessmentSequence++; assessment.value = undefined; assessmentBusy.value = false } })
function preview() {
  if (!selectedDefect.value || !note.value.trim() || !attestation.value || (decision.value === 'verified' && (!assessment.value?.eligible || assessmentBusy.value))) return
  previewReview.value = { request_id: crypto.randomUUID(), expected_hash: selectedDefect.value.revision_hash, decision: decision.value, severity: severity.value, note: note.value.trim(), human_attestation: true,
    ...(['fixed','verified'].includes(decision.value) ? { fixed_version_id: fixedVersion.value } : {}), ...(decision.value === 'verified' ? { verification_execution_id: verificationExecution.value } : {}) }
}
async function saveReview() {
  const generation = epoch, key = selectedDefect.value?.defect_key, body = previewReview.value
  if (!key || !body) return
  await perform(async (auth, valid) => { await workspacePost(`/defects/${key}/reviews`, body, auth); if (valid()) { reviewOpen.value = false; notice.value = '人工复核已另存。原规则、AI结果和业务事实保持原记录。' } })
  if (generation !== epoch || reviewOpen.value || !workspace.authorization.value) return
  report.value = undefined
  await loadDefects()
  if (generation === epoch && view.value === 'report' && selectedRun.value && !error.value) await loadReport()
}
function tab(value: string) {
  if (value === 'research') { void router.push('/reports/research'); return }
  void router.replace({ query: { ...route.query, tab: value } })
}
function tabKey(event: KeyboardEvent) {
  const buttons = Array.from((event.currentTarget as HTMLElement).querySelectorAll<HTMLButtonElement>('[role=tab]'))
  const index = buttons.indexOf(event.target as HTMLButtonElement)
  if (index < 0) return
  const destinations: Record<string, number> = { Home: 0, End: buttons.length - 1, ArrowLeft: (index - 1 + buttons.length) % buttons.length, ArrowRight: (index + 1) % buttons.length }
  const button = buttons[destinations[event.key] ?? -1]
  if (button) { event.preventDefault(); button.focus() }
}
function leaveTabs(event: FocusEvent) {
  if (!(event.relatedTarget instanceof Node) || !(event.currentTarget as HTMLElement).contains(event.relatedTarget)) focusedTab.value = ''
}
function restoreDefectFocus() {
  if (defectTrigger?.isConnected) defectTrigger.focus({ preventScroll: true })
  defectTrigger = undefined
}
watch(workspace.authorization, async auth => {
  const generation = ++epoch
  defectSequence++; verificationSequence++; assessmentSequence++; assessment.value = undefined; assessmentError.value = ''; assessmentBusy.value = false; busy.value = false
  searchSequence++; report.value = undefined; comparison.value = undefined; faultComparison.value = undefined; externalFaultComparison.value = undefined; defects.value = []; exports.value = []; reviewOpen.value = false; exportRequests.clear(); exportPending.value = false; selectedDefect.value = undefined; verificationReport.value = undefined; previewReview.value = undefined; note.value = ''; attestation.value = false; runs.value = []; versions.value = []
  if (!auth) return
  await searchRuns()
  if (epoch !== generation || workspace.authorization.value !== auth) return
  if (!basic.value) await perform(async (header, valid) => {
    let cursor = 0
    const items: VersionRow[] = []
    while (true) {
      const value = await evidenceGet<Page<VersionRow>>(`/workbench/versions?limit=50&cursor=${cursor}`, header)
      if (!valid()) return
      items.push(...value.items)
      if (!value.has_more || value.next_cursor === null) break
      cursor = value.next_cursor
    }
    versions.value = items
  })
  if (epoch !== generation || workspace.authorization.value !== auth) return
  if (!selectedRun.value) selectedRun.value = runs.value.find(item => ['completed','cancelled','failed'].includes(item.status))?.run_id ?? ''
  if (selectedRun.value && view.value !== 'defects') await loadReport()
  if (epoch !== generation || workspace.authorization.value !== auth) return
  if (previousComparison?.opened && view.value === 'compare' && previousComparison.peer === rightRun.value &&
      previousComparison.mode === comparisonMode.value) await compareRuns()
  if (basic.value) return
  await loadDefects()
  if (generation === epoch && workspace.authorization.value === auth && typeof route.query.defect === 'string') await openDefect({defect_key:route.query.defect})
}, { immediate: true })
watch([() => route.query.run, view], ([value, current], [, previous]) => {
  const changed = Boolean(value && value !== selectedRun.value)
  if (changed) selectedRun.value = String(value)
  if (current === 'defects' || !workspace.authorization.value) return
  if (changed || (previous === 'defects' && selectedRun.value !== report.value?.run.run_id)) void loadReport()
})
watch(() => route.query.peer, value => { if (typeof value === 'string') rightRun.value = value })
watch(() => route.query.mode, value => { if (value === 'version' || value === 'fault') comparisonMode.value = value })
watch(() => route.query.defect, value => { defectSequence++; reviewOpen.value = false; if (!basic.value && typeof value === 'string' && workspace.authorization.value) void openDefect({defect_key:value}) })
onBeforeUnmount(() => { epoch++; searchSequence++; defectSequence++; verificationSequence++; assessmentSequence++; exportRequests.clear() })
</script>

<template>
  <section class="reports-page workspace-page quality-page quality-panel">
    <header class="quality-heading">
      <div class="quality-title"><span class="quality-glyph"><component :is="basic ? moduleIcons.report : moduleIcons.reports" aria-hidden="true" /></span><h1>{{ basic ? '运行报告' : '缺陷与报告' }}</h1></div>
      <RouterLink class="ac-action" to="/workbench"><component :is="moduleIcons.workbench" aria-hidden="true" />打开测试工作台</RouterLink>
    </header>

    <template v-if="workspace.authorization.value">
      <div class="report-tabs quality-view-nav" role="tablist" aria-label="报告视图" @keydown="tabKey" @focusout="leaveTabs">
        <button v-for="item in tabs" :id="'report-tab-' + item.id" :key="item.id" type="button" role="tab"
          :aria-selected="view === item.id" :aria-controls="item.id === 'research' ? undefined : 'report-view-panel'"
          :tabindex="(focusedTab || view) === item.id ? 0 : -1" @focus="focusedTab = item.id" @click="tab(item.id)">
          <component :is="item.icon" aria-hidden="true" />{{ item.label }}
        </button>
      </div>
      <div id="report-view-panel" class="report-view-panel" role="tabpanel" :aria-labelledby="'report-tab-' + view">
        <p v-if="error" role="alert" class="evidence-error">{{ error }}<span v-if="exportPending"> 原导出标识已保留，再次点击将重试同一请求。</span></p>
        <p v-if="notice" role="status" class="report-notice">{{ notice }}</p>

        <section v-if="view !== 'defects'" class="report-selection quality-toolbar" :aria-label="view === 'compare' ? '运行比较配置' : '查找运行报告'">
          <div v-if="view === 'compare'" class="report-compare-mode" role="group" aria-label="比较方式">
            <button type="button" :aria-pressed="comparisonMode === 'version'" :disabled="busy" @click="comparisonMode = 'version'">版本比较</button>
            <button type="button" :aria-pressed="comparisonMode === 'fault'" :disabled="busy" @click="comparisonMode = 'fault'">正常／故障对照</button>
          </div>
          <label>
            <span>{{ view !== 'compare' ? '选择运行' : comparisonMode === 'fault' ? '正常运行' : '基准运行' }}
              <code v-if="view === 'compare' && selectedRun" :title="selectedRun">{{ selectedRun.slice(0, 8) }}</code>
            </span>
            <ElSelect v-model="selectedRun" aria-label="选择报告运行" popper-class="report-run-dropdown" :fit-input-width="true" placeholder="按对象、用例、故障或 UUID 搜索运行" filterable remote :remote-method="searchRuns" :disabled="busy" @change="loadReport">
              <ElOption v-for="item in runs" :key="item.run_id" :value="item.run_id" :label="(runReadableTitle(item) || item.run_id.slice(0,8)) + ' · ' + (names[item.status] ?? item.status) + ' · 版本ID ' + item.target_version_id" :disabled="!['completed','cancelled','failed'].includes(item.status)">
                <span class="report-run-option"><span class="report-run-name" :title="runReadableTitle(item)">{{ runReadableTitle(item) || item.run_id }}</span><small>{{ item.run_id }} · {{ names[item.status] ?? item.status }} · 版本 ID {{ item.target_version_id }}</small></span>
              </ElOption>
            </ElSelect>
          </label>
          <template v-if="view === 'compare'">
            <label>
              <span>{{ comparisonMode === 'fault' ? '故障运行' : '对比运行' }}
                <code v-if="rightRun" :title="rightRun">{{ rightRun.slice(0, 8) }}</code>
              </span>
              <ElSelect v-model="rightRun" aria-label="选择对比运行" popper-class="report-run-dropdown" :fit-input-width="true" filterable remote :remote-method="searchRuns" placeholder="按对象、用例、故障或 UUID 搜索" :disabled="busy">
                <ElOption v-for="item in runs" :key="item.run_id" :value="item.run_id" :label="(runReadableTitle(item) || item.run_id.slice(0,8)) + ' · 版本ID ' + item.target_version_id" :disabled="!['completed','cancelled','failed'].includes(item.status)">
                  <span class="report-run-option"><span class="report-run-name" :title="runReadableTitle(item)">{{ runReadableTitle(item) || item.run_id }}</span><small>{{ item.run_id }} · {{ names[item.status] ?? item.status }} · 版本 ID {{ item.target_version_id }}</small></span>
                </ElOption>
              </ElSelect>
            </label>
            <ElButton type="primary" :disabled="busy || !selectedRun || !rightRun || selectedRun === rightRun" @click="compareRuns">核对比较条件</ElButton>
          </template>
          <template v-else>
            <ElButton class="ac-action" :icon="Refresh" :disabled="busy || !selectedRun" @click="loadReport">刷新报告</ElButton>
            <InfoHint label="查找报告" text="可按对象名称、用例编号、故障类型或完整 UUID 查找更早的报告。导出保存当前快照。" />
          </template>
        </section>
        <p v-if="busy" class="workspace-loading" role="status">正在读取或保存实际记录…</p>

        <template v-if="view === 'report'">
          <div v-if="!selectedRun && !busy && !error" class="quality-empty">
            <h2>还没有可生成报告的运行</h2><p>运行结束后，可在这里查看结果并导出报告。</p><RouterLink class="ac-action" to="/workbench">前往测试工作台 <Right aria-hidden="true" /></RouterLink>
          </div>
          <template v-if="report">
            <p v-if="offline" class="offline-notice">离线模型控制记录，适用于核对平台流程。</p>
            <div class="report-brief quality-section-heading">
              <div>
                <div class="heading-with-info">
                  <h2>{{ report.target ? targetDisplayName(report.target.name) : '运行结果' }}</h2>
                  <InfoHint label="有效样本" :text="auditHints.effectiveSample" />
                </div>
                <p v-if="report.target"><code>{{ report.run.run_id.slice(0, 8) }}</code> · 修订 {{ report.target.version_no }} · 版本 ID {{ report.target.version_id }}</p>
              </div>
              <ElTag v-if="report.run.status" effect="plain" :type="report.run.status === 'failed' ? 'danger' : 'info'">{{ names[report.run.status] ?? report.run.status }}</ElTag>
            </div>
            <div class="report-summary quality-metrics" aria-label="报告摘要">
              <div><small>计划执行 / 覆盖用例</small><strong>{{ report.statistics.planned_executions }} <span>/ {{ report.statistics.unique_cases }}</span></strong></div>
              <div>
                <small>规则通过 / 有效样本</small>
                <strong v-if="reportRules">{{ reportRules.passed }} <span>/ {{ reportRules.effective }}</span></strong>
                <strong v-else>—</strong>
                <small class="metric-description">{{ !reportRules ? '统计记录待核对' : reportRules.ratePct === null ? noRateLabel('通过率') : `通过率 ${reportRules.ratePct.toFixed(1)}%` }}</small>
              </div>
              <div>
                <small>任务达成 / 有效样本</small>
                <strong v-if="reportGoals">{{ reportGoals.passed }} <span>/ {{ reportGoals.effective }}</span></strong>
                <strong v-else>—</strong>
                <small class="metric-description">{{ !reportGoals ? '统计记录待核对' : reportGoals.ratePct === null ? noRateLabel('达成率') : `达成率 ${reportGoals.ratePct.toFixed(1)}%` }}</small>
              </div>
              <div><small>轨迹事件</small><strong>{{ report.source_event_count }}</strong><small class="metric-description">累计尝试 {{ report.statistics.attempts_including_recovery }} 次（含恢复）</small></div>
            </div>

            <div class="report-breakdown-grid" role="group" aria-label="运行样本分布">
              <SampleBreakdownBar title="规则判定分布" :breakdown="reportRules" />
              <SampleBreakdownBar title="任务目标分布" :breakdown="reportGoals" rate-label="达成率" passed-label="已达成" failed-label="未达成" uncertain-label="未知／缺证据" excluded-label="安全降级／排除" />
            </div>
            <ReportTrends v-if="report.target" :key="report.run.run_id" :run-id="report.run.run_id" :target-id="report.target.target_id" />
            <RunRetrospectiveCard v-if="retroAllowed" scope="run" :run-id="report.run.run_id" />
            <div class="report-results-layout">
              <section class="report-data-card quality-surface" aria-label="执行记录">
                <div class="report-card-heading quality-section-heading"><h2>执行记录</h2><small>{{ report.executions.length }} 条</small></div>
                <div v-if="report.executions.length" class="table-scroll report-table-scroll">
                  <table class="workspace-table report-executions" role="table" aria-label="报告执行记录">
                    <thead role="rowgroup"><tr role="row"><th scope="col" role="columnheader">用例与执行</th><th scope="col" role="columnheader">状态</th><th scope="col" role="columnheader">证据完整性</th><th scope="col" role="columnheader">规则结论</th><th scope="col" role="columnheader">原始依据</th></tr></thead>
                    <tbody role="rowgroup">
                      <tr v-for="{ item, rule } in executionRows" :key="item.execution_id" role="row">
                        <td role="cell"><strong>{{ item.case_key }}</strong><small :title="item.execution_id">{{ item.execution_id.slice(0, 8) }} · {{ executionRoundLabel(item.repeat_no, item.attempt) }}</small></td>
                        <td role="cell"><span class="report-mobile-label">执行状态</span>{{ names[item.status] ?? item.status }}</td>
                        <td role="cell">
                          <span class="report-mobile-label">证据完整性</span>
                          <span v-if="item.evidence_integrity.complete" class="report-evidence-complete">完整</span>
                          <details v-else-if="item.evidence_integrity.issues.length || item.evidence_integrity.errors.length" class="report-evidence-gap">
                            <summary>存在缺口 · {{ item.evidence_integrity.issues.length + item.evidence_integrity.errors.length }} 项</summary>
                            <ul><li v-for="(reason, index) in [...item.evidence_integrity.issues, ...item.evidence_integrity.errors]" :key="index">{{ reason }}</li></ul>
                          </details>
                          <span v-else class="report-evidence-gap">存在缺口</span>
                        </td>
                        <td class="report-rule-cell" role="cell">
                          <span class="report-mobile-label">规则结论</span>
                          <strong>{{ rule.text }}</strong>
                          <small v-if="rule.detail">{{ rule.detail }}</small>
                        </td>
                        <td role="cell"><RouterLink class="ac-action" :to="'/runs/' + report.run.run_id + '?view=assertions&execution=' + item.execution_id">查看断言与业务快照 →</RouterLink></td>
                      </tr>
                    </tbody>
                  </table>
                </div>
                <p v-else class="report-empty-executions">这次运行暂无执行记录。</p>
                <div v-if="!basic" class="report-actions">
                  <ElButton class="ac-action" :disabled="busy" @click="collect">提取疑似缺陷</ElButton>
                  <ElButton v-for="item in report.defects" :key="item.defect_key" :disabled="busy" @click="openDefect(item, $event)">查看疑似缺陷 · {{ item.defect_key.slice(0,12) }}</ElButton>
                  <InfoHint label="疑似缺陷" :text="auditHints.defectCandidates" />
                </div>
              </section>

              <section class="report-export-panel quality-surface" aria-label="报告导出">
                <header class="heading-with-info"><Download aria-hidden="true" /><h2>报告导出</h2><InfoHint label="证据包内容" text="含原始判定、SQL快照、冻结配置与知识、事件及SHA256清单。ZIP中的verify.py可离线核对清单。" /></header>
                <p v-if="missingKnowledge" class="report-export-blocked">冻结知识缺失或哈希不符。核对来源后才能导出完整证据包。</p>
                <div class="report-export-controls">
                  <label>下载有效期
                    <ElSelect v-model="expiresHours" aria-label="报告有效期" :disabled="busy || exportPending"><ElOption :value="1" label="1小时" /><ElOption :value="24" label="24小时" /><ElOption :value="168" label="7天" /></ElSelect>
                  </label>
                  <ElButton type="primary" :disabled="busy || missingKnowledge" @click="generate">{{ exportPending ? '按原请求重试导出' : '生成报告与证据包' }}</ElButton>
                  <ElButton class="ac-action" :icon="Download" :disabled="busy" @click="downloadRunReportHtml(report)">下载独立 HTML 报告</ElButton>
                </div>
                <ul v-if="exports.length" class="report-downloads">
                  <li v-for="item in exports" :key="item.artifact_id">
                    <ElButton class="ac-action" :icon="Download" :disabled="busy" @click="download(item)">下载{{ names[item.kind] }}</ElButton>
                    <div><small>{{ item.bytes.toLocaleString() }} 字节 · 有效至 {{ item.expires_at }}</small><code>{{ item.sha256 }}</code></div>
                  </li>
                </ul>
              </section>
            </div>
            <details class="report-details quality-disclosure"><summary>技术与审计详情（完整来源、分母排除项与版本指纹）</summary><pre class="workspace-json" tabindex="0">{{ JSON.stringify(report, null, 2) }}</pre></details>
          </template>
        </template>

        <template v-if="!basic && view === 'defects'">
          <div class="report-defect-toolbar quality-toolbar">
            <label>缺陷状态
              <ElSelect v-model="defectStatus" aria-label="缺陷状态筛选" placeholder="全部状态" clearable @change="loadDefects(false)">
                <ElOption v-for="value in ['open','confirmed','rejected','fixed','verified']" :key="value" :value="value" :label="names[value]" />
              </ElSelect>
            </label>
            <ElButton class="ac-action" :icon="Refresh" :disabled="busy" @click="loadDefects(false)">刷新缺陷</ElButton>
            <InfoHint label="缺陷状态" text="提取生成的疑似缺陷需经人工核对后确认，复核决定单独保存。" />
          </div>
          <div v-if="!defects.length && !busy && !error" class="quality-empty">
            <h2>{{ defectStatus ? '所选状态下暂无缺陷' : '当前没有缺陷记录' }}</h2>
            <p>{{ defectStatus ? '可清除状态筛选查看其他缺陷。' : '可在已有运行报告中提取疑似缺陷。' }}</p>
            <ElButton v-if="defectStatus" class="ac-action" @click="defectStatus = ''; loadDefects(false)">清除状态筛选</ElButton>
            <ElButton v-else class="ac-action" @click="tab('report')">查看运行报告 <Right aria-hidden="true" /></ElButton>
          </div>
          <section v-if="defects.length" class="report-data-card quality-surface" aria-label="缺陷记录">
            <div class="report-card-heading quality-section-heading"><h2>缺陷记录</h2><small>已读取 {{ defects.length }} 项</small></div>
            <div class="report-defect-list">
              <button v-for="item in defects" :key="item.defect_key" :disabled="busy" @click="openDefect(item, $event)">
                <div>
                  <strong>{{ item.origin?.case_key ?? names[item.category] }}</strong>
                  <code>{{ item.defect_key }}</code>
                  <small>{{ names[item.category] }} · 严重度 {{ names[item.severity] }}{{ item.status === 'open' ? '（待复核默认值）' : '' }}</small>
                </div>
                <ElTag effect="plain" :type="item.status === 'verified' ? 'success' : item.status === 'open' ? 'warning' : 'info'">{{ names[item.status] }}</ElTag>
                <span class="ac-action-mark" aria-hidden="true"><Right /></span>
              </button>
            </div>
          </section>
          <ElButton v-if="defectCursor" class="ac-action report-more" :disabled="busy" @click="loadDefects(true)">读取更多缺陷</ElButton>
        </template>

        <template v-if="view === 'compare'">
          <div v-if="!comparison && !faultComparison && !externalFaultComparison && !busy && !error" class="quality-empty">
            <template v-if="!selectedRun || !rightRun">
              <h2>{{ comparisonMode === 'fault' ? '选择正常运行与故障运行' : '选择两次运行' }}</h2>
              <p>选好后自动检查用例、种子与评估条件。</p>
            </template>
            <div v-else aria-label="比较条件预览" role="status">
              <h2 v-if="selectedRun === rightRun">请选择两次不同的运行</h2>
              <p v-else-if="previewFailed">暂时无法读取比较条件，点击「核对比较条件」重试。</p>
              <p v-else-if="!issues">正在核对两组条件…</p>
              <template v-else-if="issues.length">
                <h2>有 {{ issues.length }} 项条件需核对</h2>
                <ul class="report-condition-issues">
                  <li v-for="issue in issues" :key="issue">{{ issue }}</li>
                </ul>
              </template>
              <h2 v-else>两组条件一致，可查看对照结果</h2>
            </div>
          </div>
          <ExternalFaultComparison v-if="externalFaultComparison" :value="externalFaultComparison" />
          <FaultPairComparison v-if="faultComparison" :value="faultComparison" />
          <RunRetrospectiveCard
            v-if="retroAllowed && faultPair"
            scope="compare"
            :left-run-id="faultPair.normal_run"
            :right-run-id="faultPair.fault_run"
            compare-mode="fault"
          />
          <template v-if="comparison && comparisonMetrics">
            <div class="report-comparison-status" :data-match="comparisonMetrics.conditionsMatch" role="status">
              <div class="report-comparison-status-head">
                <h2>{{ comparisonMetrics.conditionsMatch ? '记录中的对比条件一致' : '不能作为同条件对照' }}</h2>
                <span v-if="comparisonMetrics.delta" class="report-comparison-delta" :data-tone="comparisonMetrics.delta.tone" aria-label="同条件有效通过率变化">{{ comparison.versions ? '按两侧各自有效样本计算的通过率变化' : '有效通过率变化' }} {{ comparisonMetrics.delta.text }}</span>
              </div>
              <p>{{ comparisonMetrics.note }}</p>
            </div>
            <VersionChanges v-if="comparison.versions" :value="comparison" />
            <div class="report-comparison-counts" role="group" aria-label="两侧样本构成">
              <SampleBreakdownBar title="左侧样本构成" :breakdown="comparisonMetrics.left" />
              <SampleBreakdownBar title="右侧样本构成" :breakdown="comparisonMetrics.right" />
            </div>
            <RunRetrospectiveCard
              v-if="retroAllowed"
              scope="compare"
              :left-run-id="comparison.left_run"
              :right-run-id="comparison.right_run"
              compare-mode="version"
            />
            <section class="report-data-card quality-surface" aria-label="比较条件">
              <div class="report-card-heading quality-section-heading"><h2>条件核对</h2><small>{{ comparison.checks.length }} 项</small></div>
              <div class="table-scroll report-table-scroll">
                <table class="workspace-table report-slim-table">
                  <thead><tr><th>条件</th><th>核对</th><th>左右记录</th></tr></thead>
                  <tbody><tr v-for="item in comparison.checks" :key="item.condition">
                    <td>{{ conditions[item.condition] ?? item.condition }}</td><td><ElTag effect="plain" :type="item.status === 'match' ? 'success' : 'warning'">{{ names[item.status] }}</ElTag></td>
                    <td><ComparisonValues :label="conditions[item.condition] ?? item.condition" :left="item.left" :right="item.right" :left-run="comparison.left_run" :right-run="comparison.right_run" /></td>
                  </tr></tbody>
                </table>
              </div>
            </section>
            <section class="report-data-card quality-surface report-paired-table" aria-label="配对执行">
              <div class="report-card-heading quality-section-heading"><h2>配对执行</h2><small>{{ comparison.paired_executions.length }} 组</small></div>
              <div v-if="comparison.paired_executions.length" class="table-scroll report-table-scroll">
                <table class="workspace-table">
                  <thead><tr><th>用例 / 轮次</th><th>左侧规则结果</th><th>右侧规则结果</th><th>执行证据</th></tr></thead>
                  <tbody><tr v-for="item in comparison.paired_executions" :key="item.left_execution">
                    <td>{{ item.case_key }} · 第 {{ item.repeat_no }} 轮</td>
                    <td v-for="side in (['left','right'] as const)" :key="side" :data-rule="item[`${side}_rule`]">{{ names[item[`${side}_rule`]] ?? item[`${side}_rule`] }}</td>
                    <td class="report-pair-actions">
                      <button type="button" class="ac-action" aria-haspopup="dialog" @click="pairedEvidence?.show(item, 'left')">左侧证据</button>
                      <button type="button" class="ac-action" aria-haspopup="dialog" @click="pairedEvidence?.show(item, 'right')">右侧证据</button>
                    </td>
                  </tr></tbody>
                </table>
              </div>
              <p v-else class="report-empty-executions">没有可配对的执行记录。</p>
              <PairedEvidence ref="pairedEvidence" :comparison="comparison" :report="report" :labels="names" @recompare="compareRuns" />
            </section>
            <details class="report-details quality-disclosure">
              <summary>技术与审计详情（配对执行、排除项与目标版本变化）</summary>
              <p class="workspace-note">对照覆盖目标版本整体变化。因果归因和统计显著性需要独立实验。</p>
              <pre class="workspace-json" tabindex="0">{{ JSON.stringify(comparison, null, 2) }}</pre>
            </details>
          </template>
        </template>
      </div>
    </template>

    <ElDialog v-model="reviewOpen" title="复核缺陷与原始证据" class="report-review-dialog ac-inspect-dialog" modal-class="ac-inspect-overlay"
      width="min(1080px,94vw)" append-to-body :close-on-click-modal="false" :close-on-press-escape="!busy" :show-close="!busy" @closed="restoreDefectFocus">
      <div v-if="selectedDefect" class="report-review-content quality-panel">
        <header class="report-review-header">
          <div><h2>{{ names[selectedDefect.category] }}</h2><code>{{ selectedDefect.defect_key }}</code></div>
          <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
            <RouterLink v-if="retroAllowed" class="ac-action" :to="{ path: '/cases', query: regressionQuery }">基于此缺陷生成回归用例 <Right aria-hidden="true" /></RouterLink>
            <ElTag effect="plain" :type="selectedDefect.status === 'verified' ? 'success' : selectedDefect.status === 'open' ? 'warning' : 'info'">{{ names[selectedDefect.status] }}</ElTag>
          </div>
        </header>
        <DefectWorkflow :defect="selectedDefect" :fixed-version="fixedVersion" :assessment="assessment" :checking="assessmentBusy" :error="assessmentError" />
        <div v-for="item in selectedDefect.occurrences" :key="item.assertion.id" class="report-occurrence quality-surface">
          <header>
            <strong>{{ metricNames[item.assertion.metric] ?? item.assertion.key }} · {{ names[item.assertion.verdict] }}</strong>
            <RouterLink class="ac-action" :to="'/runs/' + item.run_id + '?view=assertions&execution=' + item.execution_id" @click="reviewOpen = false">打开原执行证据 <Right aria-hidden="true" /></RouterLink>
          </header>
          <div class="report-assertion-values">
            <section><small>预期</small><pre tabindex="0">{{ JSON.stringify(item.assertion.expected, null, 2) }}</pre></section>
            <section><small>实际</small><pre tabindex="0">{{ JSON.stringify(observed(item.assertion.actual), null, 2) }}</pre></section>
          </div>
          <p class="workspace-note">{{ item.assertion.reason }}</p>
          <details class="quality-disclosure"><summary>原始断言、评价器与证据引用</summary><pre class="workspace-json" tabindex="0">{{ JSON.stringify(item.assertion, null, 2) }}</pre></details>
        </div>
        <details class="quality-disclosure"><summary>完整复核记录</summary><pre class="workspace-json" tabindex="0">{{ JSON.stringify(selectedDefect.reviews, null, 2) }}</pre></details>
        <ReductionPanel v-if="selectedDefect.category === 'rule_violation'" :key="selectedDefect.defect_key" :defect-key="selectedDefect.defect_key" />

        <section v-if="!previewReview" class="report-review-card quality-surface" aria-label="填写复核决定">
          <div class="quality-section-heading"><h2>填写复核决定</h2></div>
          <div class="report-review-form">
            <label>复核决定<ElSelect v-model="decision" aria-label="缺陷复核决定"><ElOption v-for="value in nextDecisions" :key="value" :value="value" :label="names[value]" :disabled="value === 'verified' && selectedDefect.category !== 'rule_violation'" /></ElSelect></label>
            <label>严重度<ElSelect v-model="severity" aria-label="缺陷严重度"><ElOption v-for="value in ['low','medium','high','critical']" :key="value" :value="value" :label="names[value]" /></ElSelect></label>
            <label v-if="['fixed','verified'].includes(decision)" class="report-form-wide">关联修复版本<ElSelect v-model="fixedVersion" aria-label="关联修复版本" placeholder="选择同对象的另一版本"><ElOption v-for="item in fixOptions" :key="item.id" :value="item.id" :label="'修订 ' + item.version_no + ' · 版本ID ' + item.id" /></ElSelect></label>
            <template v-if="decision === 'verified'">
              <div class="report-form-wide report-verification-run"><span>实际验证运行</span><RunSearchSelect v-model="verificationRun" label="修复验证运行" terminal :target-version-id="fixedVersion" :disabled="!fixedVersion" @change="loadVerification" /></div>
              <label class="report-form-wide">待核对的复测执行<ElSelect v-model="verificationExecution" aria-label="修复验证执行"><ElOption v-for="item in verificationReport?.executions ?? []" :key="item.execution_id" :value="item.execution_id" :label="item.case_key + ' · ' + (names[item.status] ?? item.status) + ' · ' + item.execution_id.slice(0,8)" /></ElSelect></label>
            </template>
            <label class="report-form-wide">复核依据<ElInput v-model="note" aria-label="缺陷复核依据" type="textarea" :rows="3" :maxlength="4000" placeholder="说明依据、误报原因或修复验证的证据。" /></label>
            <ElCheckbox v-model="attestation" class="report-form-wide" aria-label="确认已人工查看证据">我已人工查看原始判定与证据，确认以上复核决定。</ElCheckbox>
          </div>
        </section>
        <section v-else class="report-review-card quality-surface" aria-label="核对复核内容">
          <div class="quality-section-heading"><h2>核对复核内容</h2></div>
          <p class="workspace-note">确认后将永久另存本次人工复核，并更新缺陷状态。</p>
          <pre class="workspace-json" aria-label="即将保存的缺陷复核" tabindex="0">{{ JSON.stringify(previewReview, null, 2) }}</pre>
        </section>
        <p v-if="error" role="alert" class="evidence-error">{{ error }} 原复核请求保留。状态冲突时请关闭后重新读取。</p>
      </div>
      <template #footer>
        <ElButton :disabled="busy" @click="reviewOpen = false">返回查看</ElButton>
        <ElButton v-if="!previewReview" type="primary" :disabled="busy || !note.trim() || !attestation || (['fixed','verified'].includes(decision) && !fixedVersion) || (decision === 'verified' && (!verificationExecution || !assessment?.eligible || assessmentBusy))" @click="preview">核对复核内容</ElButton>
        <template v-else>
          <ElButton :disabled="busy || !!error" @click="previewReview = undefined">修改复核</ElButton>
          <ElButton type="primary" :disabled="busy" @click="saveReview">确认保存复核</ElButton>
        </template>
      </template>
    </ElDialog>
  </section>
</template>
