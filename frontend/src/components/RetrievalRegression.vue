<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import data from '../data/retrieval-regression.json'

const category = ref(''), failuresOnly = ref(false), selected = ref(data.rows[0]!.id)
const rows = computed(() => data.rows.filter(row => (!category.value || row.category === category.value) && (!failuresOnly.value || !row.assessment.passed)))
const current = computed(() => rows.value.find(row => row.id === selected.value))
watch(rows, items => { if (!items.some(row => row.id === selected.value)) selected.value = items[0]?.id ?? '' })
const statuses: Record<string, string> = { supported: '有检索结果', evidence_conflict: '证据冲突', no_applicable_evidence: '无适用证据', no_lexical_match: '无词项匹配', low_relevance: '弱相关' }
const extraChunks = data.rows.reduce((total, row) => total + row.assessment.extra_chunks, 0)
</script>

<template>
  <section class="retrieval-regression" aria-label="离线检索回归结果">
    <div class="quality-metrics">
      <div><small>机械回归检查</small><strong>{{ data.metrics.passed }} / {{ data.metrics.total }}</strong></div>
      <div><small>宏平均Recall@3 · {{ data.metrics.positive_queries }} 条查询</small><strong>{{ data.metrics.macro_recall_at_3.toFixed(2) }}</strong></div>
      <div><small>无答案误召回</small><strong>{{ data.metrics.no_answer_wrong_retrieval }} / {{ data.metrics.no_answer_queries }}</strong></div>
      <div><small>额外非预期条款</small><strong>{{ extraChunks }} 条</strong></div>
    </div>
    <div class="retrieval-filters quality-toolbar">
      <label>检索分组<select v-model="category" aria-label="检索分组"><option value="">全部分组</option><option v-for="(counts, name) in data.categories" :key="name" :value="name">{{ name }} · {{ counts.passed }}/{{ counts.total }}</option></select></label>
      <label><input v-model="failuresOnly" type="checkbox" />只看未满足检查</label>
    </div>
    <div v-if="current" class="retrieval-layout">
      <nav class="retrieval-queries quality-surface" aria-label="检索问题列表">
        <button v-for="row in rows" :key="row.id" :aria-pressed="current.id === row.id" @click="selected = row.id">
          <span>{{ row.id }} · {{ row.category }}</span><strong>{{ row.query }}</strong><small v-if="!row.assessment.passed">检查未满足</small>
        </button>
      </nav>
      <article :key="current.id" class="retrieval-detail quality-surface" aria-label="检索问题详情">
        <h3>{{ current.query }}</h3>
        <dl>
          <dt>预期状态</dt><dd>{{ current.expected_statuses.map(value => statuses[value] ?? value).join(' / ') }}</dd>
          <dt>实际状态</dt><dd>{{ statuses[current.observed.status] ?? current.observed.status }}</dd>
          <dt>本例检查</dt><dd :class="current.assessment.passed ? 'retrieval-passed' : 'retrieval-failed'">{{ current.assessment.passed ? '满足冻结预期' : current.assessment.issues.join(' / ') }}</dd>
        </dl>
        <div class="retrieval-evidence">
          <section>
            <h4>预期证据</h4><p v-if="!current.expected_chunks.length">无预期条款</p>
            <blockquote v-for="chunk in current.expected_chunks" :key="chunk.document_id">{{ chunk.text }}</blockquote>
          </section>
          <section>
            <h4>实际召回 · {{ current.observed.chunks.length }} 条</h4><p v-if="!current.observed.chunks.length">没有返回条款</p>
            <div v-for="(chunk, index) in current.observed.chunks" :key="chunk.chunk_id" class="retrieval-chunk"><small>第{{ index + 1 }}条 · BM25 {{ chunk.score }}</small><blockquote>{{ chunk.text }}</blockquote></div>
          </section>
        </div>
        <details class="quality-disclosure"><summary>词项、分母与原始检索返回</summary><p>BM25分数用于当前索引内排序，不代表可信概率。额外非预期条款逐项保留，不由命中一个正确条款推断整段回答正确。</p><pre tabindex="0">{{ JSON.stringify({ reference_clock: current.reference_clock, query_tokens: 'query_tokens' in current.observed ? current.observed.query_tokens : null, assessment: current.assessment, observed: current.observed }, null, 2) }}</pre></details>
      </article>
    </div>
    <p v-else class="quality-empty" role="status">当前筛选没有问题。</p>
    <details class="retrieval-provenance quality-disclosure"><summary>冻结协议、来源SHA与适用范围</summary><p>{{ data.boundary }}</p><p>只读保存结果，不重新检索或调用模型。宏平均Recall@3仅统计{{ data.metrics.positive_queries }}条有预期证据的查询；{{ extraChunks }}条额外非预期条款单列，不当作回答正确。</p><p>{{ data.storage }}。检索使用原应用分词、BM25和适用性过滤；未连接平台主库或Redis，不是MySQL集成测试。</p><pre tabindex="0">{{ JSON.stringify(data.source, null, 2) }}</pre></details>
  </section>
</template>

<style scoped>
.retrieval-filters { margin-bottom:12px; font-size:13px; }
.retrieval-filters > label:first-child { display:grid; gap:6px; }
.retrieval-filters > label:last-child { display:flex; align-items:center; gap:7px; min-height:38px; cursor:pointer; }
.retrieval-filters select { width:220px; border:1px solid var(--ac-border); border-radius:8px; padding:9px; background:var(--ac-surface); color:var(--ac-text); font:inherit; }
.retrieval-filters select:focus-visible { outline: none; border-color: var(--ac-link); box-shadow: 0 0 0 3px color-mix(in srgb, var(--ac-link) 18%, transparent); }
.retrieval-layout { display:grid; grid-template-columns:minmax(180px, 245px) minmax(0,1fr); gap:12px; align-items:start; }
.retrieval-queries { display:grid; gap:4px; padding:6px; max-height:590px; overflow:auto; }
.retrieval-queries button {
  padding:10px;
  min-width:0;
  border:1px solid transparent;
  border-radius:8px;
  background:transparent;
  color:var(--ac-text);
  text-align:left;
  cursor:pointer;
  transition:transform .14s var(--ac-ease);
}
.retrieval-queries button:hover { background:var(--ac-glass-hover); }
.retrieval-queries button:active { transform:scale(.98); }
.retrieval-queries button[aria-pressed=true] { border-color:var(--ac-glass-line); background:var(--ac-glass-control); box-shadow:inset 2px 0 var(--ac-link); }
.retrieval-queries button:focus-visible { outline-offset:-2px; }
.retrieval-queries span,.retrieval-queries small { display:block; font-size:12px; color:var(--ac-muted); }
.retrieval-queries strong { display:block; font-size:13px; line-height:1.65; margin-top:4px; color:var(--ac-ink); }
.retrieval-detail { animation:research-detail .18s ease-out; container-type:inline-size; padding:18px; color:var(--ac-text); }
.retrieval-detail h3 { font-size:17px; color:var(--ac-ink); margin:0; }
.retrieval-detail dl { display:grid; grid-template-columns:84px minmax(0,1fr); gap:8px; font-size:13px; }
.retrieval-detail dd { margin:0; }
.retrieval-detail dt { color:var(--ac-muted); }
.retrieval-passed { color:var(--ac-success); }
.retrieval-failed { color:var(--ac-danger); }
.retrieval-evidence { display:grid; gap:10px; }
.retrieval-evidence section { min-width:0; padding:12px; border:1px solid var(--ac-border); border-radius:10px; background:var(--ac-surface-soft); }
.retrieval-detail h4 { font-size:14px; margin:0; color:var(--ac-ink); }
.retrieval-detail p,.retrieval-provenance p { font-size:13px; line-height:1.75; }
.retrieval-detail blockquote { margin:8px 0 0; padding:9px; border-inline-start:2px solid var(--ac-border-hover); background:var(--ac-surface); white-space:pre-wrap; overflow-wrap:anywhere; font-size:13px; line-height:1.75; }
.retrieval-chunk { margin-top:10px; }
.retrieval-chunk small { font-size:12px; color:var(--ac-muted); }
pre { max-height:400px; overflow:auto; white-space:pre-wrap; overflow-wrap:anywhere; font:12px/1.8 var(--ac-mono); background:var(--ac-surface-soft); padding:12px; border-radius:8px; }
@container (min-width:540px) { .retrieval-evidence { grid-template-columns:repeat(2,minmax(0,1fr)); align-items:start; } }
@media(max-width:700px) {
  .retrieval-layout { grid-template-columns:minmax(0,1fr); }
  .retrieval-queries { max-height:200px; }
  .retrieval-filters > label:first-child, .retrieval-filters select { width:100%; }
  .retrieval-filters > label:last-child,.retrieval-filters select { min-height:44px; }
  .retrieval-filters select { font-size:16px; }
  .retrieval-detail { padding:12px; }
}
@media(prefers-reduced-motion:reduce) { .retrieval-detail { animation:none; }.retrieval-queries button { transition:none; }.retrieval-queries button:active { transform:none; } }
</style>
