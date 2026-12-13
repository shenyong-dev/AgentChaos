<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { KeyRound, Settings2 } from '@lucide/vue'
import { Plus } from '@element-plus/icons-vue'
import { moduleIcons } from '../icons'
import { ElButton, ElDialog, ElOption, ElSelect } from 'element-plus'
import {
  archiveHostedTarget,
  HOSTED_OPERATORS, HOSTED_MODEL_ID, hostedRequest, saveHostedConnection, supportsHostedTemperature,
  type HostedOverview, type HostedVersion, type KnowledgeSnippet, type MockTool, type ModelConnection, type ModelOperator,
} from '../api/hostedAgents'
import { notifyModelSourceChanged } from '../modelSource'
import '../hosted.css'

interface ToolDraft { name: string; description: string; schemaText: string; mockResponseText: string }

const data = ref<HostedOverview>(), apiKey = ref(''), extraModel = ref(''), added = ref<string[]>([])
const customBaseUrl = ref(''), customLabel = ref('')
const busy = ref(false), error = ref(''), notice = ref(''), revokeOpen = ref(false)
const archiveTarget = ref<HostedVersion | null>(null)
const editing = ref<number>(), name = ref(''), prompt = ref(''), model = ref('')
const operator = ref('deepseek'), versionProvider = ref('deepseek')
const temperature = ref(0.2), maxOutput = ref(512)
const snippets = ref<KnowledgeSnippet[]>([])
const toolDrafts = ref<ToolDraft[]>([])

const operators = computed(() => {
  const rows = new Map<string, ModelOperator>(HOSTED_OPERATORS.map(item => [item.id, item]))
  for (const item of data.value?.operators ?? []) rows.set(item.id, { ...rows.get(item.id), ...item })
  return [...rows.values()]
})
const allConnections = computed<ModelConnection[]>(() => {
  const list = data.value?.connections
  if (list && list.length) return list
  return data.value?.connection ? [data.value.connection] : []
})
const connectedList = computed(() => allConnections.value.filter(c => c.connected))
const selectedConnection = computed(() => allConnections.value.find(c => c.provider === operator.value))
const versionConnection = computed(() =>
  allConnections.value.find(c => c.provider === versionProvider.value && c.connected),
)
const currentOperator = computed(() => operators.value.find(item => item.id === operator.value)
  ?? HOSTED_OPERATORS[0]!)
const operatorName = (id?: string | null) => operators.value.find(item => item.id === id)?.label ?? id ?? ''
const connectionLabel = (conn: ModelConnection) =>
  conn.provider === 'custom' && conn.label ? conn.label : operatorName(conn.provider)

const catalogModels = computed(() => {
  const seen = new Set<string>()
  const base = selectedConnection.value?.models ?? []
  return [...base, ...added.value].filter(item => {
    if (seen.has(item)) return false
    seen.add(item)
    return true
  })
})
const versionCatalogModels = computed(() => {
  const seen = new Set<string>()
  const base = versionConnection.value?.models ?? []
  return [...base, ...added.value].filter(item => {
    if (seen.has(item)) return false
    seen.add(item)
    return true
  })
})

const canPublish = computed(() => !!data.value?.vault_ready && !!versionConnection.value?.connected &&
  !!name.value.trim() && !!prompt.value.trim() && HOSTED_MODEL_ID.test(model.value))
const canSave = computed(() => !!apiKey.value.trim() && !!data.value?.vault_ready
  && (operator.value !== 'custom' || !!customBaseUrl.value.trim()))
const adjustableTemperature = computed(() =>
  supportsHostedTemperature(versionConnection.value?.provider ?? 'deepseek', model.value),
)

watch(operator, next => {
  const existing = allConnections.value.find(c => c.provider === next)
  if (next === 'custom') {
    customBaseUrl.value = existing?.base_url ?? ''
    customLabel.value = existing?.label ?? ''
  }
  if (existing?.connected && !editing.value) {
    versionProvider.value = next
    if (existing.models.length && !existing.models.includes(model.value)) {
      model.value = existing.models[0]!
    }
  }
})

async function refresh() {
  data.value = await hostedRequest<HostedOverview>()
  const list = data.value.connections?.length ? data.value.connections : [data.value.connection]
  if (!list.some(c => c.provider === operator.value)) {
    operator.value = data.value.connection.provider || 'deepseek'
  }
  const activeCustom = list.find(c => c.provider === 'custom')
  if (operator.value === 'custom' && activeCustom) {
    customBaseUrl.value = activeCustom.base_url ?? ''
    customLabel.value = activeCustom.label ?? ''
  }
  const connForVer = list.find(c => c.provider === versionProvider.value && c.connected)
    ?? list.find(c => c.connected)
  if (connForVer && !editing.value) versionProvider.value = connForVer.provider
  if (!editing.value && !versionCatalogModels.value.includes(model.value)) {
    model.value = versionCatalogModels.value[0] ?? model.value
  }
}
async function act(work: () => Promise<void>) {
  if (busy.value) return
  busy.value = true; error.value = ''; notice.value = ''
  try { await work() } catch (e) { error.value = (e as Error).message }
  finally { busy.value = false }
}
async function saveConnection() {
  const current = data.value
  if (!apiKey.value.trim() || !current?.vault_ready) return
  const provider = currentOperator.value.id
  const expectedGen = selectedConnection.value?.generation ?? 0
  const result = await saveHostedConnection(
    provider,
    apiKey.value,
    expectedGen,
    provider === 'custom' ? { base_url: customBaseUrl.value, label: customLabel.value } : undefined,
  )
  apiKey.value = ''
  added.value = []
  versionProvider.value = provider
  current.connection = result
  notifyModelSourceChanged(result)
  await refresh()
  if (result.models.length) model.value = result.models[0]!
  notice.value = result.models.length
    ? `已保存，读取到 ${result.models.length} 个模型（${connectionLabel(result)}）。`
    : `已保存 ${connectionLabel(result)} 密钥。请填写模型 ID，发送测试输入时核对模型权限。`
}
const connect = () => act(saveConnection)
const revoke = () => act(async () => {
  const targetConn = selectedConnection.value
  if (!data.value || !targetConn?.connected) return
  await hostedRequest('/connection/revoke', {
    provider: targetConn.provider,
    expected_generation: targetConn.generation,
  })
  revokeOpen.value = false; added.value = []; await refresh()
  notifyModelSourceChanged()
  notice.value = `${connectionLabel(targetConn)} 连接已撤销。`
})
function resetConnectionForm() {
  apiKey.value = ''; extraModel.value = ''; error.value = ''; notice.value = ''
  const existing = selectedConnection.value
  if (operator.value === 'custom') {
    customBaseUrl.value = existing?.base_url ?? ''
    customLabel.value = existing?.label ?? ''
  }
}
function addModel() {
  const value = extraModel.value.trim()
  if (!HOSTED_MODEL_ID.test(value)) { error.value = '请填写可用的模型标识。'; return }
  if (!added.value.includes(value)) added.value = [...added.value, value]
  model.value = value
  extraModel.value = ''
}
function addSnippet() {
  if (snippets.value.length >= 10) return
  let index = 1
  while (snippets.value.some(row => row.id === `kb-${index}`)) index++
  snippets.value = [...snippets.value, { id: `kb-${index}`, title: '', content: '' }]
}
function removeSnippet(index: number) {
  snippets.value = snippets.value.filter((_, i) => i !== index)
}
function addMockTool() {
  if (toolDrafts.value.length >= 8) return
  let index = 1
  while (toolDrafts.value.some(row => row.name === `mock_tool_${index}`)) index++
  toolDrafts.value = [
    ...toolDrafts.value,
    { name: `mock_tool_${index}`, description: '', schemaText: '{"type":"object","properties":{}}', mockResponseText: '{"ok": true}' },
  ]
}
function removeMockTool(index: number) {
  toolDrafts.value = toolDrafts.value.filter((_, i) => i !== index)
}
function resetEditor() {
  editing.value = undefined; name.value = ''; prompt.value = ''; temperature.value = 0.2
  maxOutput.value = 512; snippets.value = []; toolDrafts.value = []
  model.value = versionCatalogModels.value[0] ?? model.value
}
const edit = (version: HostedVersion) => act(async () => {
  const saved = await hostedRequest<HostedVersion>('/versions/' + version.id)
  editing.value = saved.target_id; name.value = saved.name; prompt.value = saved.system_prompt ?? ''
  versionProvider.value = saved.provider ?? 'deepseek'
  model.value = saved.model; temperature.value = saved.temperature ?? 0.2; maxOutput.value = saved.max_output_tokens
  snippets.value = (saved.knowledge_snippets ?? []).map(s => ({ ...s }))
  toolDrafts.value = (saved.mock_tools ?? []).map(t => ({
    name: t.name,
    description: t.description,
    schemaText: JSON.stringify(t.parameters_schema),
    mockResponseText: JSON.stringify(t.mock_response),
  }))
  document.getElementById('hosted-name')?.focus()
})
const publish = () => act(async () => {
  const conn = versionConnection.value
  if (!canPublish.value || !data.value || !conn) return
  const cleanSnippets = snippets.value
    .map(s => ({ id: s.id.trim(), title: s.title.trim(), content: s.content.trim() }))
    .filter(s => s.id || s.title || s.content)
  const parsedTools: MockTool[] = []
  for (const draft of toolDrafts.value) {
    if (!draft.name.trim() && !draft.description.trim()) continue
    let schema: unknown, mockRes: unknown
    try { schema = JSON.parse(draft.schemaText) }
    catch { throw new Error(`Mock 工具「${draft.name || '未命名'}」的参数 JSON 格式有误。`) }
    if (!schema || typeof schema !== 'object' || Array.isArray(schema)) {
      throw new Error('Mock 工具的参数配置需填写 JSON 对象。')
    }
    try { mockRes = JSON.parse(draft.mockResponseText.trim() || '{"ok": true}') }
    catch { throw new Error(`Mock 工具「${draft.name || '未命名'}」的返回 JSON 格式有误。`) }
    parsedTools.push({
      name: draft.name.trim(),
      description: draft.description.trim(),
      parameters_schema: schema as Record<string, unknown>,
      mock_response: mockRes,
    })
  }
  const payload: Record<string, unknown> = {
    target_id: editing.value ?? null,
    name: name.value.trim(),
    system_prompt: prompt.value.trim(),
    model: model.value,
    provider: conn.provider,
    temperature: temperature.value,
    max_output_tokens: maxOutput.value,
    expected_generation: conn.generation,
  }
  if (cleanSnippets.length) payload.knowledge_snippets = cleanSnippets
  if (parsedTools.length) payload.mock_tools = parsedTools
  const saved = await hostedRequest<HostedVersion>('/versions', payload)
  resetEditor(); await refresh(); notice.value = `${saved.name} V${saved.version_no} 已发布。`
})
const confirmArchive = () => act(async () => {
  const target = archiveTarget.value
  if (!target) return
  await archiveHostedTarget(target.target_id)
  archiveTarget.value = null
  await refresh()
  notice.value = `「${target.name}」已归档，历史运行与报告仍可查阅。`
})
onMounted(() => void act(refresh))
</script>

<template>
  <section class="hosted-page" aria-label="自建 Agent" :aria-busy="busy">
    <p v-if="busy && !data" class="hosted-note" role="status">正在读取个人模型连接。</p>
    <p v-else-if="error" class="evidence-error" role="alert">{{ error }} <button v-if="!data" class="ac-action" type="button" :disabled="busy" @click="act(refresh)">重新读取</button></p>
    <p v-if="notice" class="hosted-note" role="status">{{ notice }}</p>
    <div class="hosted-stage">
    <section class="hosted-card hosted-provider" aria-labelledby="provider-title">
      <div class="hosted-card-heading">
        <span class="hosted-icon" aria-hidden="true"><KeyRound /></span>
        <div><h2 id="provider-title">模型连接</h2><p v-if="data && !data.vault_ready">请联系管理员配置个人凭据加密服务。</p></div>
        <span v-if="selectedConnection?.connected" class="hosted-live"><i aria-hidden="true"></i>{{ selectedConnection.catalog === 'manual' ? '已保存凭据' : '已读取模型目录' }} · {{ connectionLabel(selectedConnection) }}<template v-if="selectedConnection.key_suffix"> · {{ selectedConnection.key_suffix }}</template></span>
      </div>
      <div v-if="connectedList.length" class="hosted-conn-pills" role="group" aria-label="已连接的模型厂商">
        <button
          v-for="conn in connectedList"
          :key="conn.provider"
          type="button"
          class="hosted-conn-pill"
          :class="{ 'is-active': operator === conn.provider }"
          @click="operator = conn.provider"
        >
          <i aria-hidden="true"></i>
          <span>{{ connectionLabel(conn) }}</span>
          <small v-if="conn.key_suffix">···{{ conn.key_suffix }}</small>
        </button>
      </div>
      <form class="hosted-fields" @submit.prevent="connect">
        <div class="hosted-group">
          <label>提供商
            <ElSelect id="hosted-provider" class="hosted-provider-select" v-model="operator" aria-label="提供商" placeholder="选择提供商" :disabled="busy" :fit-input-width="true" popper-class="hosted-select-dropdown">
              <ElOption v-for="item in operators" :key="item.id" :label="item.label" :value="item.id" />
            </ElSelect>
          </label>
          <template v-if="operator === 'custom'">
            <label>Base URL
              <input
                v-model="customBaseUrl"
                aria-label="自定义 Base URL"
                maxlength="255"
                :disabled="busy || !data?.vault_ready"
                :placeholder="data?.dev_direct_enabled ? '例如 http://127.0.0.1:11434/v1 或 https://...' : '例如 https://openrouter.ai/api/v1'"
              />
            </label>
            <label>连接名称
              <input
                v-model="customLabel"
                aria-label="自定义连接名称"
                maxlength="64"
                :disabled="busy || !data?.vault_ready"
                placeholder="可选，例如 本地 Ollama / OneAPI"
              />
            </label>
          </template>
          <label>API 密钥<input v-model="apiKey" type="password" autocomplete="new-password" maxlength="256" :disabled="busy || !data?.vault_ready" :placeholder="operator === 'custom' ? '输入密钥（本地 Ollama 可填 ollama）' : '输入 API 密钥，或留空使用已保存密钥'" /></label>
          <details v-if="operator !== 'custom'">
            <summary>自定义设置</summary>
            <label>API 地址<input aria-label="API 地址" :value="currentOperator.endpoint ?? currentOperator.origin" readonly tabindex="-1" placeholder="提供商默认" /></label>
          </details>
        </div>
        <div class="hosted-catalog">
          <p v-if="!catalogModels.length" class="hosted-model-empty">{{ selectedConnection?.catalog === 'manual'
            ? '模型目录不可读取，请填写你在供应商控制台看到的模型 ID。'
            : '保存密钥后读取可用模型，也可直接填写模型 ID。' }}</p>
          <ul v-else class="hosted-model-list">
            <li v-for="item in catalogModels" :key="item"><button type="button" :class="{ 'is-selected': model === item }" @click="model = item; versionProvider = operator">{{ item }}</button></li>
          </ul>
          <div class="hosted-add">
            <input v-model="extraModel" aria-label="模型 ID" maxlength="80" placeholder="模型 ID（如 qwen2.5:7b）" :disabled="busy" @keydown.enter.prevent="addModel" />
            <ElButton :icon="Plus" :disabled="busy || !extraModel.trim()" @click="addModel">添加模型</ElButton>
          </div>
        </div>
        <div class="hosted-provider-footer">
          <ElButton :disabled="busy" @click="resetConnectionForm">取消</ElButton>
          <ElButton v-if="selectedConnection?.connected" :disabled="busy" @click="revokeOpen = true">撤销</ElButton>
          <ElButton type="primary" native-type="submit" :disabled="busy || !canSave">保存连接</ElButton>
        </div>
      </form>
    </section>
    <section class="hosted-card" aria-labelledby="version-editor">
      <div class="hosted-card-heading"><span class="hosted-icon"><Settings2 aria-hidden="true" /></span><div><h2 id="version-editor">{{ editing ? '发布新版本' : '创建 Agent' }}</h2><p>发布后固定提示词、模型、知识片段与 Mock 工具。</p></div></div>
      <form class="hosted-fields" @submit.prevent="publish">
        <div class="hosted-columns">
          <label>Agent 名称<input id="hosted-name" v-model="name" maxlength="100" :disabled="busy" placeholder="例如，订单问答" /></label>
          <label>模型
            <ElSelect v-model="model" aria-label="模型" filterable allow-create default-first-option placeholder="选择或填写模型" :disabled="busy || !versionConnection?.connected" :fit-input-width="true" popper-class="hosted-select-dropdown">
              <ElOption v-for="item in versionCatalogModels" :key="item" :label="item" :value="item" />
            </ElSelect>
          </label>
        </div>
        <label v-if="connectedList.length > 1 || (editing && !versionConnection && connectedList.length)">绑定连接
          <ElSelect v-model="versionProvider" aria-label="绑定连接" :disabled="busy" :fit-input-width="true" popper-class="hosted-select-dropdown">
            <ElOption v-for="conn in connectedList" :key="conn.provider" :label="conn.key_suffix ? `${connectionLabel(conn)} ···${conn.key_suffix}` : connectionLabel(conn)" :value="conn.provider" />
          </ElSelect>
        </label>
        <p v-if="editing && !versionConnection" class="hosted-note" role="status">
          此版本绑定 {{ operatorName(versionProvider) }}。请连接该厂商，或选择一个已连接厂商发布新版本。
        </p>
        <label>系统提示词<textarea v-model="prompt" maxlength="4000" rows="4" :disabled="busy" placeholder="描述 Agent 的角色、任务以及回答要求…" /></label>
        <details class="hosted-disclosure">
          <summary>生成参数</summary>
          <div class="hosted-columns"><label v-if="adjustableTemperature">温度<input v-model.number="temperature" type="number" min="0" max="2" step="0.1" required :disabled="busy" /></label><label>输出 Token 上限<input v-model.number="maxOutput" type="number" min="64" max="2048" step="1" required :disabled="busy" /></label></div>
        </details>
        <details class="hosted-disclosure">
          <summary>轻量知识片段（可选，{{ snippets.length }}/10）</summary>
          <div class="hosted-sub-list">
            <div v-for="(item, idx) in snippets" :key="idx" class="hosted-sub-item">
              <div class="hosted-sub-head">
                <strong>片段 {{ idx + 1 }}</strong>
                <button type="button" class="ac-action" :disabled="busy" @click="removeSnippet(idx)">移除</button>
              </div>
              <div class="hosted-columns">
                <label>标识<input v-model="item.id" maxlength="40" placeholder="例如 kb-refund" :disabled="busy" /></label>
                <label>标题<input v-model="item.title" maxlength="100" placeholder="例如 退款规则" :disabled="busy" /></label>
              </div>
              <label>内容<textarea v-model="item.content" maxlength="2000" rows="2" placeholder="输入政策或参考事实，每条最多 2000 字" :disabled="busy" /></label>
            </div>
            <button type="button" class="ac-action" :disabled="busy || snippets.length >= 10" @click="addSnippet">添加知识片段</button>
          </div>
        </details>
        <details class="hosted-disclosure">
          <summary>Mock 工具定义（可选，{{ toolDrafts.length }}/8）</summary>
          <div class="hosted-sub-list">
            <div v-for="(tool, idx) in toolDrafts" :key="idx" class="hosted-sub-item">
              <div class="hosted-sub-head">
                <strong>工具 {{ idx + 1 }}</strong>
                <button type="button" class="ac-action" :disabled="busy" @click="removeMockTool(idx)">移除</button>
              </div>
              <div class="hosted-columns">
                <label>工具名<input v-model="tool.name" maxlength="64" placeholder="例如 lookup_order" :disabled="busy" /></label>
                <label>功能说明<input v-model="tool.description" maxlength="300" placeholder="查询订单状态" :disabled="busy" /></label>
              </div>
              <label>参数 Schema JSON<textarea v-model="tool.schemaText" maxlength="4096" rows="2" :disabled="busy" /></label>
              <label>模拟返回 JSON<input v-model="tool.mockResponseText" maxlength="4096" placeholder='例如 {"status":"paid"}' :disabled="busy" /></label>
            </div>
            <button type="button" class="ac-action" :disabled="busy || toolDrafts.length >= 8" @click="addMockTool">添加 Mock 工具</button>
          </div>
        </details>
        <div class="hosted-actions">
          <ElButton type="primary" native-type="submit" :disabled="busy || !canPublish">发布版本</ElButton>
          <ElButton v-if="editing" :disabled="busy" @click="resetEditor">取消编辑</ElButton>
        </div>
      </form>
    </section>
    </div>
    <section class="hosted-card hosted-version-list" aria-labelledby="hosted-list">
      <div class="hosted-card-heading"><div><h2 id="hosted-list">已发布版本</h2><p v-if="!data?.versions.length">发布一个版本后即可开始对话测试。</p></div></div>
      <article v-for="item in data?.versions ?? []" :key="item.id" class="hosted-version">
        <div>
          <h3>
            {{ item.name }}
            <span class="hosted-badge">V{{ item.version_no }}</span>
            <span v-if="item.knowledge_count" class="hosted-badge">知识 {{ item.knowledge_count }}</span>
            <span v-if="item.tools_count" class="hosted-badge">工具 {{ item.tools_count }}</span>
          </h3>
          <p>{{ item.model }} · {{ operatorName(item.provider) || currentOperator.label }} · {{ item.runnable ? '可进行测试' : '待连接模型' }}<template v-if="item.base_url"> · {{ item.base_url }}</template></p>
          <p v-if="item.prompt_preview" class="hosted-prompt-preview">{{ item.prompt_preview }}</p>
        </div>
        <div class="hosted-actions">
          <RouterLink class="ac-action" :to="{ path: '/interactive/hosted', query: { version: item.id } }"><component :is="moduleIcons.hostedTest" aria-hidden="true" />对话测试</RouterLink>
          <ElButton :disabled="busy" @click="edit(item)">改为新版本</ElButton>
          <ElButton :disabled="busy" @click="archiveTarget = item">归档</ElButton>
        </div>
      </article>
    </section>
    <ElDialog v-model="revokeOpen" title="撤销个人模型连接" width="min(92vw, 450px)" append-to-body>
      <p>撤销「{{ selectedConnection ? connectionLabel(selectedConnection) : '' }}」后，绑定该厂商的版本将暂停新的模型调用；其他已连接厂商不受影响。</p>
      <template #footer><ElButton @click="revokeOpen = false">取消</ElButton><ElButton type="danger" :loading="busy" @click="revoke">确认撤销</ElButton></template>
    </ElDialog>
    <ElDialog :model-value="Boolean(archiveTarget)" title="归档此自建 Agent？" width="min(92vw, 450px)" append-to-body @close="archiveTarget = null">
      <p>归档「{{ archiveTarget?.name }}」后将不再出现在可用列表中；历史运行、报告和证据记录保持可读。</p>
      <template #footer><ElButton @click="archiveTarget = null">取消</ElButton><ElButton type="danger" :loading="busy" @click="confirmArchive">确认归档</ElButton></template>
    </ElDialog>
  </section>
</template>
