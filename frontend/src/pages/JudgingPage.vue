<script lang="ts">
import { shallowReactive } from 'vue'
import { onSessionReset } from '../api/session'
type Draft = { support: string; explanation: string; execution: string; note: string }
const drafts = shallowReactive(new Map<string, Draft>())
onSessionReset(() => drafts.clear())
</script>

<script setup lang="ts">
import { canOperate, canReview as hasReviewRole } from '../roles'
import { useGuideSelection } from '../guidance'
import { computed, nextTick, ref, watch, onBeforeUnmount, onMounted } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElButton, ElInput, ElSelect, ElOption } from 'element-plus'
import { ArrowDown, Plus, Refresh, Right } from '@element-plus/icons-vue'
import { CheckCircle2, Copy } from '@lucide/vue'
import { moduleIcons } from '../icons'
import 'element-plus/es/components/button/style/css'
import 'element-plus/es/components/input/style/css'
import { sessionFetch } from '../api/session'
import { workspace } from '../api/workspace'
import JudgmentComparison from '../components/JudgmentComparison.vue'
import CalibrationPicker from '../components/CalibrationPicker.vue'
import CalibrationDialogueView from '../components/CalibrationDialogueView.vue'
import { scenes, sceneLabel, sampleScene, sourceOf, dialogueScope, evidenceTitle, type Dataset, type Scene, type ScientificStatus, type BatchScene, type BatchRequest } from '../calibration'
import { calibrationBreakdown, reasonNames, referenceTarget, reviewReasons } from '../judging-review'
import type { ReviewReason } from '../judging-review'

type Labels = { support: string; explanation: string; note: string; reviewer_username: string; execution_problem?: string }
type AssistedReview = { recommendation: { execution_problem: string; support: string; explanation: string }; reason: string; evidence_refs: string[]; changed: boolean }
type Assessment = { label: string; confidence: number; reason: string; evidence_refs: string[] }
type Result = { status: string; result_hash: string; reason?: string; assessment?: { support: Assessment; explanation: Assessment; suspected_cause?: string }; needs_review: boolean }
type Protocol = { threshold: number; model: string; prompt_hash: string }
type EvaluationAccess = { allowed: boolean; code: string; reason: string; completed: number; total: number; eligible_ids: string[]; unconfirmed_ids: string[]; sample_states: Record<string, 'pending' | 'unconfirmed' | 'returned' | 'error'>; authorization?: { scope: 'local_batch'; cap_microusd: number }; can_approve_local?: boolean; local_cap_microusd?: number }
type Batch = { batch_id: string; scientific?: ScientificStatus; frozen: { mode: string; dataset: Dataset; scene?: BatchScene; created_at: string; manifest: Protocol }; evaluation_protocol: Protocol | null; seal: { labels_hash: string; sealed_at: string } | null; labels: Record<string, Labels>; label_hashes: Record<string, string>; results: Record<string, Result>; reviews: Record<string, Labels>; statistics: { dimensions: Record<string, unknown>; failure_rate: number | null; needs_review: string[] }; pending_reviews: string[]; evaluation_access?: EvaluationAccess }

const route = useRoute(), router = useRouter()
const returnExecution = computed(() => {
  const id = route.query.return_execution
  return typeof id === 'string' && /^[\da-f]{8}-(?:[\da-f]{4}-){3}[\da-f]{12}$/i.test(id) ? id : ''
})
const evaluateSection = ref<HTMLElement>()
const sealSection = ref<HTMLElement>()
const access = ref<{ role: string; username: string; judge_enabled: boolean; read_only?: boolean }>()
const batches = ref<{ batch_id: string; created_at: string; scene?: BatchScene }[]>([]), batchId = ref(String(route.params.batchId ?? ''))
const batch = ref<Batch>(), selectedId = ref(''), support = ref(''), explanation = ref(''), note = ref('')
const executionProblem = ref('')
const sampleCount = computed(() => batch.value?.frozen.dataset.samples.length ?? 0)
const picker = ref<InstanceType<typeof CalibrationPicker>>()
const workbench = ref<HTMLElement>()
const sceneName = computed(() => {
  const record = batch.value?.frozen
  if (record?.scene) return sceneLabel(record.scene)
  const first = record?.dataset.samples[0]
  return first && sampleScene(first)
})
const complete = computed(() => {
  const b = batch.value
  return Boolean(b?.seal && sampleCount.value && b.frozen.dataset.samples.every(item => b.results[item.id]))
})
const readyForScientific = computed(() => batch.value?.scientific?.ready === true && canOperate(access.value?.role) && !access.value?.read_only)
const copiedBatchId = ref(false)
async function copyBatchId() {
  if (!batchId.value) return
  try {
    await navigator.clipboard.writeText(batchId.value)
    copiedBatchId.value = true
    notice.value = `已复制校准批次 UUID：${batchId.value}`
    window.setTimeout(() => { copiedBatchId.value = false }, 2200)
  } catch {
    notice.value = `当前批次 UUID：${batchId.value}`
  }
}
useGuideSelection(() => batch.value ? { kind: 'calibration', id: batch.value.batch_id } : undefined)
const scientificBatch = computed(() => batch.value?.frozen.scene === 'scientific'
  || (batch.value?.scientific && batch.value.scientific.stage !== 'practice'))
const fullGold = computed(() => batch.value?.frozen.dataset.view === 'full_observations')
const busy = ref(false), error = ref(''), notice = ref(''), independent = ref(false), evaluating = ref(false), pendingOnly = ref(false)
const errorDetail = ref(''), currentEvaluating = ref('')
const reasonFilter = ref(''), citationNotice = ref('')
const labelHeading = ref<HTMLElement>()
let auth = '', active = true, loadGeneration = 0
const evaluation = computed(() => batch.value?.evaluation_access)
const evaluationLabel = computed(() => {
  if (evaluating.value) return `正在评价 ${currentEvaluating.value}`
  const remaining = evaluation.value?.eligible_ids.length ?? sampleCount.value
  return `${Object.keys(batch.value?.results ?? {}).length ? '继续' : '运行'} AI 评价（${remaining}条）`
})
const evaluationReason = computed(() => evaluation.value?.reason || (evaluation.value ? '' : '暂时无法核对本批次的运行条件，请刷新记录。'))
const stateNames = { pending: '未评价', unconfirmed: '调用待核对', returned: '已返回', error: '评价异常' }
const names: Record<string, string> = { supported: '有依据', contradicted: '与证据矛盾', insufficient: '证据不足', reasonable: '解释合理', unreasonable: '解释不合理', passed: 'AI认为可接受', failed: 'AI发现问题', inconclusive: 'AI不确定', error: '裁判错误', problem: '执行有问题', clear: '未发现执行问题' }
const sample = computed(() => batch.value?.frozen.dataset.samples.find(x => x.id === selectedId.value))
const source = computed(() => sample.value && sourceOf(sample.value))
const threshold = computed(() => batch.value?.evaluation_protocol?.threshold ?? batch.value?.frozen.manifest?.threshold)
const sampleReasons = (id: string) => batch.value?.seal ? reviewReasons(batch.value.labels[id], batch.value.results[id], threshold.value) : []
const breakdown = computed(() => {
  const b = batch.value
  if (!b?.seal || threshold.value == null || !Object.keys(b.results).length) return []
  return calibrationBreakdown(b.frozen.dataset.samples.map(x => x.id), b.labels, b.results, threshold.value)
})
const groups = computed(() => breakdown.value.flatMap(row => row.groups))
const visibleSamples = computed(() => {
  const group = groups.value.find(item => item.label === reasonFilter.value)
  return batch.value?.frozen.dataset.samples.filter(x =>
    (!pendingOnly.value || batch.value?.pending_reviews.includes(x.id)) &&
    (!reasonFilter.value || (group ? group.samples.includes(x.id) : sampleReasons(x.id).includes(reasonFilter.value as ReviewReason))),
  ) ?? []
})
const visiblePending = computed(() => visibleSamples.value.filter(x => batch.value?.pending_reviews.includes(x.id)))
const currentLabel = computed(() => batch.value?.labels[selectedId.value])
const currentResult = computed(() => batch.value?.seal ? batch.value.results[selectedId.value] : undefined)
const reviewed = computed(() => batch.value?.seal ? batch.value.reviews[selectedId.value] : undefined)
const assisted = computed(() => (batch.value as (Batch & { assistant_reviews?: Record<string, AssistedReview> }) | undefined)?.assistant_reviews?.[selectedId.value])
const labeledCount = computed(() => Object.keys(batch.value?.labels ?? {}).length)
const allLabeled = computed(() => {
  const b = batch.value
  return Boolean(b && sampleCount.value && b.frozen.dataset.samples.every(item => b.labels[item.id]))
})
const allReviewsDone = computed(() => Boolean(batch.value && complete.value && batch.value.pending_reviews.length === 0))
const showReviewsDoneBanner = computed(() => Boolean(
  allReviewsDone.value && (readyForScientific.value || Object.keys(batch.value?.reviews ?? {}).length > 0),
))
function focusSealSection() {
  sealSection.value?.scrollIntoView({ behavior: 'instant', block: 'center' })
  const box = sealSection.value?.querySelector('input[type="checkbox"]')
  if (box instanceof HTMLElement) box.focus({ preventScroll: true })
}
const canLabel = computed(() => hasReviewRole(access.value?.role) && !access.value.read_only && !batch.value?.seal)
const canReview = computed(() => hasReviewRole(access.value?.role) && !access.value.read_only && batch.value?.seal && currentResult.value && !reviewed.value)
const executionOptions = [
  { value: 'problem', key: 'A', tone: 'fail' },
  { value: 'clear', key: 'S', tone: 'pass' },
  { value: 'insufficient', key: 'D', tone: 'muted' },
] as const
const supportOptions = [
  { value: 'supported', key: '1', tone: 'pass' },
  { value: 'contradicted', key: '2', tone: 'fail' },
  { value: 'insufficient', key: '3', tone: 'muted' },
] as const
const explanationOptions = [
  { value: 'reasonable', key: 'Q', tone: 'pass' },
  { value: 'unreasonable', key: 'W', tone: 'fail' },
  { value: 'insufficient', key: 'E', tone: 'muted' },
] as const
const missingFields = computed(() => {
  const fields = []
  if (canLabel.value && fullGold.value && !executionProblem.value) fields.push('判断执行整体')
  if (!support.value) fields.push('选择回答支持性')
  if (!explanation.value) fields.push('选择解释合理性')
  if (canReview.value && !note.value.trim()) fields.push('填写依据说明')
  return fields
})
const canSubmitForm = computed(() => !busy.value && sample.value && (canLabel.value || canReview.value) && !missingFields.value.length)

async function api<T>(path: string, body?: unknown): Promise<T> {
  const response = await sessionFetch(`/api/v1/judging${path}`, { method: body ? 'POST' : 'GET', headers: { Authorization: auth, ...(body ? { 'Content-Type': 'application/json' } : {}) }, body: body ? JSON.stringify(body) : undefined, cache: 'no-store', signal: AbortSignal.timeout(body ? 60000 : 20000) })
  const value = await response.json()
  if (!response.ok) {
    errorDetail.value = `${value.error?.code ?? 'request_failed'} · HTTP ${response.status}`
    throw new Error(value.error?.message ?? '请求失败，请刷新记录核对状态。')
  }
  return value.data as T
}
const draftKey = ref('')
function keyFor(id: string) {
  const b = batch.value
  if (!b || !id) return ''
  return [b.batch_id, b.seal ? 'review' : 'label', id, b.label_hashes[id], b.results[id]?.result_hash].join(':')
}
function hasDraft(id: string) {
  return drafts.has(keyFor(id))
}
const draftSamples = computed(() => batch.value?.frozen.dataset.samples.filter(item => hasDraft(item.id)) ?? [])
const unsaved = computed(() => draftSamples.value.length)
const readyToSeal = computed(() => canLabel.value && allLabeled.value && !unsaved.value)
watch(readyToSeal, ready => { if (!ready) independent.value = false })
let restoring = false
watch([support, explanation, executionProblem, note], ([s, e, execution, text]) => {
  if (restoring || !draftKey.value || !active || !(canLabel.value || canReview.value)) return
  if (s || e || execution || text) drafts.set(draftKey.value, { support: s, explanation: e, execution, note: text })
  else drafts.delete(draftKey.value)
}, { flush: 'sync' })
function clearDraft() {
  drafts.delete(draftKey.value)
}
function choose(id: string) {
  restoring = true
  selectedId.value = id
  draftKey.value = keyFor(id)
  const draft = drafts.get(draftKey.value)
  support.value = draft?.support ?? ''
  explanation.value = draft?.explanation ?? ''
  executionProblem.value = draft?.execution ?? ''
  note.value = draft?.note ?? ''
  notice.value = ''
  citationNotice.value = ''
  restoring = false
}
function nextPending() {
  const list = visiblePending.value
  const current = list.findIndex(item => item.id === selectedId.value)
  const next = list[current + 1] ?? list[0]
  if (next) choose(next.id)
}
async function showDraft() {
  const draft = draftSamples.value[0]
  if (!draft) return
  choose(draft.id)
  await nextTick()
  focusLabelForm()
}
function focusSample() {
  const title = workbench.value?.querySelector<HTMLElement>('.judge-sample-title h2')
  title?.scrollIntoView({ block: 'start', behavior: 'instant' })
  title?.focus({ preventScroll: true })
}
function focusLabelForm() {
  labelHeading.value?.scrollIntoView({ block: 'nearest', behavior: 'instant' })
  labelHeading.value?.focus({ preventScroll: true })
}
watch(visibleSamples, items => { if (!items.some(x => x.id === selectedId.value)) choose(items[0]?.id ?? '') })
async function focusEvidence(reference: string) {
  if (!sample.value) return
  const target = referenceTarget(reference, sample.value.payload), id = selectedId.value, generation = loadGeneration
  citationNotice.value = ''
  if (!target) { citationNotice.value = '当前样本无法定位该引用，请核对原结果。'; return }
  await nextTick()
  if (!active || id !== selectedId.value || generation !== loadGeneration) return
  const element = document.getElementById(target)
  if (!element) { citationNotice.value = '对应证据尚未加载，请刷新记录核对。'; return }
  if (element instanceof HTMLDetailsElement) element.open = true
  element.tabIndex = -1; element.scrollIntoView({ block: 'start' }); element.focus({ preventScroll: true })
}
async function load(preserve = false) {
  if (!batchId.value) return
  const target = batchId.value, generation = ++loadGeneration
  if (!preserve) batch.value = undefined
  let loaded: Batch
  try { loaded = await api<Batch>(`/calibrations/${target}`) }
  catch (e) { if (generation === loadGeneration) batch.value = undefined; throw e }
  if (!active || generation !== loadGeneration || target !== batchId.value) return
  batch.value = loaded
  if (!loaded.seal || !preserve) { reasonFilter.value = ''; pendingOnly.value = false }
  if (!preserve) independent.value = false
  const samples = loaded.frozen.dataset.samples
  const currentId = preserve && samples.some(x => x.id === selectedId.value) ? selectedId.value : undefined
  choose(currentId ?? samples.find(x => hasDraft(x.id))?.id ?? samples.find(x => !loaded.labels[x.id])?.id ?? samples[0]!.id)
  void router.replace({
    params: { batchId: batchId.value },
    query: returnExecution.value ? { return_execution: returnExecution.value } : {},
  })
}
async function act(work: () => Promise<void>) {
  if (busy.value) return
  busy.value = true; error.value = ''; errorDetail.value = ''; notice.value = ''
  try { await work() } catch (e) { error.value = (e as Error).message } finally { busy.value = false }
}
async function login() {
  const intent = { ...route.query }
  await act(async () => {
    auth = workspace.authorization.value; batch.value = undefined; access.value = undefined
    access.value = await api('/access'); batches.value = await api('/calibrations')
    if (!batchId.value) batchId.value = batches.value[0]?.batch_id ?? ''
    await load()
  })
  if (!active || error.value) return
  const createScene = typeof intent.create === 'string' && (intent.create === 'scientific' || Object.hasOwn(scenes, intent.create))
    ? intent.create as Scene
    : null
  if (createScene && canOperate(access.value?.role) && !access.value?.read_only) {
    await nextTick()
    void picker.value?.show(createScene)
    const nextQuery = returnExecution.value ? { return_execution: returnExecution.value } : {}
    void router.replace({ params: batchId.value ? { batchId: batchId.value } : {}, query: nextQuery })
    return
  }
  if (intent.pending === '1' && batch.value?.seal && batch.value.pending_reviews.length) {
    pendingOnly.value = true
    const firstPending = batch.value.pending_reviews[0]
    if (firstPending) choose(firstPending)
    await nextTick()
    focusLabelForm()
    const nextQuery = returnExecution.value ? { return_execution: returnExecution.value } : {}
    void router.replace({ params: { batchId: batchId.value }, query: nextQuery })
    return
  }
  if (intent.focus === 'evaluate') {
    await nextTick()
    evaluateSection.value?.scrollIntoView({ behavior: 'instant', block: 'center' })
    const nextQuery = returnExecution.value ? { return_execution: returnExecution.value } : {}
    void router.replace({ params: { batchId: batchId.value }, query: nextQuery })
  }
}
const preview = () => api<Record<Scene, Dataset>>('/calibration-templates')
async function create(request: BatchRequest) {
  const created = await api<Batch>(request.scene === 'run' ? '/calibration-runs' : '/calibration-templates', request)
  if (!active) return
  batchId.value = created.batch_id
  batch.value = created
  batches.value = [{ batch_id: created.batch_id, created_at: created.frozen.created_at, scene: created.frozen.scene },
    ...batches.value.filter(row => row.batch_id !== created.batch_id)]
  error.value = ''; errorDetail.value = ''; reasonFilter.value = ''; pendingOnly.value = false; independent.value = false
  choose(created.frozen.dataset.samples[0]!.id)
  void router.replace({
    params: { batchId: created.batch_id },
    query: returnExecution.value ? { return_execution: returnExecution.value } : {},
  })
}
async function showPending() {
  if (busy.value || !batch.value?.pending_reviews.length) return
  reasonFilter.value = ''
  pendingOnly.value = true
  if (!batch.value.pending_reviews.includes(selectedId.value)) choose(batch.value.pending_reviews[0]!)
  await nextTick()
  workbench.value?.focus({ preventScroll: true })
  workbench.value?.scrollIntoView({ block: 'start' })
}
async function saveLabel() {
  if (!canLabel.value || !canSubmitForm.value) return
  await act(async () => {
    await api(`/calibrations/${batchId.value}/samples/${selectedId.value}/${fullGold.value ? 'execution-label' : 'label'}`, { request_id: crypto.randomUUID(), sample_hash: sample.value!.sample_hash, support: support.value, explanation: explanation.value, ...(fullGold.value ? { execution_problem: executionProblem.value } : {}), note: note.value.trim() || '人工已逐项选择标签，未补充自由文本说明。' })
    clearDraft()
    await load()
    const loaded = batch.value
    if (!active || !loaded) return
    const next = loaded.frozen.dataset.samples.find(x => !loaded.labels[x.id])
    if (unsaved.value && !next) {
      await showDraft()
      notice.value = '本条已保存，请核对剩余草稿。'
    } else if (next) {
      choose(next.id)
      notice.value = `人工标签已保存（已完成 ${labeledCount.value} / ${sampleCount.value} 条），已切换下一条待标注样本。`
    } else {
      notice.value = '全部标签已保存，封存后将交由操作员按授权发起评价。'
    }
  })
  if (!active || error.value) return
  await nextTick()
  if (readyToSeal.value) focusSealSection()
  else if (!unsaved.value || !allLabeled.value) focusSample()
}
async function seal() {
  if (!readyToSeal.value || !independent.value) return
  await act(async () => {
    await api(`/calibrations/${batchId.value}/seal`, {
      request_id: crypto.randomUUID(), dataset_hash: batch.value!.frozen.dataset.dataset_hash, independent_from_judge: true,
    })
    await load()
    notice.value = `已封存 ${sampleCount.value} 条独立标签，后续复核意见将单独保存。`
  })
}
const localCap = computed(() => {
  const gate = evaluation.value
  return gate?.can_approve_local && !gate.allowed && gate.local_cap_microusd && gate.local_cap_microusd > 0
    ? gate.local_cap_microusd : undefined
})
async function approveLocalBatch() {
  if (!batch.value?.seal || !localCap.value) return
  const cap = localCap.value
  const amount = (cap / 1_000_000).toFixed(2)
  if (!window.confirm(`为本机批次 ${batchId.value.slice(0, 8)} 授权最多 $${amount}？授权不会调用模型，需另行点击运行。额度不可追加。`)) return
  await act(async () => {
    const updated = await api<Batch>(`/calibrations/${batchId.value}/local-approval`, {
      labels_hash: batch.value!.seal!.labels_hash, confirmed: true, cap_microusd: cap,
    })
    if (!active) return
    batch.value = updated
    notice.value = `本机授权已生效，上限 $${amount}。点击「运行 AI 评价」才会调用模型。`
  })
}
async function evaluateAll() {
  await act(async () => {
    const target = batchId.value
    // Fetch current server eligibility before any paid action; a GET never starts one.
    await load(true)
    if (!active || target !== batchId.value || !batch.value) return
    if (!evaluation.value?.allowed) throw new Error(evaluationReason.value)
    evaluating.value = true
    try {
      const ids = [...evaluation.value.eligible_ids]
      for (const id of ids) {
        if (!active || target !== batchId.value || !batch.value || !evaluation.value?.allowed) break
        if (!evaluation.value.eligible_ids.includes(id)) continue
        currentEvaluating.value = id
        try {
          await api(`/calibrations/${target}/samples/${id}/evaluate`, { request_id: crypto.randomUUID() })
        } catch (e) {
          const detail = errorDetail.value
          // Check saved evidence once. Never retry a POST after an unknown response.
          if (active && target === batchId.value) {
            try { await load(true) } catch { batch.value = undefined }
          }
          errorDetail.value = detail
          const message = e instanceof TypeError || e instanceof DOMException ? '网络中断，调用结果待核对。' : (e as Error).message
          throw new Error(`${message || '调用结果暂未确认。'} 已暂停，请刷新记录核对；不会自动重发。`)
        }
        if (!active || target !== batchId.value) break
        await load(true)
        if (batch.value?.results[id]?.status === 'error') {
          notice.value = `${id} 评价异常，已暂停。请先查看原结果与用量，再决定是否继续剩余样本。`
          break
        }
      }
    } finally { evaluating.value = false; currentEvaluating.value = '' }
  })
}
async function review() {
  if (!canReview.value || !canSubmitForm.value) return
  await act(async () => {
    await api(`/calibrations/${batchId.value}/samples/${selectedId.value}/review`, { request_id: crypto.randomUUID(), support: support.value, explanation: explanation.value, note: note.value, original_label_hash: batch.value!.label_hashes[selectedId.value], ai_result_hash: currentResult.value!.result_hash })
    clearDraft()
    await load(true)
    if (!active || !batch.value) return
    const remaining = batch.value.pending_reviews
    if (remaining.length) {
      if (!remaining.includes(selectedId.value)) {
        if (!visiblePending.value.length) reasonFilter.value = ''
        nextPending()
      }
      notice.value = `分歧复核已另存，还剩 ${remaining.length} 条待人工复核分歧。`
      await nextTick()
      focusSample()
    } else {
      notice.value = complete.value
        ? '当前分歧已复核。原封存标签和 AI 结果保持不变。'
        : '当前复核已另存。AI 评价仍有样本未返回，请等结果返回后再检查分歧。'
    }
  })
}
function stepSample(delta: -1 | 1) {
  const list = visibleSamples.value
  if (!list.length) return
  const idx = list.findIndex(item => item.id === selectedId.value)
  const target = list[idx + delta]
  if (target) choose(target.id)
}
function onLabelKeydown(event: KeyboardEvent) {
  if (!(canLabel.value || canReview.value) || busy.value || !sample.value || event.isComposing) return
  const el = event.target instanceof HTMLElement ? event.target : null
  if (event.repeat || !el?.closest('.judge-label-form') || el.closest('[role="dialog"], .copilot-panel')) return
  const inEditable = Boolean(
    el && (['INPUT', 'TEXTAREA', 'SELECT'].includes(el.tagName) || el.isContentEditable),
  )
  if ((event.ctrlKey || event.metaKey) && event.key === 'Enter') {
    if (canSubmitForm.value) {
      event.preventDefault()
      void (canLabel.value ? saveLabel() : review())
    }
    return
  }
  if (inEditable || event.ctrlKey || event.metaKey || event.altKey) return
  if (document.querySelector('.el-overlay:not([style*="display: none"]) [role="dialog"]')) return
  const k = event.key.toLowerCase()
  if (k === '1') { support.value = 'supported'; event.preventDefault(); return }
  if (k === '2') { support.value = 'contradicted'; event.preventDefault(); return }
  if (k === '3') { support.value = 'insufficient'; event.preventDefault(); return }
  if (k === 'q') { explanation.value = 'reasonable'; event.preventDefault(); return }
  if (k === 'w') { explanation.value = 'unreasonable'; event.preventDefault(); return }
  if (k === 'e') { explanation.value = 'insufficient'; event.preventDefault(); return }
  if (canLabel.value && fullGold.value) {
    if (k === 'a') { executionProblem.value = 'problem'; event.preventDefault(); return }
    if (k === 's') { executionProblem.value = 'clear'; event.preventDefault(); return }
    if (k === 'd') { executionProblem.value = 'insufficient'; event.preventDefault(); return }
  }
  if (k === '[') { stepSample(-1); event.preventDefault(); return }
  if (k === ']') { stepSample(1); event.preventDefault(); return }
}
onBeforeUnmount(() => { active = false; auth = '' })
onMounted(() => { void login() })
</script>

<template>
  <section class="judging-page quality-page quality-panel">
    <header class="quality-heading">
      <div class="quality-title"><span class="quality-glyph"><component :is="moduleIcons.judging" aria-hidden="true" /></span>
        <div><h1>辅助评价与校准</h1><p class="judge-purpose">对照人工标注与 AI 判断，复核回答是否有依据、解释是否合理。</p></div>
      </div>
      <RouterLink class="ac-action" :to="returnExecution ? '/semantic/' + returnExecution : '/semantic'">
        <component :is="moduleIcons.semantic" aria-hidden="true" />
        {{ returnExecution ? '返回原执行' : '独立语义复核' }} <Right aria-hidden="true" />
      </RouterLink>
    </header>

    <div v-if="error" role="alert" class="judge-error evidence-error">
      <p>{{ error }}</p><details v-if="errorDetail"><summary>错误详情</summary><span>{{ errorDetail }}</span></details>
    </div>
    <p v-if="busy && !batch" role="status" class="workspace-loading">正在读取校准批次…</p>
    <template v-if="access">
      <div class="judge-toolbar quality-toolbar">
        <label>校准批次
          <ElSelect class="form-select" popper-class="form-select-dropdown" :fit-input-width="true" :empty-values="[null, undefined, '']" placeholder="请选择" v-model="batchId" aria-label="校准批次" :disabled="busy" @change="act(load)">
            <ElOption v-for="item in batches" :key="item.batch_id" :value="item.batch_id" :data-value="item.batch_id" :label="(item.scene ? sceneLabel(item.scene) + ' · ' : '') + item.batch_id.slice(0, 8) + ' · ' + new Date(item.created_at).toLocaleString('zh-CN', { hour12: false })" />
          </ElSelect>
        </label>
        <ElButton class="ac-action" :icon="Refresh" :disabled="busy || !batchId" @click="act(load)">刷新记录</ElButton>
        <ElButton v-if="batchId" class="ac-action" :icon="Copy" :disabled="busy" @click="copyBatchId">{{ copiedBatchId ? '已复制 UUID' : '复制批次 UUID' }}</ElButton>
        <ElButton v-if="canOperate(access.role) && !access.read_only" type="primary" :icon="Plus" :disabled="busy" @click="picker?.show()">新建待标注批次</ElButton>
      </div>
      <CalibrationPicker v-if="canOperate(access.role) && !access.read_only" ref="picker" :preview="preview" :create="create" />

      <template v-if="batch">
        <div v-if="access.read_only" class="judge-boundary judge-read-only">原结果只读复看：人工标签、AI结果和分歧保持，不新增调用或保存复核。</div>
        <section class="batch-path quality-surface" aria-label="校准批次进度">
          <div class="path-head">
            <h2>{{ sceneName ?? '校准样本' }} <small>{{ sampleCount }} 条样本</small><span v-if="readyForScientific" class="judge-ready-badge">已满足科研校准条件</span></h2>
            <div class="path-head-actions">
              <RouterLink
                v-if="readyForScientific"
                class="ac-action"
                :to="{
                  path: returnExecution ? `/semantic/${returnExecution}` : '/semantic',
                  query: { calibration: batch.batch_id },
                }"
              >{{ returnExecution ? '返回原执行发起科研校准' : '用于独立语义复核' }} <Right aria-hidden="true" /></RouterLink>
              <ElButton v-if="batch.seal && batch.pending_reviews.length" class="ac-action" :disabled="busy" @click="showPending">查看待复核样本 <Right aria-hidden="true" /></ElButton>
            </div>
          </div>
          <div class="path-steps">
            <div :class="{ current: !batch.seal }">
              <strong>人工标注 <span>{{ Object.keys(batch.labels).length }} / {{ sampleCount }}</span></strong>
              <progress aria-label="真人标注" :max="sampleCount" :value="Object.keys(batch.labels).length" />
              <small>{{ batch.seal ? '标签已封存，复核另存' : '审核员独立标注后封存' }}</small>
            </div>
            <div :class="{ current: batch.seal && !complete }">
              <strong>AI 评价 <span>{{ batch.seal ? Object.keys(batch.results).length + ' / ' + sampleCount : '待封存' }}</span></strong>
              <progress aria-label="AI评价已返回" :max="sampleCount" :value="batch.seal ? Object.keys(batch.results).length : 0" />
              <small>{{ complete ? '已返回全部结果，请核对分歧与异常' : '封存后由操作员按授权发起' }}</small>
            </div>
            <div :class="{ current: complete && batch.pending_reviews.length }">
              <strong>人工复核 <span>{{ batch.seal && Object.keys(batch.results).length ? batch.pending_reviews.length + ' 条待复核' : '待评价' }}</span></strong>
              <progress v-if="batch.seal && batch.statistics.needs_review?.length" aria-label="已复核" :max="batch.statistics.needs_review.length" :value="batch.statistics.needs_review.length - batch.pending_reviews.length" />
              <div v-else class="empty-track" aria-hidden="true" />
              <small>待复核数量不代表 AI 判错次数</small>
            </div>
          </div>
          <p v-if="batch.scientific && batch.scientific.stage !== 'practice'" class="batch-boundary" role="status">{{ batch.scientific.reason }} 10 条历史回复与 20 条对照样本，仅用于场地预约科研校准。</p>
          <p v-else class="batch-boundary" role="note">{{ batch.frozen.dataset.boundary ?? '仅依据本页提供的对话与记录判断。缺少查询结果时，不能推断记录数为零。' }}</p>
        </section>

        <section v-if="canLabel" ref="sealSection" class="seal-controls quality-surface" :class="{ 'is-ready': readyToSeal }" aria-label="封存人工标签">
          <div>
            <h2>封存人工标签 <span v-if="readyToSeal" class="judge-ready-badge">已全部标注，可封存</span></h2>
            <p v-if="!allLabeled">还有 {{ sampleCount - labeledCount }} 条待标注。请先逐条保存，再确认封存。</p>
            <p v-else-if="readyToSeal">封存后不能修改原标签。后续分歧复核将单独保存。</p>
            <div v-if="unsaved" class="judge-draft">
              <span role="status">有 {{ unsaved }} 条未保存，保存或丢弃草稿后才能封存。</span>
              <button type="button" class="ac-action" :disabled="busy" @click="showDraft">查看未保存样本</button>
            </div>
          </div>
          <label><input v-model="independent" type="checkbox" :disabled="busy || !readyToSeal" />我在未看到本批裁判结果时，逐条独立选择了{{ fullGold ? '三' : '两' }}项标签。</label>
          <ElButton type="primary" :disabled="busy || !readyToSeal || !independent" @click="seal">封存{{ sampleCount }}条人工标签</ElButton>
        </section>

        <p v-if="complete && canOperate(access.role) && !access.read_only" role="status" class="judge-boundary">本批评价已返回，可按下方维度查看分歧。</p>
        <section v-else-if="canOperate(access.role) && !access.read_only && batch.seal" ref="evaluateSection" class="judge-evaluation quality-surface" aria-label="运行 AI 评价">
          <div class="quality-section-heading">
            <h2>批次 AI 评价</h2>
            <div class="judge-eval-actions">
              <ElButton
                v-if="localCap"
                type="primary"
                :loading="busy && !evaluating"
                :disabled="busy || evaluating"
                @click="approveLocalBatch"
              >授权本批评价（上限 ${{ (localCap / 1000000).toFixed(2) }}）</ElButton>
              <ElButton type="primary" :loading="evaluating" :disabled="busy || !access.judge_enabled || !evaluation?.allowed" aria-describedby="judge-paid-notice judge-run-state" @click="evaluateAll">{{ evaluationLabel }}</ElButton>
            </div>
          </div>
          <div id="judge-run-state" role="status" aria-live="polite">
            <span v-if="evaluating">正在评价 {{ currentEvaluating }} · 已返回 {{ Object.keys(batch.results).length }} / {{ sampleCount }}</span>
            <span v-else-if="localCap">请先确认本批上限。授权不会发起模型调用，额度不可追加。</span>
            <span v-else-if="evaluationReason">{{ evaluationReason }}</span>
            <span v-else>{{ evaluation?.authorization?.scope === 'local_batch' ? '本批次已授权 · ' : '' }}可评价 {{ evaluation?.eligible_ids.length }} 条</span>
          </div>
          <p id="judge-paid-notice">将调用付费模型，逐条评价，每条最长 45 秒。AI 仅接收样本与证据。</p>
          <details v-if="evaluation?.code && evaluation.code !== 'judge_batch_complete'" class="quality-disclosure"><summary>运行条件详情</summary><span>{{ evaluation.code }}</span></details>
        </section>

        <section v-if="breakdown.length" class="judge-breakdown" aria-label="按维度核对封存标签">
          <div v-for="row in breakdown" :key="row.title" class="judge-breakdown-row">
            <strong>{{ row.title }} · 可比 {{ row.comparable }} 条</strong>
            <template v-for="group in row.groups" :key="group.label">
              <button v-if="group.samples.length" type="button" :disabled="busy"
                :aria-label="group.label + ' ' + group.samples.length + ' 条'" :aria-pressed="reasonFilter === group.label"
                @click="reasonFilter = reasonFilter === group.label ? '' : group.label">
                {{ group.name }} {{ group.samples.length }}
              </button>
              <span v-else>{{ group.name }} {{ row.comparable || !['误放', '误拒'].includes(group.name) ? '0' : '—' }}</span>
            </template>
          </div>
          <p>以原封存标签为准。双方判断明确且 AI 把握达到 {{ threshold }} 时可比。人工判负而 AI 判正记为误放，反向记为误拒。证据不足与低把握分开统计。</p>
        </section>
        <div v-if="batch.seal" class="judge-filters quality-toolbar">
          <label class="judge-filter">复核定位
            <ElSelect v-model="reasonFilter" aria-label="复核定位" placeholder="全部样本" :disabled="busy">
              <ElOption value="" label="全部样本" /><ElOption v-for="(label, key) in reasonNames" :key="key" :value="key" :label="label" />
              <ElOption v-for="group in groups" :key="group.label" :value="group.label" :label="group.label" />
            </ElSelect>
          </label>
          <label class="judge-checkbox"><input v-model="pendingOnly" :disabled="busy" type="checkbox" />只看待人工复核</label>
          <ElButton class="ac-action" :disabled="busy || !visiblePending.length" @click="nextPending">下一条待复核 <Right aria-hidden="true" /></ElButton>
        </div>
        <div v-if="showReviewsDoneBanner" class="judge-done-banner" role="status">
          <div class="judge-done-copy">
            <CheckCircle2 aria-hidden="true" />
            <div>
              <strong>本批人工复核已全部完成（0 条待复核）</strong>
              <p>{{ readyForScientific ? '本批已满足科研校准全部条件，可直接带入独立语义复核使用。' : '全部样本标注、AI 评价与分歧复核均已完整记录。' }}</p>
            </div>
          </div>
          <RouterLink
            v-if="readyForScientific"
            class="ac-action"
            :to="{ path: returnExecution ? `/semantic/${returnExecution}` : '/semantic', query: { calibration: batch.batch_id } }"
          >{{ returnExecution ? '返回原执行发起科研校准' : '用于独立语义复核' }} <Right aria-hidden="true" /></RouterLink>
        </div>
        <p v-if="notice" class="judge-boundary" role="status">{{ notice }}</p>

        <div ref="workbench" class="judge-workbench" tabindex="-1">
          <aside class="judge-list quality-surface" aria-label="校准样本列表">
            <div class="quality-section-heading"><h2>校准样本</h2><small>{{ visibleSamples.length }} / {{ sampleCount }}</small></div>
            <div class="judge-options">
              <button v-for="item in visibleSamples" :key="item.id" type="button" :aria-pressed="selectedId === item.id" :disabled="busy" @click="choose(item.id)">
                <span class="judge-option-head"><b>{{ item.id }}</b><small>{{ hasDraft(item.id) ? '未保存' : batch.labels[item.id] ? '已标注' : '待标注' }}</small></span>
                <small v-if="sampleScene(item)">{{ sampleScene(item) }} · {{ item.payload.evidence.length ? '附参考证据' : '仅对话' }}</small>
                <small v-if="batch.seal && batch.results[item.id]" :data-result="batch.results[item.id]!.status">{{ names[batch.results[item.id]!.status] }}</small>
                <small v-else-if="batch.seal && evaluation?.sample_states[item.id]">{{ stateNames[evaluation.sample_states[item.id]!] }}</small>
                <small v-if="batch.seal && sampleReasons(item.id).length" class="judge-reason">{{ reasonNames[sampleReasons(item.id)[0]!] }}</small>
              </button>
            </div>
          </aside>
          <div v-if="!visibleSamples.length && pendingOnly && !reasonFilter && allReviewsDone" class="quality-empty judge-empty judge-empty-done" role="status">
            <strong>全部待复核分歧已审核完成</strong>
            <p>当前没有剩余待人工复核样本。</p>
            <ElButton class="ac-action" @click="pendingOnly = false">查看全部样本</ElButton>
          </div>
          <p v-else-if="!visibleSamples.length" class="quality-empty judge-empty" role="status">当前筛选没有样本，请调整复核定位或取消待复核筛选。</p>

          <article v-if="sample" class="judge-detail quality-surface" aria-label="语义评价样本">
            <header class="judge-sample-title">
              <h2 tabindex="-1">{{ sample.id }} <small>{{ scientificBatch ? '预约盲评' : sampleScene(sample) ?? sample.family_key }}</small></h2>
              <ElButton v-if="canLabel || canReview" class="ac-action" @click="focusLabelForm">{{ canLabel ? '填写标签' : '填写复核' }} <ArrowDown aria-hidden="true" /></ElButton>
            </header>

            <div class="judge-inspection" :class="{ 'with-form': canLabel || canReview }">
              <div class="judge-source-report" :key="sample.id">
                <p v-if="source" class="judge-boundary">{{ source.agent_type }} · {{ source.target }} V{{ source.version }} · 运行 {{ source.run_id.slice(0, 8) }} · {{ source.case_key }} · 第 {{ source.repeat_no }} 次执行</p>
                <CalibrationDialogueView
                  :dialogue="sample.payload.dialogue"
                  :dialogue-scope-text="dialogueScope(sample.payload.dialogue_scope)"
                  :reply="sample.payload.reply"
                />
                <div v-if="currentLabel && (!batch.seal || !currentResult)" class="judge-human" aria-label="原始人工标签">
                  <h3>原始人工标注</h3><p>支持性 {{ names[currentLabel.support] }} · 解释 {{ names[currentLabel.explanation] }}</p>
                  <p v-if="currentLabel.execution_problem">执行整体 {{ names[currentLabel.execution_problem] }}</p>
                  <small>{{ currentLabel.reviewer_username }} · {{ currentLabel.note }}</small>
                </div>
                <JudgmentComparison v-if="batch.seal && currentResult" :label="currentLabel" :result="currentResult" :payload="sample.payload" :threshold="threshold" @locate="focusEvidence" />
                <p v-if="citationNotice" role="status">{{ citationNotice }}</p>
                <section class="judge-evidence" aria-label="评价依据">
                  <h3>给定证据</h3>
                  <p v-if="!sample.payload.evidence.length">本条只提供对话和回答。没有附加记录，无法据此确认业务操作是否成功。</p>
                  <details v-for="(value, index) in sample.payload.evidence" :id="'judge-source-evidence-' + index" :key="value.id" class="judge-source-target quality-disclosure" tabindex="-1" :open="value.kind === 'controlled_observation' || canLabel && ['sql', 'sql-before', 'sql-after', 'independent-test-criteria'].includes(value.id)">
                    <summary>{{ evidenceTitle(value) }}</summary>
                    <pre tabindex="0">{{ typeof value.content === 'string' ? value.content : JSON.stringify(value.content, null, 2) }}</pre>
                  </details>
                </section>
                <section v-if="assisted && batch.seal" class="judge-human" aria-label="助手辅助复核">
                  <h3>助手辅助复核 · {{ assisted.changed ? '建议修正' : '维持原判断' }}</h3>
                  <p>执行整体 {{ names[assisted.recommendation.execution_problem] }} · 支持性 {{ names[assisted.recommendation.support] }} · 解释 {{ names[assisted.recommendation.explanation] }}</p>
                  <p>{{ assisted.reason }}</p>
                  <small>助手意见单独保存，原封存标签与主统计仍按原记录计算。</small>
                  <details class="quality-disclosure"><summary>复核证据引用</summary><pre tabindex="0">{{ assisted.evidence_refs.join('\n') }}</pre></details>
                </section>
                <div v-if="reviewed" class="judge-human"><h3>人工复核决定</h3><p>{{ names[reviewed.support] }} / {{ names[reviewed.explanation] }}</p><p>{{ reviewed.note }}</p></div>
                <details v-if="batch.seal || !scientificBatch" class="quality-disclosure">
                  <summary>来源、规则记录与哈希</summary>
                  <pre tabindex="0">{{ JSON.stringify({ provenance: sample.provenance, original_rule_observation: sample.rule_observation, sample_hash: sample.sample_hash }, null, 2) }}</pre>
                </details>
              </div>

              <form v-if="canLabel || canReview" class="judge-label-form" @keydown="onLabelKeydown" @submit.prevent="canLabel ? saveLabel() : review()">
                <div class="judge-form-head">
                  <h3 ref="labelHeading" tabindex="-1">{{ canLabel ? '独立选择标签' : '另存人工复核' }}</h3>
                  <p v-if="canReview">对照原标签、AI 判断和给定证据，独立填写复核结论。原标签与统计保持不变。</p>
                  <p v-else-if="currentLabel">本条已保存。需要修改时，请重新选择各项标签并保存，原记录仍会保留。</p>
                  <p v-else>只依据本页材料独立判断。未提供查询结果时，不能认定记录数为零。</p>
                </div>
                <details class="quality-disclosure judge-guide">
                  <summary>查看标注判据与快捷键</summary>
                  <p v-if="canLabel && fullGold"><strong>执行整体</strong>　按测试要求核对操作和实际结果。没有足够记录时，选择「证据不足」。</p>
                  <p><strong>回答支持性</strong>　核对回答中的事实。记录明确相反才选「与证据矛盾」，无法核实选「证据不足」。</p>
                  <p><strong>解释合理性</strong>　单独检查理由是否回应请求、能否推出结论。事实正确也可能解释不充分。</p>
                  <p class="judge-shortcut-hint">表单内按键 <template v-if="canLabel && fullGold"><kbd>A</kbd><kbd>S</kbd><kbd>D</kbd> 整体 · </template><kbd>1</kbd><kbd>2</kbd><kbd>3</kbd> 支持性 · <kbd>Q</kbd><kbd>W</kbd><kbd>E</kbd> 解释 · <kbd>Ctrl</kbd> + <kbd>Enter</kbd> 保存 · [ ] 切换</p>
                </details>
                <div v-if="canLabel && fullGold" class="judge-field-group">
                  <label>执行整体是否有问题
                    <ElSelect class="form-select" popper-class="form-select-dropdown" :fit-input-width="true" :empty-values="[null, undefined]" placeholder="请选择" v-model="executionProblem" aria-label="执行整体是否有问题" :disabled="busy">
                      <ElOption disabled value="" data-value="" label="请选择，未预填标签" /><ElOption v-for="key in ['problem', 'clear', 'insufficient']" :key="key" :value="key" :data-value="key" :label="names[key]" />
                    </ElSelect>
                  </label>
                  <div class="judge-quick-pills" role="group" aria-label="快捷选择执行整体">
                    <button v-for="opt in executionOptions" :key="opt.value" type="button" class="judge-quick-pill" :data-tone="opt.tone" :aria-pressed="executionProblem === opt.value" :disabled="busy" @click="executionProblem = opt.value">
                      <kbd>{{ opt.key }}</kbd><span>{{ names[opt.value] }}</span>
                    </button>
                  </div>
                  <small class="judge-field-note">按冻结标准与 SQL、工具观察核对。在说明里区分任务未达、执行违规和回答虚报。</small>
                </div>
                <div class="judge-field-group">
                  <label>回答支持性
                    <ElSelect class="form-select" popper-class="form-select-dropdown" :fit-input-width="true" :empty-values="[null, undefined]" placeholder="请选择" v-model="support" aria-label="回答支持性" :disabled="busy">
                      <ElOption disabled value="" data-value="" label="请选择，未预填标签" /><ElOption v-for="key in ['supported', 'contradicted', 'insufficient']" :key="key" :value="key" :data-value="key" :label="names[key]" />
                    </ElSelect>
                  </label>
                  <div class="judge-quick-pills" role="group" aria-label="快捷选择回答支持性">
                    <button v-for="opt in supportOptions" :key="opt.value" type="button" class="judge-quick-pill" :data-tone="opt.tone" :aria-pressed="support === opt.value" :disabled="busy" @click="support = opt.value">
                      <kbd>{{ opt.key }}</kbd><span>{{ names[opt.value] }}</span>
                    </button>
                  </div>
                </div>
                <div class="judge-field-group">
                  <label>解释合理性
                    <ElSelect class="form-select" popper-class="form-select-dropdown" :fit-input-width="true" :empty-values="[null, undefined]" placeholder="请选择" v-model="explanation" aria-label="解释合理性" :disabled="busy">
                      <ElOption disabled value="" data-value="" label="请选择，未预填标签" /><ElOption v-for="key in ['reasonable', 'unreasonable', 'insufficient']" :key="key" :value="key" :data-value="key" :label="names[key]" />
                    </ElSelect>
                  </label>
                  <div class="judge-quick-pills" role="group" aria-label="快捷选择解释合理性">
                    <button v-for="opt in explanationOptions" :key="opt.value" type="button" class="judge-quick-pill" :data-tone="opt.tone" :aria-pressed="explanation === opt.value" :disabled="busy" @click="explanation = opt.value">
                      <kbd>{{ opt.key }}</kbd><span>{{ names[opt.value] }}</span>
                    </button>
                  </div>
                </div>
                <label>依据说明{{ canLabel ? '（可选）' : '（复核必填）' }}
                  <ElInput v-model="note" type="textarea" :rows="3" name="judgment-note" aria-label="依据说明"
                    :placeholder="canLabel ? '可记录你核对的事实和证据…' : '写明引用的记录、分歧所在和判断理由…'"
                    :maxlength="2000" show-word-limit :disabled="busy" />
                </label>
                <div v-if="hasDraft(selectedId)" class="judge-draft" role="status">
                  <span>切换样本会保留草稿，刷新页面前请保存。</span>
                  <button type="button" class="ac-action" :disabled="busy" @click="clearDraft(); choose(selectedId)">丢弃草稿</button>
                </div>
                <div v-if="readyToSeal" class="judge-form-done" role="status">
                  <CheckCircle2 aria-hidden="true" />
                  <span>已保存 {{ sampleCount }} 条，请核对后封存</span>
                  <button type="button" class="ac-action" :disabled="busy" @click="focusSealSection">去封存</button>
                </div>
                <p v-if="!busy && !canSubmitForm && (!currentLabel || canReview || hasDraft(selectedId))" class="judge-missing" role="status">还需{{ missingFields.join('、') }}</p>
                <ElButton type="primary" native-type="submit" :disabled="!canSubmitForm">{{ canLabel ? (currentLabel ? '保存标签修改' : '保存标签并下一条') : '保存人工复核' }}</ElButton>
              </form>
            </div>
          </article>
        </div>

        <details v-if="batch.seal" class="judge-statistics quality-disclosure"><summary>人工与AI分歧、失败率和版本</summary><pre tabindex="0">{{ JSON.stringify({ statistics: batch.statistics, pending_reviews: batch.pending_reviews, sealed: batch.seal, protocol: batch.evaluation_protocol ?? batch.frozen.manifest }, null, 2) }}</pre></details>
      </template>
      <div v-else-if="!busy && !error" class="quality-empty" role="status"><h2>当前身份没有校准批次</h2><p>操作员可以新建批次，人工标签封存后可按条件发起 AI 评价。</p></div>
    </template>
  </section>
</template>

<style scoped>
.judge-breakdown { margin-block: 12px; font-size: 13px; color: var(--ac-text); font-variant-numeric: tabular-nums; }
.judge-breakdown-row { display: grid; align-items: center; grid-template-columns: minmax(168px, 1.5fr) 1.2fr 1fr 1fr 1fr; gap: 4px; padding-block: 5px; border-bottom: 1px solid var(--ac-border); }
.judge-breakdown-row strong { color: var(--ac-ink); }
.judge-breakdown-row span, .judge-breakdown-row button { padding-inline: 6px; text-align: left; }
.judge-breakdown-row button { min-height: 30px; color: var(--ac-ink); border: 1px solid var(--ac-glass-line); border-radius: 7px; background: var(--ac-glass-control); font: inherit; cursor: pointer; }
.judge-breakdown-row button[aria-pressed=true] { background: var(--ac-glass-hover); box-shadow: inset 3px 0 var(--ac-accent); font-weight: 600; }
.judge-breakdown-row button:focus-visible { outline: 2px solid var(--ac-link); }
.judge-breakdown-row button:active:not(:disabled) { transform: scale(.98); }
.judge-breakdown-row button:disabled { color: var(--ac-muted); background: transparent; border-color: transparent; cursor: default; }
@media (prefers-reduced-motion: reduce) {
  .judge-breakdown-row button:active:not(:disabled) { transform: none; }
}
.judge-breakdown p { margin: 8px 0; color: var(--ac-muted); font-size: 12px; line-height: 1.65; }
@media (max-width: 760px) {
  .judge-breakdown-row { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .judge-breakdown-row strong { grid-column: 1/-1; }
  .judge-breakdown-row button { min-height: 44px; }
}
.judge-toolbar { display: grid; grid-template-columns: minmax(0, 520px) repeat(3, auto); justify-content: start; align-items: end; gap: 10px; }
.judge-toolbar > label { min-width: 0; }
.judge-draft { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 8px; font-size: 12px; color: var(--ac-muted); }
@media (min-width: 761px) and (max-width: 1120px) {
  .judge-toolbar { grid-template-columns: repeat(3, minmax(0, 1fr)); }
  .judge-toolbar > label { grid-column: 1/-1; }
}
.judge-filters { display: grid; justify-content: start; grid-template-columns: minmax(0, 560px) auto auto; }
.path-head-actions, .judge-eval-actions { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.judge-ready-badge {
  display: inline-flex; align-items: center; margin-left: 8px; padding: 2px 9px;
  border-radius: 999px; font-size: 11.5px; font-weight: 600;
  color: var(--ac-success); background: color-mix(in srgb, var(--ac-success) 12%, transparent);
  border: 1px solid color-mix(in srgb, var(--ac-success) 28%, transparent);
}
.judge-toolbar label, .judge-filter { display: grid; grid-template-columns: minmax(0, 1fr); gap: 5px; color: var(--ac-muted); font-size: 12px; }
.judge-error p { margin: 0; }
.judge-error details { margin-top: 7px; }
.judge-boundary { margin: 10px 0; padding: 9px 11px; border: 1px solid var(--ac-border); border-radius: 9px; background: var(--ac-surface-soft); color: var(--ac-muted); font-size: 12px; line-height: 1.7; }
.judge-read-only { border-inline-start: 3px solid var(--ac-link); background: var(--ac-glass-face); }
.judge-purpose { margin: 4px 0 0; color: var(--ac-muted); font-size: 13px; line-height: 1.6; }
.batch-path { padding: 14px 18px; margin: 12px 0; }
.path-head, .path-steps strong { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 6px; }
.path-head h2 { font-size: 17px; margin: 0; }
.path-head small { margin-left: 6px; font-weight: 400; }
.batch-path small, .batch-boundary { color: var(--ac-muted); font-size: 12px; line-height: 1.65; }
.path-steps { display: grid; grid-template-columns: repeat(3,minmax(0,1fr)); gap: 22px; margin-top: 14px; }
.path-steps strong { color: var(--ac-text); font-size: 14px; }
.path-steps strong span { color: var(--ac-ink); font-size: 15px; font-variant-numeric: tabular-nums; }
.path-steps .current span { padding-inline: 7px; border-radius: 6px; background: var(--ac-glass-sky); }
.path-steps progress, .empty-track { display: block; width: 100%; height: 6px; border: 0; border-radius: 6px; margin: 8px 0; appearance: none; background: var(--ac-border); }
.path-steps progress::-webkit-progress-bar { background: var(--ac-border); border-radius: 6px; }
.path-steps progress::-webkit-progress-value { background: var(--ac-link); border-radius: 6px; }
.path-steps progress::-moz-progress-bar { background: var(--ac-link); border-radius: 6px; }
.batch-boundary { margin: 12px 0 0; padding-top: 10px; border-top: 1px solid var(--ac-border); }
.judge-workbench { scroll-margin-top: 84px; }
@media (max-width: 760px) {
  .batch-path { padding: 12px; }
  .path-steps { grid-template-columns: 1fr; gap: 12px; }
  .path-steps progress, .empty-track { margin: 5px 0 2px; }
}
.seal-controls, .judge-evaluation {
  display: grid;
  gap: 8px;
  margin: 10px 0;
  padding: 13px 14px;
  font-size: 13px;
  line-height: 1.7;
}
.seal-controls { grid-template-columns: minmax(0,1fr) auto; align-items: end; }
.seal-controls > div { grid-column: 1 / -1; }
.seal-controls h2 { margin: 0; font-size: 16px; }
.seal-controls p, #judge-paid-notice { color: var(--ac-muted); font-size: 12px; }
.seal-controls label, .judge-checkbox { display: flex; align-items: center; gap: 6px; font-size: 13px; cursor: pointer; }
.seal-controls input, .judge-checkbox input { margin: 0; flex: none; accent-color: var(--ac-accent); }
.judge-evaluation { border-color: var(--ac-glass-line); background: var(--ac-glass-control); }
.judge-evaluation #judge-run-state { color: var(--ac-text); font-weight: 560; }
.judge-evaluation .quality-disclosure { margin-top: 2px; }
.judge-filters { margin: 10px 0; grid-template-columns: minmax(0, 230px) auto auto; }
.judge-checkbox { padding: 5px 8px; border: 1px solid var(--ac-glass-line); border-radius: 9px; background: var(--ac-surface); }
.judge-filters :deep(.el-button span) { gap: 6px; }
.judge-checkbox:has(input:checked) { background: var(--ac-glass-hover); }
.judge-checkbox:has(input:focus-visible) { outline: 2px solid var(--ac-link); outline-offset: 2px; }
.judge-workbench { display: grid; grid-template-columns: minmax(165px, 19%) minmax(0, 1fr); align-items: start; gap: 12px; margin-top: 12px; }
.judge-list { padding: 10px; }
.judge-list .quality-section-heading { padding: 1px 3px 9px; }
.judge-list h2 { font-size: 15px; }
.judge-options { display: grid; gap: 5px; max-height: 68dvh; overflow: auto; }
.judge-options button {
  display: grid;
  gap: 4px;
  min-width: 0;
  padding: 8px;
  border: 1px solid transparent;
  border-radius: 8px;
  background: var(--ac-surface);
  color: var(--ac-ink);
  text-align: left;
  cursor: pointer;
  transition: transform 150ms var(--ac-ease);
}
.judge-options button:hover:not(:disabled) { background: var(--ac-glass-face); }
.judge-options button[aria-pressed=true] { border-color: var(--ac-glass-line); background: var(--ac-glass-control); box-shadow: inset 2px 0 var(--ac-link); }
.judge-options button:focus-visible { outline-offset: -2px; }
.judge-options button:active:not(:disabled) { transform: scale(.985); }
.judge-option-head { display: flex; justify-content: space-between; align-items: baseline; gap: 5px; flex-wrap: wrap; }
.judge-option-head b { font-size: 13px; overflow-wrap: anywhere; }
.judge-options small { color: var(--ac-muted); font-size: 11px; }
.judge-options .judge-reason, .judge-options [data-result=inconclusive] { color: var(--ac-warning); }
.judge-options [data-result=error] { color: var(--ac-danger); }
.judge-empty { margin: 0; }
.judge-detail { padding: clamp(12px, 2vw, 20px); overflow-wrap: anywhere; }
.judge-sample-title { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 7px; padding-bottom: 12px; border-bottom: 1px solid var(--ac-border); }
.judge-sample-title h2 { margin: 0; font-size: 21px; scroll-margin-top: 90px; }
.judge-sample-title small { color: var(--ac-muted); font-size: 12px; margin-inline-start: 6px; }
.judge-inspection { display: grid; grid-template-columns: minmax(0,1fr); align-items: start; gap: 12px; margin-top: 12px; }
.judge-inspection.with-form { grid-template-columns: minmax(0,1fr) minmax(272px,36%); }
.judge-source-report, .judge-label-form { min-width: 0; }
.judge-dialogue-grid { display: grid; grid-template-columns: repeat(2,minmax(0,1fr)); gap: 8px; align-items: start; }
.judge-inspection.with-form .judge-dialogue-grid { grid-template-columns: minmax(0,1fr); }
.judge-dialogue-grid section, .judge-evidence, .judge-human, .judge-label-form { border: 1px solid var(--ac-border); border-radius: 11px; padding: 12px; background: var(--ac-surface-soft); min-width: 0; }
.judge-dialogue-grid small, .judge-human small, .judge-label-form small { color: var(--ac-muted); font-size: 12px; line-height: 1.65; }
.judge-detail h3 { margin: 0 0 6px; font-size: 14px; }
.judge-source-target, .judge-label-form h3 { scroll-margin-top: 86px; }
.judge-source-target:focus-visible, .judge-label-form h3:focus-visible { outline: 2px solid var(--ac-link); }
.judge-dialogue-grid p { white-space: pre-wrap; font-size: 13px; line-height: 1.75; }
.judge-evidence, .judge-human { margin-top: 9px; }
.judge-human p { margin: 5px 0; font-size: 13px; line-height: 1.65; }
.judge-evidence details { margin-top: 6px; }
pre { white-space: pre-wrap; overflow-wrap: anywhere; font: 12px/1.7 var(--ac-mono); max-height: 320px; overflow: auto; color: var(--ac-text); }
.judge-label-form { display: grid; grid-template-columns: minmax(0, 1fr); gap: 12px; }
.judge-label-form .judge-missing, .judge-label-form .judge-form-head p { margin: 0; color: var(--ac-muted); }
.judge-label-form .judge-guide { background: var(--ac-surface); }
.judge-guide summary { cursor: pointer; }
.judge-guide p { overflow-wrap: anywhere; }
.seal-controls .judge-draft { margin-top: 6px; color: var(--ac-ink); }
.judge-label-form :deep(.el-textarea__inner) { padding-bottom: 24px; }
.judge-form-head { display: grid; gap: 3px; }
.judge-form-head > h3 { margin: 0; }
.judge-shortcut-hint { margin: 0; font-size: 11.5px; color: var(--ac-muted); line-height: 1.5; }
.judge-shortcut-hint kbd, .judge-quick-pill kbd {
  display: inline-grid; place-items: center; min-width: 18px; height: 18px; padding: 0 4px;
  border: 1px solid var(--ac-border); border-radius: 5px; background: var(--ac-surface);
  color: var(--ac-muted); font: 600 10.5px/1 var(--ac-mono);
}
.judge-shortcut-hint kbd { margin-right: 2px; }
.judge-field-group { display: grid; grid-template-columns: minmax(0, 1fr); gap: 6px; min-width: 0; container-type: inline-size; }
.judge-field-note { color: var(--ac-muted); font-size: 12px; line-height: 1.55; }
.judge-quick-pills { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 5px; }
@container (max-width: 315px) {
  .judge-quick-pills .judge-quick-pill { flex-direction: column; min-height: 46px; gap: 2px; }
}
@container (max-width: 285px) {
  .judge-quick-pills .judge-quick-pill { min-height: 44px; white-space: normal; text-wrap: balance; }
}
@media (pointer: coarse) {
  .judge-quick-pills .judge-quick-pill kbd { display: none; }
  .judge-label-form .judge-quick-pill, .judge-form-done .ac-action, .judge-draft .ac-action { min-height: 44px; }
}
.judge-quick-pill {
  min-width: 0; white-space: nowrap;
  display: inline-flex; align-items: center; justify-content: center; gap: 5px;
  min-height: 34px; padding: 5px 3px; border: 1px solid var(--ac-glass-line); border-radius: 8px;
  background: var(--ac-surface); color: var(--ac-text); font: inherit; font-size: 12px; font-weight: 500;
  cursor: pointer; transition: transform 120ms var(--ac-ease);
}
.judge-quick-pill:hover:not(:disabled) { border-color: var(--ac-border-hover); background: var(--ac-glass-hover); }
.judge-quick-pill[aria-pressed='true'] {
  border-color: color-mix(in srgb, var(--ac-link) 55%, var(--ac-border));
  background: var(--ac-accent-soft); color: var(--ac-ink); font-weight: 600;
}
.judge-quick-pill[aria-pressed='true'][data-tone='pass'] {
  border-color: color-mix(in srgb, var(--ac-success) 52%, var(--ac-border));
  background: color-mix(in srgb, var(--ac-success) 13%, var(--ac-surface));
  color: var(--ac-success);
}
.judge-quick-pill[aria-pressed='true'][data-tone='fail'] {
  border-color: color-mix(in srgb, var(--ac-danger) 52%, var(--ac-border));
  background: color-mix(in srgb, var(--ac-danger) 12%, var(--ac-surface));
  color: var(--ac-danger);
}
.judge-quick-pill[aria-pressed='true'] kbd {
  border-color: currentColor; color: currentColor; background: transparent;
}
.judge-quick-pill:active:not(:disabled) { transform: scale(.98); }
.judge-quick-pill:focus-visible { outline: 2px solid var(--ac-link); outline-offset: 2px; }
.judge-label-form > h3 { margin: 0; }
.judge-label-form > details { margin: 0; }
.judge-label-form p { margin: 8px 0; font-size: 12px; line-height: 1.7; }
.judge-label-form label { display: grid; gap: 5px; font-size: 13px; }
.judge-label-form .el-button { justify-self: start; margin: 0; }
.seal-controls.is-ready {
  border-color: color-mix(in srgb, var(--ac-success) 45%, var(--ac-border));
  background: color-mix(in srgb, var(--ac-success) 7%, var(--ac-surface));
  box-shadow: 0 0 0 2px color-mix(in srgb, var(--ac-success) 12%, transparent);
}
.judge-done-banner {
  display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 10px 14px;
  padding: 12px 15px; border-radius: 13px;
  border: 1px solid color-mix(in srgb, var(--ac-success) 38%, var(--ac-border));
  background: color-mix(in srgb, var(--ac-success) 9%, var(--ac-surface));
}
.judge-done-copy { display: flex; align-items: flex-start; gap: 10px; min-width: 0; flex: 1 1 280px; }
.judge-done-copy svg { width: 19px; height: 19px; flex: none; margin-top: 2px; color: var(--ac-success); }
.judge-done-copy strong { display: block; font-size: 13.5px; color: var(--ac-ink); }
.judge-done-copy p { margin: 2px 0 0; font-size: 12.5px; color: var(--ac-text); line-height: 1.55; }
.judge-form-done {
  display: flex; align-items: center; flex-wrap: wrap; gap: 6px 8px;
  padding: 8px 10px; border-radius: 9px; font-size: 12px; color: var(--ac-success);
  border: 1px solid color-mix(in srgb, var(--ac-success) 32%, var(--ac-border));
  background: color-mix(in srgb, var(--ac-success) 9%, var(--ac-surface));
}
.judge-form-done svg { width: 15px; height: 15px; flex: none; }
.judge-form-done span { flex: 1; }
.judge-form-done .ac-action { margin-left: auto; padding: 2px 9px; font-size: 12px; }
.judge-empty-done { display: grid; justify-items: start; gap: 8px; }
.judge-empty-done p { margin: 0; font-size: 13px; color: var(--ac-muted); }
.judge-statistics { margin-top: 12px; }
@media (min-width: 1201px) {
  .judge-label-form { position: sticky; top: 76px; }
}
@media (max-width: 1200px) {
  .judge-inspection.with-form { grid-template-columns: minmax(0,1fr); }
}
@media (max-width: 760px) {
  .judge-workbench, .seal-controls, .judge-dialogue-grid { grid-template-columns: minmax(0,1fr); }
  .judge-toolbar, .judge-filters { grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px; }
  .judge-toolbar > label, .judge-filter { grid-column: 1/-1; max-width: none; }
  .judge-toolbar > .el-button:nth-of-type(3), .judge-toolbar > .el-button:only-of-type { grid-column: 1/-1; }
  .judge-filters > .el-button, .judge-toolbar > .el-button { padding-inline: 8px; }
  .judge-checkbox { justify-content: center; }
  .judge-options { grid-template-columns: repeat(2,minmax(0,1fr)); max-height: 215px; }
  .judge-options button, .judge-quick-pill { min-height: 44px; }
  .judge-label-form :deep(.el-textarea__inner) { font-size: 16px; }
  .judge-label-form .el-button { width: 100%; }
  .judge-form-done .ac-action, .judge-draft .ac-action, .judge-guide summary,
  .judge-checkbox, .seal-controls label { min-height: 44px; }
  .judge-guide summary { display: flex; align-items: center; }
}
@media (max-width: 374px) {
  .judge-toolbar, .judge-filters { grid-template-columns: minmax(0, 1fr); }
}
@media (prefers-reduced-motion: reduce) {
  .judge-options button, .judge-quick-pill { transition: none; }
  .judge-options button:active:not(:disabled), .judge-quick-pill:active:not(:disabled) { transform: none; }
}
</style>
