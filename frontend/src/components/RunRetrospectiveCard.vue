<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { ElButton } from 'element-plus'
import { Refresh, Right } from '@element-plus/icons-vue'
import InfoHint from './InfoHint.vue'
import { evidenceGet } from '../api/evidence'
import { workspace, workspacePost } from '../api/workspace'
import { moduleIcons } from '../icons'
import type { RetrospectiveAnchor, RetrospectiveLookup, RetrospectiveResult } from '../types/reports'

const props = withDefaults(defineProps<{
  scope: 'run' | 'compare'
  runId?: string
  leftRunId?: string
  rightRunId?: string
  compareMode?: 'version' | 'fault'
  terminal?: boolean
}>(), {
  compareMode: 'version',
  terminal: true,
})

const loading = ref(false)
const generating = ref(false)
const error = ref('')
const result = ref<RetrospectiveResult | null>(null)
const stale = ref(false)
const pendingRequestId = ref<string | null>(null)
let sequence = 0

const targetKey = computed(() =>
  props.scope === 'run'
    ? `run:${props.runId ?? ''}`
    : `compare:${props.leftRunId ?? ''}:${props.rightRunId ?? ''}:${props.compareMode}`,
)

const ready = computed(() =>
  props.terminal && (
    props.scope === 'run'
      ? Boolean(props.runId)
      : Boolean(props.leftRunId && props.rightRunId)
  ),
)

const categoryLabels: Record<string, string> = {
  prompt_rule: 'Prompt 规则',
  tool_validation: '工具校验',
  state_machine: '状态机流转',
  fault_handling: '故障容错',
  safety_boundary: '安全边界',
  data_or_retrieval: '数据与检索',
  environment_or_unknown: '环境与未知',
}

const severityLabels: Record<string, string> = {
  high: '高优先',
  medium: '中优先',
  low: '低优先',
}

const layerLabels: Record<string, string> = {
  prompt: 'Prompt',
  tool: '工具校验',
  state_machine: '状态机',
  test_case: '回归用例',
  configuration: '配置环境',
}

const sideLabels: Record<string, string> = {
  left: '左侧',
  right: '右侧',
}

const viewLabels: Record<string, string> = {
  assertions: '判定',
  trace: '轨迹',
  overview: '概览',
}

function lookupUrl(requestId?: string | null) {
  const qs = requestId ? `request_id=${encodeURIComponent(requestId)}` : ''
  if (props.scope === 'run') {
    return `/reports/runs/${props.runId}/ai-retrospective${qs ? `?${qs}` : ''}`
  }
  const base = `/reports/compare/ai-retrospective?left=${props.leftRunId}&right=${props.rightRunId}&mode=${props.compareMode}`
  return qs ? `${base}&${qs}` : base
}

async function loadSaved(requestId?: string | null, options: { preserveResult?: boolean } = {}) {
  const preserveResult = Boolean(options.preserveResult)
  const seq = ++sequence
  const auth = workspace.authorization.value
  generating.value = false
  if (!preserveResult) {
    result.value = null
    stale.value = false
  }
  error.value = ''
  if (!requestId) pendingRequestId.value = null
  if (!auth || !ready.value) {
    loading.value = false
    return
  }
  loading.value = true
  try {
    const data = await evidenceGet<RetrospectiveLookup>(lookupUrl(requestId), auth)
    if (seq === sequence && auth === workspace.authorization.value) {
      result.value = data.item
      stale.value = data.stale
      pendingRequestId.value = data.item ? null : (data.pending_request_id ?? requestId ?? null)
    }
  } catch (e) {
    if (seq === sequence && auth === workspace.authorization.value) {
      const msg = (e as Error).message
      if (requestId || (!msg.includes('开发集') && !msg.includes('404'))) error.value = msg
    }
  } finally {
    if (seq === sequence) loading.value = false
  }
}

async function generate() {
  const auth = workspace.authorization.value
  if (!auth || !ready.value || generating.value) return
  const seq = ++sequence
  const requestId = pendingRequestId.value ?? crypto.randomUUID()
  pendingRequestId.value = requestId
  generating.value = true
  error.value = ''
  try {
    const data = props.scope === 'run'
      ? await workspacePost<RetrospectiveResult>(
          `/reports/runs/${props.runId}/ai-retrospective`,
          { request_id: requestId },
          auth,
        )
      : await workspacePost<RetrospectiveResult>(
          '/reports/compare/ai-retrospective',
          {
            request_id: requestId,
            left: props.leftRunId,
            right: props.rightRunId,
            mode: props.compareMode,
          },
          auth,
        )
    if (seq === sequence && auth === workspace.authorization.value) {
      result.value = data
      stale.value = false
      pendingRequestId.value = null
    }
  } catch (e) {
    if (seq === sequence && auth === workspace.authorization.value) {
      error.value = (e as Error).message
    }
  } finally {
    if (seq === sequence) generating.value = false
  }
}

function anchorTo(anchor: RetrospectiveAnchor) {
  const view = anchor.view ?? 'assertions'
  const params = new URLSearchParams()
  if (view !== 'overview') params.set('view', view)
  params.set('execution', anchor.execution_id)
  if (view === 'assertions') {
    if (anchor.assertion_id !== undefined) params.set('assertion', String(anchor.assertion_id))
    if (anchor.evaluator_version) params.set('evaluator', anchor.evaluator_version)
  } else if (view === 'trace' && anchor.event_id) {
    params.set('event', anchor.event_id)
  }
  return `/runs/${anchor.run_id}?${params.toString()}`
}

function anchorLabel(anchor: RetrospectiveAnchor) {
  const parts: string[] = []
  if (anchor.side) parts.push(sideLabels[anchor.side] ?? anchor.side)
  parts.push(anchor.case_key ?? anchor.execution_id.slice(0, 8))
  parts.push(`第 ${anchor.repeat_no} 次执行`)
  const view = anchor.view ?? 'assertions'
  parts.push(viewLabels[view] ?? view)
  return `${parts.join(' · ')} →`
}

const uncategorizedCount = computed(() => {
  const cov = result.value?.coverage
  if (!cov) return 0
  const included = cov.issue_executions_included ?? cov.executions_included ?? 0
  const clustered = cov.clustered_executions ?? 0
  return Math.max(0, included - clustered)
})

const unsampledCount = computed(() => {
  const cov = result.value?.coverage
  if (!cov) return 0
  return (cov.truncated_issue_executions ?? 0)
    + (cov.truncated_left_issues ?? 0)
    + (cov.truncated_right_issues ?? 0)
    + (cov.dropped_for_budget ?? 0)
})

watch([targetKey, () => props.terminal, workspace.authorization], () => {
  void loadSaved()
}, { immediate: true })

onBeforeUnmount(() => { sequence++ })
</script>

<template>
  <section
    v-if="ready"
    class="retro-card ac-material-card"
    :aria-label="scope === 'run' ? 'AI 运行复盘与失败聚类' : 'AI 跨版本与故障归因复盘'"
  >
    <header class="retro-head">
      <div class="retro-title-group">
        <span class="retro-icon" aria-hidden="true"><component :is="moduleIcons.analysis" /></span>
        <div class="heading-with-info">
          <h2>{{ scope === 'run' ? 'AI 运行复盘与失败聚类' : 'AI 跨版本／故障归因复盘' }}</h2>
          <span class="retro-badge">AI 辅助</span>
          <InfoHint
            label="复盘说明"
            text="基于已保存的规则断言、轨迹异常与回复自动聚类并定位证据锚点，不改写原始规则判定或人工结论；相同证据复用缓存不重复计费。"
          />
        </div>
      </div>
      <div class="retro-actions">
        <ElButton
          v-if="pendingRequestId && (!result || stale)"
          class="ac-action"
          size="small"
          :disabled="loading || generating"
          @click="loadSaved(pendingRequestId, { preserveResult: true })"
        >
          查证原请求
        </ElButton>
        <ElButton
          v-if="result && !stale"
          class="ac-action"
          size="small"
          :icon="Refresh"
          :disabled="loading || generating"
          @click="loadSaved(null, { preserveResult: true })"
        >
          刷新复盘记录
        </ElButton>
        <ElButton
          v-else
          type="primary"
          size="small"
          :loading="generating"
          :disabled="loading || generating"
          @click="generate"
        >
          生成 AI 复盘与聚类
        </ElButton>
      </div>
    </header>

    <p v-if="loading" class="retro-status" role="status">读取已保存复盘…</p>
    <p v-if="error" class="evidence-error retro-error" role="alert">
      {{ error }}
      <span v-if="pendingRequestId">（可点「查证原请求」核对原回执）</span>
    </p>
    <p v-if="stale && result" class="retro-stale" role="status">
      证据或协议已更新，下方展示较早保存的复盘；点击右上角可重新生成。
    </p>

    <div v-if="result && result.status === 'error'" class="retro-empty" role="status">
      <strong>未生成有效复盘</strong>
      <span>原因：<code>{{ result.reason ?? 'unknown' }}</code>，原始规则判定不受影响。</span>
    </div>

    <div v-else-if="result && result.status === 'completed'" class="retro-body">
      <div class="retro-hero">
        <p class="retro-headline">{{ result.headline }}</p>
        <p v-if="result.regression_summary" class="retro-regression">{{ result.regression_summary }}</p>
        <p
          v-if="result.scope === 'compare' && result.comparison && !result.comparison.conditions_match"
          class="retro-condition-warn"
          role="status"
        >
          当前记录无法确认同条件，差异原因需要复验。
        </p>
        <div v-if="result.coverage" class="retro-meta">
          <span v-if="result.coverage.total_executions !== undefined">共 {{ result.coverage.total_executions }} 条</span>
          <span v-if="result.coverage.clustered_executions !== undefined">聚类覆盖 {{ result.coverage.clustered_executions }} 条</span>
          <span v-if="uncategorizedCount > 0">已采样未归类 {{ uncategorizedCount }} 条</span>
          <span v-if="unsampledCount > 0">未采样 {{ unsampledCount }} 条</span>
          <span v-if="result.cached">已复用缓存</span>
        </div>
      </div>

      <div v-if="result.clusters?.length" class="retro-section">
        <div class="retro-section-head">
          <h3>失败聚类</h3>
          <span>{{ result.clusters.length }} 类</span>
        </div>
        <div class="retro-cluster-grid">
          <article
            v-for="(cluster, idx) in result.clusters"
            :key="`${cluster.title}-${idx}`"
            class="retro-cluster"
            :data-severity="cluster.severity"
          >
            <header class="retro-cluster-head">
              <strong>{{ cluster.title }}</strong>
              <div class="retro-cluster-tags">
                <span class="retro-chip" :data-severity="cluster.severity">{{ severityLabels[cluster.severity] ?? cluster.severity }}</span>
                <span class="retro-chip">{{ categoryLabels[cluster.category] ?? cluster.category }}</span>
                <span class="retro-count">{{ cluster.count }} 条</span>
              </div>
            </header>
            <p class="retro-cluster-summary">{{ cluster.summary }}</p>
            <footer class="retro-cluster-foot">
              <span v-if="cluster.sample_turn" class="retro-turn">疑似出错轮次为第 {{ cluster.sample_turn }} 轮</span>
              <div class="retro-anchors" aria-label="直达证据锚点">
                <RouterLink
                  v-for="anchor in cluster.anchors"
                  :key="`${anchor.run_id}-${anchor.execution_id}-${anchor.event_id ?? anchor.assertion_id ?? ''}`"
                  class="ac-action retro-anchor-btn"
                  :to="anchorTo(anchor)"
                >
                  {{ anchorLabel(anchor) }}
                </RouterLink>
              </div>
            </footer>
          </article>
        </div>
      </div>
      <p v-else class="retro-all-clean">本次运行无待聚类异常。</p>

      <div v-if="result.fixes?.length" class="retro-section">
        <div class="retro-section-head">
          <h3>修复建议</h3>
          <span>{{ result.fixes.length }} 项</span>
        </div>
        <div class="retro-fix-grid">
          <article v-for="(fix, idx) in result.fixes" :key="`${fix.title}-${idx}`" class="retro-fix">
            <div class="retro-fix-head">
              <span class="retro-layer-chip">{{ layerLabels[fix.layer] ?? fix.layer }}</span>
              <strong>{{ fix.title }}</strong>
            </div>
            <p>{{ fix.recommendation }}</p>
            <div v-if="fix.suggested_case_focus" class="retro-case-link">
              <span>补测：{{ fix.suggested_case_focus }}</span>
              <RouterLink class="ac-action retro-anchor-btn" to="/cases">
                打开 AI 生成与审核 <Right aria-hidden="true" />
              </RouterLink>
            </div>
          </article>
        </div>
      </div>

      <details v-if="result.caveats?.length" class="retro-caveats">
        <summary>观察边界（{{ result.caveats.length }}）</summary>
        <ul>
          <li v-for="(item, idx) in result.caveats" :key="idx">{{ item }}</li>
        </ul>
      </details>
    </div>

    <div v-else-if="!loading && !error" class="retro-placeholder">
      <span>尚未生成复盘，点击右上角按已保存证据聚类分析（仅开发集，不自动扣费）。</span>
    </div>
  </section>
</template>

<style scoped>
.retro-card {
  margin: 12px 0;
  border-radius: 17px;
  overflow: hidden;
  border: 1px solid var(--ac-glass-line);
}
.retro-head {
  padding: 13px 16px;
  background:
    radial-gradient(ellipse at 6% 0%, color-mix(in srgb, var(--ac-glass-sky) 36%, transparent), transparent 64%),
    var(--ac-glass-control);
  border-bottom: 1px solid var(--ac-glass-line);
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 10px 14px;
}
.retro-title-group {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
  flex: 1 1 240px;
}
.retro-icon {
  display: grid;
  place-items: center;
  width: 32px;
  height: 32px;
  flex: none;
  border: 1px solid var(--ac-glass-line);
  border-radius: 10px;
  background: var(--ac-surface);
  color: var(--ac-link);
  box-shadow: inset 0 1px var(--ac-glass-edge);
}
.retro-icon svg { width: 16px; height: 16px; }
.retro-title-group h2 {
  margin: 0;
  font-size: 15px;
  font-weight: 650;
  letter-spacing: -0.01em;
}
.retro-badge {
  padding: 2px 8px;
  border-radius: 999px;
  font-size: 11px;
  font-weight: 600;
  color: var(--ac-link);
  background: var(--ac-accent-soft);
  border: 1px solid color-mix(in srgb, var(--ac-link) 28%, transparent);
}
.retro-actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 7px;
  flex: none;
}
.retro-actions .el-button + .el-button { margin-left: 0; }

.retro-status,
.retro-placeholder,
.retro-stale,
.retro-all-clean {
  margin: 0;
  padding: 13px 16px;
  font-size: 13px;
  color: var(--ac-muted);
  line-height: 1.55;
}
.retro-stale {
  background: var(--el-color-warning-light-9);
  color: var(--ac-warning);
  border-bottom: 1px solid var(--ac-border);
}
.retro-error { margin: 10px 16px; }
.retro-empty {
  padding: 13px 16px;
  font-size: 13px;
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  color: var(--ac-muted);
}
.retro-empty strong { color: var(--ac-ink); }

.retro-body {
  padding: 14px 16px 16px;
  display: grid;
  gap: 15px;
}
.retro-hero {
  padding: 13px 15px;
  border: 1px solid var(--ac-glass-line);
  border-radius: 14px;
  background:
    linear-gradient(145deg, color-mix(in srgb, var(--ac-glass-lilac) 22%, transparent), transparent 62%),
    var(--ac-glass-face);
  box-shadow: inset 0 1px var(--ac-glass-edge);
  display: grid;
  gap: 6px;
}
.retro-headline {
  margin: 0;
  font-size: 14.5px;
  font-weight: 640;
  color: var(--ac-ink);
  line-height: 1.55;
}
.retro-regression {
  margin: 0;
  font-size: 13px;
  color: var(--ac-text);
  line-height: 1.6;
}
.retro-condition-warn {
  margin: 2px 0 0;
  padding: 7px 10px;
  border-radius: 9px;
  font-size: 12px;
  font-weight: 560;
  color: var(--ac-warning);
  background: color-mix(in srgb, var(--ac-warning) 10%, var(--ac-surface));
  border: 1px solid color-mix(in srgb, var(--ac-warning) 26%, transparent);
}
.retro-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 2px;
}
.retro-meta span {
  padding: 1px 8px;
  border-radius: 999px;
  background: var(--ac-surface);
  border: 1px solid var(--ac-border);
  font-size: 11.5px;
  color: var(--ac-muted);
  font-variant-numeric: tabular-nums;
}

.retro-section { display: grid; gap: 9px; }
.retro-section-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
}
.retro-section-head h3 {
  margin: 0;
  font-size: 13px;
  font-weight: 650;
  color: var(--ac-ink);
}
.retro-section-head span {
  font-size: 12px;
  color: var(--ac-muted);
}

.retro-cluster-grid,
.retro-fix-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(290px, 100%), 1fr));
  gap: 10px;
}
.retro-cluster {
  --sev-tone: var(--ac-muted);
  padding: 14px 15px;
  border: 1px solid color-mix(in srgb, var(--sev-tone) 22%, var(--ac-border));
  border-radius: 14px;
  background:
    linear-gradient(180deg, color-mix(in srgb, var(--sev-tone) 5%, transparent), transparent 55%),
    var(--ac-surface);
  display: flex;
  flex-direction: column;
  gap: 9px;
  min-width: 0;
}
.retro-cluster[data-severity=high] { --sev-tone: var(--ac-danger); }
.retro-cluster[data-severity=medium] { --sev-tone: var(--ac-warning); }
.retro-cluster-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
}
.retro-cluster-head strong {
  font-size: 14px;
  font-weight: 640;
  color: var(--ac-ink);
  overflow-wrap: anywhere;
}
.retro-cluster-tags {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 5px;
}
.retro-chip {
  --chip-tone: var(--ac-muted);
  padding: 2px 8px;
  border-radius: 999px;
  font-size: 11px;
  font-weight: 600;
  color: var(--chip-tone);
  background: color-mix(in srgb, var(--chip-tone) 11%, var(--ac-surface-soft));
  border: 1px solid color-mix(in srgb, var(--chip-tone) 22%, var(--ac-border));
}
.retro-chip[data-severity=high] { --chip-tone: var(--ac-danger); }
.retro-chip[data-severity=medium] { --chip-tone: var(--ac-warning); }
.retro-count {
  font-size: 11.5px;
  color: var(--ac-muted);
  font-variant-numeric: tabular-nums;
}
.retro-cluster-summary {
  margin: 0;
  font-size: 13px;
  color: var(--ac-text);
  line-height: 1.6;
  flex: 1;
  overflow-wrap: anywhere;
}
.retro-cluster-foot {
  display: grid;
  gap: 7px;
  padding-top: 8px;
  border-top: 1px solid var(--ac-border);
}
.retro-turn {
  font-size: 12px;
  color: var(--ac-warning);
  font-weight: 600;
}
.retro-anchors {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.retro-anchor-btn {
  font-size: 12px;
  padding: 4px 9px;
  min-height: 28px;
  border-radius: 9px;
}

.retro-fix {
  padding: 13px 15px;
  border: 1px solid var(--ac-glass-line);
  border-radius: 14px;
  background: var(--ac-glass-face);
  display: flex;
  flex-direction: column;
  gap: 7px;
  min-width: 0;
}
.retro-fix-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 7px;
}
.retro-layer-chip {
  padding: 2px 8px;
  border-radius: 999px;
  font-size: 11px;
  font-weight: 620;
  color: var(--ac-link);
  background: var(--ac-accent-soft);
}
.retro-fix-head strong {
  font-size: 13.5px;
  font-weight: 630;
  color: var(--ac-ink);
  overflow-wrap: anywhere;
}
.retro-fix p {
  margin: 0;
  font-size: 13px;
  color: var(--ac-text);
  line-height: 1.6;
  flex: 1;
  overflow-wrap: anywhere;
}
.retro-case-link {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding-top: 8px;
  border-top: 1px solid var(--ac-border);
  font-size: 12px;
  color: var(--ac-muted);
}

.retro-caveats ul {
  margin: 0;
  padding-inline-start: 18px;
  font-size: 12px;
  color: var(--ac-text);
  line-height: 1.65;
}
@media (max-width: 760px) {
  .retro-anchor-btn { min-height: 38px; }
}
</style>
