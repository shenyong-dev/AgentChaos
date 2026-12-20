<script setup lang="ts">
import { useGuideSelection } from '../guidance'
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElInput, ElButton, ElSelect, ElOption } from 'element-plus'
import 'element-plus/es/components/select/style/css'
import { ArrowLeft, Search } from '@element-plus/icons-vue'
import { session } from '../api/session'
import { workspace } from '../api/workspace'
import { evidenceGet } from '../api/evidence'
import SemanticPanel from '../components/SemanticPanel.vue'
import RunSearchSelect from '../components/RunSearchSelect.vue'
import { moduleIcons } from '../icons'
import { statuses } from '../types/workbench'
import type { RunSnapshot } from '../types/evidence'

const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i
const route = useRoute(), router = useRouter()
const executionId = computed(() => String(route.params.executionId ?? ''))
const enteredExecution = ref(executionId.value)
const selectedRunId = ref('')
const selectedAdapterType = ref('')
const runExecutions = ref<RunSnapshot['executions']>([])
const initialCalibration = computed(() => typeof route.query.calibration === 'string' ? route.query.calibration : undefined)
const loadingRun = ref(false)
const pickerNotice = ref('')
const pickerError = ref('')
let runLookupSeq = 0

const authorization = computed(() => workspace.authorization.value)
const canPickRun = computed(() => !!authorization.value && session.identity.value?.role !== 'reviewer')
const resultHash = computed(() => route.query.result === undefined ? undefined :
  typeof route.query.result === 'string' ? route.query.result : null)

useGuideSelection(() => executionId.value ? { kind: 'execution', id: executionId.value } : undefined)

const linkedExecution = computed(() => runExecutions.value.some(ex => ex.execution_id === executionId.value))

function resetPicker() {
  ++runLookupSeq
  loadingRun.value = false
  selectedRunId.value = ''
  selectedAdapterType.value = ''
  runExecutions.value = []
  pickerNotice.value = ''
  pickerError.value = ''
}
watch([authorization, () => session.epoch.value], resetPicker)
onBeforeUnmount(() => { ++runLookupSeq })
watch(executionId, id => {
  enteredExecution.value = id
  if (id && !linkedExecution.value) resetPicker()
})

function executionLabel(ex: RunSnapshot['executions'][number]) {
  const title = ex.case_key || `执行 ${ex.execution_id.slice(0, 8)}`
  const state = statuses[ex.status] ?? ex.status
  return `${title} · 第 ${ex.repeat_no ?? ex.attempt ?? 1} 次 · ${state}`
}

async function selectExecution(id: string, notice = '') {
  const trimmed = id.trim()
  if (!trimmed) return
  if (!runExecutions.value.some(ex => ex.execution_id === trimmed)) resetPicker()
  pickerNotice.value = notice
  enteredExecution.value = trimmed
  if (trimmed !== executionId.value || route.query.result !== undefined) {
    const nextQuery = initialCalibration.value ? { calibration: initialCalibration.value } : {}
    await router.replace({ params: { executionId: trimmed }, query: nextQuery })
  }
}

async function loadRunExecutions(runId: string, pasted = false) {
  const auth = authorization.value
  if (!runId || !auth || !canPickRun.value) return
  const ticket = ++runLookupSeq
  const current = () => ticket === runLookupSeq && auth === authorization.value
  loadingRun.value = true
  pickerError.value = ''
  pickerNotice.value = ''
  runExecutions.value = []
  try {
    if (!pasted && executionId.value) {
      await router.replace({ path: '/semantic', query: initialCalibration.value ? { calibration: initialCalibration.value } : {} })
    }
    if (!current()) return
    const snapshot = await evidenceGet<RunSnapshot>(`/runs/${encodeURIComponent(runId)}/snapshot`, auth)
    if (!current() || (pasted && executionId.value !== runId)) return
    if (snapshot.run_id.toLowerCase() !== runId.toLowerCase() || !Array.isArray(snapshot.executions)) {
      throw new Error('运行信息不一致，请重新选择。')
    }
    selectedRunId.value = snapshot.run_id
    selectedAdapterType.value = snapshot.manifest?.adapter_type ?? ''
    runExecutions.value = snapshot.executions
    const first = snapshot.executions[0]
    if (!first) {
      pickerNotice.value = '该运行尚无执行记录，可切换其他运行。'
      if (pasted) await router.replace('/semantic')
      return
    }
    const prefix = pasted ? '检测到输入的是运行 ID，' : ''
    const count = snapshot.executions.length
    await selectExecution(first.execution_id, count > 1
      ? `${prefix}共 ${count} 条执行，已载入第 1 条，可在上方切换。`
      : pasted ? prefix + '已自动定位到对应执行。' : '')
  } catch (e) {
    if (!current()) return
    runExecutions.value = []
    if (!pasted || (e as Error & { status?: number }).status !== 404) pickerError.value = (e as Error).message
  } finally {
    if (current()) loadingRun.value = false
  }
}

function handleExecutionNotFound(missingId: string) {
  if (UUID_RE.test(missingId) && missingId === executionId.value && !linkedExecution.value && !loadingRun.value) {
    void loadRunExecutions(missingId, true)
  }
}
</script>
<template>
  <section class="semantic-page quality-page quality-panel">
    <header class="quality-heading">
      <div class="quality-title"><span class="quality-glyph"><component :is="moduleIcons.semantic" aria-hidden="true" /></span><h1>独立语义复核</h1></div>
      <div class="semantic-heading-actions">
        <RouterLink v-if="selectedRunId && linkedExecution && !loadingRun" class="ac-action" :to="`/runs/${selectedRunId}?execution=${executionId}`">查看原运行证据</RouterLink>
        <RouterLink class="ac-action" to="/judging"><ArrowLeft aria-hidden="true" />返回辅助评价与校准</RouterLink>
      </div>
    </header>
    <section class="semantic-selector quality-toolbar" aria-label="选择要复核的执行">
      <div v-if="canPickRun" class="semantic-picker-row">
        <label class="semantic-picker-field">
          <span>按运行选择</span>
          <RunSearchSelect v-model="selectedRunId" label="按运行选择" @change="loadRunExecutions(selectedRunId)" />
        </label>
        <label class="semantic-picker-field">
          <span>选择执行</span>
          <ElSelect
            :model-value="linkedExecution ? executionId : ''"
            aria-label="选择执行"
            :fit-input-width="false"
            :loading="loadingRun"
            :disabled="!runExecutions.length || loadingRun"
            :placeholder="loadingRun ? '正在读取执行…' : selectedRunId ? (runExecutions.length ? '选择该运行中的执行' : '该运行尚无执行记录') : '先在左侧选定运行'"
            popper-class="semantic-exec-dropdown"
            @change="val => selectExecution(String(val ?? ''))"
          >
            <ElOption v-for="ex in runExecutions" :key="ex.execution_id" :value="ex.execution_id" :label="executionLabel(ex)">
              <span class="semantic-exec-title">{{ executionLabel(ex) }}</span>
              <small class="semantic-exec-id">{{ ex.execution_id }}</small>
            </ElOption>
          </ElSelect>
        </label>
      </div>
      <form class="semantic-login" @submit.prevent="selectExecution(enteredExecution)">
        <label>执行 ID{{ canPickRun ? '（支持直接粘贴执行 ID 或运行 ID）' : '' }}
          <ElInput v-model="enteredExecution" aria-label="执行ID" :placeholder="canPickRun ? '粘贴执行 ID 或运行 ID' : '粘贴执行 ID'" clearable autocomplete="off" :spellcheck="false" />
        </label>
        <ElButton type="primary" :icon="Search" native-type="submit" :disabled="!enteredExecution.trim()">载入执行</ElButton>
      </form>
      <p v-if="pickerNotice" class="semantic-picker-note" role="status">{{ pickerNotice }}</p>
      <p v-if="pickerError" class="evidence-error semantic-picker-error" role="alert">{{ pickerError }}</p>
    </section>
    <p v-if="loadingRun" role="status">正在读取运行中的执行记录…</p>
    <div v-if="authorization && executionId" v-show="!loadingRun">
      <p class="semantic-current">当前执行 <code>{{ executionId }}</code></p>
      <SemanticPanel :key="executionId" :execution-id="executionId" :authorization="authorization" :result-hash="resultHash" :adapter-type="selectedAdapterType || undefined" :initial-calibration="initialCalibration" standalone @not-found="handleExecutionNotFound" />
    </div>
    <div v-else-if="authorization && !loadingRun" class="quality-empty">
      <h2>选择要复核的执行</h2>
      <p>{{ canPickRun ? '在上方按运行快速选择执行，或直接粘贴执行 ID / 运行 ID 载入复核。' : '从运行证据页复制执行 ID，即可查看已有评价和人工复核。' }}</p>
      <RouterLink class="ac-action" to="/workbench">打开测试工作台</RouterLink>
    </div>
  </section>
</template>
<style scoped>
.semantic-heading-actions { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.semantic-selector { display: grid; gap: 12px; }
.semantic-picker-row { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; }
.semantic-picker-field { display: grid; gap: 5px; min-width: 0; color: var(--ac-muted); font-size: 12px; }
.semantic-picker-field :deep(.el-select) { width: 100%; }
.semantic-login { display: flex; flex-wrap: wrap; align-items: flex-end; gap: 10px; }
.semantic-login label { display: grid; gap: 5px; color: var(--ac-muted); font-size: 12px; flex: 1 1 285px; max-width: 570px; }
.semantic-picker-note { margin: 0; color: var(--ac-link); font-size: 12px; }
.semantic-picker-error { margin: 0; }
.semantic-current { display: flex; flex-wrap: wrap; align-items: baseline; gap: 4px 8px; margin: 12px 0 9px; color: var(--ac-muted); font-size: 12px; }
.semantic-current code { color: var(--ac-ink); font-family: var(--ac-mono); overflow-wrap: anywhere; }
.semantic-exec-title, .semantic-exec-id { display: block; overflow-wrap: anywhere; }
.semantic-exec-title { font-weight: 600; }
.semantic-exec-id { color: var(--ac-muted); font-size: 11px; font-family: var(--ac-mono); }
:global(.semantic-exec-dropdown .el-select-dropdown__item) { height: auto; min-height: 44px; padding-block: 6px; line-height: 1.45; white-space: normal; }
@media (max-width: 760px) {
  .semantic-picker-row { grid-template-columns: minmax(0, 1fr); }
  .semantic-login label { flex-basis: 100%; }
}
</style>
