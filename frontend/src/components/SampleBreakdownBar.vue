<script setup lang="ts">
import { computed } from 'vue'
import type { SampleBreakdown } from '../reportMetrics'
import { noRateLabel } from '../productCopy'

const props = withDefaults(defineProps<{
  title: string
  breakdown: SampleBreakdown | null
  rateLabel?: string
  passedLabel?: string
  failedLabel?: string
  uncertainLabel?: string
  excludedLabel?: string
}>(), {
  rateLabel: '通过率',
  passedLabel: '通过',
  failedLabel: '未通过',
  uncertainLabel: '待判定／证据不足',
  excludedLabel: '未完成／排除',
})

const segments = computed(() => {
  const b = props.breakdown
  if (!b?.total) return []
  return [
    { key: 'passed', label: props.passedLabel, count: b.passed },
    { key: 'failed', label: props.failedLabel, count: b.failed },
    { key: 'uncertain', label: props.uncertainLabel, count: b.uncertain },
    { key: 'excluded', label: props.excludedLabel, count: b.excluded },
  ]
})

const rateSummary = computed(() => {
  const b = props.breakdown
  if (!b) return ''
  if (b.ratePct === null) return noRateLabel(props.rateLabel)
  return `${props.rateLabel} ${b.ratePct.toFixed(1)}%（有效 ${b.passed} / ${b.effective}）`
})
</script>

<template>
  <section class="sample-breakdown" :aria-label="title">
    <header class="sample-breakdown-head">
      <div class="sample-breakdown-title">
        <h3>{{ title }}</h3>
        <small v-if="breakdown && breakdown.total > 0">共 {{ breakdown.total }} 条</small>
      </div>
      <span v-if="rateSummary" class="sample-breakdown-rate" :data-empty="breakdown?.effective === 0">{{ rateSummary }}</span>
    </header>
    <div v-if="breakdown && breakdown.total > 0" class="sample-breakdown-bar" role="img" :aria-label="`${title}：${segments.map(seg => `${seg.label} ${seg.count}`).join('，')}`">
      <i
        v-for="seg in segments.filter(s => s.count > 0)"
        :key="seg.key"
        :data-kind="seg.key"
        :style="{ width: (seg.count / breakdown.total) * 100 + '%' }"
      />
    </div>
    <p v-else class="sample-breakdown-empty">{{ breakdown ? '暂无可统计样本。' : '统计记录待核对。' }}</p>
    <ul v-if="segments.length" class="sample-breakdown-legend">
      <li v-for="seg in segments" :key="seg.key" :data-kind="seg.key" :data-zero="seg.count === 0">
        <span class="legend-dot" aria-hidden="true" />
        <span>{{ seg.label }}</span>
        <b>{{ seg.count }}</b>
      </li>
    </ul>
  </section>
</template>

<style scoped>
.sample-breakdown {
  display: grid;
  gap: 8px;
  padding: 10px 12px;
  border: 1px solid var(--ac-border);
  border-radius: 10px;
  background: var(--ac-surface-soft);
  min-width: 0;
}
.sample-breakdown-head {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  justify-content: space-between;
  gap: 6px 10px;
}
.sample-breakdown-head h3 {
  margin: 0;
  font-size: 12px;
  font-weight: 600;
  color: var(--ac-ink);
}
.sample-breakdown-title { display: flex; flex-wrap: wrap; align-items: baseline; gap: 6px; }
.sample-breakdown-title small { font-size: 12px; color: var(--ac-muted); font-variant-numeric: tabular-nums; }
.sample-breakdown-rate {
  font-size: 12px;
  font-weight: 600;
  color: var(--ac-ink);
  font-variant-numeric: tabular-nums;
}
.sample-breakdown-rate[data-empty=true] {
  color: var(--ac-muted);
  font-weight: 500;
}
.sample-breakdown-bar {
  display: flex;
  height: 8px;
  border-radius: 999px;
  overflow: hidden;
  background: var(--ac-border);
}
.sample-breakdown-bar i {
  display: block;
  flex: 0 0 auto;
  height: 100%;
}
.sample-breakdown-bar i[data-kind=passed] { background: var(--ac-success); }
.sample-breakdown-bar i[data-kind=failed] { background: var(--ac-danger); }
.sample-breakdown-bar i[data-kind=uncertain], .sample-breakdown-legend li[data-kind=uncertain] .legend-dot {
  background: repeating-linear-gradient(
    -45deg,
    var(--ac-warning),
    var(--ac-warning) 3px,
    color-mix(in srgb, var(--ac-warning) 35%, var(--ac-surface)) 3px,
    color-mix(in srgb, var(--ac-warning) 35%, var(--ac-surface)) 6px
  );
}
.sample-breakdown-bar i[data-kind=excluded] { background: var(--ac-muted); }
.sample-breakdown-empty {
  margin: 0;
  font-size: 12px;
  color: var(--ac-muted);
}
.sample-breakdown-legend {
  display: flex;
  flex-wrap: wrap;
  gap: 6px 12px;
  list-style: none;
  margin: 0;
  padding: 0;
  font-size: 12px;
  color: var(--ac-text);
}
.sample-breakdown-legend li {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-variant-numeric: tabular-nums;
}
.sample-breakdown-legend li[data-zero=true] {
  color: var(--ac-muted);
}
.legend-dot {
  width: 8px;
  height: 8px;
  border-radius: 2px;
  flex: none;
}
.sample-breakdown-legend li[data-kind=passed] .legend-dot { background: var(--ac-success); }
.sample-breakdown-legend li[data-kind=failed] .legend-dot { background: var(--ac-danger); }
.sample-breakdown-legend li[data-kind=excluded] .legend-dot { background: var(--ac-muted); }
</style>
