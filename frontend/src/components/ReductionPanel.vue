<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { ElButton, ElCheckbox, ElInput } from 'element-plus'
import { workspace, workspacePost, WorkspaceHttpError } from '../api/workspace'
import { evidenceGet } from '../api/evidence'
import { formatMicroCny } from '../money'
import InfoHint from './InfoHint.vue'

type DroppedReason = { turn_index: number; reason: string }
type Variant = {
  keep: number[]
  turns: { user: string }[]
  size: { turns: number; utf8_bytes: number }
  strategy?: string
  strategy_label?: string
  parent_variant?: number
  ai_rationale?: string
  suspected_trigger_turn?: number | null
  dropped_turn_reasons?: DroppedReason[]
  advisor_mode?: string
  can_refine?: boolean
  review: null | { semantic_preserved: boolean }
  runs: string[]
  verified: boolean
  summary: {
    same_failure: number
    valid: number
    unproven: number
    different_failure: number
    not_reproduced: number
    planned?: number
  }
  executions: { run_id: string; status: string; read_error?: string }[]
  usage_metrics?: {
    observed_calls: number
    input_tokens: number | null
    estimated_microusd: number | null
    unknown_calls: number
  }
}
type Plan = {
  plan_id: string
  revision_hash: string
  origin_run: string
  origin_execution: string
  origin_case: { turns: { user: string }[] }
  target_kind?: string
  planned_repeats?: number
  strategy?: string
  proof_supported?: boolean
  advisor?: { status: 'pending' | 'unknown' | 'failed' | 'completed'; error_code?: string }
  signature?: { value?: { invariant?: string; metric?: string; error_code?: string } }
  conditions: { budget: { agent_microusd: number }; gateway_mode: string }
  variants: Variant[]
  draft: null | { batch_id: string }
}

const props = defineProps<{ defectKey: string }>()
const plan = ref<Plan | null>(null)
const busy = ref(false)
const error = ref('')
const loaded = ref(false)
const selectedStrategy = ref<'delta' | 'legacy'>('delta')
const selectedRepeats = ref<1 | 3>(1)
const keep = ref<number[][]>([])
const note = ref<string[]>([])
const attested = ref<boolean[]>([])
const paid = ref<boolean[]>([])
const pending = new Map<string, { path: string; body: Record<string, unknown> }>()
let epoch = 0

const targetLabels: Record<string, string> = {
  booking: '场地预约',
  refund: '模拟退款',
  external: '外部 Agent',
  hosted: '自建 Agent',
}
const invariantLabels: Record<string, string> = {
  booking_count: '预约数量规则',
  rule_assertion: '规则断言失败',
  execution_error: '执行/工具异常',
  judge_failure: 'AI 裁判判定失败',
}
const ruleLabels: Record<string, string> = {
  booking_count: '预约数量规则',
  'refund.ledger': '模拟退款账本规则',
  reply_literals: '回复文字断言',
}

const plannedRepeats = computed(() => plan.value?.planned_repeats ?? 3)
const canModify = computed(() => plan.value?.proof_supported !== false)
const advisorNotice = computed(() => {
  switch (plan.value?.advisor?.status) {
    case 'pending': return 'AI 提炼请求已登记。请刷新提炼记录查看回执。'
    case 'unknown': return 'AI 提炼回执或用量未确认。本计划已暂停 AI 提炼，可继续使用二分候选。'
    case 'failed':
      if (plan.value.advisor.error_code === 'judge_budget_unavailable') return 'AI 提炼额度暂不可用。可以继续用二分候选。'
      if (plan.value.advisor.error_code === 'reduction_advisor_no_shorter') return 'AI 未找到可删减的轮次。可以继续用二分候选。'
      return '本次 AI 提炼未返回有效建议。可以继续用二分候选。'
    default: return ''
  }
})
const canSuggest = computed(() => !!plan.value && canModify.value && plan.value.variants.length < 8
  && !['pending', 'unknown'].includes(plan.value.advisor?.status ?? ''))
const runCostNote = computed(() => {
  const current = plan.value
  if (!current) return ''
  switch (current.conditions.gateway_mode) {
    case 'hosted_byok': return '使用原个人模型账户，费用由模型厂商计入该账户。'
    case 'external_http': return '使用原外部 Agent 接入，服务可能按自己的方式计费。'
    case 'offline_test_double': return '使用离线替身。'
    default: return `模型预算上限 ${formatMicroCny(current.conditions.budget.agent_microusd * plannedRepeats.value)}。`
  }
})
const signatureLabel = computed(() => {
  const val = plan.value?.signature?.value
  if (!val?.invariant) return ''
  return (val.metric && ruleLabels[val.metric]) || invariantLabels[val.invariant] || '原失败证据'
})

function sync(value: Plan | null) {
  plan.value = value
  keep.value = value?.variants.map(v => [...v.keep]) ?? []
}
async function load() {
  const generation = epoch
  const auth = workspace.authorization.value
  busy.value = true
  error.value = ''
  try {
    const value = await evidenceGet<Plan | null>(`/defects/${encodeURIComponent(props.defectKey)}/reduction`, auth)
    if (generation === epoch && auth === workspace.authorization.value) {
      sync(value)
      loaded.value = true
    }
  } catch (e) {
    if (generation === epoch) error.value = (e as Error).message
  } finally {
    if (generation === epoch) busy.value = false
  }
}
async function act(key: string, path: string, body: Record<string, unknown>) {
  if (busy.value) return
  const generation = epoch
  const auth = workspace.authorization.value
  const request = pending.get(key) ?? { path, body: { request_id: crypto.randomUUID(), ...body } }
  pending.set(key, request)
  busy.value = true
  error.value = ''
  try {
    const value = await workspacePost<Plan>(request.path, request.body, auth, key === 'suggest' ? 90_000 : 30_000)
    if (generation === epoch && auth === workspace.authorization.value) {
      sync(value)
      pending.delete(key)
    }
  } catch (e) {
    if (generation === epoch) {
      error.value = (e as Error).message
      if (e instanceof WorkspaceHttpError && e.status < 500) pending.delete(key)
      else error.value += ' 回执未确认，请按原请求重试，或刷新提炼记录。'
    }
  } finally {
    if (generation === epoch) busy.value = false
  }
}
function create() {
  return act('create', `/defects/${encodeURIComponent(props.defectKey)}/reductions`, {
    strategy: selectedStrategy.value,
    repeats: selectedRepeats.value,
  })
}
function suggest() {
  if (!plan.value) return
  return act('suggest', `/reductions/${plan.value.plan_id}/suggest`, {
    expected_hash: plan.value.revision_hash,
  })
}
function refine(index: number) {
  if (!plan.value) return
  return act(`refine:${index}`, `/reductions/${plan.value.plan_id}/variants/${index}/refine`, {
    expected_hash: plan.value.revision_hash,
  })
}
function toggle(index: number, turn: number, checked: unknown) {
  const selected = keep.value[index] ?? []
  keep.value[index] = (checked ? [...selected, turn] : selected.filter(v => v !== turn)).sort((a, b) => a - b)
}
function review(index: number, accepted: boolean) {
  if (!plan.value) return
  return act(`review:${index}`, `/reductions/${plan.value.plan_id}/variants/${index}/review`, {
    expected_hash: plan.value.revision_hash,
    keep: keep.value[index],
    semantic_preserved: accepted,
    human_attestation: attested.value[index],
    note: note.value[index]?.trim(),
  })
}
function execute(index: number) {
  if (!plan.value) return
  return act(`execute:${index}`, `/reductions/${plan.value.plan_id}/variants/${index}/execute`, {
    expected_hash: plan.value.revision_hash,
    paid_attestation: paid.value[index],
  })
}
function draft(index: number) {
  if (!plan.value) return
  return act(`draft:${index}`, `/reductions/${plan.value.plan_id}/variants/${index}/draft`, {
    expected_hash: plan.value.revision_hash,
  })
}
watch(
  [() => props.defectKey, workspace.authorization],
  () => {
    epoch++
    pending.clear()
    plan.value = null
    loaded.value = false
    busy.value = false
    error.value = ''
    keep.value = []
    note.value = []
    attested.value = []
    paid.value = []
    if (workspace.authorization.value) void load()
  },
  { immediate: true },
)
onBeforeUnmount(() => {
  epoch++
  pending.clear()
})
</script>

<template>
  <section class="reduction-panel quality-surface" aria-label="失败对话提炼">
    <div class="reduction-heading">
      <h3>失败对话提炼</h3>
      <InfoHint
        label="提炼范围"
        text="保留原文并按整轮缩减。支持普通开发用例的预约数量、模拟退款账本和外部或自建 Agent 的文字断言。AI 轨迹分析是可选的模型调用，建议仍需人工核对和实际复验。"
      />
      <ElButton :disabled="busy" @click="load">刷新提炼记录</ElButton>
    </div>
    <p v-if="error" role="alert" class="evidence-error">{{ error }}</p>

    <div v-if="loaded && !plan" class="reduction-setup">
      <div class="reduction-setup-row" role="group" aria-label="提炼策略">
        <span class="setup-label">提炼方式</span>
        <button
          type="button"
          class="setup-pill"
          :class="{ 'is-active': selectedStrategy === 'delta' }"
          :aria-pressed="selectedStrategy === 'delta'"
          :disabled="busy"
          @click="selectedStrategy = 'delta'"
        >Delta Debugging 二分</button>
        <button
          type="button"
          class="setup-pill"
          :class="{ 'is-active': selectedStrategy === 'legacy' }"
          :aria-pressed="selectedStrategy === 'legacy'"
          :disabled="busy"
          @click="selectedStrategy = 'legacy'"
        >经典删首尾</button>
      </div>
      <div class="reduction-setup-row" role="group" aria-label="验证次数">
        <span class="setup-label">验证次数</span>
        <button
          type="button"
          class="setup-pill"
          :class="{ 'is-active': selectedRepeats === 1 }"
          :aria-pressed="selectedRepeats === 1"
          :disabled="busy"
          @click="selectedRepeats = 1"
        >单次复验</button>
        <button
          type="button"
          class="setup-pill"
          :class="{ 'is-active': selectedRepeats === 3 }"
          :aria-pressed="selectedRepeats === 3"
          :disabled="busy"
          @click="selectedRepeats = 3"
        >连续复验（3 次）</button>
      </div>
      <ElButton type="primary" class="reduction-start" :disabled="busy" @click="create">提炼失败对话</ElButton>
    </div>

    <template v-if="plan">
      <p v-if="plan.conditions.gateway_mode === 'offline_test_double'" class="offline-notice">离线模型控制记录，不代表真实模型效果。</p>
      <p v-if="!canModify" class="offline-notice">旧记录可查阅。请在当前版本重新运行原用例，再开始提炼。</p>
      <div class="reduction-toolbar">
        <RouterLink class="ac-action reduction-origin" :to="`/runs/${plan.origin_run}?view=assertions&execution=${plan.origin_execution}`">查看原失败证据 →</RouterLink>
        <div class="reduction-meta-pills">
          <span v-if="plan.target_kind" class="meta-pill">{{ targetLabels[plan.target_kind] ?? plan.target_kind }}</span>
          <span v-if="signatureLabel" class="meta-pill">{{ signatureLabel }}</span>
          <span class="meta-pill">验证标准：{{ plannedRepeats }} 次同签名</span>
        </div>
        <ElButton v-if="canSuggest" class="reduction-ai-btn" :loading="busy" :disabled="busy" @click="suggest">
          {{ pending.has('suggest') ? '按原请求重试 AI 提炼' : 'AI 轨迹分析提炼' }}
        </ElButton>
      </div>
      <p v-if="advisorNotice" class="offline-notice advisor-notice" role="status">{{ advisorNotice }}</p>

      <article v-for="(variant, index) in plan.variants" :key="index" class="reduction-variant">
        <header>
          <strong>{{ index === 0 ? '原例基线' : `缩减候选 ${index}` }}</strong>
          <span v-if="index > 0 && variant.strategy_label" class="strategy-pill" :class="{ 'is-ai': variant.strategy === 'llm_trace_guided' }">
            {{ variant.strategy_label }}
          </span>
          <span>{{ variant.size.turns }} 轮 · {{ variant.size.utf8_bytes }} 字节</span>
          <span v-if="variant.verified" class="reduction-verified">
            {{ plannedRepeats === 3 ? '三次同签名复现' : `${plannedRepeats}次同签名复现` }}
          </span>
        </header>

        <div v-if="variant.ai_rationale" class="reduction-ai-note">
          <div class="ai-note-head">
            <strong>AI 轨迹分析建议</strong>
            <span v-if="variant.suspected_trigger_turn !== null && variant.suspected_trigger_turn !== undefined" class="trigger-pill">
              疑似触发：第 {{ variant.suspected_trigger_turn + 1 }} 轮
            </span>
          </div>
          <p>{{ variant.ai_rationale }}</p>
          <details v-if="variant.dropped_turn_reasons?.length" class="quality-disclosure ai-dropped-details">
            <summary>被删轮次说明（{{ variant.dropped_turn_reasons.length }} 轮）</summary>
            <ul class="dropped-reason-list">
              <li v-for="item in variant.dropped_turn_reasons" :key="item.turn_index">
                <strong>第 {{ item.turn_index + 1 }} 轮</strong>：{{ item.reason }}
              </li>
            </ul>
          </details>
        </div>

        <ol class="reduction-turns">
          <li v-for="(turn, turnIndex) in plan.origin_case.turns" :key="turnIndex" :class="{ 'reduction-removed': !keep[index]?.includes(turnIndex) }">
            <ElCheckbox
              v-if="canModify && index && !variant.review && !variant.runs.length"
              :model-value="keep[index]?.includes(turnIndex)"
              :disabled="busy || (variant.parent_variant !== undefined && !plan.variants[variant.parent_variant].keep.includes(turnIndex))"
              :aria-label="`候选${index}保留第${turnIndex + 1}轮`"
              @change="toggle(index, turnIndex, $event)"
            />
            <span>{{ turn.user }}</span>
            <span v-if="variant.suspected_trigger_turn === turnIndex" class="turn-trigger-tag">疑似触发</span>
          </li>
        </ol>

        <template v-if="canModify && index && !variant.review">
          <label>语义核对依据<ElInput v-model="note[index]" :disabled="busy" :maxlength="2000" :aria-label="`候选${index}语义核对依据`" /></label>
          <ElCheckbox v-model="attested[index]" :disabled="busy">我已核对完整条件、确认及拒绝关系；将永久另存语义决定。</ElCheckbox>
          <div class="reduction-actions">
            <ElButton
              :disabled="busy || !attested[index] || !note[index]?.trim() || !keep[index]?.length || keep[index]?.length === plan.origin_case.turns.length"
              @click="review(index, true)"
            >确认保留原意</ElButton>
            <ElButton :disabled="busy || !attested[index] || !note[index]?.trim()" @click="review(index, false)">拒绝此缩减</ElButton>
          </div>
        </template>
        <p v-else-if="variant.review">语义决定：{{ variant.review.semantic_preserved ? '人工确认保留原意' : '人工拒绝' }}</p>

        <div
          v-if="canModify && (!variant.runs.length || variant.executions.some(e => e.read_error === 'run_not_found')) && (!index || variant.review?.semantic_preserved)"
          class="reduction-launch"
        >
          <ElCheckbox v-model="paid[index]" :disabled="busy">
            确认创建{{ plannedRepeats }}次隔离执行。{{ runCostNote }}
          </ElCheckbox>
          <ElButton type="primary" :disabled="busy || !paid[index]" @click="execute(index)">
            {{ pending.has(`execute:${index}`) ? '按原请求重试验证' : variant.runs.length ? '继续创建原验证运行' : `执行${plannedRepeats}次验证` }}
          </ElButton>
        </div>

        <div v-if="variant.runs.length" class="reduction-results" role="status">
          <span>同签名 {{ variant.summary.same_failure }} / 有效 {{ variant.summary.valid }}</span>
          <span>未证实 {{ variant.summary.unproven }}</span>
          <span>其他失败 {{ variant.summary.different_failure }} · 未复现 {{ variant.summary.not_reproduced }}</span>
        </div>
        <div v-if="variant.usage_metrics?.observed_calls" class="reduction-results">
          <span>输入 {{ variant.usage_metrics.input_tokens ?? '未完整采集' }} token</span>
          <span>峰值费用估算 {{ formatMicroCny(variant.usage_metrics.estimated_microusd) }}</span>
          <span v-if="variant.usage_metrics.unknown_calls">未知用量 {{ variant.usage_metrics.unknown_calls }} 次</span>
        </div>
        <ul v-if="variant.executions.length" class="reduction-links">
          <li v-for="(execution, repeat) in variant.executions" :key="execution.run_id">
            <RouterLink class="ac-action" :to="`/runs/${execution.run_id}?view=assertions`">第{{ repeat + 1 }}次 · {{ execution.status }} →</RouterLink>
          </li>
        </ul>

        <div v-if="(index && variant.verified && !plan.draft) || variant.can_refine" class="reduction-variant-footer">
          <ElButton v-if="variant.can_refine" :disabled="busy" @click="refine(index)">继续 Delta 二分缩减</ElButton>
          <ElButton v-if="index && variant.verified && !plan.draft" type="primary" :disabled="busy" @click="draft(index)">提交回归草稿审核</ElButton>
        </div>
      </article>
      <RouterLink v-if="plan.draft" class="ac-action reduction-origin" :to="`/cases/${plan.draft.batch_id}`">打开回归草稿 · 人工通过后进入开发用例库 →</RouterLink>
    </template>
  </section>
</template>

<style scoped>
.reduction-panel { padding: 14px; margin: 16px 0; background: var(--ac-surface-soft); }
.reduction-heading, .reduction-variant header, .reduction-actions, .reduction-results, .reduction-toolbar, .reduction-meta-pills, .reduction-variant-footer {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}
.reduction-heading h3 { margin: 0; font-size: 17px; }
.reduction-heading .el-button { margin-left: auto; }
.reduction-setup { display: grid; gap: 10px; margin-top: 12px; justify-items: start; }
.reduction-setup-row { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.setup-label { font-size: 12px; color: var(--ac-muted); min-width: 56px; }
.setup-pill {
  min-height: 32px;
  padding: 5px 11px;
  border-radius: 999px;
  border: 1px solid var(--ac-border);
  background: var(--ac-surface);
  color: var(--ac-text);
  font-size: 13px;
  cursor: pointer;
}
.setup-pill.is-active {
  background: var(--ac-glass-face);
  border-color: var(--ac-glass-line);
  color: var(--ac-ink);
  font-weight: 600;
}
.setup-pill:focus-visible { outline: 2px solid var(--ac-link); outline-offset: 2px; }
.reduction-toolbar { margin-top: 10px; justify-content: space-between; }
.advisor-notice { margin-top: 10px; }
.reduction-origin, .reduction-start { margin-top: 4px; }
.meta-pill, .strategy-pill, .trigger-pill, .turn-trigger-tag {
  display: inline-flex;
  align-items: center;
  padding: 2px 8px;
  border-radius: 999px;
  border: 1px solid var(--ac-border);
  background: var(--ac-surface);
  color: var(--ac-muted);
  font-size: 12px;
}
.strategy-pill.is-ai, .trigger-pill, .turn-trigger-tag {
  background: var(--ac-glass-face);
  border-color: var(--ac-glass-line);
  color: var(--ac-ink);
}
.turn-trigger-tag { margin-left: 6px; font-size: 11px; }
.reduction-ai-note {
  margin: 10px 0 6px;
  padding: 10px 12px;
  border-radius: 10px;
  border: 1px solid var(--ac-glass-line);
  background: var(--ac-surface-soft);
}
.ai-note-head { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; margin-bottom: 4px; }
.ai-note-head strong { font-size: 13px; color: var(--ac-ink); }
.reduction-ai-note p { margin: 4px 0 0; font-size: 13px; line-height: 1.6; color: var(--ac-text); }
.ai-dropped-details { margin-top: 8px; }
.dropped-reason-list { margin: 6px 0 0; padding-left: 18px; font-size: 12px; color: var(--ac-muted); line-height: 1.6; }
.reduction-variant { margin-top: 10px; padding: 14px; background: var(--ac-surface); border: 1px solid var(--ac-glass-line); border-radius: 11px; }
.reduction-variant header { padding-bottom: 8px; border-bottom: 1px solid var(--ac-border); }
.reduction-variant header span, .reduction-results { color: var(--el-text-color-secondary); font-size: 13px; }
.reduction-turns { padding-left: 22px; line-height: 1.7; overflow-wrap: anywhere; }
.reduction-turns li { margin: 9px 0; }
.reduction-turns .el-checkbox { margin-right: 8px; }
.reduction-removed span { text-decoration: line-through; color: var(--el-text-color-secondary); }
.reduction-verified { color: var(--el-color-success) !important; font-weight: 600; }
.reduction-variant > label:not(.el-checkbox) { display: block; margin-block: 8px; }
.reduction-launch { display: grid; justify-items: start; gap: 8px; margin-top: 12px; padding: 10px; border-radius: 9px; border: 1px solid var(--ac-border); background: var(--ac-glass-control); }
.reduction-variant :deep(.el-checkbox) { height: auto; white-space: normal; line-height: 1.6; align-items: flex-start; }
.reduction-variant :deep(.el-checkbox__label) { white-space: normal; }
.reduction-variant :deep(.el-checkbox__input) { margin-top: 4px; flex-shrink: 0; }
.reduction-links { display: flex; gap: 6px; flex-wrap: wrap; list-style: none; padding: 0; }
.reduction-results { gap: 5px; margin-top: 10px; }
.reduction-results span { padding: 4px 7px; border: 1px solid var(--ac-border); border-radius: 8px; background: var(--ac-surface-soft); }
.reduction-variant-footer { margin-top: 10px; }
@media (max-width: 760px) {
  .reduction-panel, .reduction-variant { padding: 10px; }
  .reduction-heading .el-button, .reduction-actions .el-button + .el-button { margin-left: 0; }
  .reduction-panel .el-button, .setup-pill, .reduction-variant :deep(.el-checkbox) { min-height: 44px; }
  .reduction-variant :deep(.el-checkbox) { align-items: center; }
}
</style>
