<script setup lang="ts">
import { computed } from 'vue'
import { ArrowRight } from '@lucide/vue'
import { versionChanges } from '../reportMetrics'
import type { RunComparison } from '../types/reports'

const props = defineProps<{ value: RunComparison }>()
const changes = computed(() => versionChanges(props.value))
const reason = computed(() => {
  const [base, peer] = props.value.versions!
  if (!props.value.conditions_match || props.value.checks.some(c => c.status !== 'match')) return '比较条件不一致或缺失'
  if (base && peer && base.version_id === peer.version_id) return '两次运行使用相同修订'
  return '缺少两侧均有效的配对，或版本与样本记录不完整'
})
const segments = computed(() => changes.value ? [
  { name: '退化', count: changes.value.worse.length, color: 'var(--ac-danger)' },
  { name: '改善', count: changes.value.better.length, color: 'var(--ac-success)' },
  { name: '不变', count: changes.value.same, color: 'var(--ac-muted)' },
] : [])
</script>

<template>
  <section class="version-change quality-surface" aria-label="版本退化分析">
    <p v-if="!changes">{{ reason }}，不计算版本退化幅度。</p>
    <template v-else>
      <div class="change-heading">
        <h3>修订 {{ changes.base }} → {{ changes.peer }} · 有效配对 {{ changes.count }} / {{ value.paired_executions.length }}</h3>
        <span class="report-comparison-delta" :data-tone="changes.change.tone">配对通过率变化 {{ changes.change.text }}</span>
      </div>
      <div class="change-track" aria-hidden="true">
        <span v-for="item in segments" :key="item.name" :style="{ flex: item.count, background: item.color }" />
      </div>
      <div class="change-key">
        <span v-for="item in segments" :key="item.name"><i :style="{ background: item.color }" />{{ item.name }} {{ item.count }} 组</span>
      </div>
      <details v-for="group in [{ name: '退化', rows: changes.worse, text: '通过 → 失败' }, { name: '改善', rows: changes.better, text: '失败 → 通过' }].filter(g => g.rows.length)" :key="group.name">
        <summary>{{ group.name }}用例 · {{ group.text }}（{{ group.rows.length }}）</summary>
        <div v-for="row in group.rows" :key="row.left_execution" class="change-links">
          <span>{{ row.case_key }} · 第 {{ row.repeat_no }} 轮</span>
          <RouterLink class="ac-action" :to="{ path: '/runs/' + value.left_run, query: { view: 'assertions', execution: row.left_execution } }">基准断言<ArrowRight aria-hidden="true" /></RouterLink>
          <RouterLink class="ac-action" :to="{ path: '/runs/' + value.right_run, query: { view: 'assertions', execution: row.right_execution } }">对比断言<ArrowRight aria-hidden="true" /></RouterLink>
        </div>
      </details>
    </template>
  </section>
</template>

<style scoped>
.version-change { padding: 12px 16px; margin-bottom: 12px; font-size: 13px; font-variant-numeric: tabular-nums; color: var(--ac-text); }
h3, p { margin: 0; }
h3 { color: var(--ac-ink); font-size: 14px; }
.change-heading, .change-key, .change-links { display: flex; gap: 6px 14px; align-items: center; flex-wrap: wrap; overflow-wrap: anywhere; }
.change-heading { justify-content: space-between; }
.change-track { display: flex; height: 10px; margin-block: 14px 8px; overflow: hidden; border-radius: 5px; }
.change-key i { display: inline-block; width: 9px; height: 9px; border-radius: 3px; margin-right: 5px; }
.change-key { margin-bottom: 8px; }
details { border-top: 1px solid var(--ac-border); }
.change-links { padding-block: 5px; }
summary { color: var(--ac-ink); cursor: pointer; line-height: 40px; font-weight: 600; }
summary:focus-visible { outline: 2px solid var(--ac-link); }
.change-links span { margin-right: auto; }
@media (max-width: 760px) {
  .change-links span { flex-basis: 100%; }
  summary { line-height: 44px; }
}
</style>
