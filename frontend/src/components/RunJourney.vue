<script setup lang="ts" generic="T extends EvidenceStep">
import { computed, nextTick, ref, watch } from 'vue'
import { ArrowUpRight, ChevronDown, ChevronLeft, ChevronRight, CircleAlert, CircleCheck, ListFilter, Route } from '@lucide/vue'
import RunReply from './RunReply.vue'
import { focusedStep, needsReview, type EvidenceStep } from '../runJourney'

const props = defineProps<{
  steps: T[]
  diagnosis?: boolean
  title: string
  initial?: string
  expandIssue?: boolean
  windowed?: boolean
}>()
const emit = defineEmits<{ select: [id: string]; locate: [id: string] }>()
const active = ref(props.initial)
const onlyIssues = ref(false)
const rail = ref<HTMLElement>()
const issues = computed(() => props.steps.filter(needsReview))
const visible = computed(() => onlyIssues.value ? issues.value : props.steps)
const current = computed(() => focusedStep(visible.value, active.value))
const index = computed(() => current.value ? visible.value.indexOf(current.value) : -1)
const expanded = ref<string | undefined>(props.expandIssue && props.diagnosis && !props.initial ? issues.value[0]?.id : undefined)
watch(issues, rows => { if (!rows.length) onlyIssues.value = false })

function reveal() {
  const item = rail.value?.querySelector<HTMLElement>('[data-current=true]')
  const list = rail.value
  if (!item || !list) return
  const box = item.getBoundingClientRect(), bounds = list.getBoundingClientRect()
  if (box.left < bounds.left || box.right > bounds.right) list.scrollLeft += box.left - bounds.left
  if (box.top < bounds.top || box.bottom > bounds.bottom) list.scrollTop += box.top - bounds.top
}
watch(() => current.value?.id, () => nextTick(reveal), { immediate: true })
function choose(step: EvidenceStep, toggle = false) {
  active.value = step.id
  emit('select', step.id)
  if (props.diagnosis) expanded.value = toggle && expanded.value !== step.id ? step.id : undefined
  void nextTick(reveal)
}
function shift(delta: number) {
  const step = visible.value[index.value + delta]
  if (step) choose(step)
}
function filter() {
  onlyIssues.value = !onlyIssues.value
  if (current.value) choose(current.value)
}
</script>

<template>
  <section v-if="current" class="journey" :class="{ 'is-diagnosis': diagnosis }" :aria-label="diagnosis ? '请求节点诊断' : '执行回放'">
    <header class="journey-tools">
      <h3><Route aria-hidden="true" />{{ diagnosis ? '执行节点链路' : '执行回放' }} <small>{{ windowed ? '当前窗口 · ' : '' }}{{ steps.length }} 个节点</small></h3>
      <div>
        <button v-if="issues.length" class="ac-action" type="button" :aria-pressed="onlyIssues" @click="filter">
          <ListFilter aria-hidden="true" />{{ onlyIssues ? '查看全部' : '只看需核对' }} · {{ onlyIssues ? steps.length : issues.length }}
        </button>
        <button type="button" class="ac-action" aria-label="上一个节点" :disabled="index <= 0" @click="shift(-1)"><ChevronLeft aria-hidden="true" /></button>
        <button type="button" class="ac-action" aria-label="下一个节点" :disabled="index >= visible.length - 1" @click="shift(1)"><ChevronRight aria-hidden="true" /></button>
      </div>
    </header>
    <div class="journey-layout">
      <ol v-if="diagnosis" ref="rail" class="journey-rail agent-run-timeline" :aria-label="title">
        <li v-for="step in visible" :key="step.id" :data-current="current.id === step.id" :data-tone="step.tone">
          <details :open="expanded === step.id">
            <summary @click.prevent="choose(step, true)">
              <span class="agent-run-stage-title">{{ step.title }}</span>
              <span class="agent-run-state">{{ step.label }}</span>
              <slot name="badges" :step="step" />
              <ChevronDown class="agent-run-stage-chevron" aria-hidden="true" />
            </summary>
            <div class="agent-run-stage-detail"><slot name="technical" :step="step" /></div>
          </details>
        </li>
      </ol>
      <div v-else ref="rail" class="journey-track" role="group" :aria-label="title">
        <button v-for="(step, i) in visible" :key="step.id" type="button" :data-tone="step.tone" :title="step.title + ' · ' + step.label"
          :data-current="current.id === step.id" :aria-pressed="current.id === step.id" @click="choose(step)">
          <span class="step-mark">
            <CircleAlert v-if="step.tone === 'danger' || step.tone === 'warning'" aria-hidden="true" />
            <CircleCheck v-else-if="step.tone === 'success'" aria-hidden="true" />
            <template v-else>{{ onlyIssues ? steps.indexOf(step) + 1 : i + 1 }}</template>
          </span>
          <span><strong>{{ step.compactTitle ?? step.title }}</strong><small>{{ step.label }}</small></span>
        </button>
      </div>
      <section class="journey-proof" aria-label="节点证据" :data-tone="current.tone">
        <header>
          <div aria-live="polite"><small v-if="diagnosis">节点证据 · {{ index + 1 }} / {{ visible.length }}</small>
            <strong>{{ current.title }} · {{ current.label }}</strong>
          </div>
          <button v-if="current.eventId" class="ac-action" type="button" @click="emit('locate', current.eventId)">定位原始事件<ArrowUpRight aria-hidden="true" /></button>
        </header>
        <p v-if="current.note" class="journey-note">{{ current.note }}</p>
        <div v-if="current.input || current.answer" class="journey-pair">
          <div v-if="current.input"><small>测试输入</small><p>{{ current.input }}</p></div>
          <div v-if="current.answer">
            <h4 v-if="!diagnosis && current.answerLabel">{{ current.answerLabel }}</h4>
            <small v-else>本轮回复</small>
            <RunReply v-if="!diagnosis" :key="current.id" :text="current.answer" />
            <p v-else>{{ current.answer }}</p>
          </div>
        </div>
        <small v-if="current.meta" class="journey-meta">{{ current.meta }}</small>
      </section>
    </div>
  </section>
</template>

<style scoped>
.journey { min-width: 0; color: var(--ac-text); font-size: 13px; container-type: inline-size; }
.journey-tools, .journey-tools > div, .journey h3, .journey-proof header { display: flex; align-items: center; gap: 7px; flex-wrap: wrap; }
.journey-tools, .journey-proof header { justify-content: space-between; }
.journey h3 { margin: 0; font-size: 15px; color: var(--ac-ink); }
.journey h3 svg { width: 17px; height: 17px; }
.journey small { display: block; color: var(--ac-muted); font-size: 12px; font-weight: 450; }
.journey-tools .ac-action { padding-inline: 9px; }
.journey-tools [aria-pressed=true] { background: var(--ac-glass-hover); border-color: var(--ac-border-hover); }
.journey-layout { display: grid; gap: 12px; margin-top: 10px; min-width: 0; }
.journey-track { display: flex; overflow-x: auto; gap: 18px; padding: 2px 1px 6px; scrollbar-width: thin; }
.journey-track button { position: relative; display: flex; flex: 1 0 146px; align-items: center; gap: 10px; min-width: 0; padding: 10px 12px; text-align: left; color: var(--ac-ink); background: var(--ac-surface); border: 1px solid var(--ac-border); border-radius: 11px; cursor: pointer; font: inherit; }
.journey-track button + button::before { content: ''; position: absolute; right: 100%; width: 19px; height: 2px; background: var(--ac-glass-line); }
.journey-track button:hover { background: var(--ac-surface-soft); }
.journey [data-tone=danger] { --mark: var(--ac-danger); }
.journey [data-tone=warning] { --mark: var(--ac-warning); }
.journey [data-tone=success] { --mark: var(--ac-success); }
.journey [data-current=true] { border-color: var(--ac-border-hover); box-shadow: inset 0 -3px var(--mark, var(--ac-accent)); background: var(--ac-glass-control); }
.step-mark { display: grid; place-items: center; flex: none; width: 28px; height: 28px; border-radius: 9px; font-weight: 650; color: var(--mark, var(--ac-text)); background: color-mix(in srgb, currentColor 8%, transparent); }
.step-mark svg { width: 17px; height: 17px; }
.journey-track button > span:last-child { min-width: 0; }
.journey-track :is(strong,small) { display: block; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.journey-track small { margin-top: 3px; }
.journey button:focus-visible { outline: 2px solid var(--ac-accent); outline-offset: -2px; }
.journey-rail { margin: 0; max-height: 420px; overflow: auto; align-content: start; padding-right: 4px; }
.journey-rail summary { min-height: 48px; }
.journey-rail li[data-current=true] { box-shadow: inset 3px 0 var(--mark, var(--ac-accent)); }
.journey-proof { border-radius: 12px; padding: 14px; background: var(--ac-surface-soft); border: 1px solid var(--ac-border); overflow-wrap: anywhere; min-width: 0; }
.journey-proof h4 { margin: 0; font-size: 12px; color: var(--ac-muted); font-weight: 550; }
.journey-proof strong { color: var(--ac-ink); font-size: 14px; }
.journey-proof header small { margin-bottom: 6px; }
.journey-proof p { margin: 6px 0 0; line-height: 1.7; white-space: pre-wrap; }
.journey-proof .journey-note { color: var(--mark,var(--ac-text)); }
.journey-pair { display: grid; gap: 10px; margin-top: 10px; }
.journey-pair > div { min-width: 0; padding: 10px 12px; border-radius: 9px; background: var(--ac-surface); }
.journey-pair p { max-height: 220px; overflow: auto; }
.journey-meta { margin-top: 12px; font-variant-numeric: tabular-nums; }
@container (min-width: 710px) {
  .is-diagnosis .journey-layout { grid-template-columns: minmax(0, 1fr) minmax(0, 1.1fr); align-items: start; }
  .journey:not(.is-diagnosis) .journey-pair:has(> :nth-child(2)) { grid-template-columns: repeat(2,minmax(0,1fr)); }
}
@container (max-width: 440px) {
  .journey-track button { flex-basis: 126px; padding: 8px; gap: 6px; }
  .journey-track { gap: 10px; }
  .journey-track button + button::before { width: 11px; }
  .journey-proof { padding: 10px; }
  .journey-tools > div { width: 100%; }
  .journey-tools button[aria-pressed] { flex: 1; }
  .journey-tools .ac-action { padding-inline: 6px; font-size: 12px; gap: 4px; }
}
@media (max-width: 760px) {
  .journey .ac-action { min-width: 44px; min-height: 44px; }
  .journey-rail { max-height: 320px; }
}
@media (prefers-reduced-motion: no-preference) {
  .journey-track button { transition: transform 140ms var(--ac-ease); }
  .journey-track button:active { transform: scale(.98); }
}
</style>
