<script setup lang="ts">
import { computed } from 'vue'
import { ElButton } from 'element-plus'
import { TopRight } from '@element-plus/icons-vue'
const props = defineProps<{ content: unknown; tool?: string }>()
function record(value: unknown): Record<string, unknown> | undefined {
  return value !== null && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, unknown> : undefined
}
const data = computed(() => record(props.content))
const failures = computed(() => {
  const rows = data.value?.non_passed_assertions
  const sampled = data.value?.executions_sampled
  if (props.tool !== 'analyze_run_failures' || !Array.isArray(rows) || typeof sampled !== 'number') return
  const items = []
  for (const row of rows.slice(0, 3)) {
    const item = record(row)
    if (typeof item?.assertion_key !== 'string' || typeof item.count !== 'number') return
    const label = item.verdict === 'failed' ? '未通过' : item.verdict === 'inconclusive' ? '证据不足'
      : item.verdict === 'error' ? '判定异常' : undefined
    if (!label) return
    items.push({ key: item.assertion_key, label, count: item.count, reason: item.sample_reason })
  }
  return { sampled, items, more: rows.length > items.length }
})
const caseContent = computed(() => data.value?.kind === 'case' && Array.isArray(data.value.turns))
const knowledgeContent = computed(() => data.value?.kind === 'knowledge' && typeof data.value.text === 'string')
const publicReference = computed(() => data.value?.kind === 'public_reference')
const sourceURL = computed(() => {
  const value = data.value?.url
  if (!publicReference.value || typeof value !== 'string' || /[\s\\]/.test(value)) return
  try {
    const url = new URL(value)
    if (url.protocol === 'https:' && !url.username && !url.password && !url.port &&
        /^(?:[a-z0-9-]+\.)+[a-z]{2,63}$/i.test(url.hostname) &&
        !/\.(?:local|localhost|internal|test|invalid)$/i.test(url.hostname)) return url.href
  } catch { return }
})
const retrievalMessage = computed(() => {
  if (data.value?.kind !== 'retrieval_status') return ''
  return ({ matched: '已在本轮操作知识中找到相关章节。', no_match: '本轮检索未找到足够相关的章节。', no_scope: '当前身份没有可检索的知识范围。', unavailable: '操作知识暂未启用，基础指引仍可阅读。', embedding_unavailable: '语义检索暂不可用；这不表示资料不存在。' } as Record<string,string>)[String(data.value.status)] ?? '本轮知识检索状态未知。'
})
const turns = computed(() => caseContent.value ? (data.value!.turns as unknown[]).flatMap(value => {
  const turn = record(value)
  return turn && typeof turn.user === 'string' && typeof turn.number === 'number' ? [{ number: turn.number, user: turn.user, truncated: turn.truncated === true }] : []
}) : [])
const location = computed(() => record(data.value?.locations)?.turns)
</script>
<template>
  <article v-if="publicReference" class="case-source-content">
    <p v-if="data?.text" class="knowledge-original">{{ data.text }}</p>
    <small>{{ data?.publisher }}</small>
    <div v-if="sourceURL" class="public-source-link"><ElButton tag="a" :href="sourceURL" target="_blank" rel="noopener noreferrer" :icon="TopRight" size="small">打开来源原文</ElButton></div>
  </article>
  <article v-else-if="knowledgeContent" class="case-source-content">
    <p class="knowledge-original">{{ data?.text }}</p>
    <small>操作知识 · {{ data?.revision }}</small>
    <details><summary>来源与修订</summary><pre>{{ JSON.stringify(content, null, 2) }}</pre></details>
  </article>
  <div v-else-if="retrievalMessage" class="case-source-content"><p>{{ retrievalMessage }}</p><p v-if="data?.context_truncated" role="status">部分知识因上下文上限未纳入。</p><details><summary>检索范围与版本</summary><pre>{{ JSON.stringify(content, null, 2) }}</pre></details></div>
  <div v-else-if="caseContent" class="case-source-content">
    <p v-if="typeof data?.summary === 'string'">{{ data.summary }}</p>
    <p v-if="typeof location === 'string'" class="case-source-location">{{ location }}</p>
    <p v-if="data?.turns_complete !== true" role="status">当前仅展示部分输入，请打开原用例核对完整内容。</p>
    <ol aria-label="引用的用例原文">
      <li v-for="turn in turns" :key="turn.number"><strong>第 {{ turn.number }} 轮</strong><p>{{ turn.user }}</p><small v-if="turn.truncated">本轮已截断</small></li>
    </ol>
    <p v-if="typeof data?.boundary === 'string'">{{ data.boundary }}</p>
    <details><summary>前置条件、预期与原始数据</summary><pre>{{ JSON.stringify(content, null, 2) }}</pre></details>
  </div>
  <article v-else-if="failures" class="case-source-content">
    <p>已查看 {{ failures.sampled }} 次执行<span v-if="failures.more"> · 仅展示出现最多的 3 组断言</span></p>
    <ol v-if="failures.items.length" aria-label="需核对的断言">
      <li v-for="item in failures.items" :key="item.key + item.label">
        <code>{{ item.key }}</code> · <strong>{{ item.label }} · {{ item.count }} 次</strong>
        <p v-if="typeof item.reason === 'string'">{{ item.reason }}</p>
      </li>
    </ol>
    <p v-else>本次采样未列出需要核对的断言。</p>
    <small v-if="typeof data?.boundary === 'string'">{{ data.boundary }}</small>
    <details><summary>查看原始数据</summary><pre>{{ JSON.stringify(content, null, 2) }}</pre></details>
  </article>
  <pre v-else>{{ JSON.stringify(content, null, 2) }}</pre>
</template>
<style scoped>
.case-source-content{font-size:13px;line-height:1.8;overflow-wrap:anywhere}.case-source-content ol{list-style:none;padding:0}.case-source-content li{padding:12px 0;border-top:1px solid var(--ac-border)}.case-source-content li p{white-space:pre-wrap;margin:6px 0}.case-source-content strong{font-size:12px}.case-source-location,.case-source-content small{color:var(--ac-muted)}pre{white-space:pre-wrap;overflow-wrap:anywhere;font-size:12px;line-height:1.8}summary{cursor:pointer}summary:focus-visible{outline:2px solid var(--ac-link);outline-offset:3px}
</style>
<style scoped>.knowledge-original{white-space:pre-wrap}</style>
<style scoped>
.public-source-link { margin-block: 8px; }
@media (max-width: 760px) { .public-source-link .el-button { min-height: 44px; } }
</style>
