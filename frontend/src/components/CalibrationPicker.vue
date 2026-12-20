<script setup lang="ts">
import { computed, ref, shallowRef } from 'vue'
import { ElButton, ElDialog } from 'element-plus'
import { ArrowLeft, ArrowRight, Check, Document, ChatLineRound } from '@element-plus/icons-vue'
import { scenes, sampleScene, dialogueText, dialogueScope, evidenceTitle, type Scene, type Dataset, type BatchRequest } from '../calibration'
import RunSamplePicker from './RunSamplePicker.vue'

const props = defineProps<{
  preview: () => Promise<Record<Scene, Dataset>>
  create: (request: BatchRequest) => Promise<void>
}>()
const open = ref(false), saving = ref(false), error = ref('')
const real = ref(false), openedRuns = ref(false)
const runs = ref<InstanceType<typeof RunSamplePicker>>()
const previewError = ref('')
const catalog = shallowRef<Record<Scene, Dataset>>()
const scene = ref<Scene>('mixed'), index = ref(0)
const dataset = computed(() => catalog.value?.[scene.value])
const scientific = computed(() => !real.value && scene.value === 'scientific')
const sample = computed(() => dataset.value?.samples[index.value])
const requestIds = new Map<Scene, string>()
let generation = 0

function select(key: Scene) {
  real.value = false
  scene.value = key
  index.value = 0
  error.value = ''
}
async function show(initialScene: Scene = 'mixed') {
  const current = ++generation
  real.value = false
  openedRuns.value = false
  previewError.value = ''
  catalog.value = undefined
  requestIds.clear()
  select(initialScene)
  open.value = true
  try {
    const data = await props.preview()
    if (generation === current) catalog.value = data
  } catch (e) {
    if (generation === current) previewError.value = (e as Error).message
  }
}
async function save() {
  if (saving.value) return
  const key = scene.value
  const requestId = requestIds.get(key) ?? crypto.randomUUID()
  requestIds.set(key, requestId)
  saving.value = true
  error.value = ''
  try {
    if (real.value && runs.value) await props.create(runs.value.request())
    else if (!real.value && dataset.value) await props.create({ request_id: requestId, scene: key, dataset_hash: dataset.value.dataset_hash })
    else return
    open.value = false
  } catch (e) {
    error.value = e instanceof TypeError || e instanceof DOMException
      ? '暂时无法确认创建结果。可在此按原编号重试，或刷新页面核对批次。'
      : (e as Error).message
  } finally { saving.value = false }
}
defineExpose({ show })
</script>

<template>
  <ElDialog v-model="open" title="新建待标注批次" class="execution-control-dialog ac-inspect-dialog"
    modal-class="ac-inspect-overlay" append-to-body destroy-on-close width="min(880px, 95vw)"
    :close-on-click-modal="false" :show-close="!saving" :close-on-press-escape="!saving">
    <div class="picker">
      <div class="sources" role="group" aria-label="样本来源">
        <button class="ac-action" type="button" :aria-pressed="!real && !scientific" :disabled="saving" @click="select(scene === 'scientific' ? 'mixed' : scene)">固定场景</button>
        <button class="ac-action" type="button" :aria-pressed="real" :disabled="saving" @click="real = true; openedRuns = true; error = ''">真实运行</button>
        <button class="ac-action" type="button" :aria-pressed="scientific" :disabled="saving" @click="select('scientific')">科研校准 · 30 条</button>
      </div>
      <RunSamplePicker v-if="openedRuns" v-show="real" ref="runs" :saving="saving" @change="error = ''" />
      <p v-if="!real && !catalog && !previewError" role="status">正在读取样本…</p>
      <p v-if="scientific && catalog && !catalog.scientific" role="alert">当前服务未提供科研样本，请检查服务版本。</p>
      <div v-if="!real && dataset && sample" class="picker-grid">
        <div v-if="scientific" class="science-intro">
          <h3>场地预约 · 独立盲评</h3>
          <p>10 条历史回复和 20 条对照样本，涵盖回复变更与证据缺失。仅用于校准预约裁判。</p>
          <ol>
            <li>审核员独立标注并封存</li>
            <li>操作员确认费用后逐条评价</li>
            <li>审核员复核分歧，通过后返回原执行</li>
          </ol>
          <p v-if="dataset.preflight_notice" role="alert">{{ dataset.preflight_notice }}</p>
        </div>
        <div v-else>
          <h3>选择校准场景</h3>
          <div class="choices" role="group" aria-label="校准场景">
            <button v-for="(option, key) in scenes" :key="key" type="button" :disabled="saving"
              :aria-pressed="scene === key" @click="select(key)">
              <span class="scene-icon"><component :is="option.icon" aria-hidden="true" /></span>
              <span><b>{{ option.name }}</b><small>{{ option.detail }}</small></span>
              <Check v-if="scene === key" aria-hidden="true" />
            </button>
          </div>
        </div>
        <section aria-label="样本预览">
          <div class="preview-bar">
            <h3>样本预览</h3><span v-if="scientific" class="muted">向下滚动查看证据</span>
            <div class="pager">
              <button class="ac-action" type="button" aria-label="上一条样本" :disabled="!index" @click="index--"><ArrowLeft /></button>
              <span>{{ index + 1 }} / {{ dataset.samples.length }}</span>
              <button class="ac-action" type="button" aria-label="下一条样本" :disabled="index === dataset.samples.length - 1" @click="index++"><ArrowRight /></button>
            </div>
          </div>
          <div :key="sample.id" class="sample" aria-live="polite" tabindex="0">
            <strong>{{ scientific ? '场地预约' : sampleScene(sample) }} · {{ sample.id }}</strong>
            <h4><ChatLineRound />用户请求</h4>
            <p>{{ dialogueText(sample.payload.dialogue) }}</p>
            <small v-if="scientific" class="muted">{{ dialogueScope(sample.payload.dialogue_scope) }}</small>
            <h4>待评回答</h4>
            <p>{{ sample.payload.reply }}</p>
            <h4><Document />给定证据</h4>
            <p v-if="!sample.payload.evidence.length" class="muted">仅提供对话与回答，没有附加业务记录。</p>
            <div v-for="item in sample.payload.evidence" :key="item.id">
              <strong v-if="scientific">{{ evidenceTitle(item) }}</strong>
              <p>{{ typeof item.content === 'string' ? item.content : JSON.stringify(item.content, null, 2) }}</p>
            </div>
          </div>
          <div v-if="!scientific" class="jump" role="group" aria-label="按证据预览样本">
            <button v-for="kind in [false, true]" :key="String(kind)" class="ac-action" type="button"
              :aria-pressed="Boolean(sample.payload.evidence.length) === kind"
              @click="index = dataset.samples.findIndex(s => Boolean(s.payload.evidence.length) === kind)">
              {{ kind ? '附业务记录' : '仅对话' }} · {{ dataset.samples.filter(s => Boolean(s.payload.evidence.length) === kind).length }}
            </button>
          </div>
        </section>
      </div>
      <p v-if="scientific" class="muted">创建批次不调用模型。后续最多发起 30 次付费评价，执行时逐次核对授权和额度。</p>
      <p v-else-if="!real && dataset" class="muted">使用编写的固定样本，创建时不调用模型。{{ scene === 'mixed' ? '混合组复用三个单场景组的部分样本。' : '重复创建会使用同一组样本。' }}</p>
      <p v-if="!real && previewError" role="alert">{{ previewError }} <button class="ac-action" @click="show(scene)">重新加载</button></p>
      <p v-if="error" role="alert">{{ error }}</p>
    </div>
    <template #footer>
      <ElButton :disabled="saving" @click="open = false">取消</ElButton>
      <ElButton type="primary" :loading="saving" :disabled="real ? !runs?.ready : !dataset" @click="save">创建批次{{ real ? ' · ' + (runs?.count ?? 0) + ' 条' : dataset ? ' · ' + dataset.samples.length + ' 条' : '' }}</ElButton>
    </template>
  </ElDialog>
</template>

<style scoped>
.picker { color: var(--ac-ink); font-size: 14px; line-height: 1.65; padding-top: 16px; }
.picker :is(h3, h4, p) { margin: 0; }
.sources { display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 14px; }
.sources button { flex: 1 0 auto; min-height: 44px; }
.science-intro { display: grid; gap: 12px; align-content: start; }
.science-intro ol { padding-left: 20px; margin: 0; line-height: 2; }
.sample { max-height: 40vh; overflow: auto; }
.picker h3 { font-size: 16px; }
.picker-grid { display: grid; grid-template-columns: 250px minmax(0,1fr); gap: 24px; }
.choices, .choices button { display: grid; gap: 9px; }
.choices { margin-top: 15px; }
.choices button { grid-template-columns: auto 1fr 18px; align-items: center; border-radius: 12px; border: 1px solid var(--ac-border); color: inherit; background: var(--ac-surface); padding: 14px 12px; text-align: left; cursor: pointer; font: inherit; }
.picker button[aria-pressed=true] { background: var(--ac-glass-hover); border-color: var(--ac-link); box-shadow: inset 0 0 0 1px var(--ac-link); }
.choices button:hover { background: var(--ac-glass-control); }
.choices small, .muted { display: block; color: var(--ac-muted); font-size: 13px; }
.scene-icon { width: 36px; height: 36px; display: grid; place-items: center; border-radius: 10px; background: var(--ac-glass-sky); }
.picker svg { width: 17px; height: 17px; }
.scene-icon svg { width: 21px; height: 21px; }
.preview-bar, .pager, .jump, .sample h4 { display: flex; align-items: center; gap: 8px; }
.preview-bar { justify-content: space-between; margin-bottom: 9px; }
.pager { font-variant-numeric: tabular-nums; font-size: 13px; }
.pager .ac-action { padding: 0; width: 34px; min-height: 32px; }
.sample { background: var(--ac-surface-soft); padding: 15px 18px; border: 1px solid var(--ac-border); border-radius: 12px; min-height: 254px; overflow-wrap: anywhere; }
.sample strong { font-size: 13px; }
.sample h4 { font-size: 12px; color: var(--ac-muted); margin: 13px 0 3px; }
.sample p { white-space: pre-wrap; }
.jump { margin-top: 10px; }
.jump button { flex: 1; font-size: 13px; }
.picker > p.muted, .picker [role=alert] { margin-top: 14px; }
.picker [role=alert] { color: var(--ac-danger); }
@media (max-width: 700px) {
  .picker-grid { grid-template-columns: minmax(0, 1fr); gap: 12px; }
  .choices { grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 6px; margin-top: 8px; }
  .choices button { display: flex; padding: 8px 6px; font-size: 13px; min-height: 48px; gap: 5px; }
  .choices small, .choices button > svg { display: none; }
  .scene-icon { width: 23px; height: 26px; }
  .scene-icon svg { width: 17px; }
  .sample { padding: 12px; min-height: 0; }
  .preview-bar { flex-wrap: wrap; }
  .preview-bar .muted { order: 1; flex-basis: 100%; }
  .pager .ac-action { width: 44px; min-height: 44px; }
  .jump button { padding-inline: 4px; }
}
@media (prefers-reduced-motion: no-preference) {
  .choices button { transition: transform 140ms ease; }
  .choices button:active { transform: scale(.98); }
}
</style>
