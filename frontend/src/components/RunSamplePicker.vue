<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, shallowRef } from 'vue'
import { Search } from '@element-plus/icons-vue'
import { evidenceGet } from '../api/evidence'
import { workspace } from '../api/workspace'
import { targetDisplayName, type RunRow, type Page } from '../types/workbench'
import { dialogueText, type Sample, type RecordedSource, type RunRequest } from '../calibration'

type Candidate = {
  execution_id: string; case_key: string; repeat_no: number
} & ({ reason: string } | { source_hash: string; sample: Omit<Sample, 'id' | 'provenance'> & { provenance: RecordedSource } })
type Ready = Extract<Candidate, { sample: unknown }>
type Preview = { items: Candidate[]; next_cursor: number | null }
defineProps<{ saving: boolean }>()
const emit = defineEmits<{ change: [] }>()
const query = ref(''), search = ref('')
const runs = shallowRef<RunRow[]>([]), run = shallowRef<RunRow>()
const items = shallowRef<Candidate[]>([]), chosen = shallowRef<Ready[]>([])
const runCursor = ref<number | null>(null), cursor = ref<number | null>(null)
const loadingRuns = ref(false), loading = ref(false), reviewing = ref(false), consent = ref(false)
const runError = ref(''), error = ref('')
const count = computed(() => chosen.value.length)
const ready = computed(() => count.value > 0 && consent.value)
const showing = computed(() => reviewing.value ? chosen.value : items.value)
let listSequence = 0, sequence = 0, requestId = ''
const get = <T,>(path: string) => evidenceGet<T>(path, workspace.authorization.value)
async function list(more = false) {
  const current = ++listSequence
  runError.value = ''
  loadingRuns.value = true
  if (!more) {
    ++sequence
    loading.value = false
    search.value = query.value.trim()
    runs.value = []; run.value = undefined; items.value = []; runCursor.value = null; cursor.value = null
    error.value = ''; reviewing.value = false
  }
  try {
    const data = await get<Page<RunRow>>('/workbench/runs?terminal=true&limit=20&q=' +
      encodeURIComponent(search.value) + (more ? '&cursor=' + runCursor.value : ''))
    if (current !== listSequence) return
    runs.value = [...runs.value, ...data.items]
    runCursor.value = data.next_cursor
    if (!more && data.items[0] && !reviewing.value) void select(data.items[0])
  } catch (e) {
    if (current === listSequence) runError.value = (e as Error).message
  } finally { if (current === listSequence) loadingRuns.value = false }
}
async function select(row: RunRow, more = false) {
  const current = ++sequence
  run.value = row
  reviewing.value = false
  error.value = ''; loading.value = true
  if (!more) { items.value = []; cursor.value = null }
  try {
    const data = await get<Preview>('/judging/calibration-runs/' + encodeURIComponent(row.run_id) +
      (more ? '?cursor=' + cursor.value : ''))
    if (current !== sequence) return
    items.value = [...items.value, ...data.items]
    cursor.value = data.next_cursor
  } catch (e) {
    if (current === sequence) error.value = (e as Error).message
  } finally { if (current === sequence) loading.value = false }
}
const has = (row: Candidate) => chosen.value.some(item => item.execution_id === row.execution_id)
const caseTitle = (key: string) => key.length > 24 ? key.slice(0, 11) + '…' + key.slice(-6) : key
function toggle(row: Ready) {
  if (has(row)) chosen.value = chosen.value.filter(item => item.execution_id !== row.execution_id)
  else if (count.value < 12) chosen.value = [...chosen.value, row]
  consent.value = false
  requestId = crypto.randomUUID()
  if (!count.value) reviewing.value = false
  emit('change')
}
function request(): RunRequest {
  if (!ready.value) throw new Error('请先选择样本并确认共享范围。')
  return { request_id: requestId, scene: 'run', share_with_reviewers: true,
    selections: chosen.value.map(row => ({
      run_id: row.sample.provenance.run_id, execution_id: row.execution_id, source_hash: row.source_hash,
    })) }
}
defineExpose({ request, ready, count })
onMounted(() => { void list() })
onBeforeUnmount(() => { ++sequence; ++listSequence })
</script>

<template>
  <section class="record-picker" aria-label="从运行记录抽取">
    <div class="source-bar">
      <h3 v-if="reviewing">已选样本</h3>
      <form v-else role="search" @submit.prevent="list()">
        <input v-model="query" aria-label="搜索运行" maxlength="80" placeholder="Agent 名称、用例或运行编号" />
        <button type="submit" class="ac-action" aria-label="搜索"><Search /></button>
      </form>
      <button class="ac-action" type="button" :disabled="!count" :aria-pressed="reviewing" @click="reviewing = !reviewing">
        {{ reviewing ? '返回选样' : '查看已选' }} · {{ count }} / 12
      </button>
    </div>
    <div class="columns" :class="{ reviewing }">
      <div v-show="!reviewing" class="runs" role="group" aria-label="我的已结束运行">
        <button v-for="row in runs" :key="row.run_id" type="button" :aria-pressed="!reviewing && run?.run_id === row.run_id"
          @click="select(row)">
          <b>{{ row.target_name ? targetDisplayName(row.target_name) : row.run_id.slice(0, 8) }} <span v-if="row.version_no">V{{ row.version_no }}</span></b>
          <small>{{ row.adapter_type?.startsWith('hosted_dialogue:') ? '自建 Agent · ' : '' }}{{ row.run_id.slice(0,8) }} · {{ row.executions }} 条执行</small>
          <small>{{ new Date(row.created_at).toLocaleString('zh-CN', {hour12:false}) }}</small>
        </button>
        <p v-if="loadingRuns" role="status">正在读取运行…</p>
        <p v-else-if="runError" role="alert">{{ runError }}</p>
        <p v-else-if="!runs.length">没有匹配的已结束运行</p>
        <button v-if="runCursor && !loadingRuns" type="button" class="ac-action" @click="list(true)">更多运行</button>
      </div>
      <section class="records" :key="reviewing ? 'chosen' : run?.run_id" aria-label="执行样本">
        <h3 v-if="!reviewing">选择执行</h3>
        <small>{{ reviewing ? '请检查对话与证据，取消勾选即可移除。' : '每条评价一次执行的最终回复，可跨运行选取。' }}</small>
        <article v-for="row in showing" :key="row.execution_id">
          <template v-if="'sample' in row">
            <label>
              <input type="checkbox" :checked="has(row)" :disabled="saving || (!has(row) && count >= 12)"
                @change="toggle(row)" />
              <b :title="row.case_key">{{ caseTitle(row.case_key) }} · 第 {{ row.repeat_no }} 次执行</b>
            </label>
            <small>{{ targetDisplayName(row.sample.provenance.target) }} V{{ row.sample.provenance.version }} · {{ row.sample.provenance.run_id.slice(0,8) }} · {{ row.sample.payload.evidence.length ? '附业务记录' : '仅对话' }}</small>
            <p class="excerpt">{{ row.sample.payload.reply }}</p>
            <details>
              <summary>查看对话与证据</summary>
              <small>用例 {{ row.case_key }} · 执行 {{ row.execution_id.slice(0, 8) }}</small>
              <small>{{ row.sample.payload.dialogue_scope }}</small>
              <p>{{ dialogueText(row.sample.payload.dialogue) }}</p>
              <b>待评回答</b>
              <p>{{ row.sample.payload.reply }}</p>
              <div v-for="entry in row.sample.payload.evidence" :key="entry.id">
                <b>执行后业务快照</b><p>{{ JSON.stringify(entry.content, null, 2) }}</p>
              </div>
            </details>
          </template>
          <template v-else>
            <b :title="row.case_key">{{ caseTitle(row.case_key) }} · 第 {{ row.repeat_no }} 次执行</b>
            <p>{{ row.reason }}</p>
          </template>
        </article>
        <template v-if="!reviewing">
          <p v-if="loading" role="status">正在核对执行证据…</p>
          <p v-else-if="error" role="alert">{{ error }}</p>
          <p v-else-if="!items.length && run">本次运行没有执行记录。</p>
          <button v-if="run && cursor && !loading" type="button" class="ac-action" @click="select(run, true)">更多执行</button>
        </template>
      </section>
    </div>
    <label class="consent">
      <input v-model="consent" type="checkbox" :disabled="!count || saving" />
      <span>我已核对所选内容，同意将对话、证据和来源交给平台审核员。<small>创建不调用模型。封存并发起 AI 评价后，对话与证据将发送给评审模型。</small></span>
    </label>
  </section>
</template>

<style scoped>
.record-picker { font-size: 13px; overflow-wrap: anywhere; }
.source-bar, .columns, form { display: grid; gap: 12px; grid-template-columns: minmax(0, 1fr) auto; }
form { gap: 6px; min-width: 0; }
form input { min-width: 0; font: inherit; border: 1px solid var(--ac-border); background: var(--ac-surface); color: var(--ac-ink); border-radius: 10px; padding: 6px 10px; }
form svg { width: 17px; height: 17px; }
.columns { grid-template-columns: 34% minmax(0, 1fr); margin: 12px 0; }
.columns.reviewing { grid-template-columns: minmax(0,1fr); }
.source-bar { align-items: center; }
.runs, .records { min-width: 0; overflow-y: auto; max-height: min(41dvh, 430px); padding: 3px; scrollbar-gutter: stable; }
.runs button:not(.ac-action) { width: 100%; display: grid; gap: 3px; text-align: left; padding: 10px; margin-bottom: 6px; font: inherit; cursor: pointer; border: 1px solid var(--ac-border); border-radius: 11px; background: var(--ac-surface); color: inherit; }
.runs button:not(.ac-action):hover, .runs button:not(.ac-action)[aria-pressed=true] { background: var(--ac-glass-hover); }
.runs button:not(.ac-action)[aria-pressed=true] { border-color: var(--ac-link); box-shadow: inset 3px 0 var(--ac-link); }
small { display: block; color: var(--ac-muted); font-size: 12px; }
h3 { margin: 0; font-size: 16px; }
article { margin: 10px 0; padding: 10px 12px; border-radius: 11px; border: 1px solid var(--ac-border); background: var(--ac-surface-soft); }
article:has(input:checked) { border-color: var(--ac-link); }
label, summary { display: flex; align-items: center; gap: 8px; min-height: 30px; cursor: pointer; }
.record-picker details > summary { display: list-item; font-weight: 600; line-height: 30px; color: var(--ac-ink); }
.record-picker details > summary:hover, .record-picker details[open] > summary { color: var(--ac-ink); }
.record-picker article:has(details[open]) .excerpt { display: none; }
input[type=checkbox] { height: 16px; width: 16px; margin: 0; flex: none; accent-color: var(--ac-link); }
p { white-space: pre-wrap; margin: 6px 0; }
.excerpt { display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; }
.consent { padding-top: 10px; border-top: 1px solid var(--ac-border); }
[role=alert] { color: var(--ac-danger); }
@media (max-width: 700px) {
  .source-bar, .columns { grid-template-columns: minmax(0,1fr); gap: 8px; }
  form input { font-size: 16px; }
  .runs { max-height: 145px; }
  .records { max-height: none; overflow-y: visible; }
  label, summary { min-height: 44px; }
  .record-picker details > summary { line-height: 44px; }
}
@media (prefers-reduced-motion: no-preference) {
  .runs button { transition: transform 140ms ease; }
  .runs button:active { transform: scale(.98); }
}
</style>
