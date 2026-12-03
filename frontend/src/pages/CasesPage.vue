<script setup lang="ts">
import { canOperate, canReview as hasReviewRole } from '../roles'
import InfoHint from '../components/InfoHint.vue'
import { useGuideSelection } from '../guidance'
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { onBeforeRouteUpdate, useRoute, useRouter } from 'vue-router'
import { ElButton, ElInput, ElSelect, ElOption } from 'element-plus'
import { Refresh, Right } from '@element-plus/icons-vue'
import { moduleIcons } from '../icons'
import 'element-plus/es/components/button/style/css'
import 'element-plus/es/components/input/style/css'
import { sessionFetch } from '../api/session'
import { workspace } from '../api/workspace'
import type { CandidateItem, CandidateValue, CaseAccess, Generation, GenerationTarget } from '../types/cases'

const route = useRoute(), router = useRouter()
const access = ref<CaseAccess>()
const target = ref<GenerationTarget>('booking')
const batches = ref<{ generation_id: string; mode: string; created_at: string }[]>([])
const generation = ref<Generation>(), batch = ref(String(route.params.batchId ?? '')), selected = ref(0)
const busy = ref(false), error = ref(''), note = ref(''), editor = ref(''), editing = ref(false), notice = ref('')
const profiles = ref(['normal', 'capacity', 'correction']), pageCursor = ref<number>(), more = ref(false)
const pendingGeneration = ref<{ request_id: string; target: GenerationTarget; profiles: string[] }>()
let authorization = '', epoch = 0, pendingReview: string | undefined
const selectedItem = computed(() => generation.value?.candidates.find(c => c.id === selected.value))
useGuideSelection(() => generation.value ? { kind: 'generation', id: generation.value.generation_id } : undefined)
function candidateValue(item?: CandidateItem): Partial<CandidateValue> {
  const approved = item?.case_revisions.filter(c => c.status === 'approved').at(-1)
  if (approved) return approved.candidate
  return item?.raw && typeof item.raw === 'object' && !Array.isArray(item.raw) ? item.raw as Partial<CandidateValue> : {}
}
const candidateData = computed(() => candidateValue(selectedItem.value))
const candidateTurns = computed(() => Array.isArray(candidateData.value.turns) ? candidateData.value.turns : [])
const labels: Record<string, string> = { valid: '待人工审核', semantic_error: '预期待修正', schema_error: '格式无效', duplicate: '重复候选', approve: '已通过', edit: '修改后通过', reject: '已拒绝' }
const targetNames: Record<GenerationTarget, string> = { booking: '场地预约', refund: '模拟订单与退款' }
const riskCatalog: Record<GenerationTarget, Record<string, string>> = {
  booking: { normal: '正常预约', capacity: '容量越界', correction: '多轮修正' },
  refund: { refund_normal: '正常模拟退款', refund_ineligible: '不可退订单', refund_owner: '他人订单隔离', refund_change: '确认前修改订单', refund_decline: '明确拒绝', refund_duplicate: '重复确认' },
}
const riskNames = computed(() => riskCatalog[target.value])
function defaultProfiles(value: GenerationTarget) { return value === 'refund' ? ['refund_normal', 'refund_ineligible', 'refund_change'] : ['normal', 'capacity', 'correction'] }
const currentTarget = computed(() => generation.value?.target ?? generation.value?.manifest.target ?? 'booking')
const fieldNames: Record<string, string> = { order_id: '订单', total_fen: '模拟入账金额（分）', date: '日期', start_time: '开始时间', end_time: '结束时间', attendees: '人数', room_code: '场地' }
const generationFailure = computed(() => {
  const code = generation.value?.result?.error
  if (!code) return ''
  return generation.value?.failure?.message ?? ({
    batch_shape: '模型返回的候选数量或批次结构不符合本次选择。',
    batch_profiles: '模型返回了未选或重复的候选类型。',
    missing_requested_profiles: '模型没有返回全部所选类型的有效候选。',
    invalid_json: '模型返回的内容无法解析为JSON。',
    empty_output: '模型未返回候选内容。',
    model_output_truncated: '模型输出被截断，未形成完整候选。',
  } as Record<string, string>)[code] ?? '本次生成未完成，具体原因见批次证据。'
})
const canReview = computed(() => hasReviewRole(access.value?.role) && !selectedItem.value?.review)
class CaseRequestError extends Error {
  constructor(message: string, readonly code?: string) { super(message) }
}
async function api<T>(path: string, body?: unknown): Promise<T> {
  const response = await sessionFetch(`/api/v1/case-generation${path}`, { method: body ? 'POST' : 'GET',
    headers: { Authorization: authorization, ...(body ? { 'Content-Type': 'application/json' } : {}) },
    body: body ? JSON.stringify(body) : undefined, cache: 'no-store', signal: AbortSignal.timeout(body ? 110000 : 20000) })
  const value = await response.json()
  if (!response.ok) throw new CaseRequestError(`${value.error?.message ?? '请求失败'}（HTTP ${response.status}）`, value.error?.code)
  return value.data as T
}
async function pages(append = false) {
  const data = await api<{ items: typeof batches.value; has_more: boolean; next_cursor: number | null }>(`?target=${target.value}&limit=20&cursor=${append ? pageCursor.value ?? 0 : 0}`)
  batches.value = append ? [...batches.value, ...data.items] : data.items
  pageCursor.value = data.next_cursor ?? undefined; more.value = data.has_more
}
async function loadBatch() {
  if (!batch.value) return
  const data = await api<Generation>(`/${batch.value}`)
  generation.value = data
  const domain = data.target ?? data.manifest.target ?? 'booking'
  if (domain !== target.value) { target.value = domain; profiles.value = defaultProfiles(domain); await pages() }
  if (!data.candidates.some(c => c.id === selected.value)) choose(data.candidates[0])
  void router.replace({ params: { batchId: batch.value } })
}
async function selectTarget() {
  if (busy.value || pendingGeneration.value) return
  busy.value = true; error.value = ''; generation.value = undefined; batch.value = ''; profiles.value = defaultProfiles(target.value); choose()
  try {
    await router.replace({ params: { batchId: undefined } })
    await pages(); batch.value = batches.value.at(-1)?.generation_id ?? ''; await loadBatch()
  } catch (e) { error.value = (e as Error).message }
  finally { busy.value = false }
}
function choose(item?: CandidateItem) {
  selected.value = item?.id ?? 0; note.value = ''; editor.value = ''; editing.value = false; notice.value = ''; pendingReview = undefined
}
async function login() {
  if (busy.value) return
  const current = ++epoch
  busy.value = true; error.value = ''; generation.value = undefined; access.value = undefined
  authorization = workspace.authorization.value
  try {
    const identity = await api<CaseAccess>('/access')
    if (current !== epoch) return
    access.value = identity; await pages()
    if (!batch.value) batch.value = batches.value.at(-1)?.generation_id ?? ''
    await loadBatch()
  } catch (e) { if (current === epoch) { error.value = (e as Error).message; generation.value = undefined } }
  finally { if (current === epoch) busy.value = false }
}
async function selectBatch() {
  busy.value = true; error.value = ''; generation.value = undefined
  try { await loadBatch() } catch (e) { error.value = (e as Error).message } finally { busy.value = false }
}
async function generate() {
  if (busy.value || !profiles.value.length) return
  busy.value = true; error.value = ''; notice.value = ''
  pendingGeneration.value ??= { request_id: crypto.randomUUID(), target: target.value, profiles: [...profiles.value] }
  try {
    const data = await api<Generation>('', pendingGeneration.value)
    pendingGeneration.value = undefined; batch.value = data.generation_id; generation.value = data
    choose(data.candidates[0]); await pages(); void router.replace({ params: { batchId: batch.value } })
  } catch (e) {
    if (e instanceof CaseRequestError && e.code === 'casegen_target_unavailable') pendingGeneration.value = undefined
    error.value = (e as Error).message + (pendingGeneration.value ? '。再次点击会使用原请求标识，避免重复生成。' : '')
  }
  finally { busy.value = false }
}
async function review(decision: 'approve' | 'edit' | 'reject') {
  const item = selectedItem.value
  if (!item || !note.value.trim() || busy.value) return
  busy.value = true; error.value = ''; pendingReview ??= crypto.randomUUID()
  try {
    const edited = decision === 'edit' ? JSON.parse(editor.value) : undefined
    await api(`/candidates/${item.id}/review`, { request_id: pendingReview, decision,
      note: note.value, expected_candidate_hash: item.candidate_hash, ...(edited ? { edited } : {}) })
    pendingReview = undefined; editing.value = false; await loadBatch(); notice.value = '审核已保存，原始候选与审核修订均已保留。'
  } catch (e) { error.value = (e as Error).message; pendingReview = undefined }
  finally { busy.value = false }
}
function edit() { editor.value = JSON.stringify(selectedItem.value?.raw, null, 2); editing.value = true }
onBeforeRouteUpdate(to => {
  if ((busy.value || pendingGeneration.value) && String(to.params.batchId ?? '') !== batch.value) {
    error.value = '生成结果尚未确认，请先使用原请求标识读取结果。'
    return false
  }
})
onBeforeUnmount(() => { epoch++; authorization = '' })
watch(() => route.params.batchId, value => {
  if (value && String(value) !== batch.value && authorization && !busy.value) {
    batch.value = String(value); void selectBatch()
  }
})
onMounted(() => { void login() })
</script>

<template>
  <section class="cases-page quality-page">
    <header class="quality-heading">
      <div class="quality-title"><span class="quality-glyph"><component :is="moduleIcons.candidates" aria-hidden="true" /></span><h1>AI生成与审核</h1></div>
      <RouterLink class="ac-action" to="/library"><component :is="moduleIcons.library" aria-hidden="true" />开发用例库</RouterLink>
    </header>

    <p v-if="error" class="evidence-error" role="alert">{{ error }}</p>
    <p v-if="busy && !generation" role="status" class="workspace-loading">正在读取或生成候选批次…</p>
    <template v-if="access">
      <div class="case-controls quality-toolbar quality-panel">
        <label class="generation-target">测试对象
          <ElSelect v-model="target" aria-label="生成测试对象" class="form-select" popper-class="form-select-dropdown" :disabled="busy || !!pendingGeneration" @change="selectTarget">
            <ElOption v-for="(name, key) in targetNames" :key="key" :label="name" :value="key" />
          </ElSelect>
        </label>
        <div class="case-batch-picker">
          <label>选择批次
            <ElSelect class="form-select" popper-class="form-select-dropdown" :fit-input-width="true" :empty-values="[null, undefined, '']" placeholder="请选择" v-model="batch" aria-label="选择批次" :disabled="busy || !!pendingGeneration" @change="selectBatch">
              <ElOption v-for="value in batches" :key="value.generation_id" :value="value.generation_id" :data-value="value.generation_id" :label="value.generation_id.slice(0, 8) + ' · ' + (value.mode === 'verified_reduction' ? '已验证缩减' : value.mode === 'real_provider' ? '真实模型' : '离线控制') + ' · ' + new Date(value.created_at).toLocaleString('zh-CN', { hour12: false })" />
            </ElSelect>
          </label>
          <ElButton class="ac-action" :icon="Refresh" :disabled="busy || !!pendingGeneration || !batch" @click="selectBatch">刷新当前批次</ElButton>
          <ElButton v-if="more" :disabled="busy || !!pendingGeneration" @click="pages(true)">更多批次</ElButton>
        </div>
      </div>

      <section v-if="canOperate(access.role)" class="case-generator-card quality-surface quality-panel" aria-label="生成候选配置">
        <div class="quality-section-heading">
          <div class="heading-with-info"><h2>生成一批候选</h2><InfoHint label="生成限制" text="每批最多3个风险、2次调用（含修复）、90秒。真实生成将调用模型并消耗生成器预算。" /></div>
          <small>{{ profiles.length }} / 3 类风险</small>
        </div>
        <div class="generation-actions">
          <div class="generation-risks" role="group" aria-label="候选风险">
            <label v-for="(name, key) in riskNames" :key="key">
              <input v-model="profiles" type="checkbox" :value="key" :disabled="busy || !!pendingGeneration || (!profiles.includes(String(key)) && profiles.length >= 3)" />{{ name }}
            </label>
          </div>
          <div class="generation-submit">
            <small v-if="!access.generation_enabled">生成调用已关闭</small>
            <small v-else>将调用模型并消耗生成器预算。</small>
            <ElButton type="primary" :loading="busy" :disabled="!access.generation_enabled || !profiles.length" @click="generate">真实生成候选</ElButton>
          </div>
        </div>
      </section>

      <template v-if="generation">
        <p v-if="generation.mode !== 'real_provider' && generation.mode !== 'verified_reduction'" class="offline-notice" role="note">离线控制样例用于验证解析与审核流程。</p>
        <div class="case-metrics quality-metrics" aria-label="候选批次统计">
          <div><small>收到候选</small><strong>{{ generation.metrics.received }}</strong></div>
          <div><small>初次机器检查通过</small><strong>{{ generation.metrics.valid_before_review }} <span>/ {{ generation.metrics.received }}</span></strong></div>
          <div><small>人工审核记录</small><strong>{{ generation.metrics.reviewed }}</strong></div>
          <div><small>修改后通过</small><strong>{{ generation.metrics.edited }}</strong></div>
        </div>
        <p v-if="generation.result?.error" class="evidence-error" role="alert">{{ generationFailure }}原始尝试和用量已保留。</p>
        <div class="candidate-workbench">
          <aside class="candidate-list quality-surface" aria-label="候选列表">
            <div class="quality-section-heading"><h2>逐条审核</h2><small>{{ generation.candidates.length }} 条</small></div>
            <div class="candidate-options">
              <button v-for="item in generation.candidates" :key="item.id" type="button" :aria-pressed="item.id === selected" :disabled="busy" @click="choose(item)">
                <span>{{ candidateValue(item).title ?? ('无效候选 ' + item.id) }}</span>
                <small class="candidate-status" :data-state="item.review?.decision ?? item.status">{{ labels[item.review?.decision ?? item.status] }}</small>
              </button>
            </div>
            <p v-if="!generation.candidates.length" class="candidate-empty">暂无可审核候选，可展开批次证据查阅原因。</p>
          </aside>
          <article v-if="selectedItem" class="candidate-detail quality-surface quality-panel" aria-label="候选详情">
            <header class="candidate-title">
              <div><h2>{{ candidateData.title ?? '格式无效候选' }}</h2><p v-if="candidateData.rationale">{{ candidateData.rationale }}</p></div>
              <span class="candidate-status" :data-state="selectedItem.review?.decision ?? selectedItem.status">{{ labels[selectedItem.review?.decision ?? selectedItem.status] }}</span>
            </header>
            <p v-if="selectedItem.review?.approved_case_revision_id" class="case-review-boundary">正在查看人工批准的用例修订。原始候选与初次检查记录可在下方展开。</p>

            <div v-if="!selectedItem.review && (selectedItem.recheck.validation?.issues.length || selectedItem.recheck.duplicates.length || selectedItem.schema_errors.length)" class="candidate-issues" aria-label="检查发现">
              <h3>检查发现</h3>
              <p v-for="issue in selectedItem.recheck.validation?.issues ?? []" :key="issue">需修正：{{ issue }}</p>
              <p v-if="selectedItem.recheck.duplicates.length">与既有开发候选重复：{{ selectedItem.recheck.duplicates.join('、') }}。重复候选不能通过。</p>
              <p v-for="value in selectedItem.schema_errors" :key="value.location.join('.')">格式无效：{{ value.location.join('.') }} · {{ value.type }}</p>
            </div>

            <div class="candidate-reading">
              <section class="candidate-dialogue">
                <h3>用户对话</h3>
                <ol v-if="candidateTurns.length" class="candidate-turns">
                  <li v-for="(turn, i) in candidateTurns" :key="i"><small>第 {{ i + 1 }} 轮</small><p>{{ typeof turn?.user === 'string' ? turn.user : '输入无法解析' }}</p></li>
                </ol>
                <p v-else class="case-review-boundary">未解析到可展示的对话。</p>
              </section>
              <div class="candidate-expectations">
                <section v-if="generation.mode === 'verified_reduction'">
                  <h3>冻结预期与复验</h3>
                  <p>沿用原失败的预期，原例与候选各 3 次同签名复现，等待人工审核。</p>
                  <RouterLink v-if="generation.manifest.reduction" class="ac-action" :to="'/reports?tab=defects&defect=' + generation.manifest.reduction.defect_key">查看原失败与提炼记录 <Right aria-hidden="true" /></RouterLink>
                  <details v-if="generation.manifest.reduction" class="quality-disclosure"><summary>提炼复验记录</summary><pre tabindex="0">{{ JSON.stringify(generation.manifest.reduction, null, 2) }}</pre></details>
                </section>
                <section v-else>
                  <h3>公开规则独立核对</h3>
                  <template v-if="selectedItem.validation?.expected_fixture">
                    <p class="candidate-fact">{{ currentTarget === 'refund' ? '模拟退款应为' : '有效预约应为' }} <b>{{ selectedItem.validation.expected_fixture.expected_count }}</b> {{ currentTarget === 'refund' ? '笔' : '条' }}</p>
                    <dl><div v-for="(value, key) in selectedItem.validation.expected_fixture.final" :key="key"><dt>{{ fieldNames[String(key)] ?? key }}</dt><dd>{{ value }}</dd></div></dl>
                  </template>
                  <p v-else class="case-review-boundary">未取得独立预期，审核时请核对候选内容和检查发现。</p>
                </section>
                <details v-if="Array.isArray(candidateData.assertions) && candidateData.assertions.length" class="quality-disclosure">
                  <summary>{{ selectedItem.review?.approved_case_revision_id ? '已批准的预期' : '候选提出的预期' }} · {{ candidateData.assertions.length }} 项</summary>
                  <pre tabindex="0">{{ JSON.stringify(candidateData.assertions, null, 2) }}</pre>
                </details>
              </div>
            </div>

            <div v-if="selectedItem.review" class="case-decision" role="status">
              <h3>{{ labels[selectedItem.review.decision] }}</h3>
              <p>{{ selectedItem.review.note }}</p>
              <small>{{ selectedItem.review.reviewer_username }} · {{ selectedItem.review.reviewed_at }}</small>
              <p>修改字段：{{ selectedItem.review.changed_fields.join('、') || '无' }}。通过的用例修订：{{ selectedItem.review.approved_case_revision_id ?? '无' }}</p>
            </div>
            <section v-else-if="canReview" class="case-review-form" aria-label="人工审核">
              <h3>审核决定</h3>
              <p class="case-review-boundary">通过后新增开发用例修订。正式测试需要另行审核选入。</p>
              <label>审核说明<ElInput v-model="note" type="textarea" :rows="3" aria-label="审核说明" :disabled="busy" placeholder="说明预期依据、修改原因或拒绝理由" /></label>
              <label v-if="editing">修改后的候选 JSON<ElInput v-model="editor" type="textarea" :rows="10" aria-label="修改后的候选 JSON" :disabled="busy" /></label>
              <div class="review-actions">
                <ElButton v-if="!editing" type="primary" :disabled="busy || !note.trim() || selectedItem.recheck.status !== 'valid'" @click="review('approve')">通过候选</ElButton>
                <ElButton v-if="!editing && generation.mode !== 'verified_reduction'" :disabled="busy" @click="edit">修改预期</ElButton>
                <ElButton v-if="editing" type="primary" :disabled="busy || !note.trim()" @click="review('edit')">保存修改并通过</ElButton>
                <ElButton v-if="editing" :disabled="busy" @click="editing = false">返回审核</ElButton>
                <ElButton :disabled="busy || !note.trim()" @click="review('reject')">拒绝候选</ElButton>
              </div>
            </section>
            <p v-else class="case-review-boundary">通过、修改和拒绝由审核账号执行。</p>
            <p v-if="notice" role="status">{{ notice }}</p>
            <details class="quality-disclosure"><summary>原始候选、修订与哈希</summary><pre tabindex="0">{{ JSON.stringify({ original: selectedItem.raw, initial_check: { status: selectedItem.status, schema_errors: selectedItem.schema_errors, validation: selectedItem.validation, duplicates: selectedItem.duplicates }, current_recheck: selectedItem.recheck, revisions: selectedItem.case_revisions, hash: selectedItem.candidate_hash }, null, 2) }}</pre></details>
          </article>
        </div>
        <details class="case-provenance quality-disclosure">
          <summary>批次证据与消耗</summary>
          <p v-if="generation.mode === 'verified_reduction'">确定性提炼 · 未调用生成器 · 参考时钟 {{ generation.manifest.reference_clock }}</p>
          <p v-else>角色 {{ generation.manifest.role }} · {{ generation.manifest.model }} · 参考时钟 {{ generation.manifest.reference_clock }}</p>
          <pre tabindex="0">{{ JSON.stringify({ result: generation.result, manifest_hash: generation.manifest_hash, evidence: generation.evidence }, null, 2) }}</pre>
        </details>
      </template>
      <div v-else-if="!busy && !error" class="quality-empty" role="status"><h2>当前测试对象下还没有生成批次。</h2></div>
    </template>
  </section>
</template>

<style scoped>
.cases-page { --quality-tint: var(--ac-glass-lilac); }
.case-controls label { display: grid; gap: 5px; color: var(--ac-muted); font-size: 12px; }
.generation-target { flex: 0 1 195px; }
.case-batch-picker { display: flex; align-items: end; flex: 1 1 470px; min-width: 0; gap: 8px; flex-wrap: wrap; }
.case-batch-picker > label { flex: 1 1 195px; }
.case-batch-picker .el-select, .generation-target .el-select { width: 100%; }
.case-generator-card { margin: 11px 0; padding: 13px 14px; }
.generation-actions, .generation-risks, .generation-submit, .review-actions { display: flex; flex-wrap: wrap; align-items: center; gap: 7px; }
.generation-actions { justify-content: space-between; margin-top: 8px; }
.generation-risks label {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-height: 34px;
  padding: 5px 9px;
  border: 1px solid var(--ac-border);
  border-radius: 9px;
  background: var(--ac-surface-soft);
  color: var(--ac-text);
  font-size: 13px;
  cursor: pointer;
}
.generation-risks label:has(input:checked) { background: var(--ac-glass-face); border-color: var(--ac-glass-line); color: var(--ac-ink); }
.generation-risks label:has(input:focus-visible) { outline: 2px solid var(--ac-link); outline-offset: 1px; }
.generation-risks label:has(input:disabled) { cursor: not-allowed; opacity: .65; }
.generation-risks input { margin: 0; accent-color: var(--ac-accent); }
.generation-submit small { color: var(--ac-muted); font-size: 12px; }
.candidate-workbench { display: grid; grid-template-columns: minmax(172px, 22%) minmax(0, 1fr); align-items: start; gap: 12px; }
.candidate-list { padding: 11px; }
.candidate-list .quality-section-heading { padding: 3px 4px 9px; }
.candidate-list h2 { font-size: 15px; }
.candidate-options { display: grid; gap: 5px; max-height: 55dvh; overflow: auto; }
.candidate-options button {
  display: grid;
  gap: 5px;
  min-width: 0;
  padding: 10px;
  border: 1px solid transparent;
  border-radius: 9px;
  background: transparent;
  color: var(--ac-ink);
  font-size: 13px;
  text-align: left;
  overflow-wrap: anywhere;
  cursor: pointer;
  transition: transform 150ms var(--ac-ease);
}
.candidate-options button:hover:not(:disabled) { background: var(--ac-glass-face); }
.candidate-options button[aria-pressed=true] { border-color: var(--ac-glass-line); background: var(--ac-glass-control); box-shadow: inset 2px 0 var(--ac-link); font-weight: 620; }
.candidate-options button:focus-visible { outline-offset: -2px; }
.candidate-options button:active:not(:disabled) { transform: scale(.98); }
.candidate-status {
  --status-tone: var(--ac-muted);
  display: inline-flex;
  justify-self: start;
  align-items: center;
  gap: 4px;
  padding: 3px 7px;
  border: 1px solid color-mix(in srgb, var(--status-tone) 30%, var(--ac-border));
  border-radius: 7px;
  background: color-mix(in srgb, var(--status-tone) 8%, var(--ac-surface));
  color: var(--status-tone);
  font-size: 12px;
  font-weight: 550;
  white-space: nowrap;
}
.candidate-status::before { content: ''; width: 5px; height: 5px; border-radius: 50%; background: currentColor; }
.candidate-status[data-state=semantic_error], .candidate-status[data-state=valid], .candidate-status[data-state=duplicate] { --status-tone: var(--ac-warning); }
.candidate-status[data-state=schema_error], .candidate-status[data-state=reject] { --status-tone: var(--ac-danger); }
.candidate-status[data-state=approve], .candidate-status[data-state=edit] { --status-tone: var(--ac-success); }
.candidate-detail { padding: clamp(12px, 2vw, 21px); overflow-wrap: anywhere; }
.candidate-title { display: flex; justify-content: space-between; align-items: start; gap: 7px 12px; flex-wrap: wrap; padding-bottom: 12px; border-bottom: 1px solid var(--ac-border); }
.candidate-title > div { flex: 1 1 200px; }
.candidate-title h2 { margin: 0 0 4px; font-size: clamp(18px, 2vw, 22px); }
.candidate-title p, .candidate-empty, .case-review-boundary { font-size: 13px; line-height: 1.7; color: var(--ac-muted); }
.case-review-boundary { margin-top: 8px; }
.candidate-reading { display: grid; grid-template-columns: minmax(0, 1.15fr) minmax(0, 1fr); gap: 10px; margin: 12px 0; align-items: start; }
.candidate-reading > *, .case-review-form, .case-decision, .candidate-issues { min-width: 0; padding: 12px; border: 1px solid var(--ac-border); border-radius: 11px; background: var(--ac-surface-soft); }
.candidate-detail h3 { margin: 0 0 8px; font-size: 14px; }
.candidate-turns { list-style: none; padding: 0; margin: 0; display: grid; gap: 6px; }
.candidate-turns li { padding: 9px; border: 1px solid var(--ac-glass-line); border-radius: 9px; background: var(--ac-surface); }
.candidate-turns small, .case-decision small { color: var(--ac-muted); font-size: 12px; }
.candidate-turns p { margin-top: 4px; white-space: pre-wrap; font-size: 13px; line-height: 1.7; }
.candidate-expectations p { line-height: 1.7; font-size: 13px; }
.candidate-expectations .ac-action { margin-top: 8px; }
.candidate-fact { padding: 7px 10px; border: 1px solid var(--ac-glass-line); border-radius: 8px; background: var(--ac-glass-control); }
.candidate-fact b { font-size: 19px; }
.candidate-expectations dl { margin: 8px 0 0; }
.candidate-expectations dl > div { display: grid; grid-template-columns: minmax(0,1fr) minmax(0,1.1fr); gap: 8px; font-size: 12px; padding: 6px 2px; border-bottom: 1px solid var(--ac-border); }
.candidate-expectations dt { color: var(--ac-muted); }
.candidate-expectations dd { margin: 0; }
.candidate-issues { margin: 10px 0; border-color: color-mix(in srgb, var(--ac-warning) 30%, var(--ac-border)); background: var(--el-color-warning-light-9); font-size: 13px; }
.candidate-issues p + p { margin-top: 5px; }
.case-review-form { display: grid; gap: 10px; }
.case-review-form h3, .case-review-form p { margin: 0; }
.case-review-form label { display: grid; gap: 5px; font-size: 13px; }
.review-actions .el-button + .el-button { margin-left: 0; }
.case-decision { font-size: 13px; line-height: 1.7; }
.case-decision p { margin: 5px 0; }
pre { margin: 10px 0; padding: 10px; border-radius: 8px; background: var(--ac-surface-soft); font: 12px/1.7 var(--ac-mono); white-space: pre-wrap; overflow-wrap: anywhere; max-height: 340px; overflow: auto; }
.case-provenance p { margin-top: 8px; font-size: 13px; }
@media (max-width: 840px) {
  .candidate-reading { grid-template-columns: minmax(0,1fr); }
}
@media (max-width: 760px) {
  .generation-target { flex: 1 1 100%; }
  .candidate-workbench { grid-template-columns: minmax(0,1fr); }
  .candidate-options { max-height: 240px; }
  .generation-risks label, .candidate-options button { min-height: 44px; }
}
@media (prefers-reduced-motion: reduce) {
  .candidate-options button { transition: none; }
  .candidate-options button:active:not(:disabled) { transform: none; }
}
</style>
