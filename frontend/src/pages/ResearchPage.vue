<script setup lang="ts">
import { computed, defineAsyncComponent, nextTick, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ArrowDown, Timer, Warning } from '@element-plus/icons-vue'
import { FileText } from '@lucide/vue'
import { moduleIcons } from '../icons'
import research from '../data/research.json'
import { reportViews } from '../navigation'
import ResearchCaseDetail from '../components/ResearchCaseDetail.vue'
import ResearchStudyDetail from '../components/ResearchStudyDetail.vue'
import InfoHint from '../components/InfoHint.vue'
import '../research.css'
const RetrievalRegression = defineAsyncComponent(() => import('../components/RetrievalRegression.vue'))

const route = useRoute(), router = useRouter()
const evidence = ref<HTMLElement>()
const sections = ['cases', 'studies', 'retrieval', 'receipts'] as const
const section = computed(() => sections.find(value => value === route.query.section) ?? 'cases')
const selectedCase = computed(() => research.cases.find(item => item.id === route.query.case) ?? research.cases[0]!)
const selectedStudy = computed(() => research.studies.find(item => item.id === route.query.study) ?? research.studies[0]!)
const invalidSelection = computed(() => section.value === 'cases'
  ? route.query.case !== undefined && !research.cases.some(item => item.id === route.query.case)
  : section.value === 'studies' && route.query.study !== undefined && !research.studies.some(item => item.id === route.query.study))
function chooseCase(id: string) { void router.push({ path: '/reports/research', query: { case: id } }) }
function chooseStudy(id: string) { void router.push({ path: '/reports/research', query: { section: 'studies', study: id } }) }
function chooseSection(value: string) {
  if (value === 'retrieval' || value === 'receipts') void router.push({ path: '/reports/research', query: { section: value } })
  else if (value === 'studies') chooseStudy(selectedStudy.value.id)
  else chooseCase(selectedCase.value.id)
}
async function locateEvidence() {
  await nextTick()
  evidence.value?.scrollIntoView({ block: 'start' })
  evidence.value?.focus({ preventScroll: true })
}
watch(() => route.fullPath, async () => {
  if (route.hash === '#case-evidence' && section.value === 'cases' && !invalidSelection.value) await locateEvidence()
}, { immediate: true, flush: 'post' })
</script>

<template>
  <section class="workspace-page research-page quality-page">
    <header class="quality-heading">
      <div class="quality-title"><span class="quality-glyph"><component :is="moduleIcons.research" aria-hidden="true" /></span><h1>案例与实证</h1></div>
    </header>
    <nav class="research-report-nav quality-view-nav" aria-label="报告视图">
      <RouterLink v-for="item in reportViews" :key="item.id"
        :to="item.id === 'research' ? route.fullPath : { path: '/reports', query: { tab: item.id } }"
        :aria-current="item.id === 'research' ? 'page' : undefined">
        <component :is="item.icon" aria-hidden="true" />{{ item.label }}
      </RouterLink>
    </nav>
    <div class="research-toolbar">
      <div class="research-sections" role="group" aria-label="实证内容" :style="{ '--research-index': sections.indexOf(section) }">
        <button :aria-pressed="section === 'cases'" @click="chooseSection('cases')">缺陷案例 <span>{{ research.cases.length }}</span></button>
        <button :aria-pressed="section === 'studies'" @click="chooseSection('studies')">效果与覆盖 <span>{{ research.studies.length }}</span></button>
        <button :aria-pressed="section === 'retrieval'" @click="chooseSection('retrieval')">检索回归 <span>18</span></button>
        <button :aria-pressed="section === 'receipts'" @click="chooseSection('receipts')">外部回执</button>
      </div>
      <InfoHint label="案例与实证" :text="section === 'receipts' ? '外部 HTTP 响应与超时来自本地隔离验证。' : section === 'retrieval' ? '实现者新编的18条机械检索回归，执行前冻结题目、预期与源码。不是独立真人金标准或正式保留集；模型回答质量未评估，不代表当前业务状态。' : research.boundary" />
    </div>
    <p v-if="invalidSelection" role="alert" class="research-invalid">请求的{{ section === 'cases' ? '案例' : '实验' }}不存在。下方展示默认项，请重新选择。</p>

    <div :key="section" class="research-content">
    <template v-if="section === 'cases'">
      <div class="research-case-picker" role="group" aria-label="选择缺陷案例">
        <button v-for="item in research.cases" :key="item.id" :aria-pressed="selectedCase.id === item.id" @click="chooseCase(item.id)">
          <span class="quality-glyph"><FileText aria-hidden="true" /></span>
          <span><strong>{{ item.title }}</strong><small>{{ item.lead }}</small></span>
        </button>
      </div>
      <article :key="selectedCase.id" class="research-case-article quality-surface" :aria-label="selectedCase.title">
        <div class="research-case-heading"><h2>{{ selectedCase.title }}</h2><RouterLink class="ac-action" :to="{ path: '/reports/research', query: { case: selectedCase.id }, hash: '#case-evidence' }" @click="locateEvidence">查看业务证据 <ArrowDown aria-hidden="true" /></RouterLink></div>
        <ResearchCaseDetail :value="selectedCase">
          <template #evidence-heading><h3 id="case-evidence" ref="evidence" tabindex="-1">业务事实与规则依据</h3></template>
        </ResearchCaseDetail>
      </article>
      <details class="research-source quality-disclosure"><summary>摘录范围与原始文件核对</summary><p>{{ research.projection }}</p></details>
    </template>
    <template v-else-if="section === 'studies'">
      <div class="research-study-layout">
        <nav class="research-study-picker" aria-label="选择实验">
          <RouterLink v-for="item in research.studies" :key="item.id" :to="{ path: '/reports/research', query: { section: 'studies', study: item.id } }" :aria-current="selectedStudy.id === item.id ? 'page' : undefined"><span>{{ item.id }}</span><strong>{{ item.title }}</strong><small>{{ item.conclusion }}</small></RouterLink>
        </nav>
        <ResearchStudyDetail :key="selectedStudy.id" :value="selectedStudy" :cases="research.cases" />
      </div>
    </template>
    <RetrievalRegression v-else-if="section === 'retrieval'" />
    <article v-else class="research-study-detail research-receipt-study quality-surface" aria-label="外部回执验证">
      <header><h2>外部回执验证</h2><p>本地隔离验证 · 通用 HTTP</p></header>
      <div class="research-receipt-pair">
        <section class="research-study-result receipt-rejected">
          <h3 class="research-failed"><Warning aria-hidden="true" />HTTP 400 · 请求失败</h3>
          <p>外部接口返回拒绝响应。记录 HTTP 400 和 <code>application/json</code>，远端业务结果仍待查证。</p>
        </section>
        <section class="research-study-result receipt-timeout">
          <h3 class="research-unknown"><Timer aria-hidden="true" />等待超时 · 回执未知</h3>
          <p>等待期内未收到响应。保留原请求标识，后续只读查证沿用同一标识。</p>
        </section>
      </div>
      <details class="research-source quality-disclosure"><summary>验证来源与范围</summary>
        <p>隔离 MySQL、Redis 与本地 HTTP 服务覆盖拒绝响应、等待超时和按原请求恢复。检查持久记录中的回执字段和只读查证请求次数。</p>
        <code>backend/tests/test_external_http_reliability.py</code>
      </details>
    </article>
    </div>
  </section>
</template>
