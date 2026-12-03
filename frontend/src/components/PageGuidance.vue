<script setup lang="ts">
import { permitsAny } from '../roles'
import { computed, nextTick, onBeforeUnmount, ref, shallowRef, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElButton, ElDrawer, ElInput, ElTabPane, ElTabs } from 'element-plus'
import {
  ArrowLeftRight, ArrowRight, BookA, BookOpen, ChevronDown, CircleAlert, Compass, LifeBuoy,
  ListChecks, ListTree, LocateFixed, MessageCircleQuestion, RefreshCw, ScanLine, Search, Signpost, X,
} from '@lucide/vue'
import 'element-plus/es/components/tabs/style/css'
import { catalog, catalogHash, checkedRoute, guidanceGet, guideNotice, guideOpen, guideTab, openAssistant, pageID, useCurrentGuide, type GuideObservation, type GuideDecision } from '../guidance'
import { session } from '../api/session'
import { moduleIcons } from '../icons'
import InfoHint from './InfoHint.vue'

const pageIcons = {
  workspace: moduleIcons.workspace, targets: moduleIcons.targets, 'external-agents': moduleIcons.external,
  library: moduleIcons.library, workbench: moduleIcons.workbench, runs: moduleIcons.evidence,
  interactive: moduleIcons.agentTest, cases: moduleIcons.candidates, judging: moduleIcons.judging,
  semantic: moduleIcons.semantic, reports: moduleIcons.reports, environment: moduleIcons.environment,
}
const actionIcons: Record<string, typeof ArrowRight> = {
  'case.prepare': moduleIcons.workbench, 'run.trace': moduleIcons.diagnosis,
  'run.assertions': moduleIcons.judging, 'run.semantic': moduleIcons.analysis,
}
const tabs = [
  { key: 'page', label: '页面说明', icon: ListTree },
  { key: 'selection', label: '选中内容', icon: ScanLine },
  { key: 'next', label: '下一步', icon: Signpost },
  { key: 'terms', label: '术语', icon: BookA },
] as const

const route = useRoute(), router = useRouter(), { page, selected } = useCurrentGuide()
const entry = computed(() => catalog.pages[page.value]), observation = shallowRef<GuideObservation>()
const error = ref(''), busy = ref(false), acting = ref(''), search = ref(''), now = ref(Date.now())
const guideBody = ref<HTMLElement>()
function guideDisplayText(text: string) {
  return text.replace('模型对话按已授权额度付费', '模型对话按已授权额度计费')
    .replace('生成是付费操作', '生成会产生模型调用费用')
    .replace('共同约束付费', '共同约束模型调用费用')
}
const terms = computed(() => Object.entries(catalog.terms).filter(([title, text]) => (title + text).toLowerCase().includes(search.value.trim().toLowerCase())))
const stale = computed(() => !observation.value || now.value >= Date.parse(observation.value.expires_at))
const next = computed(() => !stale.value && observation.value ? observation.value.actions : entry.value.actions)
const current = computed(() => stale.value ? null : observation.value?.selection)
const actions = computed(() => next.value.flatMap(id => {
  const action = catalog.actions[id]
  if (!action) return []
  return [{ id, label: action.label, icon: actionIcons[id] ?? pageIcons[pageID(action.path)], reason: unavailable(id) }]
}))
const primaryAction = computed(() => actions.value.find(action => !action.reason)?.id)
const status = computed(() => {
  if (busy.value) return { kind: 'loading', text: '正在核对当前身份与对象状态…' }
  if (!session.identity.value) return { kind: 'general', text: '尚未登录，只提供通用说明。' }
  if (stale.value || !observation.value) return { kind: 'stale', text: '动态状态未取得或已过期，请重新核对。' }
  const until = new Date(observation.value.expires_at).toLocaleTimeString('zh-CN', { hour12: false })
  return { kind: 'verified', text: `本次身份/对象核对有效至 ${until}，跳转前会重新校验。` }
})
function selectTab(name: string | number) {
  const nextTab = tabs.find(tab => name === `guide-${tab.key}`)
  if (nextTab) guideTab.value = nextTab.key
}
async function showNext() {
  guideTab.value = 'next'
  await nextTick()
  guideBody.value?.querySelector<HTMLElement>('#tab-guide-next')?.focus({ preventScroll: true })
}
let sequence = 0, controller: AbortController | undefined
const clock = setInterval(() => { now.value = Date.now() }, 1000)
function clear() { sequence++; controller?.abort(); observation.value = undefined; busy.value = false; acting.value = ''; error.value = '' }
async function inspect() {
  clear(); if (!guideOpen.value || !session.identity.value) return
  const token = sequence, path = route.fullPath, epoch = session.epoch.value, targetPage = page.value, target = selected.value
  controller = new AbortController(); busy.value = true
  const valid = () => token === sequence && path === route.fullPath && epoch === session.epoch.value
  try {
    const value = await guidanceGet<GuideObservation>('context', targetPage, target, undefined, controller.signal)
    const expected = await catalogHash
    if (valid() && value.page === targetPage && value.catalog_hash === expected) observation.value = value
  } catch (e) { if (valid()) error.value = (e as Error).message || '动态状态未取得，基础说明仍可阅读。' }
  finally { if (valid()) busy.value = false }
}
watch([guideOpen, () => route.fullPath, session.epoch, selected], () => { search.value = ''; if (guideOpen.value) void inspect(); else clear() })
watch(() => route.fullPath, () => { guideTab.value = 'page' })
onBeforeUnmount(() => { clear(); clearInterval(clock) })
function unavailable(id: string) {
  const action = catalog.actions[id]
  if (!action) return '动作未实现'
  if (!action.public && !session.identity.value) return '请先登录'
  if (session.identity.value && !permitsAny(session.identity.value.role, action.roles)) return '当前角色无权限'
  if (action.object_kind && (!selected.value || (action.object_kind === 'run_or_execution' ? !['run','execution'].includes(selected.value.kind) : action.object_kind !== selected.value.kind))) return '请先选择或载入对应对象'
  return ''
}
async function navigate(id: string) {
  if (acting.value || unavailable(id)) return
  const action = catalog.actions[id]!
  const token = ++sequence, path = route.fullPath, epoch = session.epoch.value, target = selected.value
  controller?.abort(); controller = new AbortController(); acting.value = id; error.value = ''
  const valid = () => token === sequence && path === route.fullPath && epoch === session.epoch.value
  try {
    let targetRoute
    if (action.public) targetRoute = { path: action.path, hash: action.hash ?? '' }
    else {
      const value = await guidanceGet<GuideDecision>('actions', page.value, target, id, controller.signal)
      if (!valid()) return
      if (value.catalog_hash !== await catalogHash || value.page !== page.value) throw new Error('指引版本或页面已改变，请重新核对。')
      targetRoute = checkedRoute(id, value, target)
    }
    if (valid()) { guideOpen.value = false; await router.push(targetRoute) }
  } catch (e) { if (valid()) { error.value = (e as Error).message; observation.value = undefined } }
  finally { if (valid()) { acting.value = ''; busy.value = false } }
}
</script>
<template>
  <p v-if="guideNotice" class="guide-route-notice" role="status">{{ guideNotice }}</p>
  <ElDrawer v-model="guideOpen" title="页面使用指引" size="min(528px,100vw)" direction="rtl"
    append-to-body :show-close="false" class="guide-drawer" modal-class="guide-overlay">
    <template #header="{ close }">
      <div class="guide-toolbar-title"><BookOpen aria-hidden="true" />页面使用指引</div>
      <button class="guide-close" type="button" aria-label="关闭页面使用指引" @click="close"><X aria-hidden="true" /></button>
    </template>

    <div ref="guideBody" class="guide-body">
      <div class="guide-heading">
        <span class="guide-page-icon"><component :is="pageIcons[page]" aria-hidden="true" /></span>
        <div class="guide-heading-copy">
          <h2>{{ entry.title }}</h2>
          <p class="guide-purpose">{{ entry.purpose }}</p>
        </div>
        <InfoHint label="指引来源" :text="'目录版本 ' + catalog.version + '。' + catalog.boundary" />
      </div>

      <ElTabs :model-value="'guide-' + guideTab" class="guide-tabs" stretch @update:model-value="selectTab">
        <ElTabPane v-for="tab in tabs" :key="tab.key" :name="'guide-' + tab.key" tabindex="0">
          <template #label><component :is="tab.icon" aria-hidden="true" /><span>{{ tab.label }}</span></template>
          <div v-if="guideTab === tab.key" class="guide-content">
            <p v-if="error" class="guide-error" role="alert">
              <CircleAlert aria-hidden="true" /><span>{{ error }} 基础说明仍可使用。</span>
            </p>

            <template v-if="tab.key === 'page'">
              <section class="guide-card guide-before">
                <h3><ListChecks aria-hidden="true" />开始前</h3>
                <ul class="guide-list"><li v-for="line in entry.prerequisites" :key="line">{{ guideDisplayText(line) }}</li></ul>
              </section>
              <div class="guide-card guide-disclosures">
                <details class="guide-disclosure">
                  <summary>
                    <span class="guide-item-icon"><ArrowLeftRight aria-hidden="true" /></span><span>输入与结果</span>
                    <ChevronDown class="guide-chevron" aria-hidden="true" />
                  </summary>
                  <dl class="guide-disclosure-content guide-fields">
                    <div><dt>输入</dt><dd><p>{{ entry.inputs }}</p></dd></div>
                    <div><dt>结果</dt><dd><p>{{ entry.outputs }}</p></dd></div>
                  </dl>
                </details>
                <details class="guide-disclosure">
                  <summary>
                    <span class="guide-item-icon"><LifeBuoy aria-hidden="true" /></span><span>没有数据或遇到阻塞</span>
                    <ChevronDown class="guide-chevron" aria-hidden="true" />
                  </summary>
                  <div class="guide-disclosure-content"><p>{{ entry.empty }}</p></div>
                </details>
              </div>
              <div class="guide-page-actions">
                <ElButton class="guide-control guide-primary" type="primary" @click="showNext">
                  查看下一步<ArrowRight aria-hidden="true" />
                </ElButton>
              </div>
            </template>

            <template v-else-if="tab.key === 'terms'">
              <div class="guide-search">
                <ElInput v-model="search" aria-label="搜索平台术语" placeholder="例如：断言、预算、封存" :prefix-icon="Search" clearable />
              </div>
              <dl v-if="terms.length" class="guide-card guide-terms">
                <div v-for="([title, text]) in terms" :key="title"><dt>{{ title }}</dt><dd>{{ guideDisplayText(text) }}</dd></div>
              </dl>
              <div v-else class="guide-empty" role="status"><Search aria-hidden="true" /><p>没有匹配术语，请换一个关键词。</p></div>
            </template>

            <template v-else>
              <div class="guide-observation" :data-state="status.kind">
                <p role="status"><span class="guide-status-dot" aria-hidden="true" />{{ status.text }}</p>
                <ElButton v-if="session.identity.value" class="guide-control guide-refresh" :disabled="busy || !!acting" @click="inspect">
                  <RefreshCw aria-hidden="true" /><span>重新核对当前状态</span>
                </ElButton>
              </div>

              <template v-if="tab.key === 'selection'">
                <section v-if="current" class="guide-card guide-selected">
                  <h3>{{ current.title }}</h3>
                  <p>{{ current.summary }}</p>
                  <ul v-if="current.facts.length" class="guide-list">
                    <li v-for="fact in current.facts" :key="fact">
                      <details v-if="fact.length > 180" class="guide-inline-disclosure">
                        <summary>展开完整规则提示</summary><p>{{ fact }}</p>
                      </details>
                      <template v-else>{{ fact }}</template>
                    </li>
                  </ul>
                  <details class="guide-inline-disclosure guide-reference">
                    <summary>对象标识与来源</summary>
                    <p>{{ current.kind }} / {{ current.id }}</p><p>{{ current.references.join('、') }}</p>
                  </details>
                </section>
                <div v-else-if="!selected" class="guide-empty">
                  <LocateFixed aria-hidden="true" />
                  <div>
                    <h3>当前没有明确选择对象</h3>
                    <p v-if="page === 'judging'">可载入校准批次查看操作流程，样本答案由你判断。</p>
                    <p v-else>可查看一条开发用例、选择版本或载入运行。</p>
                  </div>
                </div>
                <ElButton v-if="selected && !['calibration','generation'].includes(selected.kind)" class="guide-control guide-ask" @click="openAssistant">
                  <MessageCircleQuestion aria-hidden="true" />问助手解释选中内容
                </ElButton>
              </template>
              <section v-else class="guide-next-intro">
                <h3><Compass aria-hidden="true" />根据当前步骤继续</h3>
                <p>{{ current?.summary ?? entry.inputs }}</p>
                <p v-if="observation && !observation.allowed">当前角色只能阅读通用说明。受保护入口仍需相应权限。</p>
              </section>

              <div v-if="actions.length" class="guide-actions">
                <ElButton v-for="action in actions" :key="action.id" class="guide-action-row"
                  :class="{ 'guide-action-featured': tab.key === 'next' && action.id === primaryAction }"
                  :aria-label="action.label" :aria-describedby="action.reason ? 'guide-reason-' + action.id : undefined"
                  :disabled="!!action.reason || !!acting" :loading="acting === action.id" @click="navigate(action.id)">
                  <span class="guide-item-icon"><component :is="action.icon" aria-hidden="true" /></span>
                  <span class="guide-action-copy">
                    <strong>{{ action.label }}</strong><small v-if="action.reason" :id="'guide-reason-' + action.id">{{ action.reason }}</small>
                  </span>
                  <ArrowRight v-if="!action.reason" class="guide-action-arrow" aria-hidden="true" />
                </ElButton>
              </div>
              <p class="guide-safety">指引可打开相关页面和未提交的配置。执行测试、业务确认、保存审核和调整模型调用开关由你在对应页面发起。</p>
            </template>
          </div>
        </ElTabPane>
      </ElTabs>
    </div>
  </ElDrawer>
</template>

<style>
.guide-overlay.el-overlay { background: rgb(18 31 55 / 28%); }
html.dark .guide-overlay.el-overlay { background: rgb(4 9 18 / 58%); }
.guide-drawer.el-drawer.rtl {
  --guide-gutter: 22px;
  top: 16px;
  right: 16px;
  bottom: auto;
  height: min(668px, calc(100dvh - 32px));
  max-width: calc(100vw - 32px);
  overflow: hidden;
  border: 1px solid var(--ac-glass-line);
  border-radius: 22px;
  background: var(--ac-surface);
  color: var(--ac-text);
  box-shadow: var(--ac-shadow-float);
}
.guide-drawer > .el-drawer__header {
  min-height: 59px;
  margin: 0;
  padding: 6px var(--guide-gutter);
  justify-content: space-between;
  border-bottom: 1px solid var(--ac-border);
  color: var(--ac-ink);
  background: linear-gradient(110deg, var(--ac-surface-soft), var(--ac-surface) 75%);
}
.guide-toolbar-title {
  display: inline-flex;
  align-items: center;
  gap: 9px;
  font-size: 14px;
  font-weight: 650;
}
.guide-toolbar-title svg, .guide-close svg { width: 17px; height: 17px; }
.guide-toolbar-title svg { color: var(--ac-link); }
.guide-close {
  display: grid;
  place-items: center;
  flex: none;
  width: 38px;
  height: 38px;
  margin-inline-end: -5px;
  border: 0;
  border-radius: 10px;
  background: transparent;
  color: var(--ac-muted);
  cursor: pointer;
}
.guide-drawer > .el-drawer__body { display: flex; min-height: 0; padding: 0; overflow: hidden; }
.guide-body { display: flex; flex: 1; flex-direction: column; min-width: 0; min-height: 0; }
.guide-heading {
  flex: none;
  display: grid;
  grid-template-columns: auto minmax(0, 1fr) auto;
  align-items: start;
  gap: 13px;
  margin: 17px var(--guide-gutter) 0;
  padding: 17px 14px 17px 16px;
  border: 1px solid var(--ac-glass-line);
  border-radius: 15px;
  background: radial-gradient(ellipse at 90% 0%, color-mix(in srgb, var(--ac-glass-sky) 62%, transparent), transparent 72%), var(--ac-surface-soft);
  box-shadow: inset 0 1px var(--ac-glass-edge);
}
.guide-page-icon, .guide-item-icon {
  display: grid;
  flex: none;
  place-items: center;
  color: var(--ac-link);
  background: var(--ac-accent-soft);
}
.guide-page-icon {
  width: 45px;
  height: 45px;
  border: 1px solid var(--ac-glass-line);
  border-radius: 12px;
  background: var(--ac-glass-control);
}
.guide-page-icon svg { width: 23px; height: 23px; }
.guide-heading h2 { margin: 0; color: var(--ac-ink); font-size: 23px; line-height: 1.3; font-weight: 670; overflow-wrap: anywhere; }
.guide-purpose { margin: 5px 0 0; font-size: 13px; line-height: 1.65; color: var(--ac-muted); }

.guide-tabs.el-tabs { display: flex; flex: 1; flex-direction: column; min-height: 0; }
.guide-tabs > .el-tabs__header {
  flex: none;
  margin: 14px var(--guide-gutter) 0;
  padding: 3px;
  border: 1px solid var(--ac-border);
  border-radius: 12px;
  background: var(--ac-surface-soft);
}
.guide-tabs .el-tabs__nav-wrap::after { display: none; }
.guide-tabs .el-tabs__nav.is-stretch { gap: 2px; }
.guide-tabs .el-tabs__item.is-top {
  display: flex;
  flex: 1 1 0;
  align-items: center;
  gap: 6px;
  height: 43px;
  padding-inline: 4px;
  border-radius: 8px;
  color: var(--ac-muted);
  font-size: 13px;
  line-height: 1.3;
  transition: none;
}
.guide-tabs .el-tabs__item svg { width: 16px; height: 16px; flex: none; }
.guide-tabs .el-tabs__item.is-active { color: var(--ac-ink); background: var(--ac-surface); box-shadow: inset 0 0 0 1px var(--ac-glass-line); font-weight: 650; }
.guide-tabs .el-tabs__item.is-active svg { color: var(--ac-link); }
.guide-tabs .el-tabs__active-bar {
  display: flex;
  justify-content: center;
  height: 3px;
  background: transparent;
  pointer-events: none;
  transition: none;
}
.guide-tabs .el-tabs__active-bar::after { content: ''; width: 18px; height: 2px; background: var(--ac-link); border-radius: 2px; }
.guide-tabs .el-tabs__item:focus-visible,
.guide-tabs .el-tab-pane:focus-visible { outline: 2px solid var(--ac-link); outline-offset: -2px; }
.guide-tabs > .el-tabs__content { flex: 1; min-height: 0; }
.guide-tabs .el-tab-pane { height: 100%; overflow: auto; overscroll-behavior: contain; scrollbar-color: var(--ac-glass-line) transparent; }
.guide-content { display: grid; align-content: start; gap: 13px; padding: 15px var(--guide-gutter) 20px; overflow-wrap: anywhere; }
.guide-content :is(p, dd, dl) { margin: 0; }
.guide-content :is(p, li, dd) { font-size: 14px; line-height: 1.65; }
.guide-content h3 { margin: 0; font-size: 15px; font-weight: 650; color: var(--ac-ink); }
.guide-content h3:has(> svg) { display: flex; align-items: center; gap: 8px; }
.guide-content h3 > svg { width: 17px; height: 17px; color: var(--ac-link); flex: none; }
.guide-card { border: 1px solid var(--ac-border); border-radius: 13px; background: var(--ac-surface); }
.guide-before { padding: 13px 15px; background: var(--ac-surface-soft); }
.guide-list { margin: 7px 0 0; padding-inline-start: 19px; }
.guide-list li + li { margin-top: 4px; }
.guide-list li::marker { color: var(--ac-link); }

.guide-disclosure + .guide-disclosure { border-top: 1px solid var(--ac-border); }
.guide-disclosure > summary {
  display: grid;
  grid-template-columns: auto minmax(0, 1fr) auto;
  align-items: center;
  gap: 10px;
  min-height: 54px;
  padding: 8px 13px;
  border-radius: 12px;
  list-style: none;
  color: var(--ac-ink);
  font-size: 14px;
  font-weight: 600;
}
.guide-disclosure > summary::-webkit-details-marker { display: none; }
.guide-disclosure[open] > summary { background: var(--ac-surface-soft); border-radius: 12px 12px 0 0; }
.guide-item-icon { width: 31px; height: 31px; border-radius: 8px; }
.guide-item-icon svg, .guide-chevron { width: 16px; height: 16px; }
.guide-chevron { color: var(--ac-muted); }
.guide-disclosure[open] .guide-chevron { transform: rotate(180deg); }
.guide-content .guide-disclosure-content { padding: 11px 14px 14px; }
.guide-fields { display: grid; gap: 9px; }
.guide-fields > div { display: grid; grid-template-columns: 42px minmax(0, 1fr); gap: 8px; }
.guide-fields dt, .guide-terms dt { color: var(--ac-ink); font-size: 14px; font-weight: 650; }
.guide-page-actions { display: flex; justify-content: flex-end; }
.guide-drawer .guide-control { min-height: 41px; padding-inline: 12px; border-radius: 9px; transition: transform 150ms var(--ac-ease); }
.guide-control > span { gap: 7px; }
.guide-control svg { width: 16px; height: 16px; flex: none; }
.guide-drawer .guide-primary { padding-inline: 15px; font-weight: 650; }

.guide-observation {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 6px 12px;
  padding: 9px 10px 9px 12px;
  border: 1px solid var(--ac-border);
  border-radius: 11px;
  background: var(--ac-surface-soft);
}
.guide-observation p { display: flex; align-items: baseline; gap: 7px; flex: 1 1 215px; color: var(--ac-muted); font-size: 13px; }
.guide-status-dot { flex: none; width: 7px; height: 7px; border-radius: 50%; background: var(--ac-muted); }
.guide-observation[data-state=stale] .guide-status-dot { background: var(--ac-warning); }
.guide-observation[data-state=verified] .guide-status-dot { background: var(--ac-link); }
.guide-drawer .guide-refresh { flex: none; min-height: 37px; font-size: 12px; }
.guide-selected, .guide-next-intro { display: grid; gap: 6px; }
.guide-selected { padding: 14px; }
.guide-selected .guide-list { margin-top: 2px; }
.guide-inline-disclosure > summary { color: var(--ac-ink); font-weight: 550; }
.guide-reference { border-top: 1px solid var(--ac-border); margin-top: 4px; padding-top: 5px; font-size: 13px; color: var(--ac-muted); }
.guide-content .guide-reference p { margin-top: 5px; font-family: var(--ac-mono); font-size: 12px; }
.guide-drawer .guide-ask { justify-self: start; margin: 0; }
.guide-next-intro { padding-inline: 2px; }
.guide-actions { display: grid; gap: 7px; }
.guide-drawer .guide-action-row {
  height: auto;
  min-height: 50px;
  margin: 0;
  padding: 8px 11px;
  justify-content: flex-start;
  border-radius: 11px;
  background: var(--ac-glass-control);
  color: var(--ac-ink);
  text-align: left;
  white-space: normal;
  box-shadow: inset 0 1px var(--ac-glass-edge);
  transition: transform 150ms var(--ac-ease);
}
.guide-action-row > span { display: flex; align-items: center; gap: 9px; flex: 1; min-width: 0; }
.guide-action-copy { display: grid; gap: 2px; flex: 1; min-width: 0; line-height: 1.45; }
.guide-action-copy strong { font-size: 14px; font-weight: 600; }
.guide-action-copy small { color: var(--ac-muted); font-size: 12px; }
.guide-action-arrow { flex: none; width: 16px; height: 16px; color: var(--ac-muted); }
.guide-drawer .guide-action-featured { background: var(--ac-accent-soft); border-color: var(--ac-glass-line); }
.guide-action-featured .guide-action-arrow { color: var(--ac-link); }
.guide-drawer .guide-action-row.is-disabled { background: var(--ac-surface-soft); box-shadow: none; }
.guide-action-row.is-disabled :is(.guide-item-icon, strong) { color: var(--ac-muted); }
.guide-action-row.is-disabled .guide-item-icon { background: transparent; }
.guide-content .guide-safety, .guide-route-notice { font-size: 12px; line-height: 1.65; color: var(--ac-muted); }
.guide-content .guide-error {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  padding: 9px 12px;
  border: 1px solid var(--el-color-danger-light-8);
  border-radius: 10px;
  background: var(--el-color-danger-light-9);
  color: var(--ac-danger);
  font-size: 13px;
}
.guide-error svg { flex: none; width: 16px; height: 16px; margin-top: 2px; }

.guide-search .el-input__wrapper { min-height: 44px; border-radius: 10px; }
.guide-search input { font-size: 14px; }
.guide-terms > div { padding: 11px 14px; }
.guide-terms > div + div { border-top: 1px solid var(--ac-border); }
.guide-terms dd { margin-top: 3px; }
.guide-empty { display: flex; gap: 10px; align-items: flex-start; padding: 15px; border: 1px dashed var(--ac-border-hover); border-radius: 12px; background: var(--ac-surface-soft); }
.guide-empty > svg { flex: none; width: 18px; height: 18px; margin-top: 3px; color: var(--ac-muted); }
.guide-empty h3 { margin-bottom: 3px; }

@media (hover: hover) and (pointer: fine) {
  .guide-close:hover, .guide-disclosure > summary:hover { background: var(--ac-glass-hover); color: var(--ac-ink); }
  .guide-tabs .el-tabs__item:hover { color: var(--ac-ink); }
  .guide-drawer .guide-action-row:not(:disabled):hover { background: var(--ac-glass-hover); border-color: var(--ac-border-hover); }
  .guide-tabs .el-tabs__active-bar, .guide-chevron, .guide-close { transition: transform 150ms var(--ac-ease); }
  .guide-tabs:has([role=tab]:focus-visible) .el-tabs__active-bar,
  .guide-disclosure > summary:focus-visible .guide-chevron { transition: none; }
}
.guide-drawer :is(.guide-close,.guide-control,.guide-action-row):active:not(:disabled) { transform: scale(.985); }
.guide-overlay:is(.el-drawer-fade-enter-active,.el-drawer-fade-leave-active) { animation: none; transition: opacity 220ms var(--ac-ease); }
.guide-overlay:is(.el-drawer-fade-enter-active,.el-drawer-fade-leave-active) .guide-drawer { animation: none; transition: transform 220ms var(--ac-ease); }
.guide-overlay:is(.el-drawer-fade-enter-from,.el-drawer-fade-leave-to) { opacity: 0; }
.guide-overlay:is(.el-drawer-fade-enter-from,.el-drawer-fade-leave-to) .guide-drawer { transform: translateX(24px); }

@media (max-width: 620px) {
  .guide-drawer.el-drawer.rtl {
    --guide-gutter: 13px;
    inset: 0;
    height: 100dvh;
    max-width: none;
    border: 0;
    border-radius: 0;
  }
  .guide-drawer > .el-drawer__header { padding-top: max(6px, env(safe-area-inset-top)); }
  .guide-content { padding-bottom: max(19px, env(safe-area-inset-bottom)); }
  .guide-drawer :is(.guide-close, .guide-heading .info-hint) { min-width: 44px; min-height: 44px; }
  .guide-heading { grid-template-columns: auto minmax(0, 1fr) auto; gap: 9px; padding-inline: 11px 6px; }
  .guide-heading h2 { font-size: 20px; }
  .guide-tabs .el-tabs__item.is-top { min-height: 44px; gap: 4px; font-size: 12px; }
  .guide-tabs .el-tabs__item svg { width: 14px; height: 14px; }
  .guide-drawer .guide-control, .guide-inline-disclosure > summary { min-height: 44px; }
  .guide-inline-disclosure > summary { display: list-item; align-content: center; }
  .guide-search input { font-size: 16px; }
  .guide-search .el-input__clear { width: 44px; height: 44px; }
  .guide-overlay:is(.el-drawer-fade-enter-from,.el-drawer-fade-leave-to) .guide-drawer { transform: translateY(18px); }
}
@media (max-height: 480px) {
  .guide-heading { margin-top: 9px; padding-block: 8px; }
  .guide-tabs > .el-tabs__header { margin-top: 8px; }
  .guide-content { padding-top: 9px; }
}
@media (prefers-reduced-motion: reduce) {
  .guide-overlay:is(.el-drawer-fade-enter-active,.el-drawer-fade-leave-active),
  .guide-overlay:is(.el-drawer-fade-enter-active,.el-drawer-fade-leave-active) .guide-drawer,
  .guide-drawer :is(.guide-control,.guide-action-row,.guide-chevron,.guide-close,.el-tabs__active-bar) { transition: none; }
  .guide-overlay:is(.el-drawer-fade-enter-from,.el-drawer-fade-leave-to) .guide-drawer,
  .guide-drawer :is(.guide-close,.guide-control,.guide-action-row):active:not(:disabled) { transform: none; }
}
</style>
