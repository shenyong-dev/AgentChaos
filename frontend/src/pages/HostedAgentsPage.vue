<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { KeyRound, Settings2 } from '@lucide/vue'
import { Plus } from '@element-plus/icons-vue'
import { moduleIcons } from '../icons'
import { ElButton, ElDialog, ElOption, ElSelect } from 'element-plus'
import {
  HOSTED_OPERATORS, HOSTED_MODEL_ID, hostedRequest, saveHostedConnection, supportsHostedTemperature,
  type HostedOverview, type HostedVersion, type ModelOperator,
} from '../api/hostedAgents'
import '../hosted.css'

const data = ref<HostedOverview>(), apiKey = ref(''), extraModel = ref(''), added = ref<string[]>([])
const busy = ref(false), error = ref(''), notice = ref(''), revokeOpen = ref(false)
const editing = ref<number>(), name = ref(''), prompt = ref(''), model = ref('')
const operator = ref('deepseek')
const temperature = ref(0.2), maxOutput = ref(512)
const operators = computed(() => {
  const rows = new Map<string, ModelOperator>(HOSTED_OPERATORS.map(item => [item.id, item]))
  for (const item of data.value?.operators ?? []) rows.set(item.id, { ...rows.get(item.id), ...item })
  return [...rows.values()]
})
const currentOperator = computed(() => operators.value.find(item => item.id === operator.value)
  ?? HOSTED_OPERATORS[0])
const operatorName = (id?: string | null) => operators.value.find(item => item.id === id)?.label ?? id ?? ''
const catalogModels = computed(() => {
  const seen = new Set<string>()
  return [...(data.value?.connection.models ?? []), ...added.value].filter(item => {
    if (seen.has(item)) return false
    seen.add(item)
    return true
  })
})
const canPublish = computed(() => !!data.value?.vault_ready && !!data.value?.connection.connected &&
  !!name.value.trim() && !!prompt.value.trim() && HOSTED_MODEL_ID.test(model.value))
const canSave = computed(() => !!apiKey.value.trim() && !!data.value?.vault_ready)
const adjustableTemperature = computed(() => supportsHostedTemperature(data.value?.connection.provider ?? 'deepseek', model.value))

async function refresh() {
  data.value = await hostedRequest<HostedOverview>()
  operator.value = data.value.connection.provider || 'deepseek'
  if (!catalogModels.value.includes(model.value)) model.value = catalogModels.value[0] ?? model.value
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
  const result = await saveHostedConnection(provider, apiKey.value, current.connection.generation)
  apiKey.value = ''
  if (provider !== current.connection.provider) { added.value = []; model.value = '' }
  current.connection = result
  await refresh()
  notice.value = result.models.length
    ? `已保存，读取到 ${result.models.length} 个模型。`
    : '密钥已保存。请填写模型 ID，发送测试输入时核对模型权限。'
}
const connect = () => act(saveConnection)
const revoke = () => act(async () => {
  if (!data.value) return
  await hostedRequest('/connection/revoke', { expected_generation: data.value.connection.generation })
  revokeOpen.value = false; added.value = []; await refresh(); notice.value = '个人模型连接已撤销。'
})
function resetConnectionForm() {
  apiKey.value = ''; extraModel.value = ''; error.value = ''; notice.value = ''
  operator.value = data.value?.connection.provider || 'deepseek'
}
function addModel() {
  const value = extraModel.value.trim()
  if (!HOSTED_MODEL_ID.test(value)) { error.value = '请填写可用的模型标识。'; return }
  if (!added.value.includes(value)) added.value = [...added.value, value]
  model.value = value
  extraModel.value = ''
}
function resetEditor() {
  editing.value = undefined; name.value = ''; prompt.value = ''; temperature.value = 0.2
  maxOutput.value = 512; model.value = catalogModels.value[0] ?? model.value
}
const edit = (version: HostedVersion) => act(async () => {
  const saved = await hostedRequest<HostedVersion>('/versions/' + version.id)
  editing.value = saved.target_id; name.value = saved.name; prompt.value = saved.system_prompt ?? ''
  model.value = saved.model; temperature.value = saved.temperature ?? 0.2; maxOutput.value = saved.max_output_tokens
  document.getElementById('hosted-name')?.focus()
})
const publish = () => act(async () => {
  if (!canPublish.value || !data.value) return
  const saved = await hostedRequest<HostedVersion>('/versions', {
    target_id: editing.value ?? null, name: name.value.trim(), system_prompt: prompt.value.trim(),
    model: model.value, temperature: temperature.value, max_output_tokens: maxOutput.value,
    expected_generation: data.value.connection.generation,
  })
  resetEditor(); await refresh(); notice.value = `${saved.name} V${saved.version_no} 已发布。`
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
        <span v-if="data?.connection.connected" class="hosted-live"><i aria-hidden="true"></i>{{ data.connection.catalog === 'manual' ? '已保存凭据' : '已读取模型目录' }} · {{ operatorName(data.connection.provider) }} · {{ data.connection.key_suffix }}</span>
      </div>
      <form class="hosted-fields" @submit.prevent="connect">
        <div class="hosted-group">
          <label>提供商
            <ElSelect id="hosted-provider" class="hosted-provider-select" v-model="operator" aria-label="提供商" placeholder="选择提供商" :disabled="busy" :fit-input-width="true" popper-class="hosted-select-dropdown">
              <ElOption v-for="item in operators" :key="item.id" :label="item.label" :value="item.id" />
            </ElSelect>
          </label>
          <label>API 密钥<input v-model="apiKey" type="password" autocomplete="new-password" maxlength="256" :disabled="busy || !data?.vault_ready" placeholder="输入 API 密钥，或留空使用已保存密钥" /></label>
          <details>
            <summary>自定义设置</summary>
            <label>API 地址<input aria-label="API 地址" :value="currentOperator.endpoint ?? currentOperator.origin" readonly tabindex="-1" placeholder="提供商默认" /></label>
          </details>
        </div>
        <div class="hosted-catalog">
          <p v-if="!catalogModels.length" class="hosted-model-empty">{{ data?.connection.catalog === 'manual'
            ? '模型目录不可读取，请填写你在供应商控制台看到的模型 ID。'
            : '保存密钥后读取可用模型，也可直接填写模型 ID。' }}</p>
          <ul v-else class="hosted-model-list">
            <li v-for="item in catalogModels" :key="item"><button type="button" :class="{ 'is-selected': model === item }" @click="model = item">{{ item }}</button></li>
          </ul>
          <div class="hosted-add">
            <input v-model="extraModel" aria-label="模型 ID" maxlength="80" placeholder="模型 ID" :disabled="busy" @keydown.enter.prevent="addModel" />
            <ElButton :icon="Plus" :disabled="busy || !extraModel.trim()" @click="addModel">添加模型</ElButton>
          </div>
        </div>
        <div class="hosted-provider-footer">
          <ElButton :disabled="busy" @click="resetConnectionForm">取消</ElButton>
          <ElButton v-if="data?.connection.connected" :disabled="busy" @click="revokeOpen = true">撤销</ElButton>
          <ElButton type="primary" native-type="submit" :disabled="busy || !canSave">保存连接</ElButton>
        </div>
      </form>
    </section>
    <section class="hosted-card" aria-labelledby="version-editor">
      <div class="hosted-card-heading"><span class="hosted-icon"><Settings2 aria-hidden="true" /></span><div><h2 id="version-editor">{{ editing ? '发布新版本' : '创建 Agent' }}</h2><p>发布后固定提示词、模型和参数。</p></div></div>
      <form class="hosted-fields" @submit.prevent="publish">
        <div class="hosted-columns">
          <label>Agent 名称<input id="hosted-name" v-model="name" maxlength="100" :disabled="busy" placeholder="例如，订单问答" /></label>
          <label>模型
            <ElSelect v-model="model" aria-label="模型" filterable allow-create default-first-option placeholder="选择或填写模型" :disabled="busy || !data?.connection.connected" :fit-input-width="true" popper-class="hosted-select-dropdown">
              <ElOption v-for="item in catalogModels" :key="item" :label="item" :value="item" />
            </ElSelect>
          </label>
        </div>
        <label>系统提示词<textarea v-model="prompt" maxlength="4000" rows="4" :disabled="busy" placeholder="描述 Agent 的角色、任务以及回答要求…" /></label>
        <details class="hosted-disclosure">
          <summary>生成参数</summary>
          <div class="hosted-columns"><label v-if="adjustableTemperature">温度<input v-model.number="temperature" type="number" min="0" max="2" step="0.1" required :disabled="busy" /></label><label>输出 Token 上限<input v-model.number="maxOutput" type="number" min="64" max="2048" step="1" required :disabled="busy" /></label></div>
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
        <div><h3>{{ item.name }} <span class="hosted-badge">V{{ item.version_no }}</span></h3><p>{{ item.model }} · {{ operatorName(item.provider) || currentOperator.label }} · {{ item.runnable ? '可进行测试' : '待连接模型' }}</p></div>
        <div class="hosted-actions">
          <RouterLink class="ac-action" :to="{ path: '/interactive/hosted', query: { version: item.id } }"><component :is="moduleIcons.hostedTest" aria-hidden="true" />对话测试</RouterLink>
          <ElButton :disabled="busy" @click="edit(item)">改为新版本</ElButton>
        </div>
      </article>
    </section>
    <ElDialog v-model="revokeOpen" title="撤销个人模型连接" width="min(92vw, 450px)" append-to-body>
      <p>撤销后，现有版本将暂停新的模型调用。已发出的原请求仍可以查证。</p>
      <template #footer><ElButton @click="revokeOpen = false">取消</ElButton><ElButton type="danger" :loading="busy" @click="revoke">确认撤销</ElButton></template>
    </ElDialog>
  </section>
</template>
