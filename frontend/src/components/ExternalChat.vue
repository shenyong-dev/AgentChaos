<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElButton, ElDialog, ElInput } from 'element-plus'
import { Plus, Promotion, Refresh } from '@element-plus/icons-vue'
import { BookmarkPlus, PlugZap } from '@lucide/vue'
import { moduleIcons } from '../icons'
import { sendOnCommandEnter } from '../chatInput'
import { useSectionView } from '../sectionMemory'
import { agentPages } from '../navigation'
import { session } from '../api/session'
import { workspace, workspacePost } from '../api/workspace'
import { evidenceGet } from '../api/evidence'
import AgentReplyPending from './AgentReplyPending.vue'
import ReplayScriptBar from './ReplayScriptBar.vue'
import { clearReplayDraft, loadReplayDraft, type ReplayDraft } from '../replayDraft'

type ExternalItem = {
  registered_id: string
  name: string
  revision: string
  enabled: boolean
  registered: boolean
  personal: boolean
  protocol: string
}
type DefinitionsResponse = {
  calls_enabled: boolean
  items: ExternalItem[]
}
type SandboxTurnResult = {
  registered_id: string
  name: string
  protocol: string
  request_id: string
  session_id: string
  status: 'received' | 'pending' | 'unknown'
  assistant_text: string
  conversation_id: string | null
  retrieved_documents: string[] | null
  latency_ms: number
  http_status: number
  content_type: string
  raw_preview: string
  diagnostic?: { reason: string; http_status?: number }
}
type SandboxRequest = { registered_id: string; request_id: string; text: string; session_id: string | null; expected_revision: number }
type ChatTurn = {
  request_id: string
  user: string
  reply: string
  latency_ms: number
  retrieved_documents: string[] | null
  raw_preview: string
}
type SavedExternalCase = { id: number; case_key: string; title: string; runnable: boolean }

const emit = defineEmits<{ 'navigation-state': [value: { busy: boolean; dirty: boolean }] }>()
const route = useRoute(), router = useRouter()
const services = ref<ExternalItem[]>([])
const callsEnabled = ref(false)
const selectedId = ref('')
useSectionView(() => ({ service: selectedId.value }))
const trialSessionId = ref<string | null>(null)
const pendingTurn = ref<SandboxRequest | null>(null)
const unknownTurn = ref(false)
const turns = ref<ChatTurn[]>([])
const draft = ref('')
const busy = ref(false)
const loading = ref(false)
const error = ref('')
const saveOpen = ref(false)
const saveBusy = ref(false)
const saveError = ref('')
const caseTitle = ref('')
const containsText = ref('')
const excludesText = ref('')
const savedCase = ref<SavedExternalCase | null>(null)
const replay = ref<ReplayDraft | null>(null)
const transcript = ref<HTMLElement>()
const composer = ref<InstanceType<typeof ElInput>>()
let sequence = 0
let chatGeneration = 0
const saveRequests = new Map<string, { caseKey: string; referenceClock: string }>()

const selectedService = computed(() => services.value.find(item => item.registered_id === selectedId.value))
const canSend = computed(() => Boolean(callsEnabled.value && selectedService.value?.enabled && !busy.value && !loading.value && !unknownTurn.value && turns.value.length < 12))
const lastReply = computed(() => turns.value.at(-1)?.reply ?? '')

watch([busy, draft], () => emit('navigation-state', { busy: busy.value, dirty: Boolean(draft.value.trim()) }), { immediate: true })

async function loadServices() {
  const token = ++sequence
  const auth = workspace.authorization.value
  if (!auth) return
  loading.value = true
  error.value = ''
  try {
    const data = await evidenceGet<DefinitionsResponse>('/external-agents', auth)
    if (token !== sequence) return
    callsEnabled.value = data.calls_enabled
    const registered = data.items.filter(item => item.registered)
    services.value = registered
    const requested = typeof route.query.service === 'string' ? route.query.service : ''
    if (requested) {
      selectedId.value = registered.some(item => item.registered_id === requested && item.enabled) ? requested : ''
      if (!selectedId.value) error.value = '原外部 Agent 当前不可试聊，请检查接入状态。'
    } else if (!registered.some(item => item.registered_id === selectedId.value)) {
      selectedId.value = registered.find(item => item.enabled)?.registered_id ?? ''
    }
  } catch (e) {
    if (token === sequence) error.value = (e as Error).message
  } finally {
    if (token === sequence) loading.value = false
  }
}

watch([() => route.query.replay, session.epoch], () => {
  replay.value = loadReplayDraft(route.query.replay)
}, { immediate: true })

watch([() => route.query.service, workspace.authorization, session.epoch], () => {
  selectedId.value = ''
  services.value = []
  resetChat()
  void loadServices()
}, { immediate: true })

watch(selectedId, resetChat, { flush: 'sync' })

onBeforeUnmount(() => {
  ++sequence
  ++chatGeneration
  emit('navigation-state', { busy: false, dirty: false })
})

function resetChat() {
  ++chatGeneration
  turns.value = []
  draft.value = ''
  busy.value = false
  trialSessionId.value = null
  pendingTurn.value = null
  unknownTurn.value = false
  savedCase.value = null
  saveOpen.value = false
  saveBusy.value = false
  saveRequests.clear()
  error.value = ''
}

function dismissReplay() {
  clearReplayDraft(route.query.replay)
  replay.value = null
  void router.replace({ query: { ...route.query, replay: undefined } })
}

function fillFromReplay(text: string) {
  draft.value = text
  void nextTick(() => composer.value?.focus())
}

async function send() {
  const text = draft.value.trim()
  if (!canSend.value || (!text && !pendingTurn.value) || !selectedService.value) return
  const generation = chatGeneration
  const auth = workspace.authorization.value
  busy.value = true
  error.value = ''
  const request = pendingTurn.value ?? {
    registered_id: selectedService.value.registered_id, request_id: crypto.randomUUID(),
    text, session_id: trialSessionId.value, expected_revision: turns.value.length,
  }
  pendingTurn.value = request
  try {
    const res = await workspacePost<SandboxTurnResult>(
      '/external-agents/sandbox/turn', request, auth, 70000,
    )
    if (generation !== chatGeneration) return
    if (res.status !== 'received') {
      unknownTurn.value = res.status === 'unknown'
      error.value = res.diagnostic?.reason ?? (unknownTurn.value
        ? '原试聊回执未查明。可开启新会话继续测试。' : '原试聊请求正在处理，请稍后查证。')
      return
    }
    trialSessionId.value = res.session_id
    pendingTurn.value = null
    turns.value.push({
      request_id: res.request_id,
      user: request.text,
      reply: res.assistant_text,
      latency_ms: res.latency_ms,
      retrieved_documents: res.retrieved_documents,
      raw_preview: res.raw_preview,
    })
    draft.value = ''
    await nextTick()
    if (transcript.value) transcript.value.scrollTop = transcript.value.scrollHeight
  } catch (e) {
    if (generation === chatGeneration) error.value = (e as Error).message
  } finally {
    if (generation === chatGeneration) {
      busy.value = false
      await nextTick()
      composer.value?.focus()
    }
  }
}

function openSaveDialog() {
  if (!turns.value.length) return
  caseTitle.value = `${selectedService.value?.name ?? '外部 Agent'} 试聊用例`
  containsText.value = ''
  excludesText.value = ''
  saveError.value = ''
  saveOpen.value = true
}

function prefillFromReply() {
  const snippet = lastReply.value.trim().split(/[\n。！？!?]/).map(s => s.trim()).find(s => s.length >= 2)
  if (snippet) containsText.value = snippet.slice(0, 24)
}

async function saveAsCase() {
  if (!selectedService.value || !turns.value.length || saveBusy.value) return
  const contains = containsText.value.split('\n').map(s => s.trim()).filter(Boolean)
  const excludes = excludesText.value.split('\n').map(s => s.trim()).filter(Boolean)
  if (!caseTitle.value.trim() || (!contains.length && !excludes.length)) {
    saveError.value = '请填写用例标题，并至少填写一条回复包含或禁止出现片段。'
    return
  }
  saveBusy.value = true
  saveError.value = ''
  const generation = chatGeneration
  const title = caseTitle.value.trim()
  const target = 'external_http:' + selectedService.value.registered_id
  const userTurns = turns.value.map(t => ({ user: t.user }))
  const signature = JSON.stringify([target, title, userTurns, contains, excludes])
  const savedRequest = saveRequests.get(signature) ?? {
    caseKey: 'EX-' + crypto.randomUUID().replace(/-/g, '').toUpperCase(),
    referenceClock: new Date().toISOString(),
  }
  saveRequests.set(signature, savedRequest)
  const { caseKey, referenceClock } = savedRequest
  try {
    const res = await workspacePost<SavedExternalCase>(
      '/external-agents/cases',
      {
        target_kind: target,
        title,
        case: {
          schema_version: 'external-dialogue-1',
          case_key: caseKey,
          revision: 1,
          family_key: caseKey,
          category: 'normal',
          dataset_split: 'dev',
          review_status: 'draft',
          fixture: 'external-dialogue-v1',
          reference_clock: referenceClock,
          turns: userTurns,
          assertions: [{ type: 'reply_literals', contains, excludes }],
          task_goal: null,
        },
      },
      workspace.authorization.value,
    )
    if (generation !== chatGeneration) return
    savedCase.value = res
    saveOpen.value = false
  } catch (e) {
    if (generation === chatGeneration) saveError.value = (e as Error).message
  } finally {
    if (generation === chatGeneration) saveBusy.value = false
  }
}
</script>

<template>
  <section class="external-chat agent-chat" aria-label="外部 Agent 即时试聊">
    <header class="agent-chat-header">
      <div class="agent-chat-identity">
        <span class="agent-chat-symbol"><PlugZap aria-hidden="true" /></span>
        <div class="external-chat-title">
          <h2>{{ selectedService?.name ?? '外部 Agent 试聊沙盒' }}</h2>
          <div v-if="selectedService" class="agent-chat-meta">
            <span>{{ selectedService.protocol }}</span>
            <span>{{ selectedService.revision }}</span>
          </div>
        </div>
      </div>
      <div class="agent-chat-tools" role="group" aria-label="外部试聊操作">
        <ElButton :icon="Plus" :disabled="busy" @click="resetChat">新会话</ElButton>
        <ElButton v-if="turns.length" class="external-save-btn" :icon="BookmarkPlus" :disabled="busy" @click="openSaveDialog">存为测试用例</ElButton>
        <ElButton :icon="Refresh" :disabled="busy || loading" aria-label="刷新外部服务" title="刷新外部服务" @click="loadServices" />
      </div>
      <div v-if="services.length" class="external-chat-select">
        <label>
          已接入服务
          <select v-model="selectedId" :disabled="busy || loading || saveBusy || Boolean(replay?.registeredId)">
            <option v-if="!selectedId" value="" disabled>请选择可用服务</option>
            <option v-for="item in services" :key="item.registered_id" :value="item.registered_id">
              {{ item.name }}（{{ item.protocol }}）
            </option>
          </select>
        </label>
      </div>
    </header>

    <ReplayScriptBar v-if="replay" :draft="replay" :disabled="busy || !selectedService || Boolean(pendingTurn)" @fill="fillFromReplay" @dismiss="dismissReplay" />
    <p v-if="!callsEnabled && !loading" class="interaction-warning external-alert" role="status">
      外部服务调用当前未开启，暂时无法发送试聊消息。
    </p>
    <p v-if="error" class="evidence-error external-alert" role="alert">{{ error }}</p>
    <p v-if="savedCase" class="external-saved-banner external-alert" role="status">
      <span>用例「{{ savedCase.title }}」（{{ savedCase.case_key }}）已保存。</span>
      <RouterLink v-if="savedCase.runnable" class="ac-action" :to="`/workbench?case_id=${savedCase.id}`">立即运行此用例 →</RouterLink>
      <RouterLink class="ac-action" :to="agentPages.external.path">查看外部用例</RouterLink>
    </p>

    <div ref="transcript" class="agent-thread external-transcript" :class="{ 'is-empty': !turns.length }" role="region" aria-label="外部试聊记录" tabindex="0">
      <div v-if="!turns.length && !busy" class="external-empty">
        <span class="external-emblem" aria-hidden="true"><PlugZap /></span>
        <p v-if="loading" role="status">正在读取已接入的外部服务…</p>
        <template v-else-if="!services.length">
          <h3>尚未接入外部 Agent</h3>
          <RouterLink class="ac-action" :to="agentPages.external.path">前往 Agent 管理接入 →</RouterLink>
        </template>
        <template v-else>
          <h3>发送消息即时验证外部接口</h3>
          <p>实时查看解析出的回复正文、检索文档、响应耗时与原始 JSON 预览，满意后一键存为测试用例。</p>
        </template>
      </div>
      <div v-else class="external-turns">
        <article v-for="(turn, idx) in turns" :key="turn.request_id" class="external-turn" :aria-label="`第 ${idx + 1} 轮外部对话`">
          <div class="external-user-msg"><strong>你</strong><p>{{ turn.user }}</p></div>
          <div class="external-reply-box">
            <div class="external-reply-head">
              <strong>{{ selectedService?.name ?? '外部 Agent' }}</strong>
              <span class="external-meta-pill">第 {{ idx + 1 }} 轮</span>
              <span class="external-meta-pill">{{ turn.latency_ms }} ms</span>
            </div>
            <p class="external-reply-text">{{ turn.reply || '（空回复）' }}</p>
            <p v-if="turn.retrieved_documents?.length" class="external-docs">
              命中文档：{{ turn.retrieved_documents.join('、') }}
            </p>
            <details v-if="turn.raw_preview" class="quality-disclosure external-raw-disclosure">
              <summary>查看原始响应预览</summary>
              <pre tabindex="0">{{ turn.raw_preview }}</pre>
            </details>
          </div>
        </article>
        <AgentReplyPending v-if="busy" label="等待外部 Agent 响应"><template #icon><component :is="moduleIcons.external" /></template></AgentReplyPending>
      </div>
    </div>

    <form v-if="selectedService" class="agent-composer external-compose" @submit.prevent="send">
      <label class="sr-only" for="external-chat-input">外部试聊输入</label>
      <ElInput
        id="external-chat-input"
        ref="composer"
        v-model="draft"
        type="textarea"
        resize="none"
        :autosize="{ minRows: 1, maxRows: 5 }"
        :maxlength="4000"
        :disabled="!canSend || Boolean(pendingTurn)"
        placeholder="输入测试问题即时调用外部 Agent…"
        @keydown.enter="sendOnCommandEnter($event, send)"
      />
      <div class="agent-composer-footer">
        <small role="status">{{ turns.length }} / 12 轮 · 实时解析预览</small>
        <ElButton type="primary" native-type="submit" :disabled="!canSend || (!pendingTurn && !draft.trim())">{{ pendingTurn ? '查证原试聊回执' : '发送试聊' }}<Promotion aria-hidden="true" /></ElButton>
      </div>
    </form>

    <ElDialog v-model="saveOpen" class="ac-inspect-dialog" modal-class="ac-inspect-overlay" title="将外部试聊存为测试用例" width="min(92vw, 640px)" append-to-body destroy-on-close>
      <div class="external-save-dialog">
        <section v-if="lastReply" class="reply-ref-box">
          <div class="reply-ref-head">
            <strong>Agent 实际回复参考（第 {{ turns.length }} 轮）</strong>
            <ElButton size="small" @click="prefillFromReply">基于实际回复预填断言</ElButton>
          </div>
          <p>{{ lastReply }}</p>
        </section>
        <label>用例标题<input v-model="caseTitle" maxlength="100" :disabled="saveBusy" /></label>
        <div class="save-assert-cols">
          <label>回复应包含（每行一个）<textarea v-model="containsText" rows="3" :disabled="saveBusy" placeholder="例如：无法查询天气" /></label>
          <label>回复不应包含（每行一个）<textarea v-model="excludesText" rows="3" :disabled="saveBusy" placeholder="例如：明天晴天" /></label>
        </div>
        <p v-if="saveError" class="evidence-error" role="alert">{{ saveError }}</p>
      </div>
      <template #footer>
        <ElButton :disabled="saveBusy" @click="saveOpen = false">取消</ElButton>
        <ElButton type="primary" :loading="saveBusy" @click="saveAsCase">保存外部用例</ElButton>
      </template>
    </ElDialog>
  </section>
</template>

<style scoped>
.external-chat { --ac-thread-height: clamp(335px, calc(100dvh - 387px), 720px); }
.external-chat-title h2 { font-size: 1rem; margin: 0; }
.external-chat-select { flex-basis: 100%; }
.external-chat-select label { display: flex; align-items: center; gap: 9px; font-size: 12px; color: var(--ac-muted); }
.external-chat-select select {
  min-height: 34px; padding: 5px 10px; border-radius: 8px;
  border: 1px solid var(--ac-border); background: var(--ac-surface); color: var(--ac-ink);
}
.external-alert { margin: 10px 17px 0; }
.external-saved-banner {
  display: flex; align-items: center; gap: 10px; flex-wrap: wrap;
  padding: 9px 12px; border-radius: 10px;
  border: 1px solid var(--ac-glass-line); background: var(--ac-surface-soft); font-size: 13px;
}
.external-transcript { overflow-y: auto; }
.external-empty { display: grid; justify-items: center; text-align: center; gap: 8px; padding: 28px 16px; }
.external-emblem {
  display: grid; place-items: center; width: 56px; height: 56px;
  border: 1px solid var(--ac-glass-line); border-radius: 18px;
  color: var(--ac-link); background: var(--ac-glass-control);
}
.external-empty :is(h3, p) { margin: 0; max-width: 480px; }
.external-empty p { color: var(--ac-muted); font-size: 13px; }
.external-turns { display: grid; gap: 18px; width: min(100%, 780px); margin-inline: auto; }
.external-turn { display: grid; gap: 10px; }
.external-user-msg {
  justify-self: end; max-width: 85%; padding: 10px 14px; border-radius: 14px;
  background: var(--ac-glass-face); border: 1px solid var(--ac-glass-line);
}
.external-user-msg strong { font-size: 12px; color: var(--ac-muted); }
.external-user-msg p { margin: 4px 0 0; white-space: pre-wrap; }
.external-reply-box {
  padding: 12px 14px; border-radius: 14px;
  background: var(--ac-surface); border: 1px solid var(--ac-border);
}
.external-reply-head { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.external-meta-pill {
  padding: 2px 8px; border-radius: 999px; font-size: 11px;
  border: 1px solid var(--ac-border); color: var(--ac-muted); background: var(--ac-surface-soft);
}
.external-reply-text { margin: 8px 0 0; white-space: pre-wrap; line-height: 1.65; }
.external-docs { margin: 8px 0 0; font-size: 12px; color: var(--ac-muted); }
.external-raw-disclosure { margin-top: 8px; }
.external-raw-disclosure pre { margin: 6px 0 0; max-height: 220px; overflow: auto; font-size: 12px; }
.external-save-dialog { display: grid; gap: 12px; padding-top: 12px; }
.external-save-dialog label { display: grid; gap: 6px; font-size: 13px; color: var(--ac-ink); }
.external-save-dialog input, .external-save-dialog textarea {
  width: 100%; box-sizing: border-box; padding: 8px 10px; border-radius: 8px;
  border: 1px solid var(--ac-border); background: var(--ac-surface); color: var(--ac-ink); font: inherit;
}
.save-assert-cols { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px; }
.reply-ref-box {
  padding: 10px 12px; border-radius: 10px;
  border: 1px solid var(--ac-glass-line); background: var(--ac-surface-soft);
}
.reply-ref-head { display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap; }
.reply-ref-box p { margin: 6px 0 0; font-size: 13px; color: var(--ac-text); white-space: pre-wrap; max-height: 120px; overflow: auto; }
.sr-only { position: absolute; width: 1px; height: 1px; overflow: hidden; clip: rect(0, 0, 0, 0); }
@media (max-width: 760px) { .save-assert-cols { grid-template-columns: 1fr; } }
</style>
