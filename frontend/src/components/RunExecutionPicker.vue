<script setup lang="ts">
import { computed } from 'vue'
import { ChevronDown, ChevronLeft, ChevronRight, Layers } from '@lucide/vue'
import { executionRoundLabel } from '../productCopy'
import { statuses } from '../types/workbench'
import type { RunSnapshot } from '../types/evidence'

type Execution = RunSnapshot['executions'][number]
const props = defineProps<{ rows: Execution[]; current: Execution; label: string }>()
const emit = defineEmits<{ select: [id: string] }>()
const index = computed(() => props.rows.findIndex(e => e.execution_id === props.current.execution_id))
const key = computed(() => props.current.case_key ?? props.current.execution_id)
const caption = computed(() => key.value.length > 24 ? key.value.slice(0, 11) + '…' + key.value.slice(-6) : key.value)
function move(delta: number) {
  const item = props.rows[index.value + delta]
  if (item) emit('select', item.execution_id)
}
</script>

<template>
  <div class="agent-run-toolbar ac-material-card">
    <details v-if="rows.length === 1" class="exec-single" :aria-label="label">
      <summary>
        <Layers aria-hidden="true" />
        <strong :title="key">{{ caption }}</strong>
        <span>{{ executionRoundLabel(current.repeat_no, current.attempt) }} · {{ statuses[current.status] ?? current.status }}</span>
        <span class="exec-id">查看标识<ChevronDown aria-hidden="true" /></span>
      </summary>
      <dl>
        <div v-if="current.case_key"><dt>用例</dt><dd>{{ current.case_key }}</dd></div>
        <div><dt>执行</dt><dd>{{ current.execution_id }}</dd></div>
      </dl>
    </details>
    <div v-else class="exec-multiple">
      <label>查看执行
        <select :value="current.execution_id" :aria-label="label" @change="emit('select', ($event.target as HTMLSelectElement).value)">
          <option v-for="row in rows" :key="row.execution_id" :value="row.execution_id">
            {{ row.case_key ?? row.execution_id.slice(0, 8) }} · {{ executionRoundLabel(row.repeat_no, row.attempt) }} · {{ statuses[row.status] ?? row.status }}
          </option>
        </select>
      </label>
      <div class="exec-pages">
        <button class="ac-action" type="button" aria-label="上一条执行" :disabled="index <= 0" @click="move(-1)"><ChevronLeft aria-hidden="true" /></button>
        <span aria-live="polite">{{ index + 1 }} / {{ rows.length }}</span>
        <button class="ac-action" type="button" aria-label="下一条执行" :disabled="index === rows.length - 1" @click="move(1)"><ChevronRight aria-hidden="true" /></button>
      </div>
    </div>
    <slot />
  </div>
</template>

<style scoped>
.exec-single, .exec-multiple { min-width: 0; flex: 1 1 500px; font-size: 13px; }
.exec-single summary, .exec-id, .exec-multiple, .exec-pages { display: flex; align-items: center; gap: 8px; }
.exec-single summary { min-height: 36px; list-style: none; cursor: pointer; flex-wrap: wrap; color: var(--ac-muted); }
.exec-single summary::-webkit-details-marker { display: none; }
.exec-single strong { color: var(--ac-ink); overflow-wrap: anywhere; }
.exec-single svg { width: 16px; height: 16px; }
.exec-id { margin-left: auto; padding: 6px 9px; color: var(--ac-ink); background: var(--ac-glass-control); border: 1px solid var(--ac-glass-line); border-radius: 9px; }
.exec-single[open] .exec-id svg { transform: rotate(180deg); }
.exec-single dl { margin: 8px 0 0; border-top: 1px solid var(--ac-border); }
.exec-single dl div { display: flex; gap: 12px; margin-top: 8px; }
.exec-single dt { color: var(--ac-muted); flex: none; }
.exec-single dd { margin: 0; font: 12px/1.6 var(--ac-mono); overflow-wrap: anywhere; }
.exec-pages { font-variant-numeric: tabular-nums; }
.exec-pages .ac-action { min-width: 38px; min-height: 38px; padding-inline: 6px; }
@media (max-width: 760px) {
  .exec-single summary { display: grid; grid-template-columns: minmax(0,1fr) auto; gap: 5px 8px; }
  .exec-single summary > svg { display: none; }
  .exec-id { grid-column: 2; grid-row: 1 / 3; min-height: 44px; font-size: 12px; gap: 3px; }
  .exec-multiple { flex-direction: column; align-items: stretch; }
  .exec-multiple label { flex: auto; }
  .exec-pages { justify-content: space-between; }
  .exec-pages .ac-action { min-width: 44px; min-height: 44px; }
}
</style>
