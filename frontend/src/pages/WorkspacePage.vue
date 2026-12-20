<script setup lang="ts">
import OfflineDemoLink from '../components/OfflineDemoLink.vue'
import { targetDisplayName } from '../types/workbench'
import InfoHint from '../components/InfoHint.vue'
import { computed, defineAsyncComponent, onBeforeUnmount, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElButton, ElInput, ElDialog, ElTag, ElSelect, ElOption, ElOptionGroup } from 'element-plus'
import { ArrowDown, Link, Right, Plus, Search, Refresh, List } from '@element-plus/icons-vue'
import { Boxes, ClipboardCheck, ListVideo, Timer } from '@lucide/vue'
import { moduleIcons } from '../icons'
import CaseReadingGuide from '../components/CaseReadingGuide.vue'
import VersionRegistration from '../components/VersionRegistration.vue'
import { workspace } from '../api/workspace'
import { session } from '../api/session'
import { resumedView, useSectionView } from '../sectionMemory'
import { canOperate } from '../roles'
const RunWizard = defineAsyncComponent(() => import('../components/RunWizard.vue'))
import { evidenceGet } from '../api/evidence'
import { openGuide, useGuideSelection, guidanceGet, checkedRoute, type GuideDecision } from '../guidance'
import { categories, externalFaultNames, type ExternalFault, statuses, knowledgeNames, runState, runLabel, runReadableTitle, runResults } from '../types/workbench'
import { observedModesLabel } from '../productCopy'
import type { Page, Overview, CaseRow, CaseDetail, RunRow, VersionRow } from '../types/workbench'
const route = useRoute(), router = useRouter()
const basic = computed(() => session.identity.value?.role === 'user')
const initialExternalFault = computed(() => {
  const value = route.query.external_fault
  return typeof value === 'string' && Object.hasOwn(externalFaultNames, value) ? value as ExternalFault : undefined
})
const managesTargets = computed(() => canOperate(session.identity.value?.role))
const section = computed(() => {
  const path = route.matched.at(-1)?.path
  return path === '/targets' ? 'targets' : path === '/library' ? 'library' : path === '/workbench' ? 'runs' : 'overview'
})
const titles = { targets: '对象与版本', library: '开发用例库', runs: '测试工作台' }
const busy = ref(false), error = ref(''), q = ref(''), filter = ref(''), versionFilter = ref(''), cursor = ref(0), history = ref<number[]>([])
const runs = ref<Page<RunRow>>(), cases = ref<Page<CaseRow>>(), versions = ref<Page<VersionRow>>()
const filterVersions = ref<VersionRow[]>([])
let filterVersionsAuth = ''
let versionRequest = 0
const versionsLoading = ref(false), versionsError = ref('')
const createVersion = ref<number>()
const filteredVersion = computed(() => filterVersions.value.find(v => String(v.id) === versionFilter.value))
const versionWarning = computed(() => {
  if (!versionFilter.value || versionsLoading.value || versionsError.value) return ''
  if (!filteredVersion.value) return '筛选版本已不可见，请清除筛选或重新选择。'
  if (!filteredVersion.value.compatible) return '筛选版本当前不可执行，仅供查阅。请切换至可执行版本后新建运行。'
  return ''
})
const expandedVersionGroups = ref(new Set<number>())
const detail = ref<CaseDetail>(), caseOpen = ref(false)
const focusExpectedOnOpen = ref(false)
const createOpen = ref(false), createRendered = ref(false), caseOrder = ref('newest')
const directCase = ref<{ id: number; adapterType: string }>()
let generation = 0, caseRequest = 0
const selected = workspace.selection
const guideVersion = ref(0)
const workflow = [
  { label: '对象与版本', path: '/targets', icon: moduleIcons.targets },
  { label: '开发用例', path: '/library', icon: moduleIcons.library },
  { label: '测试工作台', path: '/workbench', icon: moduleIcons.workbench },
]
const runDate = new Intl.DateTimeFormat('zh-CN', { dateStyle: 'short', timeStyle: 'medium', hourCycle: 'h23' })
useGuideSelection(() => section.value === 'library'
  ? detail.value && caseOpen.value ? { kind: 'case', id: String(detail.value.case_revision_id) } : selected.value.length === 1 ? { kind: 'case', id: String(selected.value[0]!.id) } : undefined
  : section.value === 'targets' && versions.value?.items.some(v => v.id === guideVersion.value) ? { kind: 'version', id: String(guideVersion.value) } : undefined,
() => {
  if (section.value !== 'library' || caseOpen.value || createOpen.value || selected.value.length !== 1) return
  const row = selected.value[0]!
  return {
    key: `case-expectation:${row.id}`, pose: 'alert', message: '选好用例了，可以先核对它的测试预期。',
    action: { label: '查看测试预期', run: () => { void showCase(row, true) } },
  }
})
const overviewMetrics = computed(() => {
  const value = workspace.overview.value
  return [
    { label: '我的运行', value: value?.counts.runs, path: '/workbench', icon: ListVideo, tone: 'blue' },
    { label: '进行中', value: (value?.counts.run_statuses.running ?? 0) + (value?.counts.run_statuses.queued ?? 0), icon: Timer, tone: 'amber' },
    { label: '可运行开发用例', value: value?.counts.development_cases, path: '/library', icon: ClipboardCheck, tone: 'teal' },
    { label: '我的测试对象', value: value?.counts.targets, path: '/targets', icon: Boxes, tone: 'violet' },
  ]
})
const pageData = computed(() => section.value === 'library' ? cases.value : section.value === 'targets' ? versions.value : runs.value)
const versionGroups = computed(() => {
  const groups = new Map<number, { name: string; icon: typeof Link | typeof moduleIcons.booking; rows: VersionRow[]; currentCount: number }>()
  for (const row of versions.value?.items ?? []) {
    let group = groups.get(row.target_id)
    if (!group) {
      const icon = row.adapter_type === 'langgraph_booking' ? moduleIcons.booking : row.adapter_type === 'reference_refund' ? moduleIcons.refund : Link
      group = { name: targetDisplayName(row.target), icon, rows: [], currentCount: 0 }
      groups.set(row.target_id, group)
    }
    group.rows.push(row)
    if (row.compatible) group.currentCount++
  }
  for (const group of groups.values()) group.rows.sort((a, b) => Number(b.compatible) - Number(a.compatible))
  return groups
})
const filterVersionGroups = computed(() => {
  const groups = new Map<number, { targetId: number; name: string; rows: VersionRow[] }>()
  for (const row of filterVersions.value) {
    let group = groups.get(row.target_id)
    if (!group) {
      group = { targetId: row.target_id, name: targetDisplayName(row.target), rows: [] }
      groups.set(row.target_id, group)
    }
    group.rows.push(row)
  }
  return [...groups.values()].map(group => ({
    ...group,
    rows: [...group.rows].sort((a, b) => Number(b.compatible) - Number(a.compatible) || b.version_no - a.version_no),
  }))
})
function versionOptionLabel(row: VersionRow) {
  const base = `${targetDisplayName(row.target)} · V${row.version_no}`
  return row.compatible ? base : `${base}（历史）`
}
async function ensureFilterVersions(force = false) {
  const auth = workspace.authorization.value
  if (!auth || (versionsLoading.value && !force && filterVersionsAuth === auth)) return
  if (!force && filterVersionsAuth === auth && filterVersions.value.length && !versionsError.value) return
  const ticket = ++versionRequest
  if (filterVersionsAuth !== auth) filterVersions.value = []
  filterVersionsAuth = auth
  versionsLoading.value = true
  versionsError.value = ''
  const rows: VersionRow[] = []
  let cursor: number | null = null
  try {
    do {
      const suffix: string = cursor === null ? '' : '&cursor=' + cursor
      const data: Page<VersionRow> = await evidenceGet('/workbench/versions?limit=50' + suffix, auth)
      if (ticket !== versionRequest || auth !== workspace.authorization.value) return
      rows.push(...data.items)
      if (!data.has_more) break
      if (!data.next_cursor || (cursor !== null && data.next_cursor >= cursor)) {
        throw new Error('版本列表分页异常。')
      }
      cursor = data.next_cursor
    } while (true)
    filterVersions.value = rows
  } catch (e) {
    if (ticket === versionRequest && auth === workspace.authorization.value) {
      filterVersions.value = []
      versionsError.value = '未能读取完整版本列表。' + (e as Error).message
    }
  } finally {
    if (ticket === versionRequest) versionsLoading.value = false
  }
}
function toggleVersionGroup(id: number) {
  if (expandedVersionGroups.value.has(id)) expandedVersionGroups.value.delete(id)
  else expandedVersionGroups.value.add(id)
}
function clearCaseFilters() { q.value = ''; filter.value = ''; versionFilter.value = ''; caseOrder.value = 'newest'; void load(true) }
const appliedRunQuery = ref('')
useSectionView(path => ({
  list: {
    term: path === '/workbench' ? appliedRunQuery.value : q.value,
    filter: filter.value, version: versionFilter.value, order: caseOrder.value, cursor: cursor.value,
    history: [...history.value], expanded: [...expandedVersionGroups.value],
  },
}))
function queryString() {
  const p = new URLSearchParams({ cursor: String(cursor.value), limit: '20' })
  const term = section.value === 'runs' ? appliedRunQuery.value : q.value
  if (term) p.set('q', term)
  if (versionFilter.value) p.set('target_version_id', versionFilter.value)
  if (section.value === 'library') {
    p.set('order', caseOrder.value)
    if (filter.value) p.set('category', filter.value)
  } else if (filter.value) {
    p.set(Object.hasOwn(runResults, filter.value) ? 'result' : 'status', filter.value)
  }
  return p.toString()
}
async function load(reset = false) {
  if (!workspace.authorization.value) return
  if (reset) { cursor.value = 0; history.value = []; appliedRunQuery.value = section.value === 'runs' ? q.value.trim() : '' }
  const token = ++generation, header = workspace.authorization.value
  busy.value = true; error.value = ''
  try {
    if (section.value === 'overview') {
      const data = await evidenceGet<Overview>('/workbench/overview', header)
      if (token !== generation) return
      const recent = await evidenceGet<Page<RunRow>>('/workbench/runs?limit=5', header)
      if (token !== generation) return
      workspace.overview.value = data; runs.value = recent
    } else if (section.value === 'library') {
      const data = await evidenceGet<Page<CaseRow>>(`/workbench/cases?${queryString()}`, header)
      if (token === generation) cases.value = data
    } else if (section.value === 'targets') {
      const data = await evidenceGet<Page<VersionRow>>(`/workbench/versions?cursor=${cursor.value}&limit=20`, header)
      if (token === generation) versions.value = data
    } else {
      const data = await evidenceGet<Page<RunRow>>(`/workbench/runs?${queryString()}`, header)
      if (token === generation) runs.value = data
    }
  } catch (e) { if (token === generation) error.value = (e as Error).message }
  finally { if (token === generation) busy.value = false }
}
function turnPage(next: boolean) { if (next && pageData.value?.next_cursor) { history.value.push(cursor.value); cursor.value = pageData.value.next_cursor } else cursor.value = history.value.pop() ?? 0; void load() }
function toggle(row: CaseRow) { if (row.default_knowledge_compatible === false) return; selected.value = selected.value.some(c => c.id === row.id) ? selected.value.filter(c => c.id !== row.id) : [...selected.value, row] }
async function showCase(row: CaseRow, focusExpected = false) { error.value = ''; const token = generation, request = ++caseRequest; caseOpen.value = false; detail.value = undefined; try { const data = await evidenceGet<CaseDetail>(`/workbench/cases/${row.id}`, workspace.authorization.value); if (token === generation && request === caseRequest) { detail.value = data; focusExpectedOnOpen.value = focusExpected; caseOpen.value = true } } catch (e) { if (token === generation && request === caseRequest) error.value = (e as Error).message } }
function focusExpectedSection() {
  if (!caseOpen.value || !focusExpectedOnOpen.value) return
  focusExpectedOnOpen.value = false
  document.getElementById('guide-expected')?.focus()
}
function openCreate() {
  directCase.value = undefined
  createVersion.value = undefined
  if (versionFilter.value && !workspace.pendingRun.value) {
    if (versionsLoading.value || !filteredVersion.value?.compatible || versionsError.value) {
      document.getElementById('version-filter-feedback')?.focus()
      return
    }
    createVersion.value = filteredVersion.value.id
  }
  if (!route.query.source) {
    createOpen.value = true
    return
  }
  createOpen.value = false
  void router.replace({ query: {
    ...route.query, source: undefined, action: undefined, pair: undefined, repair_version: undefined, external_fault: undefined,
  } }).then(() => { createOpen.value = true })
}
function closeWizard() {
  if (createOpen.value) return
  createRendered.value = false
  createVersion.value = undefined
  directCase.value = undefined
}
function guideRow(data: CaseDetail): CaseRow { const g = data.guidance; return { id: data.case_revision_id, case_key: g.case_key, revision: g.revision, family_key: String(data.dsl.family_key), category: String(data.dsl.category), split: 'dev', content_hash: data.content_hash, turns: g.turns.length, review_status: String(data.dsl.review_status ?? 'approved'), runnable: true, adapter_type: String(data.dsl.adapter_type ?? 'langgraph_booking'), knowledge_profile: g.prerequisites.knowledge_profile, default_knowledge_compatible: g.prerequisites.default_knowledge_compatible, guidance: { title: g.title, risk: g.risk, status: g.status, guide_hash: g.guide_hash } } }
function runThisCase() { const row = cases.value?.items.find(c => c.id === detail.value?.case_revision_id) ?? (detail.value ? guideRow(detail.value) : undefined); if (!row || !row.default_knowledge_compatible) return; selected.value = [row]; caseOpen.value = false; openCreate() }
watch(createOpen, open => { if (open) createRendered.value = true }, { flush: 'sync' })
watch([section, workspace.authorization], () => {
  generation++
  const saved = resumedView(route.path)?.list
  q.value = saved ? saved.term : ''
  appliedRunQuery.value = section.value === 'runs' ? q.value : ''
  filter.value = saved ? saved.filter : ''
  createVersion.value = undefined
  versionFilter.value = saved?.version ?? ''
  caseOrder.value = saved ? saved.order : 'newest'
  cursor.value = saved ? saved.cursor : 0
  history.value = saved ? [...saved.history] : []
  expandedVersionGroups.value = new Set(saved?.expanded)
  runs.value = undefined; cases.value = undefined; versions.value = undefined
  detail.value = undefined; caseOpen.value = false; createOpen.value = false
  if (workspace.authorization.value) {
    void load()
    if (section.value === 'library' || section.value === 'runs') void ensureFilterVersions()
  } else {
    filterVersions.value = []
    filterVersionsAuth = ''
    versionRequest++
    versionsLoading.value = false
    versionsError.value = ''
  }
}, { immediate: true })
watch([() => route.query.source, () => route.query.pair, () => route.query.create, () => route.query.case_id, workspace.authorization], async () => {
  const header = workspace.authorization.value, path = route.fullPath, epoch = session.epoch.value
  if (section.value !== 'runs' || !header) return
  const current = () => path === route.fullPath && epoch === session.epoch.value
  if (typeof route.query.case_id === 'string' && /^\d+$/.test(route.query.case_id)) {
    const cid = route.query.case_id
    try {
      const data = await evidenceGet<CaseDetail>(`/workbench/cases/${encodeURIComponent(cid)}`, header)
      if (current()) {
        const row = guideRow(data)
        directCase.value = { id: row.id, adapterType: row.adapter_type ?? 'langgraph_booking' }
        createOpen.value = true
        void router.replace({ query: { ...route.query, case_id: undefined, source: undefined, action: undefined } })
      }
    } catch (e) {
      if (current()) error.value = (e as Error).message
    }
    return
  }
  if (route.query.source || route.query.create === '1') {
    directCase.value = undefined
    createOpen.value = true
    if (route.query.create === '1') void router.replace({ query: { ...route.query, create: undefined } })
  }
}, { immediate: true })
let helpRequest = 0
watch([() => route.query.guide_case, () => route.query.prepare_case, workspace.authorization], async () => {
  const token = ++helpRequest, id = String(route.query.prepare_case ?? route.query.guide_case ?? ''), path = route.fullPath, header = workspace.authorization.value
  if (basic.value || section.value !== 'library' || !id || !header) return
  detail.value = undefined; caseOpen.value = false; createOpen.value = false; selected.value = []
  const action = route.query.prepare_case ? 'case.prepare' : 'case.read', target = { kind: 'case' as const, id }
  const valid = () => token === helpRequest && path === route.fullPath && header === workspace.authorization.value
  try {
    const decision = await guidanceGet<GuideDecision>('actions', 'library', target, action)
    checkedRoute(action, decision, target)
    const data = await evidenceGet<CaseDetail>(`/workbench/cases/${id}`, header)
    if (!valid()) return
    detail.value = data
    if (action === 'case.prepare') { selected.value = [guideRow(data)]; caseOpen.value = false; createOpen.value = true }
    else caseOpen.value = true
    void router.replace({ query: { ...route.query, prepare_case: undefined, guide_case: undefined } })
  } catch (e) { if (valid()) error.value = (e as Error).message }
}, { immediate: true })
onBeforeUnmount(() => { generation++; versionRequest++ })
</script>
<template>
  <section class="workspace-page">
    <div v-if="section !== 'overview'" class="page-heading" :class="{ 'catalog-heading ac-material-card': section === 'targets' || section === 'library', 'workbench-heading ac-material-card': section === 'runs' }">
      <div class="heading-with-info catalog-heading-title">
        <span class="workbench-icon"><component :is="section === 'targets' ? moduleIcons.targets : section === 'library' ? moduleIcons.library : moduleIcons.workbench" aria-hidden="true" /></span>
        <h1>{{ titles[section] }}</h1>
        <InfoHint v-if="section === 'targets'" label="版本兼容性" text="历史版本保持原样；源码或知识不同的版本需要对应的隔离运行环境，当前执行器不能代跑。" />
        <InfoHint v-if="section === 'library' && !basic" label="开发用例范围" text="展示已审核开发用例和自己的外部 Agent 用例。正式校准集和保留集不用于界面调试或Agent调优；非基础知识修订需要匹配的运行环境。" />
      </div>
      <template v-if="workspace.authorization.value">
        <div v-if="section === 'runs'" class="workbench-actions">
          <RouterLink class="ac-action" to="/library"><component :is="moduleIcons.library" aria-hidden="true" />开发用例库</RouterLink>
          <ElButton :icon="Plus" type="primary" :loading="busy" @click="openCreate">新建运行</ElButton>
        </div>
        <div v-if="section === 'targets' && !basic && managesTargets" class="catalog-actions">
          <RouterLink class="ac-action" to="/environment"><component :is="moduleIcons.environment" aria-hidden="true" />检查工程环境</RouterLink>
        </div>
        <div v-else-if="section === 'library'" class="catalog-actions">
          <RouterLink v-if="!basic" class="ac-action" to="/cases"><component :is="moduleIcons.candidates" aria-hidden="true" />生成与审核</RouterLink>
          <ElButton :icon="Plus" type="primary" :loading="busy" @click="openCreate">新建运行</ElButton>
        </div>
      </template>
    </div>

    <p v-if="workspace.pendingRun.value" class="workspace-note" role="status">上一次创建结果尚未确认，原请求参数已保留。点击“新建运行”可核对同一次请求状态，不会重复创建。</p>
    <p v-if="workspace.overview.value?.executor.observed_gateway_modes?.includes('offline_test_double')" class="offline-notice" role="note">本工作区含明确的离线模型验收记录；SQL、Redis、工具和事件为实际运行，不能计为DeepSeek模型能力成绩。</p>
    <p v-if="error" class="evidence-error" role="alert">{{ error }}</p>
    <template v-if="workspace.authorization.value">
      <VersionRegistration v-if="section === 'targets' && managesTargets" :key="workspace.authorization.value" @registered="load(true)" />
      <template v-if="section === 'overview'">
        <section class="overview-command" aria-labelledby="overview-command-title">
          <div class="overview-command-copy">
            <h1 id="overview-command-title">开始一次测试</h1>
            <p>选好对象版本和开发用例，预检后即可创建运行。</p>
            <div class="overview-command-actions">
              <ElButton :icon="Plus" type="primary" :loading="busy" @click="openCreate">新建运行</ElButton>
              <OfflineDemoLink />
              <RouterLink class="ac-action" to="/environment"><component :is="moduleIcons.environment" aria-hidden="true" />检查工程环境</RouterLink>
            </div>
          </div>
          <nav class="overview-workflow" aria-label="测试流程">
            <RouterLink v-for="item in workflow" :key="item.path" :to="item.path">
              <span class="overview-workflow-icon"><component :is="item.icon" aria-hidden="true" /></span>
              <span>{{ item.label }}</span>
            </RouterLink>
          </nav>
        </section>
        <div v-if="workspace.overview.value" class="workspace-metrics overview-metrics">
          <div v-for="item in overviewMetrics" :key="item.label" :data-tone="item.tone">
            <div class="metric-heading"><small>{{ item.label }}</small><span class="metric-icon"><component :is="item.icon" aria-hidden="true" /></span></div>
            <strong>{{ item.value }}</strong>
            <RouterLink v-if="item.path" class="overview-metric-link" :to="item.path" :aria-label="`查看${item.label}`"><span class="ac-action-mark"><Right aria-hidden="true" /></span></RouterLink>
          </div>
        </div>
        <div v-if="runs" class="section-heading overview-recent"><h2>最近运行</h2><RouterLink class="ac-action" to="/workbench">查看全部<span class="ac-action-mark"><Right aria-hidden="true" /></span></RouterLink></div>
      </template>
      <form v-if="section === 'library' || section === 'runs'" class="workspace-filters workspace-result-filters" :class="{ 'library-filters ac-material-card': section === 'library' }" @submit.prevent="load(true)">
        <h2 v-if="section === 'library'" class="library-filter-title">查找用例</h2>
        <ElInput v-model="q" :aria-label="section === 'library' ? '搜索用例编号' : '搜索运行标识'"
          :placeholder="section === 'library' ? '搜索用例编号…' : '搜索对象、用例、故障或运行 UUID…'" maxlength="80" clearable autocomplete="off" :spellcheck="false"
          @clear="load(true)">
          <template #prefix><Search aria-hidden="true" /></template>
        </ElInput>
        <ElSelect v-model="versionFilter" class="form-select version-filter-select" popper-class="form-select-dropdown version-filter-menu" :loading="versionsLoading"
          :fit-input-width="false" filterable clearable :empty-values="[null, undefined]" value-on-clear=""
          placeholder="全部版本" aria-label="版本筛选" @change="load(true)" @visible-change="open => open && ensureFilterVersions()">
          <ElOption value="" data-value="" label="全部版本" />
          <ElOptionGroup v-for="group in filterVersionGroups" :key="group.targetId" :label="group.name">
            <ElOption v-for="row in group.rows" :key="row.id" :value="String(row.id)" :data-value="String(row.id)" :label="versionOptionLabel(row)" />
          </ElOptionGroup>
        </ElSelect>
        <ElSelect v-model="filter" class="form-select" popper-class="form-select-dropdown" :fit-input-width="true"
          :empty-values="[null, undefined]" placeholder="请选择" :aria-label="section === 'library' ? '用例类别' : '运行状态'"
          @change="section === 'runs' && load(true)">
          <ElOption value="" data-value="" :label="section === 'library' ? '全部类别' : '全部状态'" />
          <template v-if="section === 'library'">
            <ElOption v-for="(name, key) in categories" :key="key" :value="key" :data-value="key" :label="name" />
          </template>
          <template v-else>
            <ElOptionGroup label="测试结果">
              <ElOption v-for="(name, key) in runResults" :key="key" :value="key" :data-value="key" :label="name" />
            </ElOptionGroup>
            <ElOptionGroup label="运行进度">
              <ElOption v-for="key in ['queued','running','cancelling','completed','failed','cancelled']"
                :key="key" :value="key" :data-value="key" :label="key === 'completed' ? '全部已结束' : statuses[key]" />
            </ElOptionGroup>
          </template>
        </ElSelect>
        <ElSelect v-if="section === 'library'" v-model="caseOrder" class="form-select" popper-class="form-select-dropdown"
          aria-label="用例排序" @change="load(true)">
          <ElOption value="newest" data-value="newest" label="最新加入优先" />
          <ElOption value="oldest" data-value="oldest" label="最早加入优先" />
        </ElSelect>
        <ElButton native-type="submit" :loading="busy">筛选</ElButton>
        <ElButton :icon="Refresh" :disabled="busy" @click="load(section === 'library'); ensureFilterVersions(true)">刷新</ElButton>
      </form>
      <div v-if="(section === 'library' || section === 'runs') && (versionsError || versionFilter)" id="version-filter-feedback" tabindex="-1" class="version-filter-feedback" role="status">
        <template v-if="versionsError || versionWarning">
          <span>{{ versionsError || versionWarning }}</span>
          <ElButton v-if="versionsError" :loading="versionsLoading" @click="ensureFilterVersions(true)">重新读取版本</ElButton>
        </template>
        <span v-else-if="versionsLoading">正在核对版本…</span>
        <span v-else-if="filteredVersion">{{ section === 'library' ? '同一对象的用例可跨版本复用。新建运行将使用' : '仅显示此版本的运行。新建运行将使用' }} {{ versionOptionLabel(filteredVersion) }}</span>
        <ElButton v-if="versionFilter" @click="versionFilter = ''; load(true)">清除版本</ElButton>
      </div>
      <p v-if="busy && (section === 'runs' || section === 'overview' || !pageData)" role="status" class="workspace-loading">正在读取真实记录…</p>
      <template v-if="section === 'targets'">
        <section v-if="versions?.items.length" class="catalog-panel version-inventory" aria-labelledby="version-inventory-title" :aria-busy="busy">
          <header class="catalog-panel-header"><div><h2 id="version-inventory-title">版本记录</h2><p>本页 {{ versionGroups.size }} 个对象 · {{ versions.items.length }} 个版本</p></div><ElButton class="ac-action" :icon="Refresh" :loading="busy" @click="load()">刷新版本</ElButton></header>
          <article v-for="[id, group] in versionGroups" :key="id" class="version-group">
            <header class="version-group-heading">
              <span class="target-kind-icon"><component :is="group.icon" aria-hidden="true" /></span>
              <div><h3>{{ group.name }}</h3><span>{{ group.rows.length }} 个版本</span></div>
              <InfoHint v-if="group.rows[0]?.adapter_type === 'reference_refund'" label="参考对象来源" text="同一项目开发者编写的模拟退款参考对象，不连接真实支付。" />
            </header>
            <div :id="`target-versions-${id}`" class="version-group-rows">
              <div v-for="(row, index) in group.rows" v-show="index <= group.currentCount || expandedVersionGroups.has(id)" :key="row.id" class="version-entry" :data-current="row.compatible">
                <div class="version-entry-main"><div><h4>修订 {{ row.version_no }}</h4><p v-if="row.model">{{ row.model }}</p></div>
                  <ElTag :type="row.compatible ? 'success' : 'info'" effect="light">{{ row.compatible ? '当前源码可执行' : '历史冻结版本' }}</ElTag>
                </div>
                <details class="version-disclosure">
                  <summary :aria-label="`修订 ${row.version_no} 的版本详情`">版本详情 <ArrowDown aria-hidden="true" /></summary>
                  <dl><dt>配置哈希</dt><dd>{{ row.config_hash }}</dd><dt>提示词哈希</dt><dd>{{ row.prompt_hash }}</dd><dt>图修订</dt><dd>{{ row.graph_revision }}</dd><dt>适配器</dt><dd>{{ row.adapter_type }}</dd></dl>
                  <ElButton v-if="managesTargets" class="ac-action" @click="guideVersion = row.id; openGuide('selection')">解释此版本</ElButton>
                </details>
              </div>
              <button v-if="group.rows.length > group.currentCount + 1" class="ac-action version-group-toggle" type="button"
                :aria-expanded="expandedVersionGroups.has(id)" :aria-controls="`target-versions-${id}`" @click="toggleVersionGroup(id)">
                {{ expandedVersionGroups.has(id) ? '收起历史版本' : `展开其余 ${group.rows.length - group.currentCount - 1} 个历史版本` }} <ArrowDown aria-hidden="true" />
              </button>
            </div>
          </article>
        </section>
        <div v-else-if="versions && !busy && !error" class="workspace-empty">
          <h2>暂无版本记录</h2>
          <p>{{ session.identity.value?.role === 'admin' ? '请核对内置对象初始化和版本登记。' : '请联系管理员核对内置对象版本。' }}</p>
        </div>
      </template>
      <template v-else-if="section === 'library'">
        <section v-if="cases" class="catalog-panel library-panel" aria-labelledby="library-results-title" :aria-busy="busy">
          <header class="catalog-panel-header library-panel-header">
            <div><h2 id="library-results-title">用例列表</h2><p>本页 {{ cases.items.length }} 条</p></div>
            <div class="case-selection-summary"><span aria-live="polite">已选 <strong>{{ selected.length }}</strong> 条</span><ElButton v-if="selected.length" type="primary" size="small" :disabled="busy" @click="openCreate">使用已选 {{ selected.length }} 条新建运行</ElButton><ElButton v-if="selected.length" class="ac-action" @click="selected = []">清空选择</ElButton></div>
          </header>
          <div v-if="cases.items.length" class="table-scroll library-results">
          <table class="workspace-table" role="table" aria-label="开发用例">
            <thead role="rowgroup"><tr role="row"><th scope="col" role="columnheader">选择</th><th scope="col" role="columnheader">用例与修订</th><th scope="col" role="columnheader">类别</th><th scope="col" role="columnheader">轮数</th><th scope="col" role="columnheader">知识条件</th><th scope="col" role="columnheader">状态</th><th scope="col" role="columnheader">操作</th></tr></thead>
            <tbody role="rowgroup">
              <tr v-for="row in cases.items" :key="row.id" role="row" :data-selected="selected.some(c => c.id === row.id)">
                <td class="case-selection" role="cell"><label><input type="checkbox" :aria-label="`选择 ${row.case_key}`" :disabled="row.default_knowledge_compatible === false" :checked="selected.some(c => c.id === row.id)" @change="toggle(row)" /></label></td>
                <td class="case-purpose-cell" role="cell">
                  <strong>{{ row.guidance?.title ?? row.case_key }}</strong>
                  <small>{{ row.case_key }} · 修订 {{ row.revision }}</small>
                  <small v-if="row.guidance?.status !== 'available'">说明待补充 / 待核对</small>
                </td>
                <td class="case-category" role="cell"><span class="case-category-label">{{ categories[row.category] ?? row.category }}</span><small v-if="row.guidance?.risk" class="case-risk-hint">{{ row.guidance.risk }}</small></td>
                <td class="case-turns" role="cell">{{ row.turns }}<span> 轮</span></td>
                <td class="case-knowledge" role="cell">{{ knowledgeNames[row.knowledge_profile] ?? row.knowledge_profile }}<small>{{ row.default_knowledge_compatible ? '匹配当前知识条件' : '需匹配知识环境' }}</small></td>
                <td class="case-review" role="cell"><ElTag effect="light" :type="row.default_knowledge_compatible ? 'success' : 'info'">{{ row.review_status === 'draft' && row.runnable ? '可运行' : row.adapter_type === 'reference_refund' ? '开发预期' : '已审核' }}</ElTag></td>
                <td class="case-actions" role="cell"><ElButton class="ac-action" @click="showCase(row)">查看用例 <Right aria-hidden="true" /></ElButton></td>
              </tr>
            </tbody>
          </table>
          </div>
          <div v-else-if="!busy && !error" class="library-empty"><component :is="moduleIcons.library" aria-hidden="true" /><p role="status">没有匹配的开发用例</p><ElButton v-if="q || filter || versionFilter || caseOrder !== 'newest'" class="ac-action" @click="clearCaseFilters">清空筛选</ElButton></div>
        </section>
      </template>
      <template v-else>
        <section v-if="runs?.items.length" class="run-list workspace-run-list" aria-label="运行记录" :aria-busy="busy">
          <header v-if="section === 'runs'" class="run-feed-heading">
            <h2><List aria-hidden="true" />运行记录</h2>
            <span>本页 {{ runs.items.length }} 条</span>
          </header>
          <div class="run-column-head" aria-hidden="true"><span>测试运行</span><span>运行状态与结果</span><span>轨迹事件</span><span>创建时间</span><span></span></div>
          <RouterLink v-for="row in runs.items" :key="row.run_id" :to="`/runs/${row.run_id}`" class="run-row">
            <div class="run-name">
              <strong v-if="runReadableTitle(row)">{{ runReadableTitle(row) }}<small> · {{ row.run_id.slice(0, 8) }}</small></strong>
              <strong v-else>{{ row.run_id.slice(0, 8) }}<small>{{ row.run_id.slice(8) }}</small></strong>
              <span>版本 {{ row.target_version_id }} · {{ row.executions }} 次执行 · {{ (row.fault && (externalFaultNames[row.fault as ExternalFault] ?? row.fault)) || '未配置故障' }} · {{ observedModesLabel(row.observed_modes) }}</span>
            </div>
            <div class="run-state" :data-status="runState(row)">{{ runLabel(row) }}</div>
            <div class="run-event-count"><strong>{{ row.event_count }}</strong><small>轨迹事件</small></div>
            <time :datetime="row.created_at">{{ runDate.format(new Date(row.created_at)) }}</time>
            <span class="run-open ac-action-mark"><Right aria-hidden="true" /></span>
          </RouterLink>
        </section>
        <div v-else-if="runs && !busy" class="workspace-empty">
          <h2>{{ appliedRunQuery || filter || versionFilter ? '没有匹配的运行' : '还没有运行记录' }}</h2>
          <ElButton v-if="appliedRunQuery || filter || versionFilter" @click="q = ''; filter = ''; versionFilter = ''; load(true)">清空筛选</ElButton>
          <RouterLink v-else class="ac-action" to="/library">浏览开发用例 <Right aria-hidden="true" /></RouterLink>
        </div>
      </template>
      <div v-if="pageData && (section !== 'targets' || versions?.items.length || history.length)" class="workspace-pagination"><span>第 {{ history.length + 1 }} 页 · 每页20条</span><ElButton :disabled="!history.length || busy" @click="turnPage(false)">上一页</ElButton><ElButton :disabled="!pageData.has_more || busy" @click="turnPage(true)">下一页</ElButton></div>
    </template>
    <ElDialog
      v-model="caseOpen"
      class="ac-inspect-dialog case-inspect-dialog"
      modal-class="ac-inspect-overlay"
      :title="detail?.dsl.review_status === 'draft' ? '测试用例与预期' : '已审核用例与独立预期'"
      width="min(1016px, 94vw)"
      append-to-body
      @opened="focusExpectedSection"
    >
      <CaseReadingGuide v-if="detail" :key="detail.case_revision_id" :detail="detail" />
      <template #footer>
        <ElButton v-if="!basic" class="ac-action" @click="openGuide('selection')">解释这条用例</ElButton>
        <ElButton @click="caseOpen = false">返回用例库</ElButton>
        <ElButton type="primary" :disabled="!detail?.guidance.prerequisites.default_knowledge_compatible" @click="runThisCase">
          使用此用例新建运行
        </ElButton>
      </template>
    </ElDialog>
    <RunWizard v-if="createRendered" v-model="createOpen" :initial-case="directCase" :from-library="section === 'library' && selected.length > 0" :start-pair="route.query.pair === '1' && route.query.action === 'copy'" :initial-external-fault="initialExternalFault" :source-run-id="typeof route.query.source === 'string' ? route.query.source : undefined" :initial-target-version-id="typeof route.query.repair_version === 'string' && /^\d+$/.test(route.query.repair_version) ? Number(route.query.repair_version) : createVersion" :action="route.query.action === 'rerun' ? 'rerun' : route.query.action === 'copy' ? 'copy' : 'new'" @closed="closeWizard" />
  </section>
</template>

<style scoped>
.catalog-heading {
  flex-wrap: wrap;
  gap: 14px;
  padding: clamp(15px, 2.3cqi, 26px);
  border: 1px solid var(--ac-glass-line);
  border-radius: 18px;
}
.catalog-heading h1 { margin: 0; }
.catalog-heading-title, .catalog-actions { display: flex; align-items: center; gap: 10px; }
.catalog-actions { flex-wrap: wrap; }
.version-disclosure summary:focus-visible { outline: 2px solid var(--ac-link); outline-offset: 3px; }
.catalog-panel { min-width: 0; border: 1px solid var(--ac-glass-line); border-radius: 16px; background: var(--ac-surface); box-shadow: var(--ac-glass-depth); }
.catalog-panel-header { display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 9px 18px; padding: 16px 19px; }
.catalog-panel-header h2, .library-filter-title { margin: 0; color: var(--ac-ink); font-size: 16px; font-weight: 650; }
.catalog-panel-header p { margin: 4px 0 0; color: var(--ac-muted); font-size: 12px; }
.version-group { display: grid; grid-template-columns: minmax(165px, .36fr) minmax(0, 1fr); gap: 14px; padding: 14px 19px; border-top: 1px solid var(--ac-border); }
.version-group-heading { display: flex; align-items: center; gap: 10px; align-self: start; min-width: 0; padding-block: 4px; }
.version-group-heading h3 { margin: 0; color: var(--ac-ink); overflow-wrap: anywhere; font-size: 15px; font-weight: 640; }
.version-group-heading div > span { display: block; margin-top: 4px; color: var(--ac-muted); font-size: 12px; }
.target-kind-icon { display: grid; flex: none; place-items: center; width: 38px; height: 38px; border: 1px solid var(--ac-glass-line); border-radius: 11px; background: var(--ac-glass-control); color: var(--ac-link); }
.target-kind-icon svg { width: 18px; height: 18px; }
.version-group-rows { display: grid; align-content: start; gap: 6px; min-width: 0; }
.version-entry { position: relative; display: grid; grid-template-columns: minmax(0, 1fr); min-height: 42px; padding: 4px 10px; border: 1px solid transparent; border-radius: 9px; }
.version-entry[data-current=true] { background: var(--ac-surface-soft); border-color: var(--ac-glass-line); }
.version-entry:has([open]) { background: var(--ac-surface-soft); border-color: var(--ac-glass-line); }
.version-entry-main { display: flex; align-items: center; flex-wrap: wrap; min-width: 0; gap: 4px 12px; padding: 5px 88px 5px 0; }
.version-entry-main > div { display: flex; align-items: baseline; flex-wrap: wrap; gap: 2px 8px; min-width: 0; }
.version-entry-main h4 { margin: 0; color: var(--ac-ink); font-size: 14px; font-weight: 630; }
.version-entry-main p { margin: 0; color: var(--ac-muted); font-size: 12px; overflow-wrap: anywhere; }
.version-disclosure summary { position: absolute; inset: 4px 10px auto auto; display: flex; align-items: center; gap: 5px; min-height: 32px; padding-inline: 6px; border-radius: 7px; color: var(--ac-text); font-size: 12px; cursor: pointer; list-style: none; }
.version-disclosure summary::-webkit-details-marker { display: none; }
.version-disclosure summary:hover { background: var(--ac-glass-hover); }
.version-disclosure summary svg { width: 13px; height: 13px; transition: transform 150ms var(--ac-ease); }
.version-disclosure[open] summary svg { transform: rotate(180deg); }
.version-disclosure dl { display: grid; grid-template-columns: auto minmax(0, 1fr); gap: 6px 10px; margin: 6px 0 12px; font-size: 12px; }
.version-disclosure dt { color: var(--ac-muted); }
.version-disclosure dd { margin: 0; overflow-wrap: anywhere; color: var(--ac-text); font-family: var(--ac-mono); }
.version-group-toggle { justify-self: start; }
.version-group-toggle svg { transition: transform 150ms var(--ac-ease); }
.version-group-toggle[aria-expanded=true] svg { transform: rotate(180deg); }
.workspace-result-filters.library-filters { gap: 9px; margin-bottom: 15px; }
.library-filter-title { flex: 1 0 100%; }
.library-filters .el-input { flex: 1 1 200px; max-width: 410px; }
.workspace-result-filters .version-filter-select { flex: 0 1 230px; min-width: 170px; }
.version-filter-feedback { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; margin: 0 0 12px; font-size: 13px; color: var(--ac-muted); overflow-wrap: anywhere; }
:global(.version-filter-menu.el-popper) { max-width: calc(100vw - 24px); }
:global(.version-filter-menu .el-select-dropdown__item),
:global(.version-filter-menu .el-select-group__title) { white-space: nowrap; text-overflow: ellipsis; overflow: hidden; }
@media (max-width: 760px) {
  .workspace-result-filters .version-filter-select { flex: 1 0 100%; width: 100%; grid-column: 1 / -1; }
  :global(.version-filter-menu .el-select-dropdown__item) { min-height: 44px; }
}
.case-selection-summary { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.case-selection-summary > .el-button { margin: 0; }
@media(max-width:760px) { .case-selection-summary > .el-button { min-height: 44px; } }
.case-selection-summary > span { padding: 5px 9px; border-radius: 8px; background: var(--ac-surface-soft); color: var(--ac-muted); font-size: 13px; white-space: nowrap; }
.case-selection-summary strong { color: var(--ac-ink); font-variant-numeric: tabular-nums; }
.library-panel .library-results { margin: 0; border: 0; border-top: 1px solid var(--ac-border); border-radius: 0 0 15px 15px; box-shadow: none; }
.library-results tr[data-selected=true] { background: var(--ac-glass-hover); }
.case-category-label { color: var(--ac-ink); font-weight: 600; }
.library-empty { display: grid; justify-items: center; gap: 8px; padding: 30px 14px; border-top: 1px solid var(--ac-border); color: var(--ac-muted); }
.library-empty p { margin: 0; }
.library-empty svg { width: 24px; height: 24px; color: var(--ac-link); }
@container (max-width: 760px) {
  .version-group { grid-template-columns: minmax(0, 1fr); gap: 8px; }
  .version-entry { border-color: var(--ac-border); }
  .library-filter-title { grid-column: 1 / -1; }
  .library-filters .el-input { max-width: none; }
}
@container (max-width: 490px) {
  .catalog-actions { width: 100%; }
  .catalog-actions > * { flex: 1; min-height: 44px; }
  .catalog-panel-header, .version-group { padding-inline: 13px; }
  .version-entry { padding-inline: 8px; min-height: 54px; }
  .version-entry-main { padding-inline-end: 72px; }
  .version-entry-main > div { display: grid; }
  .version-disclosure summary { right: 5px; min-height: 44px; }
  .library-filters > .el-button { width: 100%; }
}
@media (prefers-reduced-motion: reduce) {
  .version-disclosure summary svg, .version-group-toggle svg { transition: none; }
}
</style>

<style scoped>
.workspace-page { container-type: inline-size; }
.overview-command {
  position: relative;
  display: grid;
  grid-template-columns: minmax(290px, .83fr) minmax(0, 1fr);
  align-items: center;
  gap: 20px;
  margin-bottom: 16px;
  padding: clamp(18px, 2.45cqi, 34px);
  border: 1px solid var(--ac-glass-line);
  border-radius: 21px;
  background: radial-gradient(ellipse at 82% 0%, var(--ac-glass-sky), transparent 72%), linear-gradient(115deg, var(--ac-surface) 4%, color-mix(in srgb, var(--ac-glass-lilac) 65%, var(--ac-surface)));
  box-shadow: inset 0 1px var(--ac-glass-edge), var(--ac-glass-depth);
  color: var(--ac-ink);
  overflow: clip;
}
.overview-command::after {
  content: '';
  position: absolute;
  inset: 0 0 0 35%;
  background-image: linear-gradient(var(--ac-glass-line) 1px, transparent 1px), linear-gradient(90deg, var(--ac-glass-line) 1px, transparent 1px);
  background-size: 24px 24px;
  mask-image: linear-gradient(90deg, transparent, #000);
  opacity: .55;
  pointer-events: none;
}
.overview-command-copy, .overview-workflow { position: relative; z-index: 1; min-width: 0; }
.overview-command h1 { margin: 0; font-size: clamp(24px, 3.2cqi, 36px); line-height: 1.24; font-weight: 680; letter-spacing: -.04em; }
.overview-command p { margin: 7px 0 0; color: var(--ac-text); font-size: 14px; line-height: 1.7; }
.overview-command-actions { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 14px; margin-top: 16px; }
.overview-command-actions .el-button { min-height: 42px; font-weight: 620; }
.overview-command-actions > .ac-action { min-height: 42px; }
.overview-workflow { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: clamp(8px, 1.65cqi, 21px); isolation: isolate; }
.overview-workflow::before {
  content: '';
  position: absolute;
  z-index: -1;
  inset: 31px 14% auto;
  border-block-start: 2px dashed color-mix(in srgb, var(--ac-link) 37%, var(--ac-glass-line));
}
.overview-workflow a {
  display: grid;
  justify-items: center;
  align-content: center;
  gap: 7px;
  padding: 8px 4px;
  min-height: 83px;
  border: 1px solid var(--ac-glass-line);
  border-radius: 15px;
  color: var(--ac-ink);
  background: var(--ac-glass-face);
  box-shadow: inset 0 1px var(--ac-glass-edge), var(--ac-glass-depth);
  text-align: center;
  font-size: 13px;
  font-weight: 550;
  transition: transform 150ms var(--ac-ease);
}
.overview-workflow a:hover { background: var(--ac-glass-control); border-color: var(--ac-border-hover); }
.overview-workflow a:active { transform: scale(.97); }
.overview-workflow a:focus-visible { outline: 2px solid var(--ac-link); outline-offset: 3px; }
.overview-workflow-icon { display: grid; place-items: center; width: 32px; height: 32px; border: 1px solid var(--ac-glass-line); border-radius: 9px; color: var(--ac-link); background: var(--ac-glass-control); }
.overview-workflow-icon svg { width: 18px; height: 18px; }
.workspace-metrics.overview-metrics { gap: 12px; margin-block: 0 17px; padding-block: 0; border: 0; background: transparent; box-shadow: none; }
.workspace-metrics.overview-metrics > div {
  --metric-wash: var(--ac-glass-sky);
  min-width: 0;
  padding: 11px 15px;
  border: 1px solid var(--ac-glass-line);
  border-radius: 15px;
  background: radial-gradient(ellipse 75% 105% at 100% 0, color-mix(in srgb, var(--metric-wash) 57%, transparent), transparent), var(--ac-surface);
  box-shadow: inset 0 1px var(--ac-glass-edge), var(--ac-glass-depth);
  transition: transform 170ms var(--ac-ease);
}
.workspace-metrics.overview-metrics > div[data-tone=amber] { --metric-wash: var(--ac-glass-line); }
.workspace-metrics.overview-metrics > div[data-tone=violet] { --metric-wash: var(--ac-glass-lilac); }
.overview-metrics .metric-icon { background: var(--ac-glass-control); border: 1px solid var(--ac-glass-line); color: var(--ac-ink); }
.overview-metrics strong { margin-top: 5px; font-size: 30px; }
.overview-metric-link { position: absolute; inset: 0; display: flex; align-items: end; justify-content: end; padding: 11px; border-radius: inherit; }
.overview-metric-link:focus-visible { outline-offset: 2px; }
.overview-metric-link .ac-action-mark { background: var(--ac-glass-control); border: 1px solid var(--ac-glass-line); }
.section-heading.overview-recent { margin-block: 16px 12px; }
.workspace-result-filters { align-items: center; }
.workspace-result-filters :deep(.el-input__prefix svg) { width: 17px; height: 17px; }
.workspace-result-filters :deep(.el-button + .el-button) { margin-left: 0; }
.workspace-page .workbench-heading {
  gap: 14px;
  flex-wrap: wrap;
  padding: clamp(14px, 2.2vw, 28px);
  border: 1px solid var(--ac-glass-line);
  border-radius: 20px;
  background:
    radial-gradient(ellipse at 18% 0%, color-mix(in srgb, var(--ac-glass-sky) 52%, transparent), transparent 68%),
    linear-gradient(110deg, transparent 55%, color-mix(in srgb, var(--ac-glass-lilac) 40%, transparent)), var(--ac-surface);
}
.workbench-heading .heading-with-info { gap: 14px; }
.workbench-heading h1 { margin: 0; }
.workbench-icon {
  display: grid;
  place-items: center;
  width: 49px;
  height: 49px;
  flex: none;
  border: 1px solid var(--ac-glass-line);
  border-radius: 15px;
  background: var(--ac-glass-control);
  color: var(--ac-ink);
  box-shadow: inset 0 1px var(--ac-glass-edge), var(--ac-glass-depth);
}
.workbench-icon svg { width: 24px; height: 24px; }
.workbench-actions { display: flex; flex-wrap: wrap; align-items: center; gap: 9px; }
.workbench-actions .el-button { border-radius: 10px; }
.workspace-run-list { --run-columns: minmax(0, 1fr) 112px 80px 150px 28px; box-shadow: var(--ac-glass-depth); }
.run-feed-heading {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 16px 20px;
  background: var(--ac-glass-control);
  border-bottom: 1px solid var(--ac-border);
}
.run-feed-heading h2 { display: flex; align-items: center; gap: 8px; margin: 0; font-size: 16px; }
.run-feed-heading svg { width: 16px; height: 16px; color: var(--ac-muted); }
.run-feed-heading > span { color: var(--ac-muted); font-size: 12px; }
.workspace-run-list :is(.run-row, .run-column-head) {
  display: grid;
  grid-template-columns: var(--run-columns);
  align-items: center;
  gap: 12px;
  padding: 14px 20px;
}
.workspace-run-list .run-column-head {
  min-height: 40px;
  padding-block: 10px;
  border-bottom: 1px solid var(--ac-border);
  background: var(--ac-surface-soft);
  color: var(--ac-muted);
  font-size: 12px;
  font-weight: 580;
}
.workspace-run-list .run-column-head span:nth-child(3) { text-align: center; }
.workspace-run-list .run-row { min-height: 70px; transform: none; transition: transform 150ms var(--ac-ease); }
.workspace-run-list .run-row:active { transform: scale(.997); }
.workspace-run-list .run-row:hover .run-open { background: var(--ac-glass-hover); border-color: var(--ac-border-hover); }
.workspace-run-list .run-row:focus-visible { outline-offset: -3px; }
.workspace-run-list .run-name { min-width: 0; }
.workspace-run-list .run-name strong { overflow-wrap: anywhere; }
.workspace-run-list .run-name > span { line-height: 1.6; }
.workspace-run-list time { font-variant-numeric: tabular-nums; }
.workspace-run-list .run-event-count small { display: none; }
.workspace-run-list .run-open { width: 26px; height: 26px; border: 1px solid var(--ac-glass-line); background: var(--ac-glass-control); }
.workspace-run-list .run-state { justify-self: start; white-space: nowrap; }
.run-state[data-status=error],.run-state[data-status=failed],.run-state[data-status=has_failed] { color: var(--ac-danger); background: color-mix(in srgb,var(--ac-danger) 9%,var(--ac-surface)); border-color: color-mix(in srgb,var(--ac-danger) 25%,var(--ac-border)); }
.run-state[data-status=passed] { color: var(--ac-success); background: color-mix(in srgb,var(--ac-success) 9%,var(--ac-surface)); }
.run-state[data-status=ended] { color: var(--ac-muted); background: var(--ac-surface-soft); border-color: var(--ac-border); }
.library-results .workspace-table { min-width: 0; }
.library-results td, .library-results th { padding-inline: 14px; }
.library-results .case-selection { width: 48px; padding-inline: 6px; text-align: center; }
.case-selection label { display: grid; place-items: center; min-width: 36px; min-height: 36px; cursor: pointer; }
.case-selection label:has(input:disabled) { cursor: not-allowed; }
.case-purpose-cell { min-width: 155px; max-width: 330px; }
.case-purpose-cell strong { white-space: normal; line-height: 1.55; font-size: 14px; }
.case-purpose-cell small, .case-knowledge small { overflow-wrap: anywhere; }
.case-risk-hint { display: block; max-width: 190px; white-space: normal; line-height: 1.55; margin-top: 4px; }
.case-review, .case-actions { white-space: nowrap; }
.case-actions svg { width: 14px; height: 14px; margin-left: 4px; }
.case-turns span { display: none; }
@media (hover: hover) and (pointer: fine) {
  .overview-metric-link:hover svg, .workspace-run-list .run-row:hover .run-open svg { transform: translateX(2px); }
  .workspace-metrics.overview-metrics > div:has(.overview-metric-link:hover), .overview-workflow a:hover { transform: translateY(-3px); }
  .workspace-metrics.overview-metrics > div:has(.overview-metric-link:active), .overview-workflow a:active { transform: scale(.98); }
}
@container (max-width: 760px) {
  .overview-command { grid-template-columns: 1fr; gap: 15px; }
  .overview-command::after { inset-inline-start: 5%; }
  .overview-workflow::before { inset-block-start: 24px; }
  .overview-workflow a { min-height: 69px; gap: 5px; font-size: 12px; }
  .overview-workflow-icon { width: 28px; height: 28px; border-radius: 7px; }
  .overview-workflow-icon svg { width: 16px; height: 16px; }
  .workspace-run-list { --run-columns: minmax(0, 1fr) 94px 58px 116px 25px; }
  .workspace-run-list :is(.run-row, .run-column-head) { gap: 8px; padding-inline: 13px; }
  .workspace-run-list .run-name strong small { display: none; }
  .library-results .workspace-table, .library-results tbody { display: block; }
  .library-results thead { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); }
  .library-results tbody tr { display: grid; grid-template-columns: 44px minmax(0, 1fr) auto; gap: 4px 9px; align-items: center; padding: 10px 12px; }
  .library-results tbody tr + tr { border-top: 1px solid var(--ac-border); }
  .library-results td { border: 0; padding: 0; min-width: 0; }
  .library-results .case-selection { width: auto; grid-area: 1 / 1; }
  .case-selection label { min-height: 44px; }
  .case-purpose-cell { grid-area: 1 / 2 / auto / -1; }
  .case-category { grid-area: 2 / 2; }
  .case-turns { grid-area: 2 / 3; justify-self: end; align-self: start; color: var(--ac-muted); font-size: 12px; }
  .case-turns span { display: inline; }
  .case-knowledge { grid-area: 3 / 2 / auto / -1; }
  .case-risk-hint { max-width: none; }
  .case-review { grid-area: 4 / 2; color: var(--ac-muted); font-size: 12px; }
  .case-actions { grid-area: 4 / 3; }
  .case-actions .el-button { min-height: 44px; padding-inline: 6px; }
}
@container (max-width: 490px) {
  .overview-command { padding: 15px; gap: 12px; }
  .overview-command-actions { margin-top: 13px; }
  .overview-command-actions :is(a, .el-button), .overview-recent a { min-height: 44px; }
  .overview-command p { font-size: 13px; }
  .overview-metrics strong { font-size: 25px; margin: 4px 0 0; }
  .workspace-metrics.overview-metrics { gap: 8px; }
  .workspace-metrics.overview-metrics > div { padding: 10px 12px; }
  .overview-metric-link { padding: 8px; }
  .workspace-result-filters { display: grid; grid-template-columns: minmax(0, 1fr) auto auto; gap: 8px; }
  .workspace-result-filters.library-filters { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .workspace-result-filters > :is(.el-input, span) { grid-column: 1 / -1; width: 100%; }
  .workspace-result-filters .form-select { width: 100%; min-width: 0; }
  .workbench-heading .heading-with-info { gap: 10px; }
  .workbench-icon { width: 40px; height: 40px; border-radius: 12px; }
  .workbench-icon svg { width: 20px; height: 20px; }
  .workbench-actions { width: 100%; }
  .workbench-actions > * { flex: 1; }
  .run-feed-heading { padding: 13px; }
  .workspace-run-list .run-column-head { display: none; }
  .workspace-run-list .run-row { grid-template-columns: minmax(0, 1fr) auto 25px; grid-template-areas: 'name status open' 'time events open'; padding-block: 13px; }
  .workspace-run-list .run-name { grid-area: name; }
  .workspace-run-list .run-state { grid-area: status; align-self: start; }
  .workspace-run-list time { grid-area: time; display: block; }
  .workspace-run-list .run-event-count { grid-area: events; display: flex; justify-self: end; align-items: baseline; gap: 3px; white-space: nowrap; }
  .workspace-run-list .run-event-count strong { font-size: 12px; }
  .workspace-run-list .run-event-count small { display: inline; font-size: 11px; }
  .workspace-run-list .run-open { grid-area: open; width: 24px; height: 24px; }
}
@media (max-width: 760px) {
  .workspace-result-filters :deep(.el-input__inner), .workspace-result-filters :deep(.el-select__selected-item) { font-size: 16px; }
  .workspace-result-filters :deep(.el-input__wrapper), .workspace-result-filters :deep(.el-select__wrapper),
  .workspace-result-filters .el-button, .workspace-pagination .el-button, .page-heading .el-button, .catalog-actions .ac-action { min-height: 44px; }
}
@media (prefers-reduced-motion: reduce) {
  .overview-workflow a, .overview-metric-link svg, .workspace-metrics.overview-metrics > div, .workspace-run-list :is(.run-row, .run-open svg) { transition: none; }
  .overview-workflow a:is(:active, :hover), .overview-metric-link:hover svg, .workspace-metrics.overview-metrics > div:has(.overview-metric-link:hover), .workspace-run-list .run-row:is(:active, :hover), .workspace-run-list .run-row:hover .run-open svg { transform: none; }
}
</style>
