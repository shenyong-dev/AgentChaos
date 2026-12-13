<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { ElOption, ElSelect } from 'element-plus'
import 'element-plus/es/components/select/style/css'
import { evidenceGet } from '../api/evidence'
import { workspace } from '../api/workspace'
import { runLabel, runReadableTitle, type Page, type RunRow } from '../types/workbench'

const selected = defineModel<string>({ required: true })
const props = defineProps<{ label: string; terminal?: boolean; targetVersionId?: number; disabled?: boolean }>()
const emit = defineEmits<{ change: [] }>()
const runs = ref<RunRow[]>([])
const selectedRow = ref<RunRow>()
const loading = ref(false), error = ref('')
const queryText = ref('')
let sequence = 0

const items = computed(() => {
  const row = selectedRow.value
  return !queryText.value && row?.run_id === selected.value
    && !runs.value.some(item => item.run_id === row.run_id) ? [row, ...runs.value] : runs.value
})
function title(row: RunRow) { return runReadableTitle(row) || row.run_id.slice(0, 8) }

async function search(query = '') {
  const auth = workspace.authorization.value
  if (!auth || props.disabled) return
  const ticket = ++sequence
  queryText.value = query.trim().slice(0, 80)
  const params = new URLSearchParams({ limit: '50', q: queryText.value })
  if (props.terminal) params.set('terminal', 'true')
  if (props.targetVersionId !== undefined) params.set('target_version_id', String(props.targetVersionId))
  const current = () => ticket === sequence && auth === workspace.authorization.value
  loading.value = true
  error.value = ''
  try {
    const page = await evidenceGet<Page<RunRow>>(`/workbench/runs?${params}`, auth)
    if (!current()) return
    runs.value = page.items
    selectedRow.value = page.items.find(row => row.run_id === selected.value) ?? selectedRow.value
  } catch (cause) {
    if (!current()) return
    runs.value = []
    error.value = (cause as Error).message
  } finally { if (current()) loading.value = false }
}

function changed(id: string) {
  selectedRow.value = items.value.find(row => row.run_id === id)
  emit('change')
}

watch([workspace.authorization, () => props.targetVersionId, () => props.terminal], () => {
  sequence++
  runs.value = []
  selectedRow.value = undefined
  loading.value = false
  error.value = ''
  queryText.value = ''
})
onBeforeUnmount(() => { sequence++ })
</script>

<template>
  <div class="run-search-select">
    <ElSelect v-model="selected" :aria-label="label" :fit-input-width="true" placeholder="搜索对象、用例编号、故障或运行 UUID"
      filterable remote :remote-method="search" :loading="loading" :disabled="disabled"
      popper-class="run-search-dropdown" @change="changed" @visible-change="open => { if (open) void search(); else queryText = '' }">
      <ElOption v-for="row in items" :key="row.run_id" :value="row.run_id" :label="title(row)">
        <span class="run-picker-title">{{ title(row) }}</span>
        <small class="run-picker-meta">{{ runLabel(row) }} · {{ row.run_id }}</small>
      </ElOption>
      <template #empty><p class="run-picker-empty">{{ loading ? '正在查找运行…' : error ? '读取失败，请再试一次。' : '未找到符合条件的运行' }}</p></template>
    </ElSelect>
    <p v-if="error" class="run-picker-error" role="status">{{ error }}</p>
  </div>
</template>

<style scoped>
.run-search-select { min-width: 0; }
.run-search-select .el-select { width: 100%; }
.run-picker-title, .run-picker-meta { display: block; overflow-wrap: anywhere; }
.run-picker-title { font-weight: 600; }
.run-picker-meta { color: var(--ac-muted); font-size: 11px; }
.run-picker-error, .run-picker-empty { margin: 0; padding: 8px; font-size: 12px; white-space: normal; }
.run-picker-error { color: var(--ac-danger); }
:global(.run-search-dropdown.el-popper) { max-width: calc(100vw - 24px); }
:global(.run-search-dropdown .el-select-dropdown__item) { height: auto; min-height: 44px; padding-block: 6px; line-height: 1.5; white-space: normal; }
@media (max-width: 760px) {
  .run-search-select :deep(input) { font-size: 16px; }
  .run-search-select :deep(.el-select__wrapper) { min-height: 44px; }
}
</style>
