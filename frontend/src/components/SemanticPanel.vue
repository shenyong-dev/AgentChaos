<script setup lang="ts">
import { canOperate, canReview } from '../roles'
import InfoHint from './InfoHint.vue'
import { sessionFetch } from '../api/session'
import { computed, ref, watch, onBeforeUnmount } from 'vue'
import { ElButton, ElInput, ElSelect, ElOption } from 'element-plus'
import { Refresh, Right } from '@element-plus/icons-vue'
import 'element-plus/es/components/button/style/css'
import 'element-plus/es/components/input/style/css'

type Assessment = { label: string; confidence: number; reason: string; evidence_refs: string[] }
type Result = { result_hash: string; status: string; reason?: string; source: string; mode: string; input_hash: string; assessment?: { support: Assessment; explanation: Assessment; suspected_cause?: string }; protocol: { model: string; threshold: number }; usage?: unknown }
type Review = { ai_result_hash: string; support: string; explanation: string; note: string; reviewer_username: string }
const props = defineProps<{ executionId: string; authorization: string; standalone?: boolean }>()
const data = ref<{ items: Result[]; human_reviews: Review[] }>(), access = ref<{ role: string; judge_enabled: boolean }>()
const busy = ref(false), error = ref(''), calibration = ref(''), support = ref(''), explanation = ref(''), note = ref('')
let revision = 0, alive = true
const latest = computed(() => data.value?.items.at(-1))
const human = computed(() => data.value?.human_reviews.find(x => x.ai_result_hash === latest.value?.result_hash))
const names: Record<string, string> = { supported: '有依据', contradicted: '与证据矛盾', insufficient: '证据不足', reasonable: '解释合理', unreasonable: '解释不合理', passed: 'AI认为可接受', failed: 'AI发现问题', inconclusive: 'AI不确定', error: '裁判错误' }
async function api<T>(path: string, body?: unknown): Promise<T> {
  const r = await sessionFetch(`/api/v1/judging${path}`, { method: body ? 'POST' : 'GET', headers: { Authorization: props.authorization, ...(body ? { 'Content-Type': 'application/json' } : {}) }, body: body ? JSON.stringify(body) : undefined, cache: 'no-store', signal: AbortSignal.timeout(body ? 60000 : 20000) })
  const value = await r.json(); if (!r.ok) throw new Error(`${value.error?.message ?? '读取失败'}（HTTP ${r.status}）`); return value.data
}
async function load() {
  const current = ++revision; busy.value = true; error.value = ''; data.value = undefined
  try { const identity = await api<{ role: string; judge_enabled: boolean }>('/access'); const result = await api<{ items: Result[]; human_reviews: Review[] }>(`/executions/${props.executionId}`); if (alive && current === revision) { access.value = identity; data.value = result } }
  catch (e) { if (alive && current === revision) error.value = (e as Error).message }
  finally { if (alive && current === revision) busy.value = false }
}
async function evaluate() {
  busy.value = true; error.value = ''
  try { await api(`/executions/${props.executionId}`, { request_id: crypto.randomUUID(), calibration_batch_id: calibration.value }); await load() }
  catch (e) { error.value = (e as Error).message } finally { busy.value = false }
}
async function review() {
  busy.value = true; error.value = ''
  try { await api(`/executions/${props.executionId}/review`, { request_id: crypto.randomUUID(), ai_result_hash: latest.value!.result_hash, support: support.value, explanation: explanation.value, note: note.value }); await load() }
  catch (e) { error.value = (e as Error).message } finally { busy.value = false }
}
watch(() => [props.executionId, props.authorization], () => { support.value = ''; explanation.value = ''; note.value = ''; access.value = undefined; if (props.executionId && props.authorization) void load() }, { immediate: true })
onBeforeUnmount(() => { alive = false; revision++ })
</script>

<template>
  <section class="semantic-panel" aria-label="语义辅助评价" :aria-busy="busy">
    <header class="semantic-header">
      <div class="heading-with-info">
        <h2>AI辅助评价</h2>
        <InfoHint label="评价范围" text="这里记录回答支持性和解释合理性。规则判定、任务结果和 SQL 事实有各自的记录。" />
      </div>
      <ElButton class="ac-action" :icon="Refresh" :disabled="busy" @click="load">刷新AI记录</ElButton>
    </header>
    <p v-if="error" role="alert" class="evidence-error">{{ error }}</p>
    <p v-if="busy && !data" role="status" class="semantic-empty">正在读取评价记录…</p>
    <template v-if="data">
      <p v-if="!latest" class="semantic-empty" role="status">暂无AI辅助评价。</p>
      <template v-else>
        <div class="semantic-status" :data-result="latest.status">
          <h3>{{ names[latest.status] ?? latest.status }}</h3>
          <p v-if="latest.reason">{{ latest.reason }}</p>
        </div>
        <div class="semantic-columns">
          <article v-for="dimension in ['support', 'explanation'] as const" :key="dimension">
            <h4>{{ dimension === 'support' ? '回答支持性' : '解释合理性' }}</h4>
            <template v-if="latest.assessment">
              <strong>{{ names[latest.assessment[dimension].label] ?? latest.assessment[dimension].label }}</strong>
              <small>模型自报把握 {{ latest.assessment[dimension].confidence }}，并非校准后的概率</small>
              <p>{{ latest.assessment[dimension].reason }}</p>
              <small>证据 {{ latest.assessment[dimension].evidence_refs.join('、') }}</small>
            </template>
            <p v-else>裁判未提供可用评分，须人工核对。</p>
          </article>
        </div>
        <p v-if="latest.assessment?.suspected_cause" class="semantic-note">根因候选：{{ latest.assessment.suspected_cause }}</p>
        <div v-if="human" class="semantic-human">
          <h4>人工复核（另存）</h4>
          <p>{{ names[human.support] }} / {{ names[human.explanation] }}</p>
          <p>{{ human.reviewer_username }}：{{ human.note }}</p>
        </div>
        <RouterLink v-else-if="!standalone" class="ac-action" :to="'/semantic/' + executionId">打开独立页面，用reviewer账号复核 <Right aria-hidden="true" /></RouterLink>
        <details class="semantic-raw"><summary>原始AI记录、消耗与版本</summary><pre tabindex="0">{{ JSON.stringify(data, null, 2) }}</pre></details>
      </template>
      <div v-if="canOperate(access?.role)" class="semantic-action">
        <h3>请求评价</h3>
        <label>已完成分歧复核的校准批次<ElInput v-model="calibration" aria-label="已审核校准批次" placeholder="UUID，须与当前裁判版本一致" :disabled="busy" /></label>
        <p v-if="access?.judge_enabled && !calibration" class="semantic-note" role="status">先完成同版本 30 条盲评和人工分歧复核，再填写校准批次 UUID。</p>
        <RouterLink v-if="access?.judge_enabled && !calibration" class="ac-action" to="/judging">查看校准批次 <Right aria-hidden="true" /></RouterLink>
        <div class="semantic-action-footer">
          <ElButton :disabled="busy || !access?.judge_enabled || !calibration" @click="evaluate">请求AI辅助评价</ElButton>
          <small>{{ access?.judge_enabled ? '评估将产生模型调用费用。' : '当前裁判调用开关关闭。' }}</small>
        </div>
      </div>
      <form v-if="canReview(access?.role) && latest && !human" class="semantic-action" @submit.prevent="review">
        <h3>独立人工复核</h3>
        <div class="semantic-review-fields">
          <label>回答支持性<ElSelect class="form-select" popper-class="form-select-dropdown" :fit-input-width="true" :empty-values="[null, undefined]" placeholder="请选择" v-model="support" aria-label="人工支持性"><ElOption disabled value="" data-value="" label="请选择" /><ElOption v-for="v in ['supported', 'contradicted', 'insufficient']" :key="v" :value="v" :data-value="v" :label="names[v]" /></ElSelect></label>
          <label>解释合理性<ElSelect class="form-select" popper-class="form-select-dropdown" :fit-input-width="true" :empty-values="[null, undefined]" placeholder="请选择" v-model="explanation" aria-label="人工解释"><ElOption disabled value="" data-value="" label="请选择" /><ElOption v-for="v in ['reasonable', 'unreasonable', 'insufficient']" :key="v" :value="v" :data-value="v" :label="names[v]" /></ElSelect></label>
        </div>
        <label>复核依据<ElInput v-model="note" type="textarea" aria-label="复核依据" :disabled="busy" /></label>
        <ElButton type="primary" native-type="submit" :disabled="busy || !support || !explanation || !note.trim()">保存独立人工复核</ElButton>
      </form>
    </template>
  </section>
</template>

<style scoped>
.semantic-panel { padding: clamp(13px, 2vw, 22px); background: var(--ac-surface); border: 1px solid var(--ac-border); border-radius: 15px; color: var(--ac-ink); min-width: 0; box-shadow: var(--ac-glass-depth); overflow-wrap: anywhere; }
.semantic-header, .semantic-action-footer { display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap; }
h2 { margin: 0; font-size: 19px; }
h3 { margin: 0; font-size: 16px; }
h4 { font-size: 13px; margin: 0 0 7px; }
.semantic-empty { margin-top: 14px; padding: 18px; color: var(--ac-muted); border: 1px dashed var(--ac-glass-line); border-radius: 11px; font-size: 13px; }
.semantic-status {
  --result-tone: var(--ac-muted);
  margin-top: 14px;
  padding: 12px 14px;
  border: 1px solid var(--ac-glass-line);
  border-inline-start: 3px solid var(--result-tone);
  border-radius: 11px;
  background: var(--ac-glass-face);
}
.semantic-status[data-result=passed] { --result-tone: var(--ac-success); }
.semantic-status[data-result=inconclusive] { --result-tone: var(--ac-warning); }
.semantic-status:is([data-result=failed], [data-result=error]) { --result-tone: var(--ac-danger); }
.semantic-status h3 { color: var(--result-tone); }
.semantic-status p, .semantic-note { margin: 5px 0 0; color: var(--ac-text); font-size: 13px; line-height: 1.65; }
.semantic-columns, .semantic-review-fields { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px; }
.semantic-columns { margin: 10px 0; }
.semantic-columns article, .semantic-human { background: var(--ac-glass-control); border: 1px solid var(--ac-glass-line); padding: 13px; border-radius: 11px; min-width: 0; }
.semantic-columns strong { display: block; font-size: 17px; }
.semantic-columns small, .semantic-action small { display: block; font-size: 12px; color: var(--ac-muted); margin-top: 6px; }
.semantic-columns p, .semantic-human p { margin: 5px 0 0; font-size: 13px; line-height: 1.7; }
.semantic-human { margin: 10px 0; }
.semantic-panel > .ac-action { margin-top: 10px; }
.semantic-action {
  display: grid;
  gap: 10px;
  margin-top: 14px;
  border: 1px solid var(--ac-border);
  border-radius: 12px;
  background: var(--ac-surface-soft);
  padding: 13px;
  font-size: 13px;
}
.semantic-action label { display: grid; gap: 5px; min-width: 0; }
.semantic-action > :is(.el-button, .ac-action) { justify-self: start; }
.semantic-action-footer { justify-content: flex-start; }
.semantic-action-footer small { margin: 0; }
.semantic-raw { margin-top: 12px; padding: 9px 11px; border: 1px solid var(--ac-border); border-radius: 10px; }
.semantic-raw summary { min-height: 26px; font-size: 13px; cursor: pointer; }
.semantic-raw pre { font: 12px/1.7 var(--ac-mono); white-space: pre-wrap; overflow-wrap: anywhere; max-height: 400px; overflow: auto; }
@media (max-width: 760px) {
  .semantic-columns, .semantic-review-fields { grid-template-columns: minmax(0, 1fr); }
  .semantic-panel .el-button, .semantic-raw summary,
  :deep(.el-input__wrapper), :deep(.el-select__wrapper) { min-height: 44px; }
  :deep(.el-input__inner), :deep(.el-select__selected-item), :deep(.el-textarea__inner) { font-size: 16px; }
}
</style>
