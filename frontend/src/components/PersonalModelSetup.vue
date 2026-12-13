<script setup lang="ts">
import { computed, onBeforeUnmount, ref, shallowRef, watch } from 'vue'
import { useRouter } from 'vue-router'
import { KeyRound } from '@lucide/vue'
import { ElButton, ElDialog, ElInput, ElOption, ElSelect } from 'element-plus'
import 'element-plus/es/components/input/style/css'
import { HOSTED_MODEL_ID, hostedRequest, PrivateRequestError, saveHostedConnection,
  type HostedOverview, type HostedVersion } from '../api/hostedAgents'
import { session } from '../api/session'
import { notifyModelSourceChanged, personalModelSetupRequest, type PersonalModelSetupRequest } from '../modelSource'
import { agentPages } from '../navigation'

const props = withDefaults(defineProps<{ showTrigger?: boolean }>(), { showTrigger: true })
const router = useRouter()
const overview = ref<HostedOverview>()
const open = ref(false), busy = ref(false), testing = ref(false), error = ref('')
const manageOnly = ref(false), replacingKey = ref(false), note = ref('')
const needsRefresh = ref(false)
const returnToPicker = shallowRef<PersonalModelSetupRequest['onSaved']>()
const operator = ref(''), apiKey = ref(''), customBaseUrl = ref(''), customLabel = ref(''), model = ref('')
const storageKey = `agentchaos.personal-model-prompt.${session.identity.value?.user_id}`
let preferredProvider: string | undefined
let afterClose: (() => void) | undefined
let disposed = false

const active = computed(() => overview.value?.operators.find(item => item.id === operator.value))
const allConnections = computed(() => {
  const list = overview.value?.connections
  if (list && list.length) return list
  return overview.value?.connection ? [overview.value.connection] : []
})
const connection = computed(() => allConnections.value.find(c => c.provider === operator.value))
const connected = computed(() => Boolean(connection.value?.connected))
const showKeyForm = computed(() => manageOnly.value ? !connected.value || replacingKey.value : !testing.value)
const versions = computed(() => overview.value?.versions.filter(version =>
  version.runnable && (version.provider ?? 'deepseek') === operator.value) ?? [])
const models = computed(() => [...new Set([
  ...versions.value.map(version => version.model),
  ...(connection.value?.models ?? []),
])])
const selectedVersion = computed(() => versions.value.find(version => version.model === model.value))
const canSave = computed(() => !!overview.value?.vault_ready && !!active.value && !!apiKey.value.trim()
  && (operator.value !== 'custom' || !!customBaseUrl.value.trim()))
const canTest = computed(() => !!overview.value?.vault_ready && !!connection.value?.connected && HOSTED_MODEL_ID.test(model.value))
const operatorName = computed(() => overview.value?.operators.find(item => item.id === connection.value?.provider)?.label)

function selectDefaultModel() {
  model.value = versions.value[0]?.model ?? (models.value.length === 1 ? models.value[0] : '')
}

function resetCredentialForm() {
  apiKey.value = ''
  customBaseUrl.value = connection.value?.base_url ?? ''
  customLabel.value = connection.value?.label ?? ''
  replacingKey.value = false
}

watch(operator, () => {
  resetCredentialForm()
  selectDefaultModel()
  note.value = ''
})

async function refresh() {
  const result = await hostedRequest<HostedOverview>()
  if (disposed) return
  overview.value = result
  needsRefresh.value = false
  operator.value = result.operators.find(item => item.id === (preferredProvider ?? result.connection.provider))?.id
    ?? result.operators[0]?.id ?? ''
  testing.value = connected.value
  resetCredentialForm()
  selectDefaultModel()
}

async function act(work: () => Promise<void>) {
  if (busy.value) return
  busy.value = true
  error.value = ''
  try { await work() }
  catch (cause) {
    if (disposed || (cause as Error).name === 'AbortError') return
    error.value = (cause as Error).message
    if (cause instanceof PrivateRequestError && cause.code === 'hosted_key_changed') needsRefresh.value = true
  }
  finally { busy.value = false }
}

async function openSettings(request?: PersonalModelSetupRequest) {
  if (busy.value && open.value) return
  preferredProvider = request?.provider || undefined
  manageOnly.value = Boolean(request)
  returnToPicker.value = request?.onSaved
  note.value = ''
  overview.value = undefined
  testing.value = false
  needsRefresh.value = false
  resetCredentialForm()
  open.value = true
  await act(refresh)
}

watch(personalModelSetupRequest, request => {
  if (!request) return
  personalModelSetupRequest.value = undefined
  void openSettings(request)
})

function settingsClosed() {
  resetCredentialForm()
  error.value = ''
  note.value = ''
  returnToPicker.value = undefined
  const resume = afterClose
  afterClose = undefined
  resume?.()
}

function rereadConnection() {
  preferredProvider = operator.value || preferredProvider
  return act(refresh)
}

async function connect() {
  const current = connection.value
  const identity = session.epoch.value
  if (!canSave.value || !overview.value || needsRefresh.value) return
  await act(async () => {
    try {
      const saved = await saveHostedConnection(
        operator.value,
        apiKey.value,
        current?.provider === operator.value ? current.generation : 0,
        operator.value === 'custom'
          ? { base_url: customBaseUrl.value, label: customLabel.value }
          : undefined,
      )
      if (disposed || identity !== session.epoch.value || !overview.value) return
      overview.value = {
        ...overview.value,
        connection: saved,
        connections: [...allConnections.value.filter(item => item.provider !== saved.provider), saved],
      }
      testing.value = true
      resetCredentialForm()
      notifyModelSourceChanged(saved)
      const resume = returnToPicker.value
      if (resume) {
        const { provider, generation } = saved
        afterClose = () => { if (identity === session.epoch.value) resume({ provider, generation }) }
        open.value = false
        return
      }
      selectDefaultModel()
      note.value = '密钥已保存。'
      preferredProvider = saved.provider
      await refresh()
    } finally { apiKey.value = '' }
  })
}

async function beginTest() {
  const activeConn = connection.value
  if (!canTest.value || !activeConn || needsRefresh.value) return
  await act(async () => {
    const version = selectedVersion.value ?? await hostedRequest<HostedVersion>('/quick-test', {
      model: model.value, provider: activeConn.provider, expected_generation: activeConn.generation,
    })
    if (disposed) return
    const failure = await router.push({ path: '/interactive/hosted', query: { version: version.id } })
    if (!failure) open.value = false
  })
}

watch(() => props.showTrigger, async visible => {
  if (!visible || !session.signedInHere.value || open.value) return
  try { if (localStorage.getItem(storageKey)) return }
  catch { /* The dialog can still open when storage is unavailable. */ }
  await act(refresh)
  if (disposed || !props.showTrigger || open.value || !overview.value?.vault_ready || connection.value?.connected) return
  open.value = true
  try { localStorage.setItem(storageKey, 'shown') }
  catch { /* No credential or form field is stored in the browser. */ }
}, { immediate: true })
onBeforeUnmount(() => { disposed = true; apiKey.value = ''; afterClose = undefined })
</script>

<template>
  <button v-if="showTrigger" class="navigation-icon-button personal-model-trigger" type="button" :disabled="busy && !open"
    aria-label="配置个人模型" title="配置个人模型" aria-haspopup="dialog" @click="openSettings()">
    <KeyRound aria-hidden="true" />
  </button>
  <ElDialog v-model="open" title="配置个人模型" class="ac-inspect-dialog personal-model-dialog"
    modal-class="ac-inspect-overlay" width="min(470px, calc(100vw - 28px))" align-center append-to-body
    :close-on-click-modal="false" :close-on-press-escape="!busy" :show-close="!busy" @closed="settingsClosed">
    <div class="personal-model-body" :aria-busy="busy">
      <p v-if="error" class="evidence-error" role="alert">{{ error }}</p>
      <p v-if="manageOnly && note" class="personal-model-success" role="status">{{ note }}</p>
      <p v-if="busy && !overview" role="status">正在读取个人模型连接。</p>
      <p v-else-if="overview && !overview.vault_ready" class="personal-model-note">服务器尚未配置个人密钥加密服务。</p>
      <div v-if="overview?.vault_ready && manageOnly" class="personal-model-fields">
        <label for="personal-model-connection-provider">模型厂商</label>
        <ElSelect id="personal-model-connection-provider" v-model="operator" aria-label="模型厂商" :disabled="busy">
          <ElOption v-for="item in overview.operators" :key="item.id" :label="item.label" :value="item.id" />
        </ElSelect>
      </div>
      <section v-if="overview?.vault_ready && manageOnly && connected && !replacingKey" class="personal-model-connection" aria-label="当前模型连接">
        <div class="personal-model-connection-head">
          <strong>{{ connection?.label || operatorName }}</strong><span class="personal-model-success">已连接</span>
        </div>
        <dl class="personal-model-facts">
          <div v-if="connection?.key_suffix"><dt>密钥尾号</dt><dd>…{{ connection.key_suffix }}</dd></div>
          <div v-if="connection?.base_url"><dt>服务地址</dt><dd>{{ connection.base_url }}</dd></div>
          <div><dt>费用归属</dt><dd>个人厂商账户</dd></div>
        </dl>
        <details v-if="connection?.models.length" class="personal-model-catalog">
          <summary>可用模型（{{ connection.models.length }}）</summary>
          <ul><li v-for="id in connection.models" :key="id">{{ id }}</li></ul>
        </details>
        <p v-else class="personal-model-note">此厂商支持手动填写模型 ID。</p>
      </section>
      <form v-else-if="overview?.vault_ready && showKeyForm" class="personal-model-fields" @submit.prevent="connect">
        <p class="personal-model-note">调用费用由个人厂商账户承担。</p>
        <template v-if="!manageOnly">
          <label for="personal-model-provider">模型厂商</label>
          <ElSelect id="personal-model-provider" v-model="operator" aria-label="模型厂商" :disabled="busy">
            <ElOption v-for="item in overview.operators" :key="item.id" :label="item.label" :value="item.id" />
          </ElSelect>
        </template>
        <small v-if="active && operator !== 'custom'" class="personal-model-endpoint">{{ active.origin }}</small>
        <template v-if="operator === 'custom'">
          <label for="personal-model-base-url">自定义 Base URL</label>
          <ElInput id="personal-model-base-url" v-model="customBaseUrl" :maxlength="255" :disabled="busy"
            aria-label="自定义 Base URL" :placeholder="overview.dev_direct_enabled ? '例如 http://127.0.0.1:11434/v1 或 https://...' : '例如 https://openrouter.ai/api/v1'" />
          <label for="personal-model-label">自定义名称（可选）</label>
          <ElInput id="personal-model-label" v-model="customLabel" :maxlength="64" :disabled="busy"
            aria-label="自定义名称" placeholder="例如 本地 Ollama / OneAPI" />
        </template>
        <label for="personal-model-key">API Key</label>
        <ElInput id="personal-model-key" v-model="apiKey" type="password" autocomplete="new-password"
          :maxlength="256" :spellcheck="false" :disabled="busy" aria-label="个人 API Key" placeholder="粘贴厂商签发的密钥" />
        <p class="personal-model-note">密钥由服务端为当前账号加密保存。保存时会读取厂商的模型目录。</p>
      </form>
      <form v-else-if="overview?.vault_ready && !manageOnly" class="personal-model-fields" @submit.prevent="beginTest">
        <p class="personal-model-note">已连接 {{ operatorName }}。发送测试输入后，调用由个人账户计费。</p>
        <template v-if="allConnections.filter(conn => conn.connected).length > 1">
          <label for="personal-test-provider">测试厂商</label>
          <ElSelect id="personal-test-provider" v-model="operator" aria-label="测试厂商" :disabled="busy">
            <ElOption v-for="conn in allConnections.filter(item => item.connected)" :key="conn.provider"
              :label="conn.label || overview.operators.find(item => item.id === conn.provider)?.label || conn.provider"
              :value="conn.provider" />
          </ElSelect>
        </template>
        <label for="personal-model-id">模型</label>
        <ElSelect id="personal-model-id" v-model="model" aria-label="模型 ID" filterable allow-create
          default-first-option placeholder="选择或填写模型 ID" :disabled="busy">
          <ElOption v-for="item in models" :key="item" :label="item" :value="item" />
        </ElSelect>
        <p v-if="selectedVersion" class="personal-model-note">将使用「{{ selectedVersion.name }}」V{{ selectedVersion.version_no }}。</p>
        <p v-else-if="model" class="personal-model-note">将创建「个人模型测试」Agent，可在测试工作台中复用。</p>
      </form>
    </div>
    <template #footer>
      <div class="personal-model-actions">
        <RouterLink v-if="testing && !manageOnly" :to="agentPages.hosted.path" class="ac-action personal-model-manage" @click="open = false">管理连接</RouterLink>
        <template v-if="manageOnly && connected && !showKeyForm && !needsRefresh">
          <ElButton :disabled="busy" @click="replacingKey = true">更换密钥</ElButton>
          <ElButton type="primary" :disabled="busy" @click="open = false">完成</ElButton>
        </template>
        <template v-else>
          <ElButton :disabled="busy" @click="open = false">{{ manageOnly ? '关闭' : '稍后' }}</ElButton>
          <ElButton v-if="!overview || needsRefresh" :disabled="busy" @click="rereadConnection">重新读取</ElButton>
          <ElButton v-else-if="showKeyForm" type="primary" :disabled="!canSave" :loading="busy" @click="connect">{{ returnToPicker ? '保存并选模型' : '保存密钥' }}</ElButton>
          <ElButton v-else type="primary" :disabled="!canTest" :loading="busy" @click="beginTest">进入测试</ElButton>
        </template>
      </div>
    </template>
  </ElDialog>
</template>

<style scoped>
:global(.el-dialog.ac-inspect-dialog.personal-model-dialog) { display: flex; flex-direction: column; margin: auto; }
:global(.el-dialog.ac-inspect-dialog.personal-model-dialog .el-dialog__body) { min-height: 0; overflow-y: auto; padding-block-start: 14px; }
:global(.personal-model-dialog :is(.el-dialog__header, .el-dialog__footer)) { flex: none; }
.personal-model-trigger svg { width: 17px; height: 17px; }
.personal-model-body, .personal-model-fields { display: grid; gap: 9px; }
.personal-model-fields label { color: var(--ac-ink); font-weight: 600; }
.personal-model-fields :is(.el-input, .el-select) { width: 100%; }
.personal-model-note, .personal-model-endpoint { margin: 0; color: var(--ac-muted); line-height: 1.55; }
.personal-model-endpoint { font-size: 12px; overflow-wrap: anywhere; }
.personal-model-connection {
  display: grid; gap: 9px; padding: 12px; border: 1px solid var(--ac-border); border-radius: 10px; background: var(--ac-surface-soft);
}
.personal-model-connection-head { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; color: var(--ac-ink); }
.personal-model-success {
  width: fit-content; margin: 0; padding: 2px 6px; border-radius: 5px; font-size: 12px;
  color: var(--ac-success); background: color-mix(in srgb, var(--ac-success) 10%, transparent);
}
.personal-model-facts { display: grid; gap: 5px; margin: 0; font-size: 12px; }
.personal-model-facts div { display: flex; justify-content: space-between; align-items: baseline; gap: 8px; }
.personal-model-facts dt { flex: none; color: var(--ac-muted); }
.personal-model-facts dd { margin: 0; color: var(--ac-ink); text-align: end; overflow-wrap: anywhere; }
.personal-model-catalog { border-top: 1px solid var(--ac-border); }
.personal-model-catalog summary { display: list-item; padding-block: 8px; cursor: pointer; color: var(--ac-ink); font-size: 13px; }
.personal-model-catalog ul { display: grid; gap: 6px; max-height: 148px; margin: 0; padding: 0 0 4px 16px; overflow-y: auto; font-size: 12px; overflow-wrap: anywhere; }
.personal-model-actions { display: flex; flex-wrap: wrap; align-items: center; justify-content: end; gap: 8px; }
.personal-model-actions .el-button { margin: 0; }
.personal-model-manage { margin-inline-end: auto; }
@media (max-width: 760px) {
  :global(.el-dialog.ac-inspect-dialog.personal-model-dialog) { margin-block: auto max(12px, env(safe-area-inset-bottom)); }
  .personal-model-fields :deep(input) { font-size: 16px; min-height: 44px; }
  .personal-model-fields :deep(.el-select__wrapper), .personal-model-actions :is(.el-button, a) { min-height: 44px; }
  .personal-model-catalog summary { min-height: 44px; align-content: center; }
  .personal-model-manage { display: inline-flex; align-items: center; }
}
</style>
