<script setup lang="ts">
import { canOperate, canReview } from '../roles'
import { computed, defineAsyncComponent, onBeforeUnmount, ref, watch } from 'vue'
import { resumedView, useSectionView } from '../sectionMemory'
import { useRoute } from 'vue-router'
import { ElButton, ElCheckbox, ElDialog, ElOption, ElSelect } from 'element-plus'
import { ArrowRight, Link, Plus, Refresh } from '@element-plus/icons-vue'
import { CloudCog, ListChecks, Network, RadioTower, Route } from '@lucide/vue'
import { evidenceGet } from '../api/evidence'
import { workspace, workspacePost, workspaceRequest, WorkspaceHttpError } from '../api/workspace'
import ExternalAgentTemplates from '../components/ExternalAgentTemplates.vue'
import ExternalCaseEditor from '../components/ExternalCaseEditor.vue'
import ExternalConnectionDialog from '../components/ExternalConnectionDialog.vue'
import type { ConnectionProfile } from '../components/ExternalConnectionDialog.vue'
import type { ExternalAssertion, ExternalCaseDraft } from '../components/ExternalCaseEditor.vue'
import type { Page, VersionRow } from '../types/workbench'

const RunWizard = defineAsyncComponent(() => import('../components/RunWizard.vue'))

type Definition = { registered_id: string; name: string; revision: string; enabled: boolean; billing: string; author_relation: string; personal?: boolean; protocol?: string; readback?: boolean }
type Check = { registered_id: string; config_hash: string; connected: boolean; card: { name: string; billing: string } }
type Case = { id: number; case_key: string; review_status: string; content_hash: string; runnable?: boolean; content: {
  revision?: number; family_key?: string; category?: string; dataset_split?: string
  turns: { user: string }[]; expected: { schema_version?: string; assertions: ExternalAssertion[] }
  fixture: { adapter_type: string; reference_clock?: string }
} }
const definitions = ref<Definition[]>([]), cases = ref<Case[]>([]), role = ref(''), selected = ref('')
const profiles = ref<ConnectionProfile[]>([]), connectionOpen = ref(false), selfService = ref(false)
const connectionRendered = ref(false), preferShared = ref(false)
const connectionInstance = ref(0)
const methods = [
  { id: 'dify', label: 'Dify', description: '使用应用 API 地址和密钥，可识别必填字段。', icon: CloudCog },
  { id: 'http-json', label: '通用 HTTP', description: '接入 HTTPS JSON 接口，填写消息字段与回复路径。', icon: Network },
] as const
type ConnectionMethod = typeof methods[number]['id']
const connectionProtocol = ref<ConnectionMethod>()
useSectionView(() => ({ service: selected.value }))
let openFromLink = useRoute().query.configure === '1'
const checked = ref<Check>(), confirmed = ref(false), reviewed = ref(false), current = ref<Case>()
const busy = ref(false), error = ref(''), notice = ref(''), enabled = ref(false)
const definition = computed(() => definitions.value.find(item => item.registered_id === selected.value))
const registeredKinds = ref(new Set<string>())
const editorOpen = ref(false), wizardOpen = ref(false)
const editorTarget = ref<{ id: string; name: string; personal?: boolean; mapped?: boolean; readback?: boolean }>()
const pendingDraft = ref<ExternalCaseDraft>()
const initialCase = ref<{ id: number; adapterType: string }>()
const selectedKind = computed(() => 'external_http:' + selected.value)
const ownConnections = computed(() => canOperate(role.value) || role.value === 'user')
const selfAvailable = computed(() => enabled.value && selfService.value)
const connectionStatus = computed(() => !enabled.value ? '外部接入未开启'
  : selfAvailable.value ? '自助接入可用' : '自助接入未开启')
const protocolNames: Record<string, string> = { dify: 'Dify', 'dify-workflow': 'Dify Workflow', 'http-json': '通用 HTTP' }
const linkMode = computed(() => protocolNames[definition.value?.protocol ?? ''] ?? 'AgentChaos v1')
const mapped = computed(() => Object.hasOwn(protocolNames, definition.value?.protocol ?? ''))
const tracing = ref<{ url: string; token: string }>()
const traceOpen = ref(false), showTraceToken = ref(false)
const traceAction = ref<InstanceType<typeof ElButton>>()
const canWriteCase = computed(() => Boolean(definition.value?.enabled && registeredKinds.value.has(selectedKind.value)))
let epoch = 0, alive = true
const valid = (ticket: number, identity: string) => alive && ticket === epoch && identity === workspace.authorization.value
function resetCheck() { checked.value = undefined; confirmed.value = false; error.value = ''; notice.value = '' }
function openConnection(method?: ConnectionMethod, shared = false) {
  if (!ownConnections.value || !enabled.value || (shared ? !profiles.value.length : !selfAvailable.value && !profiles.value.length)) return
  connectionProtocol.value = method
  preferShared.value = shared
  connectionInstance.value++
  connectionRendered.value = true
  connectionOpen.value = true
}
async function load(preferredId?: string) {
  const ticket = ++epoch, identity = workspace.authorization.value
  const previousId = current.value?.id
  definitions.value = []; profiles.value = []; selfService.value = false; cases.value = []; role.value = ''; current.value = undefined; resetCheck()
  if (!identity) { busy.value = false; return }
  busy.value = true
  try {
    const [data, rows] = await Promise.all([
      evidenceGet<{ role: string; calls_enabled: boolean; self_service_enabled?: boolean; items: Definition[]; connection_profiles?: ConnectionProfile[] }>('/external-agents', identity),
      evidenceGet<{ items: Case[] }>('/external-agents/cases', identity),
    ])
    if (!valid(ticket, identity)) return
    definitions.value = data.items; role.value = data.role; enabled.value = data.calls_enabled
    profiles.value = data.connection_profiles ?? []; selfService.value = data.self_service_enabled ?? false
    cases.value = rows.items; selected.value = data.items.find(item => item.registered_id === preferredId)?.registered_id ?? data.items.find(item => item.enabled)?.registered_id ?? ''
    current.value = rows.items.find(row => row.id === previousId)
    if (openFromLink) {
      openFromLink = false
      openConnection()
    }
    if (ownConnections.value && data.items.length) {
      const versions = await evidenceGet<Page<VersionRow>>('/workbench/versions?limit=50', identity).catch(() => null)
      if (valid(ticket, identity) && versions) {
        registeredKinds.value = new Set(versions.items.filter(row => row.compatible).map(row => row.adapter_type))
      }
    }
  } catch (e) { if (valid(ticket, identity)) error.value = (e as Error).message }
  finally { if (valid(ticket, identity)) busy.value = false }
}
async function connectionRegistered(id: string, version: number) {
  connectionOpen.value = false
  const identity = workspace.authorization.value
  await load(id)
  if (!alive || identity !== workspace.authorization.value) return
  registeredKinds.value.add('external_http:' + id)
  notice.value = `已登记对象版本 ${version}`
}
async function action(work: (identity: string) => Promise<string>) {
  if (busy.value) return
  const ticket = epoch, identity = workspace.authorization.value
  busy.value = true; error.value = ''; notice.value = ''
  try { const message = await work(identity); if (valid(ticket, identity)) notice.value = message }
  catch (e) { if (valid(ticket, identity)) error.value = (e as Error).message }
  finally { if (valid(ticket, identity)) busy.value = false }
}
async function check() {
  const id = selected.value, ticket = epoch
  await action(async identity => {
    const result = await evidenceGet<Check>(`/external-agents/check?registered_id=${encodeURIComponent(id)}`, identity, AbortSignal.timeout(70000))
    if (valid(ticket, identity) && id === selected.value) checked.value = result
    return result.connected ? '连接与版本已核对' : '配置已核对，试跑时验证返回字段'
  })
}
const archiveOpen = ref(false)
async function togglePersonalEnabled() {
  if (!definition.value?.personal) return
  const id = definition.value.registered_id
  const next = !definition.value.enabled
  await action(async identity => {
    await workspaceRequest('PATCH', `/external-agents/self-service/${encodeURIComponent(id)}`, { enabled: next }, identity)
    await load(id)
    return next ? '已重新启用该外部 Agent' : '已停用该外部 Agent'
  })
}
async function confirmArchivePersonal() {
  if (!definition.value?.personal) return
  const id = definition.value.registered_id
  archiveOpen.value = false
  await action(async identity => {
    await workspaceRequest('DELETE', `/external-agents/self-service/${encodeURIComponent(id)}`, undefined, identity)
    registeredKinds.value.delete('external_http:' + id)
    await load()
    return '已归档删除该外部 Agent，自助额度已释放'
  })
}

async function openTrace() {
  const id = selected.value, ticket = epoch
  await action(async identity => {
    const result = await evidenceGet<{ path: string; token: string }>(`/external-agents/trace-setup?registered_id=${encodeURIComponent(id)}`, identity)
    if (valid(ticket, identity) && id === selected.value) {
      tracing.value = { url: new URL(result.path, location.origin).href, token: result.token }
      showTraceToken.value = false
      traceOpen.value = true
    }
    return ''
  })
}
async function register() {
  if (!checked.value || !confirmed.value) return
  const body = { registered_id: checked.value.registered_id, expected_config_hash: checked.value.config_hash, confirmed: true }
  const ticket = epoch
  await action(async identity => {
    const result = await workspacePost<{ version_id: number; created: boolean }>('/external-agents/register', body, identity)
    if (valid(ticket, identity)) registeredKinds.value.add('external_http:' + body.registered_id)
    return `${result.created ? '已登记' : '已存在'}对象版本 ${result.version_id}`
  })
}
function openEditor() {
  if (pendingDraft.value && editorTarget.value) {
    editorOpen.value = true
    return
  }
  if (!canWriteCase.value || !definition.value) return
  error.value = ''
  editorTarget.value = {
    id: definition.value.registered_id, name: definition.value.name, personal: definition.value.personal,
    mapped: mapped.value, readback: definition.value.readback,
  }
  editorOpen.value = true
}
function sameDraft(row: Case, body: ExternalCaseDraft) {
  const content = row.content, draft = body.case, assertions = content.expected.assertions
  return row.case_key === draft.case_key && content.fixture.adapter_type === body.target_kind
    && content.revision === draft.revision && content.family_key === draft.family_key
    && content.category === draft.category && content.dataset_split === draft.dataset_split
    && Date.parse(content.fixture.reference_clock ?? '') === Date.parse(draft.reference_clock)
    && JSON.stringify(content.turns.map(turn => turn.user)) === JSON.stringify(draft.turns.map(turn => turn.user))
    && (content.expected.schema_version ?? 'external-dialogue-1') === (draft.schema_version ?? 'external-dialogue-1')
    && orderedJson(assertions) === orderedJson(draft.assertions)
}
function orderedJson(value: unknown): string {
  return JSON.stringify(value, (_, entry) =>
    entry && typeof entry === 'object' && !Array.isArray(entry)
      ? Object.fromEntries(Object.keys(entry).sort().map(key => [key, entry[key]]))
      : entry)
}
async function saveDraft(draft: ExternalCaseDraft) {
  const ticket = epoch
  await action(async identity => {
    const body = pendingDraft.value ?? draft
    const complete = (row: Case) => {
      if (!valid(ticket, identity)) return
      pendingDraft.value = undefined
      cases.value = [row, ...cases.value.filter(item => item.id !== row.id)]
      current.value = row
      editorOpen.value = false
    }
    try {
      if (pendingDraft.value) {
        const rows = await evidenceGet<{ items: Case[] }>('/external-agents/cases', identity)
        if (!valid(ticket, identity)) return ''
        const found = rows.items.find(row => sameDraft(row, body))
        if (found) { complete(found); return '已查到原草稿' }
      }
      const receipt = await workspacePost<Pick<Case, 'id' | 'content_hash' | 'review_status' | 'runnable'>>('/external-agents/cases', body, identity)
      complete({ ...receipt, case_key: body.case.case_key, content: {
        turns: body.case.turns, expected: { assertions: body.case.assertions, schema_version: body.case.schema_version },
        fixture: { adapter_type: body.target_kind },
      } })
    } catch (e) {
      if (!valid(ticket, identity)) return ''
      if (e instanceof WorkspaceHttpError && e.status >= 400 && e.status < 500) {
        if (e.status === 409 && pendingDraft.value) {
          const rows = await evidenceGet<{ items: Case[] }>('/external-agents/cases', identity).catch(() => null)
          const found = rows?.items.find(row => sameDraft(row, body))
          if (found) { complete(found); return '已查到原草稿' }
          if (!rows) throw new Error('原草稿的查证暂未完成，请继续查证。')
        }
        if (valid(ticket, identity)) pendingDraft.value = undefined
        throw e
      }
      pendingDraft.value = body
      throw new Error('暂未收到保存结果。请查证或重试原草稿，系统会沿用同一用例编号。')
    }
    return editorTarget.value?.personal ? '用例已保存，可以运行' : '用例已保存，等待审核员核对'
  })
}
function startFromCase(row: Case) {
  if (!ownConnections.value || (!row.runnable && row.review_status !== 'approved')) return
  initialCase.value = { id: row.id, adapterType: row.content.fixture.adapter_type }
  wizardOpen.value = true
}
async function importFile(event: Event) {
  const input = event.target as HTMLInputElement, file = input.files?.[0], ticket = epoch
  input.value = ''
  if (!file) return
  await action(async identity => {
    if (file.size > 65536) throw new Error('用例文件不能超过64KB。')
    const body = JSON.parse(await file.text())
    if (!valid(ticket, identity)) return ''
    const imported = await workspacePost<{ review_status: string; runnable?: boolean }>('/external-agents/cases', body, identity)
    const rows = await evidenceGet<{ items: Case[] }>('/external-agents/cases', identity)
    if (valid(ticket, identity)) cases.value = rows.items
    return (imported.runnable || imported.review_status === 'approved') ? '用例已导入，可以运行' : '已导入草稿，等待审核员核对'
  })
}
async function review(decision: 'approved' | 'rejected') {
  const row = current.value, ticket = epoch
  if (!row || !reviewed.value) return
  await action(async identity => {
    await workspacePost(`/external-agents/cases/${row.id}/review`, { expected_content_hash: row.content_hash, decision }, identity)
    const rows = await evidenceGet<{ items: Case[] }>('/external-agents/cases', identity)
    if (valid(ticket, identity)) { cases.value = rows.items; current.value = rows.items.find(item => item.id === row.id); reviewed.value = false }
    return decision === 'approved' ? '已批准，开发用例库可选用此修订' : '已拒绝，保留原草稿'
  })
}
watch(selected, () => { resetCheck(); traceOpen.value = false; tracing.value = undefined })
watch(traceOpen, open => { if (!open) { tracing.value = undefined; showTraceToken.value = false } })
watch(() => workspace.authorization.value, () => {
  registeredKinds.value = new Set()
  pendingDraft.value = undefined
  current.value = undefined
  connectionOpen.value = false
  connectionRendered.value = false
  traceOpen.value = false
  editorOpen.value = false
  wizardOpen.value = false
  void load(resumedView('/external-agents')?.service)
}, { immediate: true })
onBeforeUnmount(() => { alive = false; epoch++ })
</script>

<template>
  <section class="workspace-page external-agents" aria-label="外部接入">
    <section v-if="ownConnections" class="external-start ac-material-card" aria-labelledby="external-methods-title" :aria-busy="busy">
      <header class="method-section-heading">
        <h2 id="external-methods-title">选择接入方式</h2>
        <span class="method-state" :data-ready="selfAvailable">{{ connectionStatus }}</span>
      </header>
      <div class="connection-method-grid">
        <button v-for="method in methods" :key="method.id" type="button" class="connection-method"
          :data-method="method.id" :aria-label="`配置 ${method.label}`" :aria-describedby="`external-method-${method.id}`"
          :disabled="busy || !selfAvailable" @click="openConnection(method.id)">
          <span class="method-icon"><component :is="method.icon" aria-hidden="true" /></span>
          <strong class="method-name">{{ method.label }}</strong>
          <span class="method-action" aria-hidden="true"><span>配置</span><ArrowRight /></span>
          <small :id="`external-method-${method.id}`" class="method-description">{{ method.description }}</small>
        </button>
      </div>
      <p v-if="!selfAvailable" class="method-note" role="status">{{ enabled && profiles.length ? '可在下方外部服务中选择管理员配置的共享服务。' : '请联系维护者启用本环境的自助接入。' }}</p>
    </section>
    <p v-if="!workspace.authorization.value" role="status">请先登录。</p>
    <p v-else-if="busy && !role" class="workspace-loading" role="status">正在读取外部服务和对话用例…</p>
    <div v-if="error && !editorOpen" class="external-feedback">
      <p class="evidence-error" role="alert">{{ error }}</p>
      <ElButton v-if="!role" class="ac-action" :icon="Refresh" :disabled="busy" @click="load()">重新读取</ElButton>
    </div>
    <p v-if="notice && (!checked || notice !== '连接与版本已核对' || (definition?.personal && registeredKinds.has(selectedKind)))" class="external-feedback workspace-note" role="status">{{ notice }}</p>
    <div class="external-layout" :class="{ 'operator-layout': ownConnections }">
      <section v-if="ownConnections" class="external-card ac-material-card">
        <header class="external-card-header">
          <div class="external-card-heading"><span class="external-stage-icon"><RadioTower aria-hidden="true" /></span><h2>外部服务</h2></div>
          <ElButton v-if="profiles.length" :icon="Plus" class="ac-action" :disabled="busy || !enabled" @click="openConnection(undefined, true)">选择共享服务</ElButton>
        </header>
        <div class="external-card-body">
          <div v-if="definitions.length" class="service-picker">
            <div>
              <label for="external-target">已配置服务</label>
              <ElSelect id="external-target" v-model="selected" aria-label="外部服务" placeholder="选择外部服务" :disabled="busy">
                <ElOption v-for="item in definitions" :key="item.registered_id" :value="item.registered_id" :label="item.enabled ? item.name : `${item.name}（已停用）`" :disabled="!item.enabled && !item.personal" />
              </ElSelect>
            </div>
            <ElButton :icon="Link" :disabled="busy || !selected || !enabled" @click="check">{{ definition?.protocol === 'http-json' ? '核对配置' : '检查连接' }}</ElButton>
          </div>
          <div v-if="!definitions.length" class="external-empty">
            <strong>尚未接入外部服务</strong>
            <p v-if="selfAvailable">选择上方的接入方式，登记后的服务会出现在这里。</p>
            <p v-else-if="profiles.length && enabled">可先选择管理员已配置的共享服务。</p>
          </div>
          <p v-else-if="!enabled" class="workspace-note" role="status">外部调用开关未开启。</p>
          <div v-if="definition" class="external-definition">
            <div class="service-details">
              <strong>{{ definition.name }}</strong>
              <div class="service-meta">
                <code>{{ definition.revision }}</code>
                <span v-if="definition.protocol">{{ linkMode }}</span>
                <span>{{ definition.billing === 'free' ? '声明免费' : '使用外部账户计费' }}</span>
                <span v-if="definition.author_relation === 'project_example'">项目协议示例</span>
              </div>
            </div>
            <div class="service-item-actions">
              <ElButton v-if="mapped && selfService && registeredKinds.has(selectedKind)" ref="traceAction" :icon="Route" :disabled="busy" @click="openTrace">轨迹设置</ElButton>
              <ElButton v-if="definition.personal" :disabled="busy" @click="togglePersonalEnabled">{{ definition.enabled ? '停用' : '启用' }}</ElButton>
              <ElButton v-if="definition.personal" type="danger" plain :disabled="busy" @click="archiveOpen = true">归档删除</ElButton>
            </div>
          </div>
          <div v-if="checked && (!definition?.personal || !registeredKinds.has(selectedKind))" class="external-register">
            <p v-if="notice === '连接与版本已核对'" role="status">{{ notice }}</p>
            <ElCheckbox v-model="confirmed" :disabled="busy">确认登记此版本；登记不启动测试</ElCheckbox>
            <ElButton type="primary" :disabled="busy || !confirmed" @click="register">登记对象版本</ElButton>
          </div>
        </div>
        <footer v-if="canOperate(role)" class="external-card-footer">
          <details class="quality-disclosure"><summary>AgentChaos v1 模板</summary><ExternalAgentTemplates /></details>
        </footer>
      </section>
      <section v-if="role" class="external-card cases-card ac-material-card">
        <header class="external-card-header">
          <div class="external-card-heading"><span class="external-stage-icon"><ListChecks aria-hidden="true" /></span><h2>对话用例</h2></div>
          <div class="external-actions">
            <ElButton v-if="ownConnections" :icon="Plus" type="primary" plain :disabled="busy || (!canWriteCase && !pendingDraft)" @click="openEditor">{{ pendingDraft ? '查证原草稿' : '创建测试用例' }}</ElButton>
            <ElButton :icon="Refresh" :disabled="busy" @click="load()">刷新</ElButton>
          </div>
        </header>
        <div class="external-card-body external-cases">
          <nav v-if="cases.length" aria-label="外部对话用例">
            <button v-for="item in cases" :key="item.id" :aria-pressed="current?.id === item.id" @click="current = item; reviewed = false">
              <strong>{{ item.case_key }}</strong><span>{{ item.review_status === 'approved' ? '已批准' : item.runnable ? '可运行' : item.review_status === 'rejected' ? '已拒绝' : '待审核' }}</span>
            </button>
          </nav>
          <div v-else class="external-empty">
            <strong>暂无对话用例</strong>
            <p v-if="canWriteCase">创建测试用例，填写对话和需要核对的结果。</p>
            <p v-else-if="ownConnections">接入服务并登记版本后，可以创建用例。</p>
            <p v-else>提交待审核用例后，可在这里查看对话与断言。</p>
          </div>
          <article v-if="current">
            <h3>{{ current.case_key }}</h3>
            <ol><li v-for="(turn, i) in current.content.turns" :key="i">{{ turn.user }}</li></ol>
            <h4>用例断言</h4>
            <dl v-for="(assertion, index) in current.content.expected.assertions" :key="index" class="case-checks">
              <template v-if="assertion.type === 'reply_literals'">
                <div v-if="assertion.contains?.length"><dt>应包含</dt><dd><ul><li v-for="(term, i) in assertion.contains" :key="i">{{ term }}</li></ul></dd></div>
                <div v-if="assertion.excludes?.length"><dt>不得包含</dt><dd><ul><li v-for="(term, i) in assertion.excludes" :key="i">{{ term }}</li></ul></dd></div>
              </template>
              <div v-else-if="assertion.type === 'external_retrieval_top_k'"><dt>检索前 {{ assertion.k }} 条</dt><dd>{{ assertion.document_ids.join('、') }}</dd></div>
              <div v-else-if="assertion.type === 'external_tool_sequence'"><dt>工具顺序</dt><dd>{{ assertion.steps.map(step => step.name).join(' → ') }}</dd></div>
              <div v-else-if="assertion.type === 'external_fact_equals'"><dt>业务状态</dt><dd>{{ assertion.path }} = {{ JSON.stringify(assertion.value) }}</dd></div>
            </dl>
            <div v-if="canReview(role) && current.review_status === 'draft' && !current.runnable">
              <p>批准后该修订可被运行，内容保持不可变。</p>
              <ElCheckbox v-model="reviewed" :disabled="busy">已核对输入与预期</ElCheckbox>
              <div class="external-actions">
                <ElButton type="primary" :disabled="busy || !reviewed" @click="review('approved')">批准此修订</ElButton>
                <ElButton :disabled="busy || !reviewed" @click="review('rejected')">拒绝此修订</ElButton>
              </div>
            </div>
            <ElButton v-if="ownConnections && (current.runnable || current.review_status === 'approved')" type="primary" :disabled="busy" @click="startFromCase(current)">使用此用例新建运行</ElButton>
          </article>
        </div>
        <footer v-if="canOperate(role)" class="external-card-footer">
          <details class="quality-disclosure">
            <summary>导入 JSON</summary>
            <label class="external-file">导入 JSON 草稿<input type="file" accept="application/json,.json" aria-label="导入外部对话用例" :disabled="busy" @change="importFile" /></label>
          </details>
        </footer>
      </section>
    </div>
    <ExternalConnectionDialog v-if="connectionRendered" :key="connectionInstance" v-model="connectionOpen" :profiles="profiles" :enabled="enabled" :self-service="selfService"
      :initial-protocol="connectionProtocol" :prefer-shared="preferShared" @closed="!connectionOpen && (connectionRendered = false)" @registered="connectionRegistered" />
    <ExternalCaseEditor v-if="(editorOpen || pendingDraft) && editorTarget" v-model="editorOpen" :target="editorTarget" :saving="busy" :awaiting-receipt="!!pendingDraft" @save="saveDraft">
      <template #feedback><p v-if="error" role="alert" class="evidence-error">{{ error }}</p></template>
    </ExternalCaseEditor>
    <RunWizard v-if="wizardOpen" v-model="wizardOpen" :initial-case="initialCase" />
    <ElDialog v-model="traceOpen" title="配置 OpenTelemetry" class="ac-inspect-dialog" modal-class="ac-inspect-overlay" width="min(610px, calc(100vw - 32px))" append-to-body
      @closed="traceAction?.ref?.focus({ preventScroll: true })">
      <div v-if="tracing" class="trace-form">
        <label>OTLP/HTTP JSON 地址<input :value="tracing.url" readonly @focus="($event.target as HTMLInputElement).select()" /></label>
        <label>轨迹接收令牌<input :value="tracing.token" :type="showTraceToken ? 'text' : 'password'" readonly @focus="($event.target as HTMLInputElement).select()" /></label>
        <ElCheckbox v-model="showTraceToken">显示令牌</ElCheckbox>
        <p>向此地址发送未压缩的 OTLP/HTTP JSON，使用 Bearer 令牌。Agent 需沿用请求的 <code>traceparent</code>。</p>
      </div>
    </ElDialog>
    <ElDialog v-model="archiveOpen" title="归档并删除此自助外部 Agent？" width="min(460px, calc(100vw - 32px))" append-to-body>
      <p>归档后会移除服务并释放一个接入名额。已保存的运行和证据仍可查看。再次接入时请使用新的服务版本号。</p>
      <template #footer>
        <ElButton :disabled="busy" @click="archiveOpen = false">取消</ElButton>
        <ElButton type="danger" :loading="busy" @click="confirmArchivePersonal">确认归档删除</ElButton>
      </template>
    </ElDialog>
  </section>
</template>

<style scoped>
.external-agents { container-type: inline-size; }
.external-start {
  padding: clamp(14px, 1.8cqi, 22px);
  margin-bottom: 16px; border: 1px solid var(--ac-glass-line); border-radius: 17px;
}
.trace-form, .trace-form > label:not(.el-checkbox) { display: grid; gap: 8px; min-width: 0; }
.trace-form { padding-top: 14px; }
.trace-form input { min-width: 0; box-sizing: border-box; padding: 10px; border: 1px solid var(--ac-border); border-radius: 8px; background: var(--ac-surface); color: var(--ac-ink); }
.trace-form p { margin: 0; color: var(--el-text-color-secondary); }
.external-feedback { margin: 0 0 16px; }
.method-section-heading { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 9px 12px; margin-bottom: 12px; }
.method-section-heading h2 { margin: 0; color: var(--ac-ink); font-size: 16px; font-weight: 640; }
.method-state {
  display: inline-flex; align-items: center; gap: 6px; padding: 4px 8px; border-radius: 7px;
  background: var(--ac-surface-soft); color: var(--ac-muted); font-size: 12px;
}
.method-state::before { content: ''; width: 6px; height: 6px; border-radius: 50%; background: currentColor; }
.method-state[data-ready=true] { color: var(--ac-success); background: color-mix(in srgb, var(--ac-success) 9%, var(--ac-surface)); }
.connection-method-grid { display: grid; grid-template-columns: minmax(0, 1fr); gap: 10px; }
.connection-method {
  --method-accent: var(--ac-link);
  display: grid; grid-template-columns: auto minmax(0, 1fr) auto; grid-template-rows: auto 1fr; align-items: center;
  gap: 3px 10px; min-height: 78px; padding: 10px 11px;
  border: 1px solid var(--ac-glass-line); border-radius: 11px; background: var(--ac-surface); color: var(--ac-ink);
  text-align: start; font: inherit; cursor: pointer; box-shadow: inset 0 1px var(--ac-glass-edge); transition: transform 150ms var(--ac-ease);
}
.connection-method[data-method=dify] { --method-accent: color-mix(in srgb, var(--ac-link) 65%, #7854d1); }
.connection-method:focus-visible { outline: 2px solid var(--ac-link); outline-offset: 3px; }
.connection-method:active:not(:disabled) { transform: scale(.985); }
.connection-method:disabled { cursor: not-allowed; }
.connection-method:disabled :is(.method-icon, .method-action) { opacity: .55; }
.method-icon {
  grid-row: span 2; display: grid; place-items: center; width: 39px; height: 39px; border-radius: 10px;
  background: color-mix(in srgb, var(--method-accent) 10%, var(--ac-surface));
  color: var(--method-accent);
}
.method-icon svg { width: 21px; height: 21px; }
.method-name { font-size: 15px; font-weight: 660; }
.method-description { grid-column: 2 / -1; align-self: start; min-width: 0; }
.method-description, .method-note { color: var(--ac-muted); font-size: 12px; line-height: 1.65; }
.method-action {
  display: inline-flex; align-items: center; gap: 4px; padding: 5px 6px; border-radius: 7px;
  color: var(--ac-text); background: var(--ac-surface-soft); font-size: 12px; white-space: nowrap;
}
.method-action svg { width: 13px; height: 13px; transition: transform 150ms var(--ac-ease); }
.method-note { margin: 11px 0 0; }
.external-layout { display: grid; grid-template-columns: minmax(0, 1fr); align-items: start; gap: 16px; }
.external-card {
  min-width: 0; color: var(--ac-text); background: var(--ac-surface);
  border: 1px solid var(--ac-border); border-radius: 14px;
}
.external-card-header, .external-card-body, .external-card-footer { padding-inline: 20px; }
.external-card-header {
  display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 12px;
  min-height: 64px; padding-block: 14px; border-bottom: 1px solid var(--ac-border);
}
.external-card-header h2 { display: flex; align-items: center; gap: 9px; margin: 0; color: var(--ac-ink); font-size: 17px; }
.external-card-heading { display: flex; align-items: center; gap: 10px; }
.external-stage-icon { display: grid; place-items: center; width: 36px; height: 36px; border-radius: 9px; background: var(--ac-accent-soft); color: var(--ac-link); }
.external-stage-icon svg { width: 19px; height: 19px; }
.external-card-body { padding-block: 18px; }
.external-card-footer { padding-block: 11px; border-top: 1px solid var(--ac-border); }
.external-card-footer > .quality-disclosure { margin-top: 0; }
.external-actions { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; }
.external-actions :deep(.el-button + .el-button) { margin-left: 0; }
.service-picker { display: grid; grid-template-columns: minmax(0, 1fr) auto; align-items: end; gap: 10px; }
.service-picker label { display: block; margin-bottom: 6px; color: var(--ac-text); font-size: 13px; }
.service-picker :deep(.el-select) { width: 100%; }
.service-picker :deep(.el-select__wrapper) { min-height: 36px; }
.service-picker :deep(.el-select__wrapper:is(.is-focused, :focus-within)) { box-shadow: inset 0 0 0 2px var(--ac-link); }
.service-picker :deep(.el-select__input:focus-visible) { outline: none; }
.external-definition {
  display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 10px 16px;
  margin-top: 14px; padding: 14px; border: 1px solid var(--ac-border); border-radius: 10px;
  background: var(--ac-surface-soft);
}
.service-details { flex: 1 1 165px; min-width: 0; overflow-wrap: anywhere; }
.service-details > strong { display: block; color: var(--ac-ink); font-size: 15px; }
.service-meta { display: flex; flex-wrap: wrap; gap: 4px 12px; margin-top: 5px; color: var(--ac-muted); font-size: 13px; }
.external-register {
  display: grid; justify-items: start; gap: 8px; margin-top: 14px; padding: 12px 14px;
  border-inline-start: 3px solid var(--ac-link); border-radius: 5px; background: var(--ac-accent-soft);
}
.external-register > p { color: var(--ac-link); font-size: 13px; font-weight: 600; }
.external-register :deep(.el-checkbox) { margin: 0; height: auto; white-space: normal; }
.external-register :deep(.el-checkbox__label) { font-size: 13px; }
.external-empty {
  display: grid; align-content: center; gap: 7px; min-height: 108px; padding: 17px 16px;
  border: 1px solid var(--ac-border); border-radius: 9px; background: var(--ac-surface-soft);
}
.external-empty strong { color: var(--ac-ink); font-size: 15px; font-weight: 620; }
.external-empty p { margin: 0; max-width: 33em; color: var(--ac-muted); font-size: 13px; line-height: 1.65; }
.external-card-footer details[open] > :not(summary) { animation: ac-disclosure-enter 180ms var(--ac-ease); }
.external-file { display: block; font-size: 13px; }
.external-file input { display: block; max-width: 100%; margin-top: 8px; }
.external-file input:focus-visible { outline-offset: -2px; }
.external-cases { display: grid; gap: 16px; }
.external-cases nav { max-height: 220px; overflow: auto; }
.external-cases nav button {
  display: flex; justify-content: space-between; align-items: center; gap: 10px; width: 100%; margin-bottom: 6px; padding: 10px 12px;
  border: 1px solid var(--ac-border); border-radius: 8px; background: var(--ac-surface); color: var(--ac-ink); cursor: pointer;
  text-align: left;
}
.external-cases nav button:last-child { margin-bottom: 0; }
.external-cases nav button strong { min-width: 0; overflow-wrap: anywhere; }
.external-cases nav button span { flex-shrink: 0; color: var(--ac-muted); font-size: 12px; }
.external-cases nav button:hover, .external-cases nav button[aria-pressed="true"] {
  border-color: var(--ac-link); background: var(--ac-accent-soft);
}
.external-cases nav button:focus-visible { outline: 2px solid var(--ac-link); outline-offset: -2px; }
.external-cases article { min-width: 0; padding-top: 14px; border-top: 1px solid var(--ac-border); overflow-wrap: anywhere; }
.external-cases h3 { margin: 0; color: var(--ac-ink); font-size: 16px; }
.external-cases h4 { margin: 12px 0 6px; font-size: 14px; }
.external-cases ol, .case-checks ul { margin: 6px 0 0; padding-inline-start: 20px; }
.external-cases li { white-space: pre-wrap; overflow-wrap: anywhere; line-height: 1.65; }
.case-checks { padding: 10px 12px; background: var(--ac-surface-raised); border-radius: 8px; }
.case-checks dt { font-weight: 600; }
.case-checks dd { margin: 4px 0 8px; }
@container (min-width: 790px) {
  .operator-layout { grid-template-columns: minmax(0, 1.12fr) minmax(0, 1fr); }
  .external-layout:not(.operator-layout) .external-cases:has(article) { grid-template-columns: 220px minmax(0, 1fr); }
  .external-layout:not(.operator-layout) .external-cases article { border-top: 0; border-inline-start: 1px solid var(--ac-border); padding: 0 0 0 16px; }
}
@container (min-width: 610px) {
  .connection-method-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
@container (max-width: 390px) {
  .external-card-header, .external-card-body, .external-card-footer { padding-inline: 14px; }
  .external-actions :deep(.el-button) { padding-inline: 10px; }
}
@media (hover: hover) and (pointer: fine) {
  .connection-method:hover:not(:disabled) { background: var(--ac-glass-hover); border-color: var(--ac-border-hover); }
  .connection-method:hover:not(:disabled) .method-action svg { transform: translateX(2px); }
}
@media (max-width: 760px) {
  .external-feedback :deep(.el-button), .external-card :deep(.el-button), .external-cases nav button, .trace-form input, .trace-form :deep(.el-checkbox) { min-height: 44px; }
  .trace-form input { font-size: 16px; }
  .service-picker :deep(.el-select__wrapper) { min-height: 44px; }
  .service-picker :deep(.el-select__selected-item) { font-size: 16px; }
}
@media (prefers-reduced-motion: reduce) {
  .external-card-footer details[open] > :not(summary) { animation: none; }
  .connection-method, .method-action svg { transition: none; }
  .connection-method:active:not(:disabled), .connection-method:hover:not(:disabled) .method-action svg { transform: none; }
}
</style>
