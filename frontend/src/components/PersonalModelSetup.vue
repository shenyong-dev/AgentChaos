<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { KeyRound } from '@lucide/vue'
import { ElButton, ElDialog, ElInput, ElOption, ElSelect } from 'element-plus'
import 'element-plus/es/components/input/style/css'
import { HOSTED_MODEL_ID, hostedRequest, PrivateRequestError, saveHostedConnection,
  type HostedOverview, type HostedVersion } from '../api/hostedAgents'
import { session } from '../api/session'
import { agentPages } from '../navigation'

const router = useRouter()
const overview = ref<HostedOverview>()
const open = ref(false), busy = ref(false), testing = ref(false), error = ref('')
const needsRefresh = ref(false)
const operator = ref(''), apiKey = ref(''), model = ref('')
const storageKey = `agentchaos.personal-model-prompt.${session.identity.value?.user_id}`
let disposed = false

const active = computed(() => overview.value?.operators.find(item => item.id === operator.value))
const connection = computed(() => overview.value?.connection)
const versions = computed(() => overview.value?.versions.filter(version => version.runnable) ?? [])
const models = computed(() => [...new Set([
  ...versions.value.map(version => version.model),
  ...(connection.value?.models ?? []),
])])
const selectedVersion = computed(() => versions.value.find(version => version.model === model.value))
const canSave = computed(() => !!overview.value?.vault_ready && !!active.value && !!apiKey.value.trim())
const canTest = computed(() => !!overview.value?.vault_ready && !!connection.value?.connected && HOSTED_MODEL_ID.test(model.value))
const operatorName = computed(() => overview.value?.operators.find(item => item.id === connection.value?.provider)?.label)

function selectDefaultModel() {
  model.value = versions.value[0]?.model ?? (models.value.length === 1 ? models.value[0] : '')
}

async function refresh() {
  const result = await hostedRequest<HostedOverview>()
  if (disposed) return
  overview.value = result
  needsRefresh.value = false
  operator.value = result.operators.find(item => item.id === result.connection.provider)?.id
    ?? result.operators[0]?.id ?? ''
  testing.value = result.connection.connected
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

async function openSettings() {
  open.value = true
  await act(refresh)
}

async function connect() {
  const current = connection.value
  if (!canSave.value || !current || needsRefresh.value) return
  await act(async () => {
    try {
      const saved = await saveHostedConnection(operator.value, apiKey.value, current.generation)
      if (disposed || !overview.value) return
      overview.value = { ...overview.value, connection: saved,
        versions: overview.value.versions.filter(version => version.provider === saved.provider) }
      testing.value = true
      selectDefaultModel()
      await refresh()
    } finally { apiKey.value = '' }
  })
}

async function beginTest() {
  const current = connection.value
  if (!canTest.value || !current || needsRefresh.value) return
  await act(async () => {
    const version = selectedVersion.value ?? await hostedRequest<HostedVersion>('/quick-test', {
      model: model.value, expected_generation: current.generation,
    })
    if (disposed) return
    const failure = await router.push({ path: '/interactive/hosted', query: { version: version.id } })
    if (!failure) open.value = false
  })
}

onMounted(async () => {
  if (!session.signedInHere.value) return
  try { if (localStorage.getItem(storageKey)) return }
  catch { /* The dialog can still open when storage is unavailable. */ }
  await act(refresh)
  if (disposed || open.value || !overview.value?.vault_ready || connection.value?.connected) return
  open.value = true
  try { localStorage.setItem(storageKey, 'shown') }
  catch { /* No credential or form field is stored in the browser. */ }
})
onBeforeUnmount(() => { disposed = true; apiKey.value = '' })
</script>

<template>
  <button class="navigation-icon-button personal-model-trigger" type="button" :disabled="busy && !open"
    aria-label="配置个人模型" title="配置个人模型" aria-haspopup="dialog" @click="openSettings">
    <KeyRound aria-hidden="true" />
  </button>
  <ElDialog v-model="open" title="配置个人模型" class="ac-inspect-dialog personal-model-dialog"
    modal-class="ac-inspect-overlay" width="min(470px, calc(100vw - 28px))" append-to-body
    :close-on-click-modal="false" :close-on-press-escape="!busy" :show-close="!busy" @closed="apiKey = ''; error = ''">
    <div class="personal-model-body" :aria-busy="busy">
      <p v-if="error" class="evidence-error" role="alert">{{ error }}</p>
      <p v-if="busy && !overview" role="status">正在读取个人模型连接。</p>
      <p v-else-if="overview && !overview.vault_ready" class="personal-model-note">服务器尚未配置个人密钥加密服务。</p>
      <form v-else-if="overview && !testing" class="personal-model-fields" @submit.prevent="connect">
        <p class="personal-model-note">使用自己的厂商 API Key 进行测试，费用计入对应厂商账户。</p>
        <label for="personal-model-provider">模型厂商</label>
        <ElSelect id="personal-model-provider" v-model="operator" aria-label="模型厂商" :disabled="busy">
          <ElOption v-for="item in overview.operators" :key="item.id" :label="item.label" :value="item.id" />
        </ElSelect>
        <small v-if="active" class="personal-model-endpoint">{{ active.origin }}</small>
        <label for="personal-model-key">API Key</label>
        <ElInput id="personal-model-key" v-model="apiKey" type="password" autocomplete="new-password"
          :maxlength="256" :spellcheck="false" :disabled="busy" aria-label="个人 API Key" placeholder="粘贴厂商签发的密钥" />
        <p class="personal-model-note">密钥由服务端为当前账号加密保存。保存时会读取厂商的模型目录。</p>
      </form>
      <form v-else-if="overview" class="personal-model-fields" @submit.prevent="beginTest">
        <p class="personal-model-note">已连接 {{ operatorName }}。发送测试输入后，调用由个人账户计费。</p>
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
        <RouterLink v-if="testing" :to="agentPages.hosted.path" class="personal-model-manage" @click="open = false">管理连接</RouterLink>
        <ElButton :disabled="busy" @click="open = false">稍后</ElButton>
        <ElButton v-if="!overview || needsRefresh" :disabled="busy" @click="act(refresh)">重新读取</ElButton>
        <ElButton v-else-if="!testing" type="primary" :disabled="!canSave" :loading="busy" @click="connect">保存密钥</ElButton>
        <ElButton v-else type="primary" :disabled="!canTest" :loading="busy" @click="beginTest">进入测试</ElButton>
      </div>
    </template>
  </ElDialog>
</template>

<style scoped>
.personal-model-trigger svg { width: 17px; height: 17px; }
.personal-model-body, .personal-model-fields { display: grid; gap: 9px; }
.personal-model-fields label { color: var(--ac-ink); font-weight: 600; }
.personal-model-fields :is(.el-input, .el-select) { width: 100%; }
.personal-model-note, .personal-model-endpoint { margin: 0; color: var(--ac-muted); line-height: 1.55; }
.personal-model-endpoint { font-size: 12px; overflow-wrap: anywhere; }
.personal-model-actions { display: flex; flex-wrap: wrap; align-items: center; justify-content: end; gap: 8px; }
.personal-model-actions .el-button { margin: 0; }
.personal-model-manage { margin-inline-end: auto; color: var(--ac-link); padding-block: 8px; }
@media (max-width: 760px) {
  .personal-model-fields :deep(input) { font-size: 16px; min-height: 44px; }
  .personal-model-fields :deep(.el-select__wrapper), .personal-model-actions :is(.el-button, a) { min-height: 44px; }
  .personal-model-manage { display: inline-flex; align-items: center; }
}
</style>
