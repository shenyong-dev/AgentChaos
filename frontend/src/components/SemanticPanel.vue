<script setup lang="ts">
import { canOperate, canReview } from '../roles'
import InfoHint from './InfoHint.vue'
import { sessionFetch } from '../api/session'
import { sceneLabel, type BatchScene, type ScientificStatus } from '../calibration'
import { computed, ref, watch, onBeforeUnmount } from 'vue'
import { ElButton, ElInput, ElSelect, ElOption } from 'element-plus'
import { Refresh, Right } from '@element-plus/icons-vue'
import 'element-plus/es/components/button/style/css'
import 'element-plus/es/components/input/style/css'

type Assessment = { label: string; confidence: number; reason: string; evidence_refs: string[] }
type JudgeMode = 'calibrated' | 'assistant'
type RubricDimensionResult = {
  key: string
  name?: string
  label: string
  score: number | null
  confidence: number
  reason: string
  evidence_refs: string[]
  issue_turn?: number | null
}
type Result = {
  result_hash: string
  status: string
  reason?: string
  source: string
  mode: string
  judge_mode?: JudgeMode
  input_hash: string
  assessment?: {
    support?: Assessment
    explanation?: Assessment
    suspected_cause?: string
    improvement_suggestion?: string
    dimensions?: RubricDimensionResult[]
    average_score?: number | null
    conclusion?: string
  }
  protocol: { model: string; threshold: number; version?: string }
  usage?: unknown
}
type Review = { ai_result_hash: string; support: string; explanation: string; note: string; reviewer_username: string }
type Access = { role: string; judge_enabled: boolean; assistant_enabled?: boolean; assistant_reason?: string | null }
type CalibrationBatchSummary = { batch_id: string; created_at: string; scene?: BatchScene }
type CalibrationBatchDetail = { batch_id: string; scientific?: ScientificStatus }
type CalibrationGuide = {
  title: string
  detail: string
  actionLabel: string
  to: { path: string; query?: Record<string, string> }
}

const props = defineProps<{
  executionId: string
  authorization: string
  standalone?: boolean
  resultHash?: string | null
  adapterType?: string
  initialCalibration?: string
}>()
const emit = defineEmits<{ notFound: [executionId: string] }>()
const data = ref<{ items: Result[]; human_reviews: Review[]; adapter_type?: string | null }>(), access = ref<Access>()
const busy = ref(false), error = ref(''), calibration = ref(props.initialCalibration ?? ''), support = ref(''), explanation = ref(''), note = ref('')
const calibrationBatches = ref<CalibrationBatchSummary[]>([]), batchesLoaded = ref(false), loadingBatches = ref(false)
const status = ref<ScientificStatus>(), checking = ref(false), checkError = ref(''), listError = ref('')
let checkSeq = 0
const selectedMode = ref<JudgeMode>()
const adapter = computed(() => data.value?.adapter_type === undefined ? props.adapterType : data.value.adapter_type)
const booking = computed(() => adapter.value === 'langgraph_booking')
const researchLink = computed(() => ({ path: '/judging', query: { create: 'scientific', return_execution: props.executionId } }))
const calibrationGuide = computed<CalibrationGuide | null>(() => {
  const state = status.value
  if (!booking.value || !state || state.ready) return null
  const titles = {
    practice: '该批次仅用于日常评价', offline: '离线批次不能用于真实评价',
    outdated: '需要重新校准', label: '等待人工封存', evaluate: '等待批次评价',
    review: '等待分歧复核', unusable: '暂无可比评价', ready: '已核对',
  }
  const step = state.stage
  const restart = ['practice', 'offline', 'outdated'].includes(step)
  const query: Record<string, string> = { return_execution: props.executionId }
  if (step === 'review') query.pending = '1'
  if (step === 'evaluate') query.focus = 'evaluate'
  return {
    title: titles[step], detail: state.reason,
    actionLabel: restart ? '新建科研批次' : step === 'evaluate' ? '查看评价条件' : '查看批次',
    to: restart ? researchLink.value : { path: '/judging/' + calibration.value.trim(), query },
  }
})
const views = [
  { mode: 'assistant', label: '日常评判' },
  { mode: 'calibrated', label: '科研校准' },
] as const
let revision = 0, alive = true

const pinned = computed(() => props.resultHash !== undefined)
const activeMode = computed(() => pinned.value ? 'assistant' : selectedMode.value ?? data.value?.items.at(-1)?.judge_mode ?? 'calibrated')
const visibleResults = computed(() => data.value?.items.filter(item =>
  (item.judge_mode ?? 'calibrated') === activeMode.value && (!pinned.value || item.result_hash === props.resultHash),
) ?? [])
const latest = computed(() => visibleResults.value.at(-1))
const canSwitch = computed(() => views.every(view => data.value?.items.some(
  item => (item.judge_mode ?? 'calibrated') === view.mode,
)))
const human = computed(() => data.value?.human_reviews.find(x => x.ai_result_hash === latest.value?.result_hash))
const semanticDimensions = computed(() => [
  { title: '回答支持性', rating: latest.value?.assessment?.support },
  { title: '解释合理性', rating: latest.value?.assessment?.explanation },
])
const names: Record<string, string> = {
  supported: '有依据', contradicted: '与证据矛盾', insufficient: '证据不足',
  reasonable: '解释合理', unreasonable: '解释不合理',
  pass: '通过', warn: '需关注', fail: '存在问题', unconfirmed: '低于门槛',
  passed: 'AI认为可接受', failed: 'AI发现问题', inconclusive: 'AI不确定', error: '裁判错误',
}
const evidenceNames: Record<string, string> = {
  business_snapshot: '业务快照与回执', dialogue: '对话片段', reply: '最后回复',
  trace_events: '调用轨迹', manual_inputs: '人工补充输入', rule_assertions: '规则判定', public_rules: '冻结知识',
}

// Old receipts can contain a raw mean even when a score missed the threshold.
function ratingKey(dim: RubricDimensionResult) {
  if (dim.label === 'insufficient') return dim.label
  return latest.value && dim.confidence >= latest.value.protocol.threshold ? dim.label : 'unconfirmed'
}
const completeScore = computed(() => {
  const assessment = latest.value?.assessment
  return assessment?.dimensions?.length && assessment.dimensions.every(
    dim => dim.score != null && ratingKey(dim) !== 'unconfirmed' && dim.label !== 'insufficient',
  ) ? assessment.average_score : null
})
const dimensionTally = computed(() => {
  const dims = latest.value?.assessment?.dimensions
  if (!dims?.length) return []
  const order = ['pass', 'warn', 'fail', 'insufficient', 'unconfirmed'] as const
  return order
    .map(key => ({ key, label: names[key], count: dims.filter(d => ratingKey(d) === key).length }))
    .filter(item => item.count > 0)
})

function toneForLabel(label: string) {
  if (label === 'pass' || label === 'supported' || label === 'reasonable') return 'pass'
  if (label === 'warn') return 'warn'
  if (label === 'fail' || label === 'contradicted' || label === 'unreasonable') return 'fail'
  return 'muted'
}

async function api<T>(path: string, body?: unknown): Promise<T> {
  const r = await sessionFetch(`/api/v1/judging${path}`, {
    method: body ? 'POST' : 'GET',
    headers: { Authorization: props.authorization, ...(body ? { 'Content-Type': 'application/json' } : {}) },
    body: body ? JSON.stringify(body) : undefined,
    cache: 'no-store',
    signal: AbortSignal.timeout(body ? 60000 : 20000),
  })
  const value = await r.json()
  if (!r.ok) {
    const err = new Error(`${value.error?.message ?? '读取失败'}（HTTP ${r.status}）`) as Error & { status?: number; code?: string }
    err.status = r.status
    err.code = value.error?.code
    throw err
  }
  return value.data
}

async function load() {
  const current = ++revision
  const executionId = props.executionId
  busy.value = true; error.value = ''
  try {
    const identity = await api<Access>('/access')
    const result = await api<{ items: Result[]; human_reviews: Review[]; adapter_type?: string | null }>(`/executions/${executionId}`)
    if (alive && current === revision) { access.value = identity; data.value = result }
  } catch (e) {
    if (alive && current === revision) {
      error.value = (e as Error).message
      if ((e as Error & { status?: number }).status === 404) emit('notFound', executionId)
    }
  } finally {
    if (alive && current === revision) busy.value = false
  }
}

function selectMode(mode: JudgeMode) {
  selectedMode.value = mode
  support.value = ''; explanation.value = ''; note.value = ''
}

async function checkCalibration() {
  const ticket = ++checkSeq
  const id = calibration.value.trim()
  status.value = undefined
  checkError.value = ''
  checking.value = false
  if (!booking.value || !id || pinned.value || !canOperate(access.value?.role)) return
  if (!/^[\da-f]{8}-(?:[\da-f]{4}-){3}[\da-f]{12}$/i.test(id)) {
    checkError.value = '请输入完整的批次 UUID。'
    return
  }
  checking.value = true
  try {
    const detail = await api<CalibrationBatchDetail>('/calibrations/' + encodeURIComponent(id))
    if (detail.batch_id !== id.toLowerCase() || !detail.scientific) throw new Error('无法核对该批次资格，请刷新。')
    if (alive && ticket === checkSeq) status.value = detail.scientific
  } catch (e) {
    if (alive && ticket === checkSeq) checkError.value = (e as Error).message
  } finally {
    if (ticket === checkSeq) checking.value = false
  }
}
watch([calibration, booking, access], checkCalibration, { flush: 'sync' })

async function evaluate(mode: JudgeMode) {
  if (busy.value || (mode === 'calibrated' && (!booking.value || !status.value?.ready))) return
  const current = ++revision
  busy.value = true; error.value = ''
  try {
    const body = mode === 'assistant'
      ? { request_id: crypto.randomUUID(), mode: 'assistant' }
      : { request_id: crypto.randomUUID(), mode: 'calibrated', calibration_batch_id: calibration.value.trim() }
    await api(`/executions/${props.executionId}`, body)
    if (alive && current === revision) {
      selectMode(mode)
      await load()
    }
  } catch (e) {
    if (alive && current === revision) {
      const err = e as Error & { status?: number; code?: string }
      error.value = err.message
      if (mode === 'calibrated' && err.status === 409) await checkCalibration()
    }
  } finally {
    if (alive && current === revision) busy.value = false
  }
}

async function review() {
  busy.value = true; error.value = ''
  try {
    await api(`/executions/${props.executionId}/review`, {
      request_id: crypto.randomUUID(),
      ai_result_hash: latest.value!.result_hash,
      support: support.value,
      explanation: explanation.value,
      note: note.value,
    })
    await load()
  } catch (e) {
    error.value = (e as Error).message
  } finally {
    busy.value = false
  }
}

function batchOptionLabel(item: CalibrationBatchSummary) {
  const prefix = item.scene ? `${sceneLabel(item.scene)} · ` : ''
  const when = new Date(item.created_at)
  const timeText = Number.isNaN(when.getTime()) ? item.created_at : when.toLocaleString('zh-CN', { hour12: false })
  return `${prefix}${item.batch_id.slice(0, 8)} · ${timeText}`
}

async function ensureCalibrationBatches(force = false) {
  if (!props.authorization || loadingBatches.value || (batchesLoaded.value && !force)) return
  loadingBatches.value = true
  listError.value = ''
  try {
    calibrationBatches.value = await api<CalibrationBatchSummary[]>('/calibrations')
    batchesLoaded.value = true
  } catch (e) {
    listError.value = '读取批次失败，可重新展开或输入 UUID。' + (e as Error).message
  } finally {
    loadingBatches.value = false
  }
}

watch(() => props.initialCalibration, next => {
  calibration.value = next ?? ''
})


watch(() => [props.executionId, props.authorization], () => {
  revision++
  selectedMode.value = undefined
  ++checkSeq
  status.value = undefined
  calibrationBatches.value = []
  listError.value = ''
  support.value = ''; explanation.value = ''; note.value = ''
  access.value = undefined; data.value = undefined
  batchesLoaded.value = false
  if (props.executionId && props.authorization) void load()
}, { immediate: true })
onBeforeUnmount(() => { alive = false; revision++ })
</script>

<template>
  <section class="semantic-panel ac-material-card" aria-label="语义辅助评价" :aria-busy="busy">
    <header class="semantic-header">
      <div class="semantic-title-bar">
        <div class="heading-with-info">
          <h2>AI 辅助评价</h2>
          <InfoHint label="评价范围" text="日常评判面向开发集，基于对话、回执、轨迹与规则输出四维评分；科研校准须匹配 30 条盲评批次。所有结果仅供辅助参考，不替代规则判定与人工复核。" />
        </div>
        <div v-if="canSwitch && !pinned" class="semantic-segmented" role="group" aria-label="查看评判模式">
          <button
            v-for="view in views"
            :key="view.mode"
            type="button"
            class="semantic-segment-btn"
            :aria-pressed="activeMode === view.mode"
            :disabled="busy"
            @click="selectMode(view.mode)"
          >
            {{ view.label }}
          </button>
        </div>
      </div>
      <div class="semantic-toolbar-actions">
        <ElButton
          v-if="data && !pinned && canOperate(access?.role)"
          type="primary"
          size="small"
          :disabled="busy || !access?.assistant_enabled"
          :title="access?.assistant_enabled ? '相同证据复用原回执，首次调用计费' : (access?.assistant_reason ?? '当前服务暂未开放日常评判')"
          @click="evaluate('assistant')"
        >
          发起日常AI辅助评判
        </ElButton>
        <ElButton class="ac-action semantic-refresh-btn" size="small" :icon="Refresh" :disabled="busy" @click="load">
          刷新AI记录
        </ElButton>
      </div>
    </header>

    <p v-if="error" role="alert" class="evidence-error semantic-alert">{{ error }}</p>
    <p v-if="data && !pinned && canOperate(access?.role) && access?.assistant_enabled" class="semantic-empty">日常评判首次调用计费，相同证据复用已有回执。</p>
    <p v-if="busy && !data" role="status" class="semantic-empty">正在读取评价记录…</p>

    <template v-if="data">
      <p v-if="pinned" class="semantic-receipt" role="status">
        {{ latest ? '正在查看批量汇总引用的评判回执。' : '未找到汇总引用的原回执，请返回运行刷新汇总。' }}
        <RouterLink class="ac-action" :to="'/semantic/' + executionId">查看最新记录</RouterLink>
      </p>
      <div v-if="!latest && !pinned" class="semantic-empty" role="status">
        <strong>暂无AI辅助评价。</strong>
        <span v-if="canOperate(access?.role) && access?.assistant_enabled">点击右上角按钮即可生成四维评分与改进建议。</span>
        <span v-else-if="canOperate(access?.role) && access?.assistant_reason">{{ access.assistant_reason }}</span>
      </div>

      <template v-else-if="latest">
        <!-- Hero Verdict Banner -->
        <div class="semantic-hero" :data-result="latest.status">
          <div class="semantic-hero-main">
            <span class="semantic-hero-dot" aria-hidden="true" />
            <div class="semantic-hero-copy">
              <div class="semantic-hero-title-row">
                <h3>{{ names[latest.status] ?? latest.status }}</h3>
                <span class="semantic-pill semantic-pill--mode">
                  {{ latest.judge_mode === 'assistant' ? '日常智能辅助 · AI辅助结论' : '科研校准模式' }}
                </span>
              </div>
              <div v-if="dimensionTally.length" class="semantic-tally" aria-label="维度分布">
                <span v-for="item in dimensionTally" :key="item.key" class="semantic-tally-chip" :data-tone="toneForLabel(item.key)">
                  {{ item.count }} {{ item.label }}
                </span>
              </div>
              <p v-else-if="latest.reason" class="semantic-hero-reason">{{ latest.reason }}</p>
            </div>
          </div>
          <div v-if="typeof completeScore === 'number'" class="semantic-score-pill">
            <span class="semantic-score-label">综合均值 {{ completeScore }} / 5</span>
            <span class="semantic-score-track" aria-hidden="true">
              <span class="semantic-score-fill" :style="{ width: `${completeScore * 20}%` }" />
            </span>
          </div>
        </div>

        <p v-if="dimensionTally.length && completeScore == null" class="semantic-dim-meta">
          部分维度缺少证据或把握低于 {{ latest.protocol.threshold }}，不计算综合均值。原评分可在原始记录中查看。
        </p>
        <div v-if="latest.assessment?.dimensions?.length" class="semantic-bento">
          <article
            v-for="dim in latest.assessment.dimensions"
            :key="dim.key"
            class="semantic-dim-card"
            :data-tone="toneForLabel(ratingKey(dim))"
          >
            <header class="semantic-dim-head">
              <div class="semantic-dim-title">
                <h4>{{ dim.name ?? dim.key }}</h4>
                <span class="semantic-status-chip" :data-tone="toneForLabel(ratingKey(dim))">
                  {{ names[ratingKey(dim)] }}
                </span>
              </div>
              <div v-if="dim.score != null && ratingKey(dim) !== 'unconfirmed'" class="semantic-meter" :aria-label="`评分 ${dim.score} 分，满分 5 分`">
                <span class="semantic-meter-bars" aria-hidden="true">
                  <i v-for="step in 5" :key="step" :class="{ filled: step <= dim.score }" />
                </span>
                <span class="semantic-meter-num">{{ dim.score }}/5</span>
              </div>
            </header>

            <p class="semantic-dim-reason">{{ dim.reason }}</p>

            <footer class="semantic-dim-foot">
              <span v-if="dim.evidence_refs.length" class="semantic-evidence-chip">
                依据 {{ dim.evidence_refs.map(ref => evidenceNames[ref] ?? ref).join('、') }}
              </span>
              <span class="semantic-dim-meta">
                <template v-if="dim.issue_turn"><strong class="semantic-turn-tag">{{ ratingKey(dim) === 'fail' || ratingKey(dim) === 'warn' ? '问题位于' : '核对' }}第 {{ dim.issue_turn }} 轮</strong> · </template>
                把握 {{ dim.confidence }}
              </span>
            </footer>
          </article>
        </div>

        <!-- Calibrated 2-Dimension Grid -->
        <div v-else-if="activeMode === 'calibrated'" class="semantic-bento">
          <article
            v-for="{ title, rating } in semanticDimensions"
            :key="title"
            class="semantic-dim-card"
            :data-tone="rating ? toneForLabel(rating.label) : 'muted'"
          >
            <header class="semantic-dim-head">
              <div class="semantic-dim-title">
                <h4>{{ title }}</h4>
                <span v-if="rating" class="semantic-status-chip" :data-tone="toneForLabel(rating.label)">
                  {{ names[rating.label] ?? rating.label }}
                </span>
              </div>
            </header>
            <template v-if="rating">
              <p class="semantic-dim-reason">{{ rating.reason }}</p>
              <footer class="semantic-dim-foot">
                <span class="semantic-evidence-chip">证据 {{ rating.evidence_refs.join('、') }}</span>
                <span class="semantic-dim-meta">模型自报把握 {{ rating.confidence }}</span>
              </footer>
            </template>
            <p v-else class="semantic-dim-reason">裁判未提供可用评分，须人工核对。</p>
          </article>
        </div>

        <!-- Elevated Insights Callout (Root Cause + Suggestion) -->
        <div
          v-if="latest.assessment?.suspected_cause || latest.assessment?.improvement_suggestion"
          class="semantic-insights"
        >
          <section v-if="latest.assessment?.suspected_cause" class="semantic-insight-card semantic-insight-card--cause">
            <span class="semantic-insight-label">待核对的原因</span>
            <p>根因候选：{{ latest.assessment.suspected_cause }}</p>
          </section>
          <section v-if="latest.assessment?.improvement_suggestion" class="semantic-insight-card semantic-insight-card--fix">
            <span class="semantic-insight-label">优化方向</span>
            <p>改进建议：{{ latest.assessment.improvement_suggestion }}</p>
          </section>
        </div>

        <!-- Human Review Banner -->
        <div v-if="human" class="semantic-human">
          <div class="semantic-human-head">
            <h4>人工复核</h4>
            <span class="semantic-pill">{{ names[human.support] }} / {{ names[human.explanation] }}</span>
          </div>
          <p>{{ human.reviewer_username }}：{{ human.note }}</p>
        </div>

        <!-- Compact Footer Row: Technical Details + Reviewer Link -->
        <div class="semantic-meta-row">
          <details class="semantic-raw">
            <summary>原始记录与用量</summary>
            <pre tabindex="0">{{ JSON.stringify(visibleResults, null, 2) }}</pre>
          </details>
          <RouterLink v-if="!human && !standalone" class="ac-action semantic-review-link" :to="'/semantic/' + executionId">
            reviewer 复核 <Right aria-hidden="true" />
          </RouterLink>
        </div>
      </template>

      <p v-if="!pinned && canOperate(access?.role) && !booking" class="semantic-empty">
        {{ adapter ? '当前对象可使用日常评判，科研校准仅适用于场地预约。' : '暂未确认对象类型，可使用日常评判。' }}
      </p>
      <div v-if="!pinned && canOperate(access?.role) && booking" class="semantic-calibrated-dock">
        <div class="semantic-dock-label">
          <span>科研校准</span>
          <InfoHint
            label="科研校准要求"
            text="需先完成同版本 30 条盲评与分歧复核并选择或填入校准批次 UUID。评估将产生模型调用费用。"
          />
        </div>
        <ElSelect
          :model-value="calibrationBatches.some(b => b.batch_id === calibration) ? calibration : ''"
          class="semantic-dock-picker"
          size="small"
          clearable
          filterable
          :fit-input-width="false"
          :loading="loadingBatches"
          placeholder="选择已有校准批次"
          aria-label="选择已有校准批次"
          no-data-text="暂无批次，请选择「新建科研批次」"
          :disabled="busy"
          @visible-change="open => open && ensureCalibrationBatches()"
          @update:model-value="v => calibration = String(v ?? '')"
        >
          <ElOption
            v-for="item in calibrationBatches"
            :key="item.batch_id"
            :value="item.batch_id"
            :label="batchOptionLabel(item)"
          />
        </ElSelect>
        <ElInput
          v-model="calibration"
          class="semantic-dock-input"
          size="small"
          aria-label="已审核校准批次"
          placeholder="或直接粘贴 30 条盲评批次 UUID"
          :disabled="busy"
        />
        <div class="semantic-dock-actions">
          <RouterLink class="ac-action semantic-dock-link" :to="researchLink">
            新建科研批次 <Right aria-hidden="true" />
          </RouterLink>
          <ElButton
            size="small"
            :disabled="busy || !access?.judge_enabled || !status?.ready || checking"
            @click="evaluate('calibrated')"
          >
            请求AI辅助评价
          </ElButton>
        </div>
      </div>

      <template v-if="!pinned && canOperate(access?.role) && booking">
        <p v-if="listError" role="alert">{{ listError }}</p>
        <p v-if="checking" role="status">正在核对批次…</p>
        <p v-else-if="checkError" role="alert">{{ checkError }} <button class="ac-action" @click="checkCalibration">重新核对</button></p>
        <div v-else-if="calibrationGuide" class="semantic-guide-card" role="status">
          <div class="semantic-guide-copy"><strong>{{ calibrationGuide.title }}</strong><p>{{ calibrationGuide.detail }}</p></div>
          <RouterLink class="ac-action semantic-guide-cta" :to="calibrationGuide.to">{{ calibrationGuide.actionLabel }} <Right aria-hidden="true" /></RouterLink>
        </div>
        <p v-else-if="status?.ready" role="status">批次核对通过。{{ access?.judge_enabled ? '点击请求将调用付费模型。' : '当前账号未开放模型评价。' }}</p>
        <p v-else class="semantic-empty">选择已完成的 30 条预约盲评批次，核对通过后才可发起付费评价。</p>
      </template>

      <!-- Reviewer Adjudication Form -->
      <form
        v-if="canReview(access?.role) && activeMode === 'calibrated' && latest && !human"
        class="semantic-review-form"
        @submit.prevent="review"
      >
        <div class="semantic-review-head">
          <h3>独立人工复核</h3>
        </div>
        <div class="semantic-review-fields">
          <label>
            回答支持性
            <ElSelect class="form-select" popper-class="form-select-dropdown" :fit-input-width="true" :empty-values="[null, undefined]" placeholder="请选择" v-model="support" aria-label="人工支持性">
              <ElOption disabled value="" data-value="" label="请选择" />
              <ElOption v-for="v in ['supported', 'contradicted', 'insufficient']" :key="v" :value="v" :data-value="v" :label="names[v]" />
            </ElSelect>
          </label>
          <label>
            解释合理性
            <ElSelect class="form-select" popper-class="form-select-dropdown" :fit-input-width="true" :empty-values="[null, undefined]" placeholder="请选择" v-model="explanation" aria-label="人工解释">
              <ElOption disabled value="" data-value="" label="请选择" />
              <ElOption v-for="v in ['reasonable', 'unreasonable', 'insufficient']" :key="v" :value="v" :data-value="v" :label="names[v]" />
            </ElSelect>
          </label>
        </div>
        <label>
          复核依据
          <ElInput v-model="note" type="textarea" :rows="2" aria-label="复核依据" placeholder="简述核对依据…" :disabled="busy" />
        </label>
        <ElButton type="primary" native-type="submit" :disabled="busy || !support || !explanation || !note.trim()">
          保存独立人工复核
        </ElButton>
      </form>
    </template>
  </section>
</template>

<style scoped>
.semantic-panel {
  padding: clamp(16px, 2.2vw, 24px);
  border-radius: 18px;
  color: var(--ac-ink);
  min-width: 0;
  display: grid;
  gap: 14px;
  overflow-wrap: anywhere;
}

/* Header & iOS Segmented Control */
.semantic-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px 14px;
}
.semantic-title-bar {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px 14px;
  min-width: 0;
}
.semantic-header h2 {
  margin: 0;
  font-size: 17px;
  font-weight: 650;
  letter-spacing: -0.015em;
}
.semantic-segmented {
  display: inline-flex;
  padding: 3px;
  gap: 2px;
  border: 1px solid var(--ac-glass-line);
  border-radius: 11px;
  background: var(--ac-glass-face);
  box-shadow: inset 0 1px var(--ac-glass-edge);
}
.semantic-segment-btn {
  padding: 4px 12px;
  min-height: 28px;
  border: 1px solid transparent;
  border-radius: 8px;
  background: transparent;
  color: var(--ac-muted);
  font-size: 12px;
  font-weight: 560;
  cursor: pointer;
  transition: background-color 160ms var(--ac-ease), color 160ms var(--ac-ease), box-shadow 160ms var(--ac-ease);
}
.semantic-segment-btn:hover:not(:disabled) {
  color: var(--ac-ink);
}
.semantic-segment-btn[aria-pressed=true] {
  border-color: var(--ac-glass-line);
  background: var(--ac-glass-control);
  color: var(--ac-ink);
  font-weight: 640;
  box-shadow: inset 0 1px var(--ac-glass-edge), 0 1px 3px rgb(20 38 72 / 10%);
}
.semantic-toolbar-actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}
.semantic-toolbar-actions .el-button + .el-button {
  margin-left: 0;
}
.semantic-refresh-btn {
  min-height: 30px;
  padding: 4px 10px;
  font-size: 12px;
}
.semantic-alert {
  margin: 0;
}
.semantic-guide-card {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px 14px;
  padding: 12px 14px;
  border: 1px solid color-mix(in srgb, var(--ac-link) 28%, var(--ac-border));
  border-radius: 12px;
  background: color-mix(in srgb, var(--ac-accent-soft) 72%, var(--ac-surface));
}
.semantic-guide-copy {
  display: grid;
  gap: 3px;
  flex: 1 1 280px;
  min-width: 0;
}
.semantic-guide-copy strong {
  font-size: 13px;
  color: var(--ac-ink);
}
.semantic-guide-copy p {
  margin: 0;
  font-size: 12.5px;
  line-height: 1.6;
  color: var(--ac-text);
}
.semantic-guide-cta {
  flex: none;
  background: var(--ac-link);
  color: #fff;
  border-color: transparent;
}
.semantic-guide-cta:hover {
  background: color-mix(in srgb, var(--ac-link) 88%, #000);
  color: #fff;
}

/* Empty State */
.semantic-empty {
  margin: 0;
  padding: 20px 16px;
  border: 1px dashed var(--ac-glass-line);
  border-radius: 14px;
  background: var(--ac-glass-face);
  color: var(--ac-muted);
  font-size: 13px;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: center;
  gap: 6px;
  text-align: center;
}
.semantic-empty strong {
  color: var(--ac-ink);
  font-weight: 600;
}

/* Hero Verdict Banner */
.semantic-hero {
  --tone: var(--ac-muted);
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 12px 18px;
  padding: 14px 16px;
  border: 1px solid color-mix(in srgb, var(--tone) 24%, var(--ac-glass-line));
  border-radius: 15px;
  background:
    radial-gradient(ellipse at 0% 0%, color-mix(in srgb, var(--tone) 11%, transparent), transparent 62%),
    var(--ac-glass-face);
  box-shadow: inset 0 1px var(--ac-glass-edge);
}
.semantic-hero[data-result=passed] { --tone: var(--ac-success); }
.semantic-hero[data-result=inconclusive] { --tone: var(--ac-warning); }
.semantic-hero:is([data-result=failed], [data-result=error]) { --tone: var(--ac-danger); }
.semantic-hero-main {
  display: flex;
  align-items: flex-start;
  gap: 11px;
  min-width: 0;
  flex: 1 1 260px;
}
.semantic-hero-dot {
  width: 10px;
  height: 10px;
  border-radius: 50%;
  margin-top: 6px;
  flex: none;
  background: var(--tone);
  box-shadow: 0 0 0 4px color-mix(in srgb, var(--tone) 18%, transparent);
}
.semantic-hero-copy {
  display: grid;
  gap: 6px;
  min-width: 0;
}
.semantic-hero-title-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}
.semantic-hero h3 {
  margin: 0;
  font-size: 16px;
  font-weight: 660;
  color: var(--tone);
  letter-spacing: -0.01em;
}
.semantic-pill {
  display: inline-flex;
  align-items: center;
  padding: 2px 9px;
  border: 1px solid var(--ac-glass-line);
  border-radius: 999px;
  background: var(--ac-surface);
  color: var(--ac-muted);
  font-size: 11px;
  font-weight: 560;
}
.semantic-tally {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.semantic-tally-chip {
  --chip-tone: var(--ac-muted);
  font-size: 12px;
  font-weight: 560;
  color: var(--chip-tone);
  padding: 1px 8px;
  border-radius: 999px;
  background: color-mix(in srgb, var(--chip-tone) 10%, var(--ac-surface));
  font-variant-numeric: tabular-nums;
}
.semantic-tally-chip[data-tone=pass] { --chip-tone: var(--ac-success); }
.semantic-tally-chip[data-tone=warn] { --chip-tone: var(--ac-warning); }
.semantic-tally-chip[data-tone=fail] { --chip-tone: var(--ac-danger); }
.semantic-hero-reason {
  margin: 0;
  font-size: 13px;
  color: var(--ac-text);
  line-height: 1.55;
}
.semantic-score-pill {
  display: grid;
  gap: 5px;
  min-width: 124px;
  padding: 8px 12px;
  border: 1px solid var(--ac-glass-line);
  border-radius: 12px;
  background: var(--ac-surface);
  box-shadow: inset 0 1px var(--ac-glass-edge);
}
.semantic-score-label {
  font-size: 12px;
  font-weight: 640;
  color: var(--ac-ink);
  font-variant-numeric: tabular-nums;
}
.semantic-score-track {
  display: block;
  height: 5px;
  border-radius: 999px;
  background: var(--ac-border);
  overflow: hidden;
}
.semantic-score-fill {
  display: block;
  height: 100%;
  border-radius: inherit;
  background: var(--tone);
}

/* 2x2 Rubric Bento Grid */
.semantic-bento {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px;
}
.semantic-dim-card {
  --dim-tone: var(--ac-muted);
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 15px 16px;
  border: 1px solid color-mix(in srgb, var(--dim-tone) 20%, var(--ac-border));
  border-radius: 14px;
  background:
    linear-gradient(180deg, color-mix(in srgb, var(--dim-tone) 5%, transparent), transparent 58%),
    var(--ac-surface);
  box-shadow: inset 0 1px var(--ac-glass-edge), 0 1px 2px rgb(18 32 58 / 3%);
  min-width: 0;
}
.semantic-dim-card[data-tone=pass] { --dim-tone: var(--ac-success); }
.semantic-dim-card[data-tone=warn] { --dim-tone: var(--ac-warning); }
.semantic-dim-card[data-tone=fail] { --dim-tone: var(--ac-danger); }
.semantic-dim-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  flex-wrap: wrap;
}
.semantic-dim-title {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  min-width: 0;
}
.semantic-dim-title h4 {
  margin: 0;
  font-size: 14px;
  font-weight: 640;
  color: var(--ac-ink);
}
.semantic-status-chip {
  --chip-tone: var(--ac-muted);
  display: inline-flex;
  align-items: center;
  padding: 2px 8px;
  border-radius: 999px;
  font-size: 11px;
  font-weight: 620;
  color: var(--chip-tone);
  background: color-mix(in srgb, var(--chip-tone) 12%, transparent);
  border: 1px solid color-mix(in srgb, var(--chip-tone) 26%, transparent);
}
.semantic-status-chip[data-tone=pass] { --chip-tone: var(--ac-success); }
.semantic-status-chip[data-tone=warn] { --chip-tone: var(--ac-warning); }
.semantic-status-chip[data-tone=fail] { --chip-tone: var(--ac-danger); }

.semantic-meter {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}
.semantic-meter-bars {
  display: inline-flex;
  gap: 3px;
}
.semantic-meter-bars i {
  display: block;
  width: 10px;
  height: 4px;
  border-radius: 999px;
  background: var(--ac-border);
}
.semantic-meter-bars i.filled {
  background: var(--dim-tone);
}
.semantic-meter-num {
  font-size: 12px;
  font-weight: 640;
  color: var(--ac-ink);
  font-variant-numeric: tabular-nums;
}

.semantic-dim-reason {
  margin: 0;
  font-size: 13px;
  line-height: 1.65;
  color: var(--ac-text);
  flex: 1;
}
.semantic-dim-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 6px 10px;
  padding-top: 9px;
  border-top: 1px solid var(--ac-border);
  font-size: 11.5px;
  color: var(--ac-muted);
}
.semantic-evidence-chip {
  padding: 2px 8px;
  border-radius: 7px;
  background: var(--ac-surface-soft);
  border: 1px solid var(--ac-border);
  color: var(--ac-text);
}
.semantic-receipt { display: flex; align-items: center; flex-wrap: wrap; gap: 4px 10px; }
.semantic-dim-meta {
  font-variant-numeric: tabular-nums;
}
.semantic-turn-tag {
  color: var(--ac-warning);
  font-weight: 620;
}

/* Elevated Insights Bento */
.semantic-insights {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(280px, 100%), 1fr));
  gap: 10px;
}
.semantic-insight-card {
  padding: 13px 15px;
  border-radius: 14px;
  border: 1px solid var(--ac-glass-line);
  background: var(--ac-glass-face);
  display: grid;
  gap: 5px;
  align-content: start;
}
.semantic-insight-card--cause {
  background:
    linear-gradient(155deg, color-mix(in srgb, var(--ac-warning) 7%, transparent), transparent 65%),
    var(--ac-glass-face);
  border-color: color-mix(in srgb, var(--ac-warning) 24%, var(--ac-glass-line));
}
.semantic-insight-card--fix {
  background:
    linear-gradient(155deg, color-mix(in srgb, var(--ac-glass-sky) 32%, transparent), transparent 65%),
    var(--ac-glass-face);
  border-color: color-mix(in srgb, var(--ac-accent) 22%, var(--ac-glass-line));
}
.semantic-insight-label {
  font-size: 11px;
  font-weight: 660;
  letter-spacing: 0.04em;
  color: var(--ac-muted);
}
.semantic-insight-card--cause .semantic-insight-label { color: var(--ac-warning); }
.semantic-insight-card--fix .semantic-insight-label { color: var(--ac-link); }
.semantic-insight-card p {
  margin: 0;
  font-size: 13px;
  line-height: 1.65;
  color: var(--ac-ink);
}

/* Human Review Banner */
.semantic-human {
  padding: 13px 15px;
  border-radius: 13px;
  border: 1px solid var(--ac-glass-line);
  background: var(--ac-glass-control);
  display: grid;
  gap: 6px;
}
.semantic-human-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}
.semantic-human h4 { margin: 0; font-size: 13px; font-weight: 640; }
.semantic-human p { margin: 0; font-size: 13px; color: var(--ac-text); line-height: 1.6; }

/* Compact Meta Row */
.semantic-meta-row {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px 12px;
}
.semantic-raw {
  flex: 1 1 220px;
  min-width: 0;
}
.semantic-raw pre {
  margin: 0;
  font: 12px/1.65 var(--ac-mono);
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  max-height: 360px;
  overflow: auto;
}
.semantic-review-link {
  min-height: 32px;
  font-size: 12px;
}

/* Compact Inline Calibrated Dock */
.semantic-calibrated-dock {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px 10px;
  padding: 10px 12px;
  border: 1px solid var(--ac-border);
  border-radius: 12px;
  background: var(--ac-surface-soft);
}
.semantic-dock-label {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: 12.5px;
  font-weight: 620;
  color: var(--ac-text);
  white-space: nowrap;
}
.semantic-dock-picker {
  flex: 1 1 210px;
  min-width: 170px;
}
.semantic-dock-input {
  flex: 1 1 200px;
  min-width: 0;
}
.semantic-dock-actions {
  display: inline-flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}
.semantic-dock-link {
  min-height: 30px;
  padding: 3px 9px;
  font-size: 12px;
}

/* Reviewer Form */
.semantic-review-form {
  display: grid;
  gap: 10px;
  padding: 14px 16px;
  border: 1px solid var(--ac-glass-line);
  border-radius: 14px;
  background: var(--ac-glass-face);
}
.semantic-review-head h3 {
  margin: 0;
  font-size: 14px;
  font-weight: 640;
}
.semantic-review-fields {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
}
.semantic-review-form label {
  display: grid;
  gap: 5px;
  font-size: 12.5px;
  color: var(--ac-text);
  min-width: 0;
}
.semantic-review-form > .el-button {
  justify-self: start;
}

@media (max-width: 760px) {
  .semantic-guide-card { flex-wrap: wrap; }
  .semantic-dock-actions :is(.ac-action, .el-button), .semantic-guide-cta,
  .semantic-calibrated-dock :deep(:is(.el-input__wrapper, .el-select__wrapper)) { min-height: 44px; }
  .semantic-bento,
  .semantic-review-fields {
    grid-template-columns: minmax(0, 1fr);
  }
  .semantic-dock-input {
    flex-basis: 100%;
  }
  .semantic-panel .el-button,
  .semantic-segment-btn,
  .semantic-raw summary,
  :deep(.el-input__wrapper),
  :deep(.el-select__wrapper) {
    min-height: 44px;
  }
  :deep(.el-input__inner),
  :deep(.el-select__selected-item),
  :deep(.el-textarea__inner) {
    font-size: 16px;
  }
}
@media (prefers-reduced-motion: reduce) {
  .semantic-segment-btn { transition: none; }
}
</style>
