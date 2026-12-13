<script setup lang="ts">
import {computed,onBeforeUnmount,onMounted,reactive,ref,watch} from 'vue'
import {onBeforeRouteLeave,onBeforeRouteUpdate,useRoute,useRouter} from 'vue-router'
import {ElButton,ElDialog,ElDropdown,ElDropdownMenu,ElDropdownItem} from 'element-plus'
import 'element-plus/es/components/dropdown/style/css'
import {ArrowDown,Check} from '@element-plus/icons-vue'
import { moduleIcons } from '../icons'
import InfoHint from '../components/InfoHint.vue'
import InteractivePage from './InteractivePage.vue'
import RefundInteractivePage from './RefundInteractivePage.vue'
import HostedChat from '../components/HostedChat.vue'
import ExternalChat from '../components/ExternalChat.vue'
import {session} from '../api/session'
import '../agent-chat.css'
const route=useRoute(),router=useRouter()
const domainOf=(path:string)=>path.startsWith('/interactive/hosted')?'hosted':path.startsWith('/interactive/external')?'external':path.startsWith('/interactive/refund')?'refund':'booking'
const domain=computed(()=>domainOf(route.path))
const scenarios = {
  booking: { label: '场地预约', hint: '查场地、生成草稿与确认', icon: moduleIcons.booking },
  refund: { label: '模拟订单与退款', hint: '查订单、核对模拟退款', icon: moduleIcons.refund },
}
const picked = computed(() => scenarios[domain.value === 'refund' ? 'refund' : 'booking'])
const defaultPaths = { booking: '/interactive', refund: '/interactive/refund', hosted: '/interactive/hosted', external: '/interactive/external' }
const paths = reactive<Partial<typeof defaultPaths>>({})
const lastScenario = ref<keyof typeof scenarios>('booking')
const platformPath = computed(() => (domain.value === 'hosted' || domain.value === 'external') ? paths[lastScenario.value] ?? defaultPaths[lastScenario.value] : route.fullPath)
const hostedPath = computed(() => domain.value === 'hosted' ? route.fullPath : paths.hosted ?? defaultPaths.hosted)
const externalPath = computed(() => domain.value === 'external' ? route.fullPath : paths.external ?? defaultPaths.external)
const pickerOpen = ref(false)
const picker = ref<InstanceType<typeof ElDropdown>>()
const pickerTrigger = ref<HTMLButtonElement>()
function dismissPicker(event: KeyboardEvent) {
  if (event.key !== 'Escape' || !pickerOpen.value) return
  event.preventDefault()
  event.stopPropagation()
  picker.value?.handleClose()
  pickerTrigger.value?.focus({ preventScroll: true })
}
onMounted(() => document.addEventListener('keydown', dismissPicker, true))
const state=ref({busy:false,dirty:false}),warning=ref(''),confirmOpen=ref(false)
let adoptingPath:string|undefined
function allowAdoption(id:string){adoptingPath='/interactive/refund/'+id}
function allowHosted(path:string){adoptingPath=path}
let resolveSwitch:((value:boolean)=>void)|undefined
async function protect(){
 if(state.value.busy){warning.value='当前操作尚未查明，请先读取原请求回执。';return false}
 if(!state.value.dirty)return true
 resolveSwitch?.(false);confirmOpen.value=true;return await new Promise<boolean>(resolve=>resolveSwitch=resolve)
}
function decide(value:boolean){confirmOpen.value=false;resolveSwitch?.(value);resolveSwitch=undefined}
onBeforeRouteUpdate(async(to,from)=>{
 const internal=to.path===adoptingPath;adoptingPath=undefined
 if(internal)return
 const different=domainOf(to.path)!==domainOf(from.path)
 if(different||(domain.value==='refund'&&to.path!==from.path)||(domain.value==='hosted'&&to.fullPath!==from.fullPath)){
  if(!await protect())return false
  if(different)paths[domain.value]=from.fullPath
  state.value={busy:false,dirty:false}
 }
})
onBeforeRouteLeave(async(_to,from)=>{if(!await protect())return false;paths[domain.value]=from.fullPath;return true})
async function select(value: unknown) {
  if ((value !== 'booking' && value !== 'refund') || value === domain.value) return
  warning.value = ''
  await router.push(paths[value] ?? defaultPaths[value])
}
watch(domain, value => {
  if (value === 'booking' || value === 'refund') lastScenario.value = value
  pickerOpen.value = false; warning.value = ''
}, { immediate: true })
watch(() => state.value.busy, busy => { if (!busy) warning.value = '' })
watch(()=>session.epoch.value,()=>{
 for(const key of Object.keys(defaultPaths) as (keyof typeof defaultPaths)[]) delete paths[key]
 lastScenario.value = domain.value === 'refund' ? 'refund' : 'booking'
 state.value={busy:false,dirty:false};decide(false);warning.value=''
})
onBeforeUnmount(() => {
  document.removeEventListener('keydown', dismissPicker, true)
  resolveSwitch?.(false)
})
</script>
<template>
 <section class="agent-test-page has-floating-assistant">
  <header class="page-heading agent-test-header">
    <div class="agent-test-title"><h1>Agent 测试</h1><InfoHint label="测试对象" text="平台 Agent 包含场地预约和模拟订单与退款。我的 Agent 使用你的个人模型账户。" /></div>
    <div class="agent-test-actions">
      <nav class="agent-test-modes" aria-label="Agent 类别">
        <RouterLink :to="platformPath" :aria-current="domain === 'booking' || domain === 'refund' ? 'page' : undefined">
          <component :is="moduleIcons.platformAgent" aria-hidden="true" />平台 Agent
        </RouterLink>
        <RouterLink :to="hostedPath" :aria-current="domain === 'hosted' ? 'page' : undefined">
          <component :is="moduleIcons.hostedTest" aria-hidden="true" />我的 Agent
        </RouterLink>
        <RouterLink :to="externalPath" :aria-current="domain === 'external' ? 'page' : undefined">
          <component :is="moduleIcons.external" aria-hidden="true" />外部 Agent
        </RouterLink>
      </nav>
      <div v-if="domain === 'booking' || domain === 'refund'" class="agent-test-scenarios">
        <span class="agent-scenario-label">测试场景</span>
        <ElDropdown ref="picker" trigger="click" placement="bottom-start" :show-arrow="false" :offset="8" :hide-timeout="0" popper-class="agent-object-menu" @command="select" @visible-change="pickerOpen = $event">
          <button ref="pickerTrigger" type="button" class="ac-action agent-object-trigger" :class="{ 'is-open': pickerOpen }" :aria-label="`选择测试对象，当前${picked.label}`">
            <span class="agent-object-icon"><component :is="picked.icon" aria-hidden="true" /></span>
            <span>{{ picked.label }}</span><ArrowDown class="agent-object-chevron" aria-hidden="true" />
          </button>
          <template #dropdown>
            <ElDropdownMenu aria-label="测试对象">
              <ElDropdownItem v-for="(option, key) in scenarios" :key="key" :command="key" :aria-label="option.label" :aria-current="key === domain ? 'true' : undefined">
                <span class="agent-object-icon"><component :is="option.icon" aria-hidden="true" /></span>
                <span class="agent-object-label"><strong>{{ option.label }}</strong><small>{{ option.hint }}</small></span>
                <Check v-if="key === domain" class="agent-object-check" aria-hidden="true" />
              </ElDropdownItem>
            </ElDropdownMenu>
          </template>
        </ElDropdown>
      </div>
    </div>
    <RouterLink v-if="session.identity.value?.role !== 'user'" class="ac-action agent-test-environment" to="/environment" aria-label="检查环境" title="检查环境"><component :is="moduleIcons.environment" aria-hidden="true" /><span>检查环境</span></RouterLink>
  </header>
  <p v-if="warning" role="alert" class="evidence-error">{{ warning }}</p>
  <InteractivePage v-if="domain==='booking'" embedded @navigation-state="state=$event" />
  <RefundInteractivePage v-else-if="domain==='refund'" @navigation-state="state=$event" @adopt-session="allowAdoption" />
  <ExternalChat v-else-if="domain==='external'" @navigation-state="state=$event" />
  <HostedChat v-else @navigation-state="state=$event" @adopt-session="allowHosted" />
  <ElDialog v-model="confirmOpen" title="切换并清空未发送输入？" width="min(460px,94vw)" append-to-body :close-on-click-modal="false" @closed="decide(false)"><p>未发送的文字将清空，已保存的对话和业务记录保留。</p><template #footer><ElButton @click="decide(false)">继续编辑</ElButton><ElButton type="primary" @click="decide(true)">清空并继续</ElButton></template></ElDialog>
 </section>
</template>
<style scoped>
.agent-test-page .agent-test-header {
  display: grid; grid-template-columns: auto minmax(0, 1fr) auto; grid-template-areas: 'title filters environment';
  align-items: center; gap: 10px 19px; margin-bottom: 17px;
}
.agent-test-title, .agent-test-actions, .agent-test-scenarios { display: flex; align-items: center; gap: 9px; }
.agent-test-title { grid-area: title; }
.agent-test-actions { grid-area: filters; flex-wrap: wrap; min-width: 0; gap: 8px 15px; }
.agent-test-environment { grid-area: environment; justify-self: end; min-height: 44px; }
.agent-test-title h1 { margin: 0; }
.agent-test-modes {
  display: inline-flex; align-items: center; gap: 4px; padding: 3px;
  border: 1px solid var(--ac-glass-line); border-radius: 13px; background: var(--ac-surface-soft);
}
.agent-test-modes a {
  display: inline-flex; align-items: center; justify-content: center; gap: 7px; min-height: 38px; padding: 5px 12px;
  border: 1px solid transparent; border-radius: 9px; color: var(--ac-text); font-size: 13px;
  font-weight: 600; white-space: nowrap; text-decoration: none; transition: transform 150ms var(--ac-ease);
}
.agent-test-modes a[aria-current=page] {
  color: var(--ac-ink); border-color: var(--ac-glass-line); background: var(--ac-glass-control);
  box-shadow: inset 0 1px var(--ac-glass-edge), 0 1px 4px #1d335412;
}
.agent-test-modes a:hover { color: var(--ac-ink); }
.agent-test-modes a:active { transform: scale(.97); }
.agent-test-modes a:focus-visible { outline: 2px solid var(--ac-link); outline-offset: 1px; }
.agent-test-modes svg { width: 16px; height: 16px; color: var(--ac-link); }
.agent-scenario-label { color: var(--ac-muted); font-size: 12px; white-space: nowrap; }
.agent-test-actions .agent-object-trigger { min-height: 44px; padding: 5px 11px 5px 6px; }
.agent-object-chevron { margin-left: 4px; color: var(--ac-muted); transition: transform 180ms var(--ac-ease); }
.agent-object-trigger.is-open .agent-object-chevron { transform: rotate(180deg); }
@media (max-width: 940px) {
  .agent-test-page .agent-test-header { grid-template-columns: minmax(0, 1fr) auto; grid-template-areas: 'title environment' 'filters filters'; }
}
@media (max-width: 760px) {
  .agent-test-page .agent-test-header { gap: 9px; margin-bottom: 13px; }
  .agent-test-modes a { min-height: 44px; }
  .agent-test-environment span { display: none; }
  .agent-test-environment { min-width: 44px; justify-content: center; padding-inline: 0; }
}
@media (max-width: 540px) {
  .agent-test-modes { width: 100%; flex-wrap: wrap; max-width: 100%; box-sizing: border-box; }
  .agent-test-modes a { flex: 1 1 auto; padding: 5px 8px; font-size: 12px; gap: 4px; }
}
@media (prefers-reduced-motion: reduce) {
  .agent-test-modes a, .agent-object-chevron { transition: none; }
  .agent-test-modes a:active { transform: none; }
}
</style>
