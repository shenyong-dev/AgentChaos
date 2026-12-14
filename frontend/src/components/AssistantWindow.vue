<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue'
import { useRoute } from 'vue-router'
import { useLockscreen, useZIndex } from 'element-plus'
import { ElFocusTrap } from 'element-plus/es/components/focus-trap/index.mjs'
import { Bell, Close, MuteNotification, Right } from '@element-plus/icons-vue'
import { Maximize2, Minimize2 } from '@lucide/vue'
import { session } from '../api/session'
import { assistantHintsEnabled, assistantOpen, guideOpen, openAssistant, useCurrentGuide, type AssistantCue, type PageID } from '../guidance'
import type { CopilotActivity } from '../copilot'
import AssistantFox from './AssistantFox.vue'
import CopilotPanel from './CopilotPanel.vue'

const props = defineProps<{ localOnly?: boolean }>()
const route = useRoute(), { page, cue, selected } = useCurrentGuide()
const { nextZIndex } = useZIndex()
const fullscreen = ref(false), narrow = ref(false), rendered = ref(false), instant = ref(false)
const hasConversationPanel = ref(false)
const zIndex = ref(2000), viewportHeight = ref<number>()
const launcher = ref<HTMLButtonElement>(), panel = ref<HTMLElement>()
const activity = ref<CopilotActivity>('idle')
const activityLabels: Record<CopilotActivity, string> = {
  idle: '',
  typing: '正在输入',
  sending: '正在发送问题',
  thinking: '正在准备回答',
  checking: '正在查原回执',
  answered: '回答已就绪',
  failed: '暂未生成答复',
  uncertain: '可查询原回执',
}
const modal = computed(() => fullscreen.value || narrow.value)
const trapped = computed(() => assistantOpen.value && modal.value)
useLockscreen(trapped)

const pageHint = shallowRef<AssistantCue>(), dwellHint = shallowRef<AssistantCue>()
const hint = computed(() => pageHint.value ?? dwellHint.value)
const seen = new Set<string>()
const hintAllowed = computed(() => assistantHintsEnabled.value && !!session.identity.value && !['judging', 'semantic'].includes(page.value))
const currentCue = computed(() => hintAllowed.value && !props.localOnly ? cue.value : undefined)
const pose = computed(() => hint.value?.pose ?? (currentCue.value?.message ? 'awake' : currentCue.value?.pose ?? 'awake'))
watch(session.epoch, () => { seen.clear(); pageHint.value = undefined })
watch([currentCue, assistantOpen, guideOpen], ([current, open, guide]) => {
  if (!current?.message || open || guide) { pageHint.value = undefined; return }
  if (current.key === pageHint.value?.key) { pageHint.value = current; return }
  pageHint.value = undefined
  if (seen.has(current.key)) return
  seen.add(current.key)
  pageHint.value = current
}, { immediate: true })

const adminHelp = [
  { title: '排查登录问题', text: '在登录日志中筛选账号、结果和时间，再打开对应的登录明细。' },
  { title: '核对模型配置', text: '平台模型由服务端配置，个人模型可在顶部工具栏连接厂商 API Key。' },
  { title: '查看运行进度', text: '在全站运行中打开执行明细，核对每条用例的状态和尝试次数。' },
]
const dwellTips: Partial<Record<PageID, string>> = {
  environment: '如果还卡在环境检查，可以先看「操作就绪」里哪一项阻塞了下一步。',
  'external-agents': '如果接入还没完成，可以先核对 API 地址和必填字段。登记成功后，再从一条对话用例开始。',
  interactive: '要核对刚才发生了什么，可以打开「证据」，对照工具与规则和业务查证。',
  library: '挑选用例时，可以先看看测试预期。这样拿到运行结果后，更容易知道哪些地方值得核对。',
  runs: '如果结果还看不明白，可以先对照运行里的业务事实和判定依据。',
}
const foreground = ref(!document.hidden)
const dwellScope = computed(() => `${session.epoch.value}:${route.path}:${selected.value?.kind ?? ''}:${selected.value?.id ?? ''}`)
const reminded = new Set<string>()
const dwellMs = 60_000
let clockScope = '', visibleMs = 0, startedAt: number | undefined
let dwellTimer: ReturnType<typeof setTimeout> | undefined
function pauseDwell() {
  clearTimeout(dwellTimer)
  if (startedAt !== undefined) visibleMs += performance.now() - startedAt
  startedAt = undefined
}
function showDwell() {
  pauseDwell()
  if (clockScope !== dwellScope.value || !hintAllowed.value || document.hidden || assistantOpen.value || guideOpen.value || pageHint.value) return
  const focus = document.activeElement
  if (focus?.matches('input:not([type=checkbox], [type=radio], [readonly]), textarea:not([readonly]), select, [contenteditable=true]') || focus?.closest('[aria-modal=true]')) {
    dwellTimer = setTimeout(showDwell, 30_000)
    return
  }
  reminded.add(clockScope)
  dwellHint.value = {
    key: `dwell:${clockScope}`, pose: 'nod',
    message: props.localOnly ? '需要排查登录或运行吗？我把几个常用入口标在平台管理指引里了。'
      : dwellTips[page.value] ?? '如果还在找下一步，可以打开使用指引。刚才的回答也可以从「最近讨论」回看。',
    action: { label: props.localOnly ? '查看指引' : '打开助手', run: openAssistant },
  }
}
function updateVisibility() { foreground.value = !document.hidden }
watch(session.epoch, () => reminded.clear())
watch(() => props.localOnly, () => { assistantOpen.value = false; activity.value = 'idle' })
watch([dwellScope, hintAllowed, foreground, assistantOpen, guideOpen, pageHint], ([key, allowed, visible, open, guide, existing]) => {
  pauseDwell()
  if (clockScope !== key) { clockScope = key; visibleMs = 0; dwellHint.value = undefined }
  if (!allowed || !visible || open || guide) { dwellHint.value = undefined; return }
  if (existing || reminded.has(key)) return
  startedAt = performance.now()
  dwellTimer = setTimeout(showDwell, Math.max(0, dwellMs - visibleMs))
}, { immediate: true })

function measureViewport() {
  viewportHeight.value = window.visualViewport?.height ?? window.innerHeight
  narrow.value = window.matchMedia('(max-width: 760px)').matches
}
onMounted(() => {
  measureViewport()
  document.addEventListener('visibilitychange', updateVisibility)
  window.addEventListener('resize', measureViewport)
  window.visualViewport?.addEventListener('resize', measureViewport)
})
onBeforeUnmount(() => {
  pauseDwell()
  document.removeEventListener('visibilitychange', updateVisibility)
  window.removeEventListener('resize', measureViewport)
  window.visualViewport?.removeEventListener('resize', measureViewport)
})
watch(assistantOpen, async open => {
  if (!open) return
  rendered.value = true
  if (!props.localOnly) hasConversationPanel.value = true
  zIndex.value = nextZIndex()
  await nextTick()
  if (assistantOpen.value && !modal.value) panel.value?.focus({ preventScroll: true })
}, { immediate: true })
function openFromLauncher(event: MouseEvent) {
  instant.value = event.detail === 0
  openAssistant()
}
function closeAssistant(event?: KeyboardEvent | MouseEvent) {
  if (!assistantOpen.value || event?.defaultPrevented) return
  instant.value = event instanceof KeyboardEvent || event?.detail === 0
  assistantOpen.value = false
}
function restoreFocus() {
  const focused = document.activeElement
  if (!assistantOpen.value && !guideOpen.value &&
    (!focused || focused === document.body || panel.value?.contains(focused))) {
    launcher.value?.focus({ preventScroll: true })
  }
  instant.value = false
}
function dismissHint() {
  if (pageHint.value) pageHint.value = undefined
  else dwellHint.value = undefined
  launcher.value?.focus({ preventScroll: true })
}
function followHint() {
  const action = hint.value?.action
  dismissHint()
  action?.run()
}
</script>

<template>
  <Teleport to="body">
    <div v-show="!assistantOpen && !guideOpen" class="assistant-launcher-area">
      <Transition name="assistant-hint">
        <section v-if="hint" :key="hint.key" class="assistant-nudge" aria-label="小狐狸提示">
          <p role="status">{{ hint.message }}</p>
          <div class="assistant-nudge-actions">
            <button v-if="hint.action" class="ac-action" type="button" @click="followHint">{{ hint.action.label }}<Right aria-hidden="true" /></button>
            <button type="button" class="assistant-nudge-dismiss" aria-label="关闭这条提示" @click="dismissHint"><Close aria-hidden="true" /></button>
          </div>
        </section>
      </Transition>
      <button ref="launcher" type="button" class="assistant-launcher" :class="{ 'assistant-launcher--dwell': dwellHint && !pageHint }"
        :title="localOnly ? '平台管理指引' : '测试助手'" :aria-label="localOnly ? '打开平台管理指引' : '打开测试助手'" aria-haspopup="dialog" :aria-expanded="assistantOpen" @click="openFromLauncher">
        <AssistantFox :pose="pose" :blink="!assistantOpen && !guideOpen" />
        <span class="assistant-launcher-label">{{ localOnly ? '管理指引' : '测试助手' }}</span>
      </button>
    </div>
  </Teleport>
  <Teleport to="body">
    <Transition name="assistant-slide" @after-leave="restoreFocus">
      <div v-if="rendered" v-show="assistantOpen" class="assistant-layer"
        :class="{ 'assistant-layer--modal': modal, 'assistant-layer--instant': instant }"
        :inert="!assistantOpen" :style="{ zIndex, '--assistant-viewport-height': viewportHeight ? viewportHeight + 'px' : undefined }">
        <ElFocusTrap :focus-trap-el="panel" :trapped="trapped" :loop="modal" focus-start-el="container" @release-requested="closeAssistant">
          <section ref="panel" role="dialog" aria-labelledby="assistant-window-title" :aria-modal="modal || undefined" tabindex="-1"
            class="assistant-window" :class="{ 'assistant-window-fullscreen': fullscreen || narrow }" @keydown.esc="!modal && closeAssistant($event)">
            <header class="assistant-window-header">
              <div class="assistant-window-title">
                <span class="assistant-window-portrait"><AssistantFox :activity="activity" blink /></span>
                <div>
                  <h2 id="assistant-window-title">{{ localOnly ? '平台管理指引' : '平台测试助手' }}</h2>
                  <small class="assistant-window-activity" role="status" aria-label="小狐狸状态" :data-activity="activity">{{ activityLabels[activity] }}</small>
                </div>
              </div>
              <div class="assistant-window-controls">
                <button type="button" aria-label="主动提示" :aria-pressed="assistantHintsEnabled"
                  :title="assistantHintsEnabled ? '关闭主动提示' : '开启主动提示'" @click="assistantHintsEnabled = !assistantHintsEnabled">
                  <component :is="assistantHintsEnabled ? Bell : MuteNotification" aria-hidden="true" />
                </button>
                <button v-if="!narrow" type="button" class="assistant-window-resize" :aria-label="fullscreen ? '退出助手全屏' : '全屏测试助手'"
                  :title="fullscreen ? '退出全屏' : '全屏'" :aria-pressed="fullscreen" @click="fullscreen = !fullscreen">
                  <component :is="fullscreen ? Minimize2 : Maximize2" aria-hidden="true" />
                </button>
                <button type="button" aria-label="关闭测试助手" title="关闭" @click="closeAssistant"><Close aria-hidden="true" /></button>
              </div>
            </header>
            <section v-if="localOnly" class="assistant-admin-help" aria-label="管理操作指引">
              <p>小狐狸可以帮你找到常用管理操作。</p>
              <dl><div v-for="item in adminHelp" :key="item.title"><dt>{{ item.title }}</dt><dd>{{ item.text }}</dd></div></dl>
            </section>
            <CopilotPanel v-if="hasConversationPanel" v-show="!localOnly" :suspended="localOnly" @activity="!localOnly && (activity = $event)" />
          </section>
        </ElFocusTrap>
      </div>
    </Transition>
  </Teleport>
</template>

<style>
.assistant-launcher-area { position: fixed; z-index: 1500; right: max(18px, env(safe-area-inset-right)); bottom: max(18px, env(safe-area-inset-bottom)); }
.assistant-launcher {
  display: flex; align-items: center; gap: 4px; justify-content: center; min-width: 62px; min-height: 50px; padding: 1px 13px 1px 3px;
  border: 1px solid var(--ac-glass-line); border-radius: 25px; color: var(--ac-ink);
  background: linear-gradient(115deg, var(--ac-glass-lilac), var(--ac-surface) 69%);
  box-shadow: inset 0 1px var(--ac-glass-edge), var(--ac-shadow-float); font: inherit; cursor: pointer;
  transition: transform 150ms var(--ac-ease); --fox-size: 46px;
}
.assistant-launcher-label { font-size: 12px; font-weight: 650; line-height: 1.3; }
.assistant-launcher:active { transform: scale(.97); }
.assistant-launcher--dwell .assistant-fox { animation: assistant-fox-nod 190ms var(--ac-ease); }
@keyframes assistant-fox-nod {
  from { transform: rotate(0); }
  48% { transform: translateY(-4px) rotate(-5deg); }
  to { transform: rotate(3deg); }
}
.assistant-launcher:focus-visible, .assistant-window-controls button:focus-visible, .assistant-nudge button:focus-visible { outline: 2px solid var(--ac-link); outline-offset: 3px; }
.assistant-nudge {
  position: absolute; right: 0; bottom: calc(100% + 9px); width: max-content; max-width: min(286px, calc(100vw - 36px));
  padding: 10px 12px; border: 1px solid var(--ac-glass-line); border-radius: 13px;
  background: var(--ac-surface); box-shadow: var(--ac-glass-depth); transform-origin: right bottom;
}
.assistant-nudge p { margin: 0; color: var(--ac-ink); font-size: 13px; line-height: 1.55; }
.assistant-nudge-actions { display: flex; justify-content: flex-end; align-items: center; gap: 5px; margin-top: 6px; }
.assistant-nudge-actions .ac-action {
  display: inline-flex; align-items: center; gap: 4px; min-height: 28px; padding: 3px 8px; border: 1px solid var(--ac-glass-line);
  border-radius: 7px; color: var(--ac-ink); background: var(--ac-glass-control); font: inherit; font-size: 12px; cursor: pointer;
}
.assistant-nudge-dismiss, .assistant-window-controls button {
  display: grid; place-items: center; min-width: 32px; min-height: 32px; padding: 6px; border: 0; border-radius: 8px;
  background: transparent; color: var(--ac-muted); cursor: pointer;
}
.assistant-nudge-dismiss svg { width: 14px; height: 14px; }
.assistant-hint-enter-active, .assistant-hint-leave-active { transition: opacity 150ms var(--ac-ease), transform 150ms var(--ac-ease); }
.assistant-hint-enter-from, .assistant-hint-leave-to { opacity: 0; transform: translateY(4px) scale(.98); }

.assistant-layer { position: fixed; inset: 0; pointer-events: none; }
.assistant-layer--modal { pointer-events: auto; background: #1a274a55; }
.assistant-window {
  position: absolute; inset-block: 12px; inset-inline-end: 12px; display: flex; flex-direction: column;
  width: clamp(410px, 37vw, 560px); max-width: calc(100vw - 24px); min-height: 0;
  overflow: hidden; pointer-events: auto; container-type: inline-size;
  border: 1px solid var(--ac-glass-line); border-radius: 21px; outline: none;
  background: var(--ac-surface); color: var(--ac-text); box-shadow: var(--ac-shadow-float);
}
.assistant-window-fullscreen { inset: 0; width: 100%; max-width: none; height: var(--assistant-viewport-height, 100dvh); border: 0; border-radius: 0; }
.assistant-window-header {
  display: flex; align-items: center; justify-content: space-between; flex: none; gap: 8px; min-height: 65px; padding: 7px 13px;
  background: radial-gradient(ellipse at 9% 0%, color-mix(in srgb, var(--ac-glass-lilac) 56%, transparent), transparent 68%), var(--ac-surface);
  border-bottom: 1px solid var(--ac-border);
}
.assistant-window-title, .assistant-window-controls { display: flex; align-items: center; gap: 5px; }
.assistant-window-title { --fox-size: 41px; min-width: 0; gap: 8px; }
.assistant-window-portrait {
  display: grid; place-items: center; flex: none; width: 45px; height: 45px;
  border: 1px solid var(--ac-glass-line); border-radius: 13px;
  background: var(--ac-glass-control); box-shadow: inset 0 1px var(--ac-glass-edge);
}
.assistant-window-title h2 { margin: 0; color: var(--ac-ink); font-size: 16px; font-weight: 680; line-height: 1.35; }
.assistant-window-activity { display: block; color: var(--ac-link); font-size: 11px; line-height: 14px; }
.assistant-window-activity[data-activity=uncertain] { color: var(--ac-warning); }
.assistant-window-activity[data-activity=failed] { color: var(--ac-danger); }
.assistant-window-controls { gap: 3px; }
.assistant-window-controls svg { width: 17px; height: 17px; }
.assistant-window-controls button:hover, .assistant-nudge-dismiss:hover { background: var(--ac-glass-hover); color: var(--ac-ink); }
.assistant-window-controls button[aria-pressed=false] svg { opacity: .8; }
.assistant-window > .copilot-panel { flex: 1; height: auto; min-height: 0; }
.assistant-admin-help { padding: 16px; overflow: auto; }
.assistant-admin-help p { margin: 0; color: var(--ac-muted); font-size: 13px; }
.assistant-admin-help dl { display: grid; gap: 10px; margin: 13px 0 0; }
.assistant-admin-help dl > div { padding: 12px; border: 1px solid var(--ac-glass-line); border-radius: 12px; background: var(--ac-glass-control); }
.assistant-admin-help dt { color: var(--ac-ink); font-weight: 650; }
.assistant-admin-help dd { margin: 5px 0 0; color: var(--ac-muted); font-size: 13px; line-height: 1.65; }
.assistant-slide-enter-active, .assistant-slide-leave-active { transition: opacity 200ms var(--ac-ease); }
.assistant-slide-enter-active .assistant-window, .assistant-slide-leave-active .assistant-window { transition: transform 220ms var(--ac-ease); }
.assistant-slide-enter-from, .assistant-slide-leave-to { opacity: 0; }
.assistant-slide-enter-from .assistant-window, .assistant-slide-leave-to .assistant-window { transform: translateX(18px); }
.assistant-layer--instant, .assistant-layer--instant .assistant-window { transition: none !important; }

@media (hover: hover) and (pointer: fine) {
  .assistant-launcher:hover { border-color: var(--ac-border-hover); transform: translateY(-2px); }
}
@media (max-width: 1100px) {
  .assistant-launcher { min-width: 48px; min-height: 48px; padding: 1px; border-radius: 14px; --fox-size: 44px; }
  .assistant-launcher-label { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); }
}
@media (max-width: 760px), (pointer: coarse) {
  .assistant-window-controls button, .assistant-nudge-actions :is(button, .ac-action) { min-height: 44px; min-width: 44px; }
}
@media (max-width: 760px) {
  .assistant-window-header { min-height: 54px; padding-inline: 8px; }
  .assistant-window-title { --fox-size: 36px; }
  .assistant-window-portrait { width: 39px; height: 39px; border-radius: 11px; }
  .assistant-slide-enter-from .assistant-window, .assistant-slide-leave-to .assistant-window { transform: translateY(10px); }
}
@media (prefers-reduced-motion: reduce) {
  .assistant-launcher--dwell .assistant-fox { animation: none; }
  .assistant-launcher, .assistant-hint-enter-active, .assistant-hint-leave-active,
  .assistant-slide-enter-active, .assistant-slide-leave-active,
  .assistant-slide-enter-active .assistant-window, .assistant-slide-leave-active .assistant-window { transition: none; }
  .assistant-launcher:is(:hover, :active), .assistant-hint-enter-from, .assistant-hint-leave-to,
  .assistant-slide-enter-from .assistant-window, .assistant-slide-leave-to .assistant-window { transform: none; }
}
</style>
