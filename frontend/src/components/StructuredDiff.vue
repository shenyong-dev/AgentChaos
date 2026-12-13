<script setup lang="ts">
import { computed, ref } from 'vue'
import { compareFields, MAX_DIFF_DEPTH, MAX_DIFF_ROWS, type DiffKind } from '../structuredDiff'

const props = withDefaults(defineProps<{
  left: unknown
  right: unknown
  leftTitle?: string
  rightTitle?: string
  label?: string
  defaultDiffOnly?: boolean
}>(), {
  leftTitle: '变更前',
  rightTitle: '变更后',
  label: '字段差异对照',
  defaultDiffOnly: true,
})

const diffOnly = ref(props.defaultDiffOnly)
const diff = computed(() => compareFields(props.left, props.right))
const partial = computed(() => diff.value.rowLimit || diff.value.depthLimit)

const counts = computed(() => {
  let changed = 0, added = 0, removed = 0
  for (const row of diff.value.rows) {
    if (row.kind === 'changed') changed++
    else if (row.kind === 'added') added++
    else if (row.kind === 'removed') removed++
  }
  return { changed, added, removed, totalDiff: changed + added + removed }
})

const visibleRows = computed(() =>
  diffOnly.value ? diff.value.rows.filter(row => row.kind !== 'same') : diff.value.rows,
)

const kindLabel: Record<DiffKind, string> = {
  added: '新增',
  removed: '移除',
  changed: '变更',
  same: '一致',
  uncompared: '待核对',
}
</script>

<template>
  <section v-if="diff.structured && diff.rows.length" class="structured-diff" :aria-label="label">
    <header class="structured-diff-header">
      <div class="structured-diff-summary">
        <strong>{{ label }}</strong>
        <span v-if="counts.totalDiff">
          变更 {{ counts.changed }} · 新增 {{ counts.added }} · 移除 {{ counts.removed }}
        </span>
        <span v-else-if="!partial">全部字段一致（{{ diff.rows.length }} 项）</span>
      </div>
      <label class="structured-diff-toggle">
        <input v-model="diffOnly" type="checkbox" />
        仅看差异
      </label>
    </header>
    <p v-if="partial" class="structured-diff-limit" role="status">
      {{ diff.rowLimit ? `已达 ${MAX_DIFF_ROWS} 项上限。` : '' }}{{ diff.depthLimit ? `第 ${MAX_DIFF_DEPTH} 层以下未展开。` : '' }}其余字段请查看原始 JSON。
    </p>
    <div class="table-scroll diff-scroll" tabindex="0" role="region" aria-label="字段对照表">
      <table class="workspace-table structured-diff-table" role="table">
        <thead role="rowgroup">
          <tr role="row">
            <th scope="col" role="columnheader">字段路径</th>
            <th scope="col" role="columnheader">{{ leftTitle }}</th>
            <th scope="col" role="columnheader">{{ rightTitle }}</th>
            <th scope="col" role="columnheader">变化</th>
          </tr>
        </thead>
        <tbody role="rowgroup">
          <tr v-for="row in visibleRows" :key="row.path" :data-kind="row.kind" role="row">
            <th scope="row" role="rowheader"><code>{{ row.path }}</code></th>
            <td class="diff-value" role="cell"><span aria-hidden="true" class="diff-value-label">{{ leftTitle }}</span><code>{{ row.left }}</code></td>
            <td class="diff-value" role="cell"><span aria-hidden="true" class="diff-value-label">{{ rightTitle }}</span><code>{{ row.right }}</code></td>
            <td class="diff-status" role="cell"><span class="diff-badge" :data-kind="row.kind">{{ kindLabel[row.kind] }}</span></td>
          </tr>
          <tr v-if="!visibleRows.length" class="diff-empty" role="row">
            <td colspan="4" role="cell">{{ partial ? '已对比的字段暂无差异。' : '未发现字段差异。' }}</td>
          </tr>
        </tbody>
      </table>
    </div>
  </section>
</template>

<style scoped>
.structured-diff {
  display: grid;
  gap: 8px;
  padding: 10px 12px;
  border: 1px solid var(--ac-border);
  border-radius: var(--ac-radius, 10px);
  background: var(--ac-surface-soft);
  min-width: 0;
  container-type: inline-size;
}
.structured-diff-header {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}
.structured-diff-summary {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 8px;
  font-size: 12px;
}
.structured-diff-summary strong { color: var(--ac-ink); font-size: 13px; }
.structured-diff-summary span { color: var(--ac-muted); font-variant-numeric: tabular-nums; }
.structured-diff-toggle {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-height: 24px;
  font-size: 12px;
  color: var(--ac-muted);
  cursor: pointer;
}
.structured-diff-toggle:has(:focus-visible) { outline: 2px solid var(--ac-link); outline-offset: 3px; border-radius: var(--ac-radius-sm); }
.structured-diff-limit { margin: 0; font-size: 12px; line-height: 1.6; color: var(--ac-warning); }
.diff-scroll { max-height: min(340px, 40dvh); overscroll-behavior: contain; }
.diff-scroll:focus-visible { outline: 2px solid var(--ac-link); outline-offset: 2px; }
.structured-diff-table { min-width: 0; table-layout: fixed; }
.structured-diff-table :is(th,td) { padding: 8px 10px; white-space: normal; overflow-wrap: anywhere; }
.structured-diff-table thead th { position: sticky; top: 0; }
.structured-diff-table thead th:last-child { width: 70px; }
.structured-diff-table code {
  font-family: ui-monospace, SFMono-Regular, Consolas, monospace;
  font-size: 12px;
  overflow-wrap: anywhere;
}
.diff-value-label { display: none; }
.structured-diff-table tr[data-kind=changed] { background: var(--ac-accent-soft); }
.structured-diff-table tr[data-kind=added] { background: var(--el-color-success-light-9); }
.structured-diff-table tr[data-kind=removed] { background: var(--el-color-danger-light-9); }
.diff-badge {
  display: inline-block;
  padding: 2px 6px;
  border-radius: 6px;
  font-size: 11px;
  white-space: nowrap;
  border: 1px solid var(--ac-border);
  color: var(--ac-muted);
  background: var(--ac-surface);
}
.diff-badge[data-kind=changed] { color: var(--ac-warning); border-color: var(--ac-warning); }
.diff-badge[data-kind=added] { color: var(--ac-success); border-color: var(--ac-success); }
.diff-badge[data-kind=removed] { color: var(--ac-danger); border-color: var(--ac-danger); }
@container (max-width: 460px) {
  .structured-diff-table, .structured-diff-table tbody { display: block; }
  .structured-diff-table thead { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); }
  .structured-diff-table tbody tr { display: grid; grid-template-columns: repeat(2,minmax(0,1fr)); }
  .structured-diff-table tbody tr + tr { border-top: 1px solid var(--ac-border); }
  .structured-diff-table :is(th,.diff-status,.diff-empty td) { grid-column: 1 / -1; }
  .diff-value-label { display: block; margin-bottom: 3px; color: var(--ac-muted); font-size: 12px; }
}
@media (max-width: 760px) { .structured-diff-toggle { min-height: 44px; } }
</style>
