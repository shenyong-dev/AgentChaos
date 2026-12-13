<script setup lang="ts">
import { computed, ref, shallowRef, watch } from 'vue'
import { ElButton, ElTag } from 'element-plus'
import { session, sessionFetch } from '../api/session'

interface BatchSummary {
  run_id: string
  rubric_hash: string
  total_executions: number
  judged_executions: number
  verdict_counts: Record<string, number>
  dimension_averages: Array<{ key: string; name: string; average_score: number; count: number }>
  dimension_quality?: Array<{ key: string; name: string; insufficient: string[]; low_confidence: string[] }>
  confidence_threshold?: number
  mixed_protocols?: boolean
  items: Array<{ execution_id: string; result_hash: string }>
  boundary: string
  latest_job?: AsyncJudgeJob | null
  latest_job_unavailable?: boolean
}

interface BatchRequest {
  request_id: string
  only_failed: boolean
  max_executions: number
  after_execution_id?: string | null
}

interface AsyncJudgeJob {
  job_id: string
  run_id: string
  request_id: string
  status: 'queued' | 'running' | 'completed' | 'partial' | 'failed'
  only_failed: boolean
  after_execution_id: string | null
  max_executions: number | null
  uses_default_rubric: boolean
  can_retry: boolean
  total: number
  processed: number
  completed: number
  remaining: number
  errors: Array<{ execution_id: string | null; code: string; message: string }>
  next_after_execution_id: string | null
  summary: BatchSummary | null
}

const props = defineProps<{ runId: string }>()
const summary = ref<BatchSummary | null>(null)
const job = ref<AsyncJudgeJob | null>(null)
const pending = shallowRef<BatchRequest>()
const onlyFailed = ref(true)
const busy = ref(false)
const loading = ref(false)
const error = ref('')
let pollTimer: ReturnType<typeof setTimeout> | undefined
let viewController: AbortController
let pollVersion = 0

const activeJob = computed(() => job.value && ['queued', 'running'].includes(job.value.status))
const exclusions = computed(() => summary.value?.dimension_quality?.flatMap(dim => [
  { key: dim.key, name: dim.name, reason: '证据不足', ids: dim.insufficient },
  { key: dim.key, name: dim.name, reason: '低于门槛', ids: dim.low_confidence },
].filter(group => group.ids.length)) ?? [])
const hashes = computed(() => new Map(summary.value?.items?.map(item => [item.execution_id, item.result_hash])))
const canStart = computed(() => summary.value && !summary.value.latest_job_unavailable && !loading.value && !busy.value)
const canResume = computed(() => job.value?.status === 'partial' && job.value.remaining > 0 && job.value.uses_default_rubric && job.value.max_executions !== null)
const canRetry = computed(() => job.value?.can_retry && job.value.uses_default_rubric && job.value.max_executions !== null)
const statusLabel = computed(() => {
  switch (job.value?.status) {
    case 'queued': return '排队中'
    case 'running': return '评判中'
    case 'completed': return '已完成'
    case 'partial': return job.value.remaining ? '已暂停' : '已结束，有异常'
    case 'failed': return '任务异常'
    default: return ''
  }
})

function clearPoll() {
  pollVersion++
  if (pollTimer !== undefined) {
    clearTimeout(pollTimer)
    pollTimer = undefined
  }
}

class BatchRequestError extends Error {
  constructor(message: string, readonly status: number) { super(message) }
}

async function apiJson<T>(path: string, signal: AbortSignal, body?: BatchRequest): Promise<T> {
  const res = await sessionFetch(`/api/v1/judging${path}`, {
    method: body === undefined ? 'GET' : 'POST',
    headers: body === undefined ? undefined : { 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
    cache: 'no-store',
    signal: AbortSignal.any([signal, AbortSignal.timeout(20000)]),
  })
  const payload = await res.json()
  if (!res.ok) throw new BatchRequestError(payload.error?.message ?? `操作失败（HTTP ${res.status}）。`, res.status)
  return payload.data as T
}

function applyJob(value: AsyncJudgeJob, restoring = false) {
  job.value = value
  // A stored job snapshot can predate later single-execution judgments.
  if (!restoring && value.uses_default_rubric && value.summary) summary.value = value.summary
  if (activeJob.value || (restoring && value.uses_default_rubric)) onlyFailed.value = value.only_failed
  if (pending.value?.request_id === value.request_id) pending.value = undefined
  if (activeJob.value) schedulePoll(value.job_id, 1500)
}

async function loadSummary(clearError = true) {
  const signal = viewController.signal
  loading.value = true
  clearPoll()
  if (clearError) error.value = ''
  try {
    const current = await apiJson<BatchSummary>(`/runs/${encodeURIComponent(props.runId)}/assistant-summary`, signal)
    if (signal.aborted) return
    summary.value = current
    if (current.latest_job) applyJob(current.latest_job, true)
    else if (!current.latest_job_unavailable) job.value = null
    if (current.latest_job_unavailable) error.value = '批量任务状态暂不可读，请刷新状态。'
  } catch (e) {
    if (!signal.aborted) error.value = (e as Error).message
  } finally {
    if (!signal.aborted) loading.value = false
  }
}

function schedulePoll(jobId: string, delay: number) {
  clearPoll()
  const version = pollVersion
  pollTimer = setTimeout(() => void pollJob(jobId, version), delay)
}

async function pollJob(jobId: string, version: number) {
  const signal = viewController.signal
  const current = () => !signal.aborted && version === pollVersion
  try {
    const latest = await apiJson<AsyncJudgeJob>(
      `/runs/${encodeURIComponent(props.runId)}/assistant-jobs/${encodeURIComponent(jobId)}`,
      signal,
    )
    if (!current()) return
    error.value = ''
    applyJob(latest)
    if (!activeJob.value && (!latest.summary || !latest.uses_default_rubric)) void loadSummary()
  } catch (e) {
    if (!current()) return
    error.value = (e as Error).message
    if (e instanceof BatchRequestError && e.status === 404) job.value = null
    else if (!(e instanceof BatchRequestError) || e.status >= 500) schedulePoll(jobId, 3000)
  }
}

async function submit(body: BatchRequest) {
  if (busy.value || loading.value) return
  const signal = viewController.signal
  busy.value = true
  error.value = ''
  pending.value = body
  clearPoll()
  try {
    const created = await apiJson<AsyncJudgeJob>(
      `/runs/${encodeURIComponent(props.runId)}/assistant-evaluate/async`,
      signal, body,
    )
    if (!signal.aborted) applyJob(created)
  } catch (e) {
    if (signal.aborted) return
    if (e instanceof BatchRequestError && e.status < 500) pending.value = undefined
    error.value = (e as Error).message
    await loadSummary(false)
  } finally {
    if (!signal.aborted) busy.value = false
  }
}

function startBatch() {
  if (!canStart.value || activeJob.value || pending.value) return
  void submit({ request_id: crypto.randomUUID(), only_failed: onlyFailed.value, max_executions: 10 })
}

function resumeBatch(retry: boolean) {
  const existing = job.value
  if (retry && pending.value) { void submit(pending.value); return }
  if (!existing || existing.max_executions === null || !(retry ? canRetry.value : canResume.value)) return
  void submit({
    request_id: retry ? existing.request_id : crypto.randomUUID(),
    only_failed: existing.only_failed,
    max_executions: existing.max_executions,
    after_execution_id: retry ? existing.after_execution_id : existing.next_after_execution_id,
  })
}

watch([() => props.runId, session.epoch], (_, __, cleanup) => {
  viewController = new AbortController()
  const controller = viewController
  cleanup(() => { controller.abort(); clearPoll() })
  summary.value = null
  job.value = null
  pending.value = undefined
  onlyFailed.value = true
  busy.value = false
  clearPoll()
  void loadSummary()
}, { immediate: true })
</script>

<template>
  <section class="batch-judge-card ac-material-card" aria-label="整批 AI 辅助评判">
    <div class="batch-judge-head">
      <div>
        <h3>整批 AI 辅助评判</h3>
        <p v-if="summary" aria-live="polite">
          已评判 {{ summary.judged_executions }} / {{ summary.total_executions }} 条执行
          <span v-if="summary.verdict_counts.inconclusive"> · 待核对 {{ summary.verdict_counts.inconclusive }} 条</span>
          <span v-if="summary.verdict_counts.error"> · 评判异常 {{ summary.verdict_counts.error }} 条</span>
          <span v-if="summary.judged_executions && !summary.dimension_averages.length"> · 暂无达到置信要求的评分</span>
        </p>
        <p v-else-if="loading">正在读取本运行 AI 辅助评判汇总…</p>
        <p v-else>可对当前开发运行的终态执行发起后台批量 AI 辅助评分。</p>
      </div>
      <div class="batch-judge-controls">
        <label class="batch-judge-toggle">
          <input v-model="onlyFailed" name="onlyFailed" type="checkbox" :disabled="loading || busy || Boolean(activeJob) || Boolean(pending)" />
          <span>仅评判失败用例</span>
        </label>
        <ElButton
          type="primary"
          size="small"
          :loading="busy || Boolean(activeJob) && !canRetry"
          :disabled="!canStart || Boolean(activeJob) || Boolean(pending)"
          @click="startBatch"
        >
          {{ activeJob ? `评判中 (${job?.processed ?? 0}/${job?.total ?? 0})` : '发起整批 AI 评判' }}
        </ElButton>
        <ElButton
          v-if="canResume && !pending"
          size="small"
          :disabled="!canStart"
          @click="resumeBatch(false)"
        >
          继续评判剩余项（{{ job?.remaining }}）
        </ElButton>
        <ElButton v-if="canRetry || pending" size="small" :disabled="busy || loading" @click="resumeBatch(true)">
          重新提交原任务
        </ElButton>
        <ElButton v-if="error && !busy" size="small" :loading="loading" @click="loadSummary()">
          刷新状态
        </ElButton>
      </div>
    </div>
    <ul v-if="job?.errors.length" class="batch-judge-errors">
      <li v-for="(item, index) in job.errors" :key="index">{{ item.message }}</li>
    </ul>
    <p v-if="error" class="evidence-error" role="alert">{{ error }}</p>
    <div v-if="job" class="batch-judge-progress" role="status">
      <ElTag size="small" :type="job.status === 'completed' ? 'success' : job.status === 'failed' ? 'danger' : 'warning'">{{ statusLabel }}</ElTag>
      <span>{{ job.only_failed ? '仅失败用例' : '全部用例' }}</span>
      <span>本批进度 {{ job.processed }} / {{ job.total }}（已返回 {{ job.completed }}<template v-if="job.errors.length"> · 异常 {{ job.errors.length }}</template>）</span>
    </div>
    <p v-if="summary?.mixed_protocols" class="batch-judge-note">本次汇总含不同评判配置，仅供逐条复核。</p>
    <div v-else-if="summary?.dimension_averages.length" class="batch-judge-dims" aria-label="维度平均分">
      <span v-for="dim in summary.dimension_averages" :key="dim.key" class="batch-judge-dim">
        {{ dim.name }} <strong>{{ dim.average_score }}/5</strong>（{{ dim.count }} 条）
      </span>
    </div>
    <details v-if="exclusions.length" class="batch-exclusions">
      <summary>未计入均分的维度 · 把握门槛 {{ summary?.confidence_threshold }}</summary>
      <div v-for="group in exclusions" :key="group.key + group.reason">
        <span>{{ group.name }} · {{ group.reason }} {{ group.ids.length }} 条</span>
        <template v-for="id in group.ids" :key="id">
          <RouterLink v-if="hashes.get(id)" class="ac-action" :to="{ path: '/semantic/' + id, query: { result: hashes.get(id) } }"
            :aria-label="'查看执行 ' + id + ' 的' + group.name + '评判'">{{ id.slice(0, 8) }}</RouterLink>
          <span v-else>{{ id.slice(0, 8) }} 缺少回执标识</span>
        </template>
      </div>
    </details>
  </section>
</template>

<style scoped>
.batch-judge-card {
  display: grid; gap: 10px; margin-bottom: 12px; padding: 14px 16px;
  border: 1px solid var(--ac-glass-line); border-radius: 16px;
}
.batch-judge-head { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 10px 16px; }
.batch-judge-head h3 { margin: 0; font-size: 1rem; color: var(--ac-ink); }
.batch-judge-head p { margin: 4px 0 0; font-size: 12px; color: var(--ac-muted); }
.batch-judge-controls { display: flex; flex-wrap: wrap; align-items: center; gap: 10px; }
.batch-judge-toggle { display: inline-flex; align-items: center; gap: 6px; font-size: 13px; color: var(--ac-text); cursor: pointer; }
.batch-judge-progress { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; font-size: 13px; color: var(--ac-text); }
.batch-judge-errors { margin: 0; padding-inline-start: 18px; color: var(--ac-muted); font-size: 13px; }
.batch-judge-dims { display: flex; flex-wrap: wrap; gap: 8px; }
.batch-judge-dim {
  display: inline-flex; align-items: center; gap: 5px; padding: 3px 10px;
  border: 1px solid var(--ac-glass-line); border-radius: 999px;
  background: var(--ac-glass-control); font-size: 12px; color: var(--ac-text);
}
.batch-judge-dim strong { color: var(--ac-ink); }
.batch-exclusions, .batch-judge-note { font-size: 13px; color: var(--ac-text); margin: 0; overflow-wrap: anywhere; }
.batch-exclusions summary { cursor: pointer; color: var(--ac-ink); font-weight: 600; line-height: 2; }
.batch-exclusions div { display: flex; flex-wrap: wrap; align-items: center; column-gap: 12px; padding-block: 4px; border-top: 1px solid var(--ac-border); }
.batch-exclusions a.ac-action { font-family: var(--ac-mono); }
.batch-exclusions :focus-visible { outline: 2px solid var(--ac-link); outline-offset: 2px; }
@media (max-width: 760px) {
  .batch-exclusions summary { min-height: 44px; line-height: 44px; }
  .batch-exclusions span { flex-basis: 100%; }
  .batch-judge-dim { flex-wrap: wrap; overflow-wrap: anywhere; border-radius: 10px; }
  .batch-judge-controls :deep(.el-button), .batch-judge-toggle { min-height: 44px; }
}
</style>
