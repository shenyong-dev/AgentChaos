<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { ElButton } from 'element-plus'
import { Braces, ListChecks } from '@lucide/vue'
import { workspace, workspacePost, WorkspaceHttpError } from '../api/workspace'

type Protocol = 'http-json' | 'dify' | 'dify-workflow' | 'agentchaos-http-1'
type AuthType = 'bearer' | 'x-api-key' | 'basic'
type Challenge = { name?: string; value?: string; managed?: boolean; dev_direct?: boolean }
type DifyField = { variable: string; label: string; type: 'text-input' | 'paragraph' | 'number' | 'select' | 'checkbox'; required?: false; max_length?: number; options?: string[] }
type DifyDiscovery = { schema_hash: string } & (
  { status: 'available'; fields: DifyField[] } | { status: 'unavailable'; reason: 'invalid_form' | 'unsupported_field' }
)
type InputValue = string | number | boolean
const DIFY_API_ADDRESS = 'https://api.dify.ai/v1'
const MIN_COST_USD = 0.000001
const MAX_COST_USD = 0.1
const costRange = `${MIN_COST_USD} 至 ${MAX_COST_USD} 美元`
const props = defineProps<{ enabled: boolean; initialProtocol?: Protocol }>()
const emit = defineEmits<{ registered: [id: string, version: number] }>()
const protocol = ref<Protocol>(props.initialProtocol ?? 'http-json')
const protocols: { id: Protocol; name: string }[] = [
  { id: 'http-json', name: '通用 HTTP（JSON）' },
  { id: 'dify', name: 'Dify' },
  { id: 'dify-workflow', name: 'Dify Workflow' },
  { id: 'agentchaos-http-1', name: 'AgentChaos v1' },
]
const endpoint = ref(protocol.value === 'dify' || protocol.value === 'dify-workflow' ? DIFY_API_ADDRESS : ''), name = ref(''), revision = ref('v1'), token = ref('')
const authType = ref<AuthType>('bearer'), authHeader = ref('X-API-Key')
const timeoutSeconds = ref<number>(protocol.value === 'dify' || protocol.value === 'dify-workflow' ? 30 : 15)
const message = ref('message'), workflowMessage = ref('query'), answer = ref('answer'), sessionMode = ref('none')
const sessionField = ref('session_id'), sessionPath = ref('session_id'), historyField = ref('messages')
const retrievalPath = ref(''), documentIdPath = ref('document_id')
const readbackPath = ref(''), readbackIdPath = ref('request_id'), toolFault = ref(false)
const extraBody = ref('')
const paid = ref(protocol.value === 'dify' || protocol.value === 'dify-workflow'), cost = ref<number | string>('')
const proof = ref<Challenge>(), stage = ref<'address' | 'verify'>('address')
const busy = ref(false), error = ref('')
const probeText = ref('你好，请简要介绍一下你的功能。'), probeBusy = ref(false), probeError = ref('')
const probeResult = ref<{ assistant_text: string; latency_ms: number; retrieved_documents: string[] | null; raw_preview: string } | null>(null)
const probePending = ref(false)
let probeRequest: { signature: string; id: string } | undefined
const difySchema = ref<DifyDiscovery>(), discoveryError = ref(''), manualDify = ref(false)
const difyValues = ref<Record<string, InputValue>>({})
const difySection = ref<HTMLFieldSetElement>()
const workflow = computed(() => protocol.value === 'dify-workflow')
const difyFields = computed(() => difySchema.value?.status === 'available' ? difySchema.value.fields.filter(field =>
  field.required !== false && (!workflow.value || field.variable !== workflowMessage.value.trim())) : [])
const workflowTextFields = computed(() => difySchema.value?.status === 'available' ? difySchema.value.fields.filter(field =>
  field.type === 'text-input' || field.type === 'paragraph') : [])
let active = true
const addressInput = ref<HTMLInputElement>()
const difyAddress = computed(() => {
  try {
    const address = new URL(endpoint.value.trim())
    if (address.protocol !== 'https:' || address.port || address.username || address.password) return
    if (address.hostname === 'udify.app' && /^\/(?:agent|chat)\/[^/]+\/?$/.test(address.pathname)) return 'share'
    if (address.hostname === 'api.dify.ai' && /^\/v1(?:\/chat-messages|\/workflows\/run|\/)?$/.test(address.pathname) &&
      !address.search && !address.hash) return 'api'
  } catch {
    // The URL input handles incomplete or invalid addresses.
  }
})
const mapped = computed(() => protocol.value !== 'agentchaos-http-1')
const managedDify = computed(() => (protocol.value === 'dify' || protocol.value === 'dify-workflow') && difyAddress.value === 'api')
const isDify = computed(() => protocol.value === 'dify' || protocol.value === 'dify-workflow')
const showDifySuggestion = computed(() => difyAddress.value === 'share' ||
  (difyAddress.value === 'api' && !isDify.value))
const placeholders: Record<Protocol, string> = {
  'http-json': 'https://agent.example.com/chat（开发环境支持 http://127.0.0.1:8080/chat）',
  'dify': DIFY_API_ADDRESS,
  'dify-workflow': DIFY_API_ADDRESS + '/workflows/run',
  'agentchaos-http-1': 'https://agent.example.com/agentchaos/v1',
}
const costError = computed(() => {
  if (cost.value === '') return ''
  const amount = Number(cost.value)
  if (!(amount >= MIN_COST_USD && amount <= MAX_COST_USD)) return `金额超出范围，请输入 ${costRange}。`
  if (Number(amount.toFixed(6)) !== amount) return `金额最多保留 6 位小数，允许填写 ${costRange}。`
  return ''
})
const canVerify = computed(() => props.enabled && proof.value && name.value.trim() &&
  /^[a-zA-Z0-9._-]{1,64}$/.test(revision.value.trim()) && /^[!-~]{16,512}$/.test(token.value) &&
  (!paid.value || (cost.value !== '' && !costError.value)))
const validWorkflowMessage = computed(() => !workflow.value ||
  (/^[A-Za-z_][A-Za-z0-9_-]{0,63}$/.test(workflowMessage.value.trim()) &&
    (difySchema.value?.status !== 'available' ||
      workflowTextFields.value.some(field => field.variable === workflowMessage.value.trim()))))
const canSubmitDify = computed(() => validWorkflowMessage.value && (manualDify.value ||
  (difySchema.value?.status === 'available' &&
    difyFields.value.every(field => validValue(field, difyValues.value[field.variable])))))
const requestTimeoutMs = 70_000
const submitDisabled = computed(() => busy.value || !props.enabled ||
  (stage.value === 'address' ? !endpoint.value.trim() || difyAddress.value === 'share'
    : !canVerify.value || (isDify.value && !canSubmitDify.value)))
const submitLabel = computed(() => stage.value === 'address'
  ? (managedDify.value ? '继续配置' : '获取域名验证记录')
  : (protocol.value === 'http-json' ? (proof.value?.dev_direct ? '验证并登记' : '验证域名并登记') : '验证并接入'))
defineExpose({ busy, submitDisabled, submitLabel })

watch(protocol, kind => {
  endpoint.value = kind === 'dify' ? DIFY_API_ADDRESS : kind === 'dify-workflow' ? DIFY_API_ADDRESS + '/workflows/run' : ''
  timeoutSeconds.value = kind === 'dify' || kind === 'dify-workflow' ? 30 : 15
  if (kind === 'dify' || kind === 'dify-workflow') {
    paid.value = true
    authType.value = 'bearer'
  }
  if (kind === 'dify-workflow') workflowMessage.value = 'query'
}, { flush: 'sync' })
function resetDifyInputs() {
  difySchema.value = undefined
  manualDify.value = false
  difyValues.value = {}
  discoveryError.value = ''
}
watch([endpoint, protocol], ([, kind], [, prior]) => {
  proof.value = undefined
  token.value = ''
  stage.value = 'address'
  error.value = ''
  resetDifyInputs()
  if (kind === 'dify' || kind === 'dify-workflow' || prior === 'dify' || prior === 'dify-workflow') extraBody.value = ''
}, { flush: 'sync' })
watch(token, (_, prior) => {
  probeRequest = undefined
  probePending.value = false
  probeResult.value = null
  probeError.value = ''
  if (isDify.value && prior) {
    resetDifyInputs()
    extraBody.value = ''
  }
}, { flush: 'sync' })
watch(workspace.authorization, () => {
  token.value = ''
  proof.value = undefined
  stage.value = 'address'
  busy.value = false
  extraBody.value = ''
  error.value = ''
  resetDifyInputs()
}, { flush: 'sync' })
onBeforeUnmount(() => { active = false; token.value = '' })

function useDifyAddress() {
  protocol.value = 'dify'
  endpoint.value = DIFY_API_ADDRESS
  addressInput.value?.focus()
}

function bodyFields() {
  if (!extraBody.value.trim()) return {}
  const parsed: unknown = JSON.parse(extraBody.value, (_key, value: unknown) => {
    if (isDify.value && typeof value === 'number' && !validNumber(value)) {
      throw new Error('请使用有限、可准确表示的 JSON 数字。')
    }
    return value
  })
  if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) throw new Error('附加字段需填写一个 JSON 对象。')
  const fields = parsed as Record<string, unknown>
  if (isDify.value && Object.hasOwn(fields, 'inputs') &&
    (!fields.inputs || typeof fields.inputs !== 'object' || Array.isArray(fields.inputs))) {
    throw new Error('Dify inputs 需填写 JSON 对象。')
  }
  return fields
}
function validNumber(value: unknown): value is number {
  return typeof value === 'number' && Number.isFinite(value) && (!Number.isInteger(value) || Number.isSafeInteger(value))
}
function validValue(field: DifyField, value: unknown): value is InputValue {
  if (field.type === 'checkbox') return typeof value === 'boolean'
  if (field.type === 'number') return validNumber(value)
  if (field.type === 'select') return typeof value === 'string' && field.options?.includes(value) === true
  return typeof value === 'string' && !!value.trim() && Array.from(value).length <= (field.max_length ?? 4096)
}
function guidedInputs() {
  return Object.fromEntries(difyFields.value.flatMap(field => {
    const value = difyValues.value[field.variable]
    return validValue(field, value) ? [[field.variable, value]] : []
  }))
}
function mappings(discovery = false) {
  let fields = discovery ? {} : bodyFields()
  if (isDify.value && !discovery && !manualDify.value && difyFields.value.length) {
    fields = { ...fields, inputs: { ...fields.inputs as Record<string, unknown> | undefined, ...guidedInputs() } }
  }
  return {
    ...(protocol.value === 'http-json' ? {
      message_field: message.value.trim() || null, answer_path: answer.value.trim(),
      session_field: sessionMode.value === 'session' ? sessionField.value.trim() : null,
      session_path: sessionMode.value === 'session' ? sessionPath.value.trim() : null,
      history_field: sessionMode.value === 'history' ? historyField.value.trim() : null,
      retrieval_path: retrievalPath.value.trim() || null,
      document_id_path: documentIdPath.value.trim() || 'document_id',
    } : workflow.value && !discovery ? { message_field: workflowMessage.value.trim() } : {}),
    readback_path: managedDify.value ? null : readbackPath.value.trim() || null,
    readback_id_path: readbackIdPath.value.trim() || 'request_id',
    sandbox_tool_fault: !managedDify.value && toolFault.value,
    body_fields: fields,
  }
}

function connection(discovery = false) {
  return {
    endpoint: endpoint.value.trim(), protocol: protocol.value, name: name.value.trim(), revision: revision.value.trim(),
    access_token: token.value, cost_upper_microusd: paid.value ? Math.round(Number(cost.value) * 1e6) : 0,
    timeout_seconds: Math.max(1, Math.min(60, Math.round(Number(timeoutSeconds.value) || 15))),
    auth_type: authType.value,
    ...(authType.value === 'x-api-key' && authHeader.value.trim() ? { auth_header: authHeader.value.trim() } : {}),
    ...(mapped.value ? { http: mappings(discovery) } : {}),
    ...(!discovery && isDify.value && !manualDify.value && difySchema.value?.status === 'available'
      ? { expected_inputs_hash: difySchema.value.schema_hash } : {}),
  }
}

function useManualInputs(values = guidedInputs()) {
  if (!manualDify.value && Object.keys(values).length) {
    const fields = bodyFields()
    extraBody.value = JSON.stringify({ ...fields, inputs: { ...fields.inputs as Record<string, unknown> | undefined, ...values } }, null, 2)
  }
  manualDify.value = true
}
function switchDifyInputMode() {
  if (manualDify.value) useGuidedInputs()
  else useManualInputs()
  void nextTick(() => difySection.value?.querySelector<HTMLElement>('[data-dify-value]')?.focus())
}
function useGuidedInputs() {
  try {
    const typed = bodyFields().inputs as Record<string, unknown> | undefined
    for (const field of difyFields.value) {
      const value = typed && Object.hasOwn(typed, field.variable) ? typed[field.variable] : undefined
      if (validValue(field, value)) difyValues.value[field.variable] = value
    }
    error.value = ''
    manualDify.value = false
  } catch (e) { error.value = e instanceof SyntaxError ? '请修正 JSON 后再切换到表单。' : (e as Error).message }
}

async function runPreSaveProbe() {
  if (!canVerify.value || busy.value || probeBusy.value || !probeText.value.trim() ||
    (workflow.value && !canSubmitDify.value)) return
  const identity = workspace.authorization.value
  probeBusy.value = true
  probeError.value = ''
  probeResult.value = null
  try {
    const connect = connection(false), text = probeText.value.trim()
    const signature = JSON.stringify([connect, text])
    if (probeRequest?.signature !== signature) probeRequest = { signature, id: crypto.randomUUID() }
    const request = probeRequest
    probePending.value = true
    const res = await workspacePost<{
      status: 'received' | 'pending' | 'unknown'
      diagnostic?: { reason: string }
      assistant_text: string
      latency_ms: number
      retrieved_documents: string[] | null
      raw_preview: string
    }>(
      '/external-agents/self-service/test-turn',
      { connect, request_id: request.id, text },
      identity,
      requestTimeoutMs,
    )
    if (active && workspace.authorization.value === identity && probeRequest === request) {
      if (res.status === 'received') {
        probePending.value = false
        probeResult.value = res
      } else {
        probeError.value = res.diagnostic?.reason ?? (res.status === 'pending'
          ? '探活请求正在处理。' : '探活原回执未查明。')
      }
    }
  } catch (e) {
    if (active && workspace.authorization.value === identity) probeError.value = (e as Error).message
  } finally {
    if (active) probeBusy.value = false
  }
}

async function discoverInputs() {
  if (!isDify.value || !canVerify.value || busy.value) return
  const identity = workspace.authorization.value, address = endpoint.value, credential = token.value, kind = protocol.value
  const current = () => active && workspace.authorization.value === identity && protocol.value === kind &&
    endpoint.value === address && token.value === credential
  busy.value = true; error.value = ''; discoveryError.value = ''
  try {
    const result = await workspacePost<DifyDiscovery>('/external-agents/self-service/dify-inputs', connection(true), identity, requestTimeoutMs)
    if (!current()) return
    if (!result || !/^[a-f0-9]{64}$/.test(result.schema_hash) ||
      (result.status === 'available' ? !Array.isArray(result.fields) : result.status !== 'unavailable')) {
      throw new Error('Invalid input discovery response')
    }
    const previous = guidedInputs()
    difySchema.value = result
    if (result.status === 'available') {
      if (workflow.value && !validWorkflowMessage.value && workflowTextFields.value.length === 1) {
        workflowMessage.value = workflowTextFields.value[0].variable
      }
      difyValues.value = Object.fromEntries(result.fields.map(field => {
        const value = Object.hasOwn(previous, field.variable) ? previous[field.variable] : undefined
        return [field.variable, validValue(field, value) ? value : '']
      }))
    } else useManualInputs(previous)
  } catch (e) {
    if (!current()) return
    useManualInputs()
    difySchema.value = undefined
    discoveryError.value = e instanceof WorkspaceHttpError ? e.message : '暂时无法读取应用配置。'
  } finally {
    if (current()) {
      busy.value = false
      await nextTick()
      if (current()) difySection.value?.querySelector<HTMLElement>('[data-dify-value]')?.focus()
    }
  }
}

async function submit() {
  if (submitDisabled.value) return
  const identity = workspace.authorization.value
  const current = () => active && workspace.authorization.value === identity
  if (managedDify.value && stage.value === 'address') {
    endpoint.value = workflow.value ? DIFY_API_ADDRESS + '/workflows/run' : DIFY_API_ADDRESS
  }
  const address = { endpoint: endpoint.value.trim(), protocol: protocol.value }
  error.value = ''; busy.value = true
  try {
    if (stage.value === 'address') {
      const result = await workspacePost<Challenge>('/external-agents/self-service/challenge', address, identity)
      if (current()) { proof.value = result; stage.value = 'verify' }
    } else if (canVerify.value) {
      const result = await workspacePost<{ registered_id: string; version_id: number }>('/external-agents/self-service/connect', connection(), identity, requestTimeoutMs)
      if (current()) { token.value = ''; emit('registered', result.registered_id, result.version_id) }
    }
  } catch (e) {
    if (current()) error.value = e instanceof SyntaxError
      ? (isDify.value ? 'Dify inputs 的 JSON 格式有误。' : '附加字段的 JSON 格式有误。')
      : (e as Error).message
  } finally {
    if (current()) busy.value = false
  }
}
</script>

<template>
  <form id="external-self-form" class="self-form" @submit.prevent="submit">
    <fieldset class="protocol-picker" :disabled="busy">
      <legend>接入方式</legend>
      <label v-for="option in protocols" :key="option.id">
        <input v-model="protocol" type="radio" name="external-protocol" :value="option.id" />
        <span>{{ option.name }}</span>
      </label>
    </fieldset>
    <label>Agent 服务地址
      <input ref="addressInput" v-model="endpoint" type="url" autocomplete="url" maxlength="420"
        :aria-describedby="showDifySuggestion ? 'dify-address-hint' : undefined"
        :placeholder="placeholders[protocol]" required :disabled="busy" />
    </label>
    <div v-if="showDifySuggestion" class="dify-address-suggestion">
      <p id="dify-address-hint" role="status">{{ difyAddress === 'share'
        ? '这是 Dify 分享页。请使用 Dify API 地址接入。'
        : '这是 Dify Cloud API 地址。选择 Dify 可自动配置回复格式。' }}</p>
      <ElButton size="small" :disabled="busy || !enabled" @click="useDifyAddress">
        {{ protocol === 'dify' ? '使用 Dify API 地址' : '切换到 Dify' }}
      </ElButton>
    </div>
    <template v-if="stage === 'verify' && proof">
      <div v-if="!proof.managed" class="dns-panel" role="region" aria-label="域名验证">
        <p>在域名管理面板添加以下 TXT 记录。</p>
        <label>记录名称<input :value="proof.name" readonly @focus="($event.target as HTMLInputElement).select()" /></label>
        <label>记录值<input :value="proof.value" readonly @focus="($event.target as HTMLInputElement).select()" /></label>
      </div>
      <div class="self-row">
        <label>服务名称<input v-model="name" maxlength="100" :placeholder="mapped ? '例如 售后工单助手' : '与能力卡一致'" required :disabled="busy" /></label>
        <label>服务版本<input v-model="revision" maxlength="64" required :disabled="busy" /></label>
      </div>
      <label>{{ isDify ? 'Dify API 密钥' : '服务访问令牌' }}
        <input v-model="token" type="password" autocomplete="new-password" maxlength="512" required :disabled="busy" />
      </label>
      <fieldset v-if="protocol === 'http-json'" :disabled="busy">
        <legend>请求与回复</legend>
        <div class="self-row">
          <label>消息字段<input v-model="message" maxlength="64" placeholder="message" /></label>
          <label>回复路径<input v-model="answer" maxlength="160" placeholder="data.answer" required /></label>
        </div>
        <label>多轮对话
          <select v-model="sessionMode">
            <option value="none">单轮请求</option><option value="session">沿用服务会话 ID</option><option value="history">随请求发送历史</option>
          </select>
        </label>
        <div v-if="sessionMode === 'session'" class="self-row">
          <label>发送会话字段<input v-model="sessionField" maxlength="64" required /></label>
          <label>返回会话路径<input v-model="sessionPath" maxlength="160" required /></label>
        </div>
        <label v-if="sessionMode === 'history'">历史字段<input v-model="historyField" maxlength="64" required /></label>
      </fieldset>
      <details v-if="mapped && !managedDify" class="quality-disclosure connection-details">
        <summary>{{ isDify ? '业务查证与工具故障' : '检索、业务查证与附加字段' }}</summary>
        <fieldset :disabled="busy" aria-label="证据配置">
          <div v-if="protocol === 'http-json'" class="self-row">
            <label>检索来源列表路径<input v-model="retrievalPath" maxlength="160" placeholder="metadata.documents" /></label>
            <label>文档 ID 路径<input v-model="documentIdPath" maxlength="160" /></label>
          </div>
          <div v-if="!managedDify" class="self-row">
            <label>同站只读接口路径<input v-model="readbackPath" maxlength="240" placeholder="/test/ticket-status" /></label>
            <label>返回的请求 ID 路径<input v-model="readbackIdPath" maxlength="160" /></label>
          </div>
          <label v-if="!managedDify" class="check-line"><input v-model="toolFault" type="checkbox" />测试工具支持接收故障请求</label>
          <p v-if="toolFault && !managedDify"><code>X-AgentChaos-Test-Fault: tool_error</code></p>
          <label v-if="!isDify">附加请求字段<textarea v-model="extraBody" rows="2" maxlength="4096" placeholder='例如 {"inputs":{"language":"zh"}}' /></label>
        </fieldset>
      </details>
      <div class="self-row">
        <label>鉴权方式
          <select v-model="authType" :disabled="busy || isDify">
            <option value="bearer">Bearer Token</option>
            <option value="x-api-key">自定义 API Key Header</option>
            <option value="basic">Basic Auth</option>
          </select>
        </label>
        <label>单次超时（秒）
          <input v-model.number="timeoutSeconds" type="number" min="1" max="60" :disabled="busy" />
        </label>
      </div>
      <label v-if="authType === 'x-api-key'">鉴权 Header 名称
        <input v-model="authHeader" maxlength="64" placeholder="例如 X-API-Key" :disabled="busy" />
      </label>
      <p v-if="proof?.dev_direct" role="status" class="workspace-note">开发直连模式：已跳过公网 DNS TXT 校验，支持本地/内网端口直接调试。</p>
      <div class="self-row">
        <label>服务费用<select v-model="paid" :disabled="busy"><option :value="false">免费</option><option :value="true">由我的外部账户付费</option></select></label>
        <div v-if="paid" class="cost-field" :class="{ 'is-invalid': costError }">
          <label>单次费用上限（美元）
            <input v-model.number="cost" type="number" :min="MIN_COST_USD" :max="MAX_COST_USD" :step="MIN_COST_USD"
              required :disabled="busy" :aria-invalid="Boolean(costError) || undefined" aria-describedby="external-cost-hint" />
          </label>
          <p id="external-cost-hint" class="cost-hint" aria-live="polite">
            {{ costError || `允许填写 ${costRange}。` }}
          </p>
        </div>
      </div>
      <fieldset v-if="isDify" ref="difySection" class="dify-inputs" :disabled="busy">
        <legend>Dify 应用输入</legend>
        <div class="dify-actions">
          <ElButton :disabled="!canVerify || busy" @click="discoverInputs">
            {{ difySchema || discoveryError ? '重新识别字段' : '识别必填字段' }}
          </ElButton>
          <ElButton v-if="!manualDify || difySchema?.status === 'available'" :icon="manualDify ? ListChecks : Braces" @click="switchDifyInputMode">
            {{ manualDify ? '使用字段表单' : '手动填写 inputs' }}
          </ElButton>
        </div>
        <label v-if="workflow">Workflow 消息变量
          <select v-if="workflowTextFields.length" v-model="workflowMessage" required>
            <option value="" disabled>选择接收测试消息的变量</option>
            <option v-for="field in workflowTextFields" :key="field.variable" :value="field.variable">{{ field.label }}（{{ field.variable }}）</option>
          </select>
          <input v-else v-model="workflowMessage" maxlength="64" placeholder="query" required />
        </label>
        <p v-if="workflow && difySchema?.status === 'available' && !workflowTextFields.length" role="status">请在 Dify 工作流添加一个接收测试消息的文本输入变量，再重新识别。</p>
        <p v-if="discoveryError" role="alert">字段识别未完成。{{ discoveryError }}可先填写 JSON，保存时会再次验证密钥。</p>
        <p v-else-if="difySchema?.status === 'unavailable'" role="status">
          {{ difySchema.reason === 'unsupported_field' ? '应用含自动表单暂不支持的必填字段，请手动填写 inputs。'
            : 'Dify 未返回可可靠识别的字段定义，请手动填写 inputs。' }}
        </p>
        <p v-else-if="difySchema?.status === 'available' && !difyFields.length" role="status">{{ workflow ? '其余变量无需填写。' : '应用配置未声明必填字段。' }}</p>
        <p v-else-if="!difySchema && !manualDify">填好服务信息和密钥后，可读取应用的必填字段。</p>
        <template v-if="manualDify">
          <label>手动配置 inputs（JSON）
            <textarea v-model="extraBody" data-dify-value rows="3" maxlength="4096" spellcheck="false"
              placeholder='{"inputs":{"department":"客服"}}' aria-describedby="dify-json-help" />
          </label>
          <p id="dify-json-help">按 Dify 应用的字段要求填写。确认无需传值时可留空。</p>
        </template>
        <template v-else-if="difyFields.length">
          <p role="status">识别到 {{ difyFields.length }} 个必填字段。请填写测试值。</p>
          <label v-for="field in difyFields" :key="field.variable">
            <span class="dify-field-label">{{ field.label }} <code v-if="field.label !== field.variable">{{ field.variable }}</code></span>
            <textarea v-if="field.type === 'paragraph'" :value="difyValues[field.variable] as string"
              @input="difyValues[field.variable] = ($event.target as HTMLTextAreaElement).value" data-dify-value
              rows="2" :maxlength="field.max_length ?? 4096" required />
            <select v-else-if="field.type === 'select'" v-model="difyValues[field.variable]" data-dify-value required>
              <option value="" disabled>请选择</option>
              <option v-for="option in field.options" :key="option" :value="option">{{ option }}</option>
            </select>
            <select v-else-if="field.type === 'checkbox'" v-model="difyValues[field.variable]" data-dify-value required>
              <option value="" disabled>请选择</option><option :value="true">是</option><option :value="false">否</option>
            </select>
            <input v-else-if="field.type === 'number'" v-model.number="difyValues[field.variable]" data-dify-value type="number" step="any" required />
            <input v-else v-model="difyValues[field.variable]" data-dify-value :maxlength="field.max_length ?? 4096" required />
          </label>
        </template>
      </fieldset>
      <details class="quality-disclosure connection-details">
        <summary>保存前即时探活试聊（可选）</summary>
        <div class="probe-body">
          <label>测试消息<input v-model="probeText" maxlength="4000" :disabled="busy || probeBusy" placeholder="输入一条测试消息，检查字段映射与解析结果" /></label>
          <div class="dify-actions">
            <ElButton :loading="probeBusy" :disabled="!canVerify || busy || !probeText.trim() || (workflow && !canSubmitDify)" @click="runPreSaveProbe">{{ probePending ? '查证原探活回执' : '发送探活消息' }}</ElButton>
          </div>
          <p v-if="probeError" role="alert" class="evidence-error">{{ probeError }}</p>
          <div v-if="probeResult" class="probe-result" role="status">
            <div class="probe-result-head"><strong>探活成功</strong><span>{{ probeResult.latency_ms }} ms</span></div>
            <p class="probe-reply">{{ probeResult.assistant_text || '（空回复）' }}</p>
            <p v-if="probeResult.retrieved_documents?.length">命中文档：{{ probeResult.retrieved_documents.join('、') }}</p>
            <details v-if="probeResult.raw_preview" class="quality-disclosure">
              <summary>查看原始响应 JSON</summary>
              <pre tabindex="0">{{ probeResult.raw_preview }}</pre>
            </details>
          </div>
        </div>
      </details>
    </template>
    <p v-if="error" role="alert" class="evidence-error">{{ error }}</p>
  </form>
</template>

<style scoped>
.self-form, .self-form label, .self-form fieldset { display: grid; gap: 8px; min-width: 0; }
.self-form { gap: 16px; }
.self-form label { color: var(--ac-ink); font-size: 13px; font-weight: 500; }
.self-form fieldset { margin: 0; padding: 12px; border: 1px solid var(--ac-border); border-radius: 8px; }
.self-form legend { padding-inline: 6px; font-weight: 600; }
.self-form p { margin: 0; font-size: 13px; color: var(--ac-muted); }
.self-form :is(input:not([type=radio],[type=checkbox]), select, textarea) {
  min-width: 0; width: 100%; box-sizing: border-box; min-height: 40px;
  padding: 7px 10px; border: 1px solid var(--ac-border); border-radius: 8px;
  background: var(--ac-surface); color: var(--ac-text); font: inherit;
}
.self-form :is(input:not([type=radio],[type=checkbox]), select, textarea):focus-visible { outline: none; border-color: var(--ac-link); box-shadow: 0 0 0 3px color-mix(in srgb, var(--ac-link) 18%, transparent); }
.dns-panel, .self-row { display: grid; gap: 10px; }
.dns-panel, .dify-address-suggestion { background: var(--ac-surface-raised); padding: 12px; border-radius: 8px; }
.dify-address-suggestion { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 12px; justify-content: space-between; }
.self-row { grid-template-columns: repeat(2,minmax(0,1fr)); }
.self-form .protocol-picker { display:flex; flex-wrap:wrap; align-items:center; gap: 8px 16px; }
.self-form .protocol-picker label, .self-form .check-line { display: flex; align-items: center; gap:6px; cursor:pointer; min-height:32px; }
.cost-field { display: grid; align-content: start; gap: 6px; min-width: 0; }
.cost-field .cost-hint { font-size: 12px; line-height: 1.5; }
.cost-field.is-invalid :is(.cost-hint, input) { color: var(--ac-danger); }
.self-form .cost-field.is-invalid input { border-color: var(--ac-danger); }
.self-form .cost-field.is-invalid input:focus-visible { outline-color: var(--ac-danger); }
.self-form .connection-details { margin-top: 0; }
.dify-actions { display: flex; flex-wrap: wrap; align-items: center; gap: 6px 10px; }
.dify-actions :deep(.el-button + .el-button) { margin-left: 0; }
.probe-body { display: grid; gap: 10px; }
.probe-result { display: grid; gap: 6px; padding: 10px; border-radius: 8px; border: 1px solid var(--ac-glass-line); background: var(--ac-surface-soft); }
.probe-result-head { display: flex; align-items: center; justify-content: space-between; font-size: 12px; color: var(--ac-ink); }
.probe-reply { margin: 0; color: var(--ac-text); white-space: pre-wrap; }
.probe-result pre { margin: 6px 0 0; max-height: 180px; overflow: auto; font-size: 12px; }
.dify-field-label { overflow-wrap: anywhere; }
.dify-field-label code { color: var(--ac-muted); font-weight: 400; }
.dify-inputs p[role="alert"] { color: var(--ac-danger); }
@media (max-width: 760px) {
  .self-form :is(input:not([type=radio],[type=checkbox]), select, textarea) { min-height: 44px; font-size: 16px; }
  .self-form :is(.protocol-picker label, .check-line), .self-form :deep(.el-button) { min-height: 44px; }
}
@media (max-width: 540px) { .self-row { grid-template-columns: 1fr; } }
</style>
