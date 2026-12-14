<script setup lang="ts">
import { computed, onMounted, ref, shallowRef, useId, watch } from 'vue'
import { ChevronDown, Cloud, KeyRound, LockKeyhole, Settings2, X } from '@lucide/vue'
import { ElTooltip } from 'element-plus'
import 'element-plus/es/components/tooltip/style/css'
import { isCurrentPersonalConnection, notifyModelSourceChanged, requestPersonalModelSetup, type ModelSourceKind, type ModelSourceOptions, type ModelRouteSummary, type SavedModelConnection } from '../modelSource'

const props = defineProps<{
  options: ModelSourceOptions
  source: ModelSourceKind
  provider: string
  model: string
  disabled?: boolean
  lockedRoute?: ModelRouteSummary | null
}>()

const emit = defineEmits<{
  'update:source': [value: ModelSourceKind]
  'update:provider': [value: string]
  'update:model': [value: string]
}>()

const pickerId = useId()
const expanded = ref(false)
const trigger = ref<HTMLButtonElement>()
const picker = ref<HTMLElement>()
const popoverContainer = ref<HTMLElement>()
const savedConnection = shallowRef<SavedModelConnection>()
const popperOptions = { modifiers: [{ name: 'preventOverflow', options: { altAxis: true, tether: false, padding: 8 } }] }
onMounted(() => {
  // Keep the popup inside the assistant's focus trap in fullscreen.
  popoverContainer.value = trigger.value?.closest<HTMLElement>('.assistant-window') ?? undefined
})

const compatible = computed(() => props.options.personal.connections.filter(item => item.compatible))
const incompatible = computed(() => props.options.personal.connections.filter(item => !item.compatible))
const connection = computed(() => compatible.value.find(item => item.provider === props.provider))
const connectionUpdating = computed(() => Boolean(connection.value && !isCurrentPersonalConnection(connection.value)))
const isLocked = computed(() => Boolean(props.disabled || props.lockedRoute))
const canConfigure = computed(() => Boolean(props.options.personal.setup_route) && !props.options.personal.role_restricted)
const source = computed(() => props.lockedRoute?.source ?? props.source)
const catalogPending = computed(() => {
  const saved = savedConnection.value
  return saved && !props.options.personal.connections.some(item => item.provider === saved.provider && item.generation >= saved.generation)
})
const savedNotice = computed(() => {
  if (catalogPending.value) return '密钥已保存，正在刷新模型列表。'
  if (source.value === 'platform' && !isLocked.value && compatible.value.some(item => item.provider === savedConnection.value?.provider)) {
    return '密钥已保存。切换到「我的 API Key」后可选模型。'
  }
  return '密钥已保存。'
})
watch(expanded, visible => { if (!visible) savedConnection.value = undefined })

const modelAvailable = computed(() => Boolean(connection.value && !connectionUpdating.value && props.model.trim() &&
  (connection.value.catalog === 'manual' || connection.value.models.includes(props.model))))
const modelLabel = computed(() => source.value === 'platform'
  ? '平台 DeepSeek'
  : props.lockedRoute?.model || (modelAvailable.value ? props.model : '我的 API Key'))
const feeLabel = computed(() => source.value === 'platform' ? '免费' : '个人计费')
const unavailable = computed(() => {
  if (props.lockedRoute) return ''
  if (source.value === 'platform') return props.options.platform.available ? '' : '暂不可用'
  if (connectionUpdating.value) return '待更新'
  if (!connection.value) return props.provider ? '连接不可用' : '未配置'
  return modelAvailable.value ? '' : '待选模型'
})
const platformModel = computed(() => props.lockedRoute?.source === 'platform' ? props.lockedRoute.model : props.options.platform.model)
const personalModel = computed(() => {
  const selected = props.lockedRoute
  if (selected?.source === 'personal') return selected.provider_label + ' / ' + selected.model
  return modelAvailable.value && connection.value ? connection.value.provider_label + ' / ' + props.model : ''
})

function focusPicker() {
  const modelField = savedConnection.value && source.value === 'personal'
    ? picker.value?.querySelector<HTMLElement>('[data-model-choice]:not(:disabled)') : undefined
  const initial = modelField ?? picker.value?.querySelector<HTMLInputElement>('input[type=radio]:checked:not(:disabled)') ?? picker.value
  initial?.focus({ preventScroll: true })
}

function closePicker() {
  expanded.value = false
  trigger.value?.focus({ preventScroll: true })
}

function openConfiguration(provider = source.value === 'personal' ? props.provider : undefined) {
  closePicker()
  requestPersonalModelSetup(provider, saved => {
    if (!trigger.value?.isConnected) return
    savedConnection.value = saved
    expanded.value = true
  })
}

defineExpose({ openConfiguration })

function updateProvider(event: Event) {
  emit('update:provider', (event.target as HTMLSelectElement).value)
}

function updateModel(event: Event) {
  emit('update:model', (event.target as HTMLSelectElement | HTMLInputElement).value)
}
</script>

<template>
  <div class="model-source-bar" role="region" aria-label="模型来源切换">
    <ElTooltip v-model:visible="expanded" trigger="click" placement="top-start" strategy="fixed" effect="light" :offset="8"
      role="dialog" aria-label="选择对话模型" :show-arrow="false" :persistent="false" :append-to="popoverContainer"
      :show-after="0" :hide-after="0" :popper-options="popperOptions" popper-class="model-source-popover" @show="focusPicker">
      <button ref="trigger" class="model-source-trigger" type="button" aria-haspopup="dialog"
        :aria-label="['选择模型', modelLabel, unavailable || feeLabel].join('，')" :aria-expanded="expanded"
        :title="personalModel || modelLabel">
        <component :is="isLocked ? LockKeyhole : source === 'platform' ? Cloud : KeyRound" :size="15" aria-hidden="true" />
        <span class="model-source-trigger-label">{{ modelLabel }}</span>
        <span class="model-source-billing" :class="{ 'is-free': source === 'platform' && !unavailable, 'is-unavailable': unavailable }">{{ unavailable || feeLabel }}</span>
        <ChevronDown :size="13" aria-hidden="true" class="model-source-chevron" />
      </button>
      <template #content>
        <section ref="picker" class="model-source-picker"
          tabindex="-1" @keydown.esc.stop.prevent="closePicker">
          <header class="model-source-picker-header">
            <strong>对话模型</strong>
            <button type="button" class="model-source-close" aria-label="关闭模型选择" @click="closePicker"><X :size="16" aria-hidden="true" /></button>
          </header>
          <p v-if="savedConnection" class="model-source-saved" role="status">{{ savedNotice }}</p>

          <div class="model-source-choices" role="radiogroup" aria-label="选择模型来源">
            <label class="model-source-option" :class="{ 'is-active': source === 'platform' }">
              <input type="radio" :name="pickerId" aria-label="平台 DeepSeek（免费）" :checked="source === 'platform'"
                :disabled="isLocked" @change="emit('update:source', 'platform')" />
              <span class="model-source-choice-text"><strong>平台 DeepSeek</strong><small>{{ platformModel }}</small></span>
              <span class="model-source-billing is-free">免费</span>
            </label>
            <label class="model-source-option" :class="{ 'is-active': source === 'personal' }">
              <input type="radio" :name="pickerId" aria-label="我的 API Key" :checked="source === 'personal'"
                :disabled="isLocked" @change="emit('update:source', 'personal')" />
              <span class="model-source-choice-text"><strong>我的 API Key</strong><small>{{ personalModel || '使用个人模型连接' }}</small></span>
              <span class="model-source-billing">个人账户计费</span>
            </label>
          </div>

          <p v-if="lockedRoute" class="model-source-note" role="status">当前工具流程沿用原模型，完成后可切换。</p>
          <p v-else-if="disabled" class="model-source-note" role="status">当前请求处理完毕后可切换模型。</p>
          <p v-else-if="source === 'platform' && !options.platform.available" class="model-source-note" role="status">
            {{ options.platform.reason || '平台模型暂不可用。' }}
          </p>

          <div v-if="source === 'personal' && !lockedRoute" class="model-source-personal">
            <template v-if="compatible.length">
              <label class="model-source-field">
                <span>厂商</span>
                <select aria-label="选择个人模型厂商" :value="provider" :disabled="isLocked" @change="updateProvider">
                  <option v-if="!connection" :value="provider" disabled>{{ provider ? '原连接不可用' : '选择厂商' }}</option>
                  <option v-for="item in compatible" :key="item.provider" :value="item.provider">{{ item.label || item.provider_label }}</option>
                </select>
              </label>
              <label v-if="connection && !connectionUpdating" class="model-source-field">
                <span>模型</span>
                <select v-if="connection.catalog === 'discovered'" aria-label="选择个人模型" data-model-choice
                  :value="modelAvailable ? model : ''" :disabled="isLocked" @change="updateModel">
                  <option v-if="!modelAvailable" value="" disabled>请选择模型</option>
                  <option v-for="id in connection.models" :key="id" :value="id">{{ id }}</option>
                </select>
                <input v-else type="text" aria-label="输入个人模型标识" data-model-choice placeholder="输入模型 ID" :value="model"
                  :disabled="isLocked" @input="updateModel" />
              </label>
              <p v-if="connectionUpdating && !catalogPending" class="model-source-note" role="status">请刷新该厂商的模型列表。</p>
            </template>
            <p v-else-if="!catalogPending" class="model-source-note" role="status">{{ options.personal.role_restricted ? '当前账号可使用平台 DeepSeek。' : '暂无可用的个人模型连接。' }}</p>
            <p v-if="!compatible.length && incompatible.length" class="model-source-note">
              {{ incompatible.map(item => item.provider_label).join('、') }} 可在「我的 Agent」使用。
            </p>
          </div>

          <footer v-if="canConfigure && !isLocked" class="model-source-picker-footer">
            <button v-if="catalogPending || connectionUpdating" type="button" class="model-source-configure" @click="notifyModelSourceChanged()">刷新模型列表</button>
            <button type="button" class="model-source-configure" aria-haspopup="dialog" @click="openConfiguration()">
              <Settings2 :size="15" aria-hidden="true" />配置个人模型
            </button>
          </footer>
        </section>
      </template>
    </ElTooltip>
  </div>
</template>

<style scoped>
.model-source-bar { flex: 0 1 auto; min-width: 0; max-width: 100%; }
.model-source-trigger {
  display: flex; align-items: center; gap: 6px; max-width: 100%; min-height: 34px; padding: 4px 8px;
  border: 1px solid var(--ac-border); border-radius: 8px; background: var(--ac-surface); color: var(--ac-ink);
  font: inherit; font-size: 12px; font-weight: 600; white-space: nowrap; cursor: pointer;
}
.model-source-trigger:hover, .model-source-trigger[aria-expanded=true] { border-color: var(--ac-border-hover); background: var(--ac-surface-soft); }
.model-source-trigger:active, .model-source-configure:active { transform: scale(.98); }
.model-source-trigger svg { flex: none; color: var(--ac-link); }
.model-source-trigger .model-source-chevron { color: var(--ac-muted); }
.model-source-trigger-label { overflow: hidden; text-overflow: ellipsis; }
.model-source-billing {
  flex: none; padding: 2px 4px; border-radius: 4px; color: var(--ac-muted); background: var(--ac-surface-soft);
  font-size: 11px; font-weight: 600; line-height: 1.3; white-space: nowrap;
}
.model-source-billing.is-free { color: var(--ac-success); background: color-mix(in srgb, var(--ac-success) 10%, transparent); }
.model-source-billing.is-unavailable { color: var(--ac-warning); background: color-mix(in srgb, var(--ac-warning) 10%, transparent); }
:global(.el-popper.model-source-popover) {
  width: min(354px, calc(100vw - 24px)); min-width: 0; padding: 8px; border: 1px solid var(--ac-glass-line); border-radius: 13px;
  background: var(--ac-surface); color: var(--ac-ink); box-shadow: var(--ac-shadow-float);
  max-height: min(410px, calc(var(--assistant-viewport-height, 100dvh) - 82px)); overflow-y: auto; overscroll-behavior: contain;
}
.model-source-picker { display: grid; gap: 7px; min-width: 0; outline: none; }
.model-source-saved { margin: 0; padding: 4px 7px; border-radius: 6px; color: var(--ac-success); background: color-mix(in srgb, var(--ac-success) 10%, transparent); font-size: 12px; }
.model-source-picker-header { display: flex; align-items: center; justify-content: space-between; padding-inline-start: 5px; font-size: 13px; }
.model-source-close, .model-source-configure {
  display: inline-flex; align-items: center; justify-content: center; gap: 6px; min-height: 30px;
  border: 0; border-radius: 7px; background: transparent; color: var(--ac-text); cursor: pointer; font: inherit;
}
.model-source-close { width: 30px; color: var(--ac-muted); }
.model-source-close:hover, .model-source-configure:hover { background: var(--ac-surface-soft); }
.model-source-choices { display: grid; gap: 4px; }
.model-source-option {
  display: flex; align-items: center; gap: 9px; min-height: 46px; padding: 6px 8px;
  border: 1px solid transparent; border-radius: 8px; cursor: pointer;
}
.model-source-option:hover { background: var(--ac-surface-soft); }
.model-source-option.is-active { border-color: var(--ac-border); background: var(--ac-accent-soft); }
.model-source-option:has(input:disabled) { cursor: default; }
.model-source-option input { flex: none; margin: 0; accent-color: var(--ac-link); }
.model-source-choice-text { display: grid; flex: 1; min-width: 0; gap: 2px; }
.model-source-choice-text strong { font-size: 13px; line-height: 1.25; }
.model-source-choice-text small { color: var(--ac-muted); overflow-wrap: anywhere; font-size: 11px; line-height: 1.35; }
.model-source-trigger:focus-visible, .model-source-option:has(input:focus-visible),
.model-source-field :is(select, input):focus-visible, .model-source-close:focus-visible, .model-source-configure:focus-visible {
  outline: 2px solid var(--ac-link); outline-offset: 1px;
}
.model-source-personal { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1.18fr); gap: 6px; padding: 0 4px; }
.model-source-note { grid-column: 1 / -1; margin: 0; padding: 3px 5px; color: var(--ac-muted); font-size: 12px; line-height: 1.5; }
.model-source-field { display: grid; gap: 4px; min-width: 0; color: var(--ac-muted); font-size: 12px; }
.model-source-field :is(select, input) {
  width: 100%; min-width: 0; min-height: 34px; padding: 0 7px; border: 1px solid var(--ac-border);
  border-radius: 7px; background: var(--ac-surface); color: var(--ac-ink); font: inherit;
}
.model-source-picker-footer { padding: 4px 0 0; border-top: 1px solid var(--ac-border); }
.model-source-configure { justify-content: flex-start; width: 100%; padding-inline: 8px; border: 1px solid var(--ac-glass-line); background: var(--ac-glass-control); color: var(--ac-ink); font-size: 12px; }
@media (max-width: 760px), (pointer: coarse) {
  .model-source-trigger, .model-source-close, .model-source-configure, .model-source-field :is(select, input) { min-height: 44px; }
  .model-source-close { width: 44px; }
  .model-source-field :is(select, input) { font-size: 16px; }
}
@media (max-width: 360px) {
  .model-source-trigger { gap: 4px; padding-inline: 6px; }
  .model-source-trigger > svg:first-child { display: none; }
}
@media (max-height: 460px) {
  :global(.el-popper.model-source-popover) { max-height: calc(var(--assistant-viewport-height, 100dvh) * .57); }
}
@media (prefers-reduced-motion: reduce) {
  .model-source-trigger:active, .model-source-configure:active { transform: none; }
  :global(.model-source-popover) { transition: none !important; }
}
</style>
