<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElButton, ElDialog, ElInput } from 'element-plus'
import { Plus, Promotion, Refresh } from '@element-plus/icons-vue'
import { BookmarkPlus, ChevronDown, Columns2, History, Logs, Settings2 } from '@lucide/vue'
import { useSectionView } from '../sectionMemory'
import { moduleIcons } from '../icons'
import { sendOnCommandEnter } from '../chatInput'
import AgentReplyPending from './AgentReplyPending.vue'
import { hostedErrors, hostedRequest, hostedStatus, PrivateRequestError,
  type HostedCase, type HostedChat, type HostedHistory, type HostedOverview, type HostedTurn } from '../api/hostedAgents'
import HostedCaseDraft from './HostedCaseDraft.vue'
import ReplayScriptBar from './ReplayScriptBar.vue'
import { clearReplayDraft, loadReplayDraft, type ReplayDraft } from '../replayDraft'
import { session } from '../api/session'
import '../hosted.css'

const emit = defineEmits<{ 'navigation-state': [value: { busy: boolean; dirty: boolean }]; 'adopt-session': [path: string] }>()
const route = useRoute(), router = useRouter()
const data = ref<HostedOverview>(), chat = ref<HostedChat>(), histories = ref<HostedHistory[]>([])
const versionId = ref<number>(), draft = ref(''), busy = ref(false), reading = ref(false), error = ref('')
const historyOpen = ref(false), caseOpen = ref(false), savedCase = ref<HostedCase>()
useSectionView(() => ({ version: chat.value?.version_id ?? versionId.value }))
const abMode = ref(false), abVersionA = ref<number>(), abVersionB = ref<number>()
const abSessionA = ref<string>(), abSessionB = ref<string>()
type AbRound = { user: string; idA: string; idB: string; a?: HostedTurn; b?: HostedTurn; errA?: string; errB?: string }
const abRounds = ref<AbRound[]>([])
let abEpoch = 0
const runnableVersions = computed(() => data.value?.versions.filter(v => v.runnable) ?? [])
const versionA = computed(() => data.value?.versions.find(v => v.id === abVersionA.value))
const versionB = computed(() => data.value?.versions.find(v => v.id === abVersionB.value))
const finalReceipt = (turn?: HostedTurn) => turn?.status === 'received' || turn?.status === 'failed'
const abNeedsReceipt = computed(() => abRounds.value.some(row => !finalReceipt(row.a) || !finalReceipt(row.b)))
const canAbSend = computed(() => Boolean(abMode.value && versionA.value?.runnable && versionB.value?.runnable
  && versionA.value.id !== versionB.value.id && !busy.value && !reading.value && !abNeedsReceipt.value && abRounds.value.length < 12))
const abStorageKey = () => `agentchaos.hosted.comparison.${session.identity.value?.user_id}`
const validId = (value: unknown) => typeof value === 'string' && /^[0-9a-f-]{36}$/i.test(value)
function rememberAb() {
  const owner = session.identity.value?.user_id
  if (!owner) return
  try {
    if (!abSessionA.value || !abSessionB.value || !abRounds.value.length) {
      sessionStorage.removeItem(abStorageKey())
      return
    }
    sessionStorage.setItem(abStorageKey(), JSON.stringify({
      open: abMode.value, versionA: abVersionA.value, versionB: abVersionB.value,
      sessionA: abSessionA.value, sessionB: abSessionB.value,
      rounds: abRounds.value.map(({ idA, idB }) => ({ idA, idB })),
    }))
  } catch { /* Keep the original identifiers in memory if storage is unavailable. */ }
}
function restoreAb() {
  abEpoch++
  abMode.value = false; abRounds.value = []
  abSessionA.value = undefined; abSessionB.value = undefined
  abVersionA.value = undefined; abVersionB.value = undefined
  if (!session.identity.value?.user_id) return
  try {
    const raw = sessionStorage.getItem(abStorageKey())
    if (!raw) return
    const saved = JSON.parse(raw)
    if (!validId(saved.sessionA) || !validId(saved.sessionB) || !Number.isInteger(saved.versionA)
      || !Number.isInteger(saved.versionB) || !Array.isArray(saved.rounds) || saved.rounds.length > 12
      || !saved.rounds.every((row: AbRound) => validId(row?.idA) && validId(row?.idB))) return
    abMode.value = saved.open === true
    abSessionA.value = saved.sessionA; abSessionB.value = saved.sessionB
    abVersionA.value = saved.versionA; abVersionB.value = saved.versionB
    abRounds.value = saved.rounds.map(({ idA, idB }: AbRound) => ({ idA, idB, user: '' }))
  } catch { /* Start with an empty panel if the comparison state cannot be read. */ }
}
function resetAb() {
  abEpoch++
  abRounds.value = []; abSessionA.value = undefined; abSessionB.value = undefined
  const preferred = runnableVersions.value.find(v => v.id === current.value?.id) ?? runnableVersions.value[0]
  abVersionA.value = preferred?.id
  abVersionB.value = runnableVersions.value.find(v => v.id !== preferred?.id)?.id
  rememberAb()
}
function toggleAbMode() {
  if (busy.value || reading.value) return
  abMode.value = !abMode.value
  error.value = ''
  if (abMode.value) {
    if (!abRounds.value.length) resetAb()
    else if (abNeedsReceipt.value) void readAb()
  } else if (sessionId.value && !chat.value) {
    void load()
  }
  rememberAb()
}
async function readAb(keepLoading = false) {
  if (!abSessionA.value || !abSessionB.value) return
  const epoch = abEpoch
  reading.value = true
  try {
    await Promise.all((['a', 'b'] as const).map(async side => {
      const left = side === 'a', id = left ? abSessionA.value : abSessionB.value
      const version = left ? abVersionA.value : abVersionB.value
      const idField = left ? 'idA' : 'idB', errField = left ? 'errA' : 'errB'
      try {
        const saved = await hostedRequest<HostedChat>('/chats/' + id)
        if (epoch !== abEpoch) return
        if (saved.id !== id || saved.version_id !== version) throw new Error('原会话信息不一致。')
        for (const row of abRounds.value) {
          const receipt = saved.turns.find(turn => turn.request_id === row[idField])
          if (receipt) {
            row[side] = receipt
            row.user = receipt.user
            row[errField] = undefined
          } else if (!row[side]) {
            row[errField] = '尚未查到这一侧的原回执。'
          }
        }
      } catch (e) {
        if (epoch !== abEpoch) return
        for (const row of abRounds.value) {
          if (!finalReceipt(row[side])) row[errField] = (e as Error).message
        }
      }
    }))
    if (epoch === abEpoch) await scrollToEnd()
  } finally { if (epoch === abEpoch && !keepLoading) reading.value = false }
}
async function sendAb() {
  const text = draft.value.trim(), vA = versionA.value, vB = versionB.value
  if (!canAbSend.value || !text || !vA || !vB) return
  const epoch = abEpoch
  busy.value = true; error.value = ''
  const sA = abSessionA.value ?? crypto.randomUUID()
  const sB = abSessionB.value ?? crypto.randomUUID()
  abSessionA.value = sA; abSessionB.value = sB
  const expected = abRounds.value.length
  abRounds.value.push({ user: text, idA: crypto.randomUUID(), idB: crypto.randomUUID() })
  const entry = abRounds.value[expected]
  rememberAb()
  const callOne = async (side: 'a' | 'b', sid: string, vid: number, requestId: string) => {
    const errField = side === 'a' ? 'errA' : 'errB'
    try {
      const saved = await hostedRequest<HostedChat>('/turns', {
        session_id: sid, request_id: requestId, version_id: vid, text, expected_turns: expected,
      })
      if (epoch !== abEpoch) return
      const turn = saved.turns.find(row => row.request_id === requestId)
      if (saved.id !== sid || saved.version_id !== vid || !turn) throw new Error('请查证这一侧的原回执。')
      entry[side] = turn
    } catch (e) { if (epoch === abEpoch) entry[errField] = (e as Error).message }
  }
  draft.value = ''
  try {
    if ((vA.provider ?? 'deepseek') === (vB.provider ?? 'deepseek')) {
      await callOne('a', sA, vA.id, entry.idA)
      if (epoch === abEpoch) await callOne('b', sB, vB.id, entry.idB)
    } else {
      await Promise.all([callOne('a', sA, vA.id, entry.idA), callOne('b', sB, vB.id, entry.idB)])
    }
    if (epoch === abEpoch) await scrollToEnd()
  } finally { busy.value = false; await nextTick(); composer.value?.focus() }
}
const replay = ref<ReplayDraft | null>(null)
watch([() => route.query.replay, () => session.identity.value?.user_id], () => {
  replay.value = loadReplayDraft(route.query.replay)
}, { immediate: true })
function fillFromReplay(text: string) { draft.value = text; void nextTick(() => composer.value?.focus()) }
function dismissReplay() { clearReplayDraft(route.query.replay); replay.value = null; void router.replace({ query: { ...route.query, replay: undefined } }) }
const transcript = ref<HTMLElement>(), composer = ref<InstanceType<typeof ElInput>>(), saveAction = ref<InstanceType<typeof ElButton>>()
const unknownTransport = ref(false)
const last = computed(() => chat.value?.turns.at(-1))
const needsReceipt = computed(() => unknownTransport.value || last.value?.status === 'pending' || last.value?.status === 'unknown')
const toolbarNeedsReceipt = computed(() => abMode.value ? abNeedsReceipt.value : needsReceipt.value)
const abStatus = computed(() => abNeedsReceipt.value ? '请先查证两侧原回执。'
  : !versionA.value?.runnable || !versionB.value?.runnable ? '请选择两个可运行版本。'
  : versionA.value.id === versionB.value.id ? '请选择两个不同的版本进行 A/B 对比。'
  : `A/B 并排对比 · ${abRounds.value.length} / 12 轮`)
const current = computed(() => data.value?.versions.find(item => item.id === (chat.value?.version_id ?? versionId.value)))
const turnCount = computed(() => chat.value?.turns.length ?? 0)
const canSend = computed(() => !!current.value?.runnable && !reading.value && !busy.value &&
  !needsReceipt.value && turnCount.value < 12)
const caseRounds = computed(() => {
  const inputs: string[] = []
  return chat.value?.turns.flatMap((turn, index) => {
    if (turn.status !== 'received') return []
    inputs.push(turn.user)
    return [{ turn: index + 1, inputs: [...inputs], reply: turn.reply ?? '' }]
  }) ?? []
})
const composerStatus = computed(() => {
  if (needsReceipt.value) return '请查证原回执，或开启新会话。'
  if (turnCount.value >= 12) return '已到 12 轮上限，可开启新会话。'
  if (turnCount.value && !current.value?.runnable) return '此版本需要可用的个人模型连接。'
  return `个人模型计费 · ${turnCount.value} / 12 轮`
})
const sessionId = computed(() => typeof route.params.hostedSessionId === 'string' ? route.params.hostedSessionId : undefined)
let sequence = 0, adopting: string | undefined
const pendingTurns = new Map<string, string>()
function pendingKey(id: string) {
  return `agentchaos.hosted.pending.${session.identity.value?.user_id}.${id}`
}
function remembered(id: string) {
  try { return pendingTurns.get(id) ?? sessionStorage.getItem(pendingKey(id)) }
  catch { return pendingTurns.get(id) }
}
function remember(id: string, request?: string) {
  if (request) pendingTurns.set(id, request)
  else pendingTurns.delete(id)
  try {
    if (request) sessionStorage.setItem(pendingKey(id), request)
    else sessionStorage.removeItem(pendingKey(id))
  } catch { /* Keep the original identifier in memory if storage is unavailable. */ }
}
watch([busy, draft], () => emit('navigation-state', { busy: busy.value, dirty: !!draft.value.trim() }), { immediate: true })
function pickVersion() {
  const requested = Number(route.query.version)
  if (data.value?.versions.some(v => v.id === requested)) versionId.value = requested
  else if (!data.value?.versions.some(v => v.id === versionId.value)) versionId.value = data.value?.versions[0]?.id
}
async function load() {
  const token = ++sequence, id = sessionId.value
  reading.value = true; error.value = ''
  try {
    const [overview, history] = await Promise.all([
      hostedRequest<HostedOverview>(), hostedRequest<HostedHistory[]>('/chats'),
    ])
    if (token !== sequence) return
    data.value = overview; histories.value = history; pickVersion()
    if (abMode.value) { await readAb(true); return }
    const saved = id ? await hostedRequest<HostedChat>('/chats/' + id) : undefined
    if (token !== sequence) return
    chat.value = saved
    const pending = id && remembered(id)
    if (pending && !saved?.turns.some(turn => turn.request_id === pending)) {
      unknownTransport.value = true
      error.value = '原会话尚未查到这一轮。可继续查证，或开启独立新会话。'
    } else {
      if (id && pending) { remember(id); draft.value = '' }
      unknownTransport.value = false
    }
    await scrollToEnd()
  } catch (e) {
    if (token !== sequence) return
    error.value = (e as Error).message
    if (id && e instanceof PrivateRequestError && e.code === 'hosted_chat_not_found') unknownTransport.value = true
  } finally { if (token === sequence) reading.value = false }
}
async function refreshFromToolbar(event: MouseEvent) {
  const button = event.currentTarget
  const restoreFocus = button === document.activeElement
  if (abMode.value && abRounds.value.length) await readAb()
  else await load()
  await nextTick()
  if (restoreFocus && button instanceof HTMLButtonElement && document.activeElement === document.body) {
    button.focus({ preventScroll: true })
  }
}
async function scrollToEnd() {
  await nextTick()
  if (transcript.value) transcript.value.scrollTop = transcript.value.scrollHeight
}
watch(busy, waiting => { if (waiting) void scrollToEnd() })
watch(() => session.identity.value?.user_id, restoreAb, { immediate: true, flush: 'sync' })
watch(() => route.fullPath, () => {
  if (!route.path.startsWith('/interactive/hosted')) return
  if (adopting && sessionId.value === adopting) return
  historyOpen.value = false; caseOpen.value = false
  chat.value = undefined; draft.value = ''; savedCase.value = undefined; unknownTransport.value = false
  void load()
}, { immediate: true })
onBeforeUnmount(() => { ++sequence; ++abEpoch; emit('navigation-state', { busy: false, dirty: false }) })
async function send() {
  const text = draft.value.trim(), version = current.value
  if (!canSend.value || !text || !version) return
  busy.value = true; error.value = ''
  const id = sessionId.value ?? crypto.randomUUID()
  const body = { session_id: id, request_id: crypto.randomUUID(), version_id: version.id,
    text, expected_turns: chat.value?.turns.length ?? 0 }
  let dispatched = false
  try {
    if (!sessionId.value) {
      adopting = id
      const path = '/interactive/hosted/' + id
      emit('adopt-session', path)
      const failure = await router.replace({ path, query: { version: version.id, replay: route.query.replay } })
      if (failure) throw new Error('会话地址暂未建立，请再试一次。')
    }
    remember(id, body.request_id)
    dispatched = true
    chat.value = await hostedRequest<HostedChat>('/turns', body)
    remember(id); draft.value = ''; unknownTransport.value = false
    await scrollToEnd()
  } catch (e) {
    error.value = (e as Error).message
    if (dispatched && (!(e instanceof PrivateRequestError) || e.status >= 500)) {
      unknownTransport.value = true
      error.value = '发送回执暂未确认。请核对原会话后再继续。'
    } else if (dispatched) remember(id)
  } finally { adopting = undefined; busy.value = false; await nextTick(); composer.value?.focus() }
}
async function startNew() {
  const id = current.value?.id
  if (busy.value) return
  if (abMode.value) { error.value = ''; draft.value = ''; resetAb(); return }
  if (!sessionId.value) { chat.value = undefined; draft.value = ''; savedCase.value = undefined; return }
  await router.push({ path: '/interactive/hosted', query: id ? { version: id } : {} })
}
async function openHistory() {
  historyOpen.value = true
  try { histories.value = await hostedRequest<HostedHistory[]>('/chats') }
  catch (e) { error.value = (e as Error).message }
}
function caseSaved(value: HostedCase) { savedCase.value = value; caseOpen.value = false }
function restoreSaveFocus() { saveAction.value?.ref?.focus({ preventScroll: true }) }
</script>

<template>
  <section class="hosted-chat agent-chat" aria-label="我的 Agent 对话">
    <header class="agent-chat-header">
      <div class="agent-chat-identity">
        <span class="agent-chat-symbol"><component :is="moduleIcons.hosted" aria-hidden="true" /></span>
        <div class="hosted-chat-title">
          <h2>{{ abMode ? 'A/B 对比' : current?.name ?? '我的 Agent 对话' }}</h2>
          <div v-if="current && !abMode" class="agent-chat-meta"><span>V{{ current.version_no }}</span><span>{{ current.model }}</span></div>
        </div>
      </div>
      <div class="agent-chat-tools" role="group" aria-label="会话操作">
        <ElButton :icon="Plus" :disabled="busy || reading" @click="startNew">{{ abMode ? '新建对比' : '新会话' }}</ElButton>
        <ElButton v-if="abMode || runnableVersions.length >= 2" :icon="Columns2" :type="abMode ? 'primary' : undefined" :disabled="busy || reading" @click="toggleAbMode">{{ abMode ? '退出 A/B' : 'A/B 对比' }}</ElButton>
        <ElButton :icon="History" :disabled="busy" :aria-expanded="historyOpen" aria-controls="hosted-chat-history" @click="historyOpen ? historyOpen = false : openHistory()">会话记录</ElButton>
        <RouterLink v-if="!abMode && current" class="ac-action hosted-chat-edit-link" :to="{ path: '/hosted-agents', query: { edit: String(current.id) } }"><Settings2 aria-hidden="true" />修改配置</RouterLink>
        <ElButton v-if="!abMode && caseRounds.length" ref="saveAction" class="hosted-save" :icon="BookmarkPlus" :disabled="busy || reading" @click="caseOpen = true">存为用例</ElButton>
        <ElButton :class="{ 'agent-refresh': !toolbarNeedsReceipt }" :icon="Refresh" :disabled="busy || reading"
          :aria-label="toolbarNeedsReceipt ? '查证原回执' : '刷新'" :title="toolbarNeedsReceipt ? undefined : '刷新'" @click="refreshFromToolbar"><span v-if="toolbarNeedsReceipt">查证原回执</span></ElButton>
      </div>
      <div v-if="abMode" class="hosted-ab-picker hosted-fields">
        <label>版本 A
          <select v-model.number="abVersionA" :disabled="busy || abRounds.length > 0" aria-label="对比版本 A">
            <option v-for="v in runnableVersions" :key="v.id" :value="v.id">{{ v.name }} · V{{ v.version_no }} ({{ v.model }})</option>
          </select>
        </label>
        <label>版本 B
          <select v-model.number="abVersionB" :disabled="busy || abRounds.length > 0" aria-label="对比版本 B">
            <option v-for="v in runnableVersions" :key="v.id" :value="v.id">{{ v.name }} · V{{ v.version_no }} ({{ v.model }})</option>
          </select>
        </label>
      </div>
      <div v-else-if="data && data.versions.length > 1 && !chat" class="hosted-chat-select hosted-fields">
        <label>对话版本
          <select v-model.number="versionId" :disabled="busy || reading || unknownTransport">
            <option v-for="v in data.versions" :key="v.id" :value="v.id">{{ v.name }} · V{{ v.version_no }}</option>
          </select>
        </label>
      </div>
    </header>
    <section v-show="historyOpen" id="hosted-chat-history" class="hosted-history" aria-label="已保存的会话">
      <p v-if="!histories.length">暂无会话记录。</p>
      <RouterLink v-for="item in histories" :key="item.id" class="ac-action" :to="'/interactive/hosted/' + item.id">
        <span>{{ item.title }}</span><small>{{ hostedStatus[item.status] }}</small>
      </RouterLink>
    </section>
    <ReplayScriptBar v-if="replay" :draft="replay" :disabled="busy" @fill="fillFromReplay" @dismiss="dismissReplay" />
    <p v-if="error" class="evidence-error hosted-chat-alert" role="alert">{{ error }}</p>
    <p v-if="savedCase" class="hosted-note hosted-chat-alert" role="status">用例「{{ savedCase.title }}」已保存。<RouterLink class="ac-action" :to="`/workbench?case_id=${savedCase.id}`">立即运行此用例 →</RouterLink> <RouterLink class="ac-action" to="/library">查看开发用例库</RouterLink></p>
    <div ref="transcript" class="agent-thread hosted-transcript" :class="{ 'is-empty': abMode ? !abRounds.length : !turnCount }" :aria-busy="reading" role="region" aria-label="对话回执" tabindex="0">
      <div v-if="abMode" class="hosted-turns">
        <div v-if="!abRounds.length && !busy" class="hosted-chat-empty">
          <h3>Prompt A/B 并排试聊</h3>
          <p>向两个版本发送同一条输入，对比回复、Token、知识命中与工具调用。</p>
        </div>
        <article v-for="(round, rIdx) in abRounds" :key="rIdx" class="hosted-chat-turn">
          <div class="hosted-user-message"><strong>第 {{ rIdx + 1 }} 轮输入</strong><p>{{ round.user }}</p></div>
          <div class="hosted-ab-grid">
            <div class="hosted-ab-card">
              <div class="hosted-ab-head"><strong>A · {{ versionA?.name }} V{{ versionA?.version_no }}</strong><span class="hosted-badge">{{ versionA?.model }}</span></div>
              <p v-if="round.errA" class="evidence-error">{{ round.errA }}</p>
              <p v-else-if="round.a?.reply" class="hosted-reply-text">{{ round.a.reply }}</p>
              <p v-else class="hosted-help">{{ round.a?.code ? (hostedErrors[round.a.code] ?? round.a.code) : '无回复' }}</p>
              <small v-if="round.a?.usage" class="hosted-help">输入 {{ round.a.usage.input_tokens }} · 输出 {{ round.a.usage.output_tokens }} Token</small>
              <small v-if="round.a?.retrieved_ids?.length" class="hosted-help">命中知识：{{ round.a.retrieved_ids.join(', ') }}</small>
              <small v-if="round.a?.tool_calls?.length" class="hosted-help">Mock 工具：{{ round.a.tool_calls.map(t => t.name).join(', ') }}</small>
            </div>
            <div class="hosted-ab-card">
              <div class="hosted-ab-head"><strong>B · {{ versionB?.name }} V{{ versionB?.version_no }}</strong><span class="hosted-badge">{{ versionB?.model }}</span></div>
              <p v-if="round.errB" class="evidence-error">{{ round.errB }}</p>
              <p v-else-if="round.b?.reply" class="hosted-reply-text">{{ round.b.reply }}</p>
              <p v-else class="hosted-help">{{ round.b?.code ? (hostedErrors[round.b.code] ?? round.b.code) : '无回复' }}</p>
              <small v-if="round.b?.usage" class="hosted-help">输入 {{ round.b.usage.input_tokens }} · 输出 {{ round.b.usage.output_tokens }} Token</small>
              <small v-if="round.b?.retrieved_ids?.length" class="hosted-help">命中知识：{{ round.b.retrieved_ids.join(', ') }}</small>
              <small v-if="round.b?.tool_calls?.length" class="hosted-help">Mock 工具：{{ round.b.tool_calls.map(t => t.name).join(', ') }}</small>
            </div>
          </div>
        </article>
        <AgentReplyPending v-if="busy" label="正在并排对比版本 A 与版本 B"><template #icon><component :is="moduleIcons.hosted" /></template></AgentReplyPending>
      </div>
      <div v-else-if="!turnCount && !busy" class="hosted-chat-empty">
        <span class="hosted-chat-emblem" aria-hidden="true"><component :is="moduleIcons.hostedTest" /></span>
        <p v-if="reading" role="status">正在读取版本与会话…</p>
        <h3 v-else-if="!data">暂时无法读取对话</h3>
        <template v-else-if="!current">
          <h3>发布自己的 Agent 后开始测试</h3>
          <RouterLink class="ac-action" to="/hosted-agents">打开自建 Agent</RouterLink>
        </template>
        <template v-else-if="!current.runnable">
          <h3>此版本需要可用的个人模型连接</h3>
          <RouterLink class="ac-action" to="/hosted-agents">管理个人模型连接</RouterLink>
        </template>
        <template v-else>
          <h3>输入你想验证的场景</h3>
          <p>发一条测试消息，或从会话记录继续。</p>
        </template>
      </div>
      <div v-else class="hosted-turns">
        <article v-for="(turn, index) in chat?.turns" :key="turn.request_id" class="hosted-chat-turn" :aria-label="`第 ${index + 1} 轮对话`">
          <div class="hosted-user-message"><strong>你</strong><p>{{ turn.user }}</p></div>
          <div class="hosted-reply">
            <span class="hosted-reply-icon"><component :is="moduleIcons.hosted" aria-hidden="true" /></span>
            <div class="hosted-reply-content">
              <div class="hosted-turn-head">
                <strong>{{ current?.name ?? 'Agent' }}</strong>
                <span class="hosted-round">第 {{ index + 1 }} 轮</span>
                <span v-if="turn.status !== 'received'" class="hosted-badge" :data-status="turn.status">{{ hostedStatus[turn.status] }}</span>
              </div>
              <p v-if="turn.reply" class="hosted-reply-text">{{ turn.reply }}</p>
              <p v-if="turn.code || turn.finish === 'length'" class="hosted-help">{{ hostedErrors[turn.code ?? 'hosted_reply_truncated'] ?? '可在调用回执中核对状态。' }}</p>
              <details class="hosted-receipt">
                <summary><Logs aria-hidden="true" />调用回执<ChevronDown class="hosted-receipt-chevron" aria-hidden="true" /></summary>
                <dl>
                  <div><dt>状态</dt><dd>{{ hostedStatus[turn.status] }}</dd></div>
                  <div v-if="turn.usage"><dt>模型用量</dt><dd>输入 {{ turn.usage.input_tokens }} · 输出 {{ turn.usage.output_tokens }} Token</dd></div>
                  <div v-else-if="turn.status !== 'pending'"><dt>模型用量</dt><dd>模型商用量未返回</dd></div>
                  <div v-if="turn.retrieved_ids?.length"><dt>命中知识</dt><dd>{{ turn.retrieved_ids.join(', ') }}</dd></div>
                  <div v-if="turn.tool_calls?.length"><dt>Mock 工具</dt><dd>{{ turn.tool_calls.map(t => t.name).join(', ') }}</dd></div>
                  <div><dt>原请求标识</dt><dd><code>{{ turn.request_id }}</code></dd></div>
                </dl>
              </details>
            </div>
          </div>
        </article>
        <AgentReplyPending v-if="busy" label="等待 Agent 回复"><template #icon><component :is="moduleIcons.hosted" /></template></AgentReplyPending>
      </div>
    </div>
    <form v-if="abMode || current" class="agent-composer hosted-compose" @submit.prevent="abMode ? sendAb() : send()">
      <label class="hosted-visually-hidden" for="hosted-chat-input">测试输入</label>
      <ElInput id="hosted-chat-input" ref="composer" v-model="draft" type="textarea" resize="none" :autosize="{ minRows: 1, maxRows: 5 }"
        :maxlength="4000" :disabled="abMode ? !canAbSend : !canSend" :placeholder="abMode ? '输入要发给版本 A 与版本 B 的消息…' : '描述测试输入或继续追问…'" @keydown.enter="sendOnCommandEnter($event, abMode ? sendAb : send)" />
      <div class="agent-composer-footer">
        <small role="status">{{ abMode ? abStatus : composerStatus }}</small>
        <ElButton type="primary" native-type="submit" :disabled="(abMode ? !canAbSend : !canSend) || !draft.trim()">{{ abMode ? '发送 A/B 对比' : '发送测试输入' }}<Promotion aria-hidden="true" /></ElButton>
      </div>
    </form>
    <ElDialog v-model="caseOpen" title="将对话存为个人用例" width="min(92vw, 620px)" append-to-body destroy-on-close @closed="restoreSaveFocus">
      <HostedCaseDraft v-if="chat && caseOpen && caseRounds.length" :key="chat.id" :version-id="chat.version_id" :source="{ id: chat.id, rounds: caseRounds }" @saved="caseSaved" />
    </ElDialog>
  </section>
</template>

<style scoped>
.hosted-chat { --ac-thread-height: clamp(335px, calc(100dvh - 387px), 720px); }
.hosted-chat-title { min-width: 0; overflow-wrap: anywhere; }
.hosted-chat-title h2 { font-size: 1rem; }
.hosted-chat-select { flex-basis: 100%; }
.hosted-chat-select label { display: flex; align-items: center; gap: 9px; font-size: 12px; color: var(--ac-muted); }
.hosted-fields.hosted-chat-select label select { width: min(100%, 270px); min-height: 34px; padding-block: 5px; }
.agent-chat .agent-chat-tools .hosted-save:not(:disabled) {
  background: color-mix(in srgb, var(--ac-link) 9%, var(--ac-surface));
  border-color: color-mix(in srgb, var(--ac-link) 32%, var(--ac-border));
  color: var(--ac-ink);
}
.agent-chat .agent-chat-tools .hosted-save:hover:not(:disabled) { background: var(--ac-glass-hover); }
.hosted-history, .hosted-chat-alert { margin: 10px 17px 0; }
.hosted-history {
  display: grid; gap: 4px; max-height: 176px; padding: 6px; overflow: auto;
  border: 1px solid var(--ac-border); border-radius: 12px; background: var(--ac-surface-soft);
}
.hosted-history p { margin: 5px 8px; color: var(--ac-muted); }
.hosted-history .ac-action { justify-content: space-between; gap: 8px; overflow-wrap: anywhere; white-space: normal; }
.hosted-history small { flex: none; color: var(--ac-muted); }
.hosted-history [aria-current='page'] { border-color: var(--ac-link); }
.hosted-transcript { overflow-y: auto; }
.hosted-transcript:focus-visible { outline: 2px solid var(--ac-link); outline-offset: -2px; }
.hosted-chat-empty { display: grid; justify-items: center; text-align: center; gap: 8px; }
.hosted-chat-emblem {
  display: grid; place-items: center; width: 60px; height: 60px; margin-bottom: 7px;
  border: 1px solid var(--ac-glass-line); border-radius: 19px; color: var(--ac-link);
  background: var(--ac-glass-control); box-shadow: inset 0 1px var(--ac-glass-edge), var(--ac-glass-depth);
}
.hosted-chat-emblem svg { width: 26px; height: 26px; }
.hosted-chat-empty :is(h3, p) { margin: 0; }
.hosted-chat-empty h3 { font-size: clamp(1.15rem, 2vw, 1.55rem); }
.hosted-chat-empty p { color: var(--ac-muted); }
.hosted-turns { display: grid; gap: 21px; width: min(100%, 780px); margin-inline: auto; }
.hosted-chat-turn { display: grid; min-width: 0; gap: 15px; overflow-wrap: anywhere; }
.hosted-chat-turn + .hosted-chat-turn { padding-top: 21px; border-top: 1px solid var(--ac-border); }
.hosted-user-message {
  justify-self: end; max-width: 86%; padding: 9px 14px 10px;
  border: 1px solid var(--ac-glass-line); border-radius: 15px 15px 5px 15px;
  background: color-mix(in srgb, var(--ac-glass-sky) 54%, var(--ac-surface));
}
.hosted-user-message strong, .hosted-round { color: var(--ac-muted); font-size: 12px; }
.hosted-user-message p, .hosted-reply-text { margin: 4px 0 0; white-space: pre-wrap; font-size: 15px; line-height: 1.7; }
.hosted-reply { display: grid; grid-template-columns: auto minmax(0, 1fr); align-items: start; gap: 10px; }
.hosted-reply-icon {
  display: grid; place-items: center; width: 30px; height: 30px;
  border: 1px solid var(--ac-glass-line); border-radius: 9px; color: var(--ac-link);
  background: var(--ac-glass-control);
}
.hosted-reply-icon svg, .hosted-receipt svg { width: 16px; height: 16px; flex: none; }
.hosted-turn-head { display: flex; align-items: center; flex-wrap: wrap; gap: 5px 9px; min-height: 28px; }
.hosted-reply-content .hosted-help { margin-top: 5px; }
.hosted-badge[data-status='failed'] { color: var(--el-color-danger-dark-2); background: var(--el-color-danger-light-9); }
.hosted-badge:is([data-status='unknown'], [data-status='pending']) { color: var(--el-color-warning-dark-2); background: var(--el-color-warning-light-9); }
.hosted-receipt { margin-top: 4px; color: var(--ac-muted); font-size: 12px; }
.hosted-receipt summary { display: inline-flex; align-items: center; gap: 5px; min-height: 28px; cursor: pointer; list-style: none; }
.hosted-receipt summary::-webkit-details-marker { display: none; }
.hosted-receipt summary:focus-visible { outline: 2px solid var(--ac-link); outline-offset: 2px; border-radius: 4px; }
.hosted-receipt-chevron { transition: transform 150ms var(--ac-ease); }
.hosted-receipt[open] .hosted-receipt-chevron { transform: rotate(180deg); }
.hosted-receipt dl { display: grid; gap: 5px; padding: 9px 11px; margin: 0; border-radius: 9px; background: var(--ac-surface-soft); }
.hosted-receipt dl div { display: flex; gap: 5px 12px; flex-wrap: wrap; }
.hosted-receipt dd { min-width: 0; margin: 0; color: var(--ac-text); }
.hosted-chat-edit-link { min-height: 36px; padding-inline: 12px; justify-content: center; }
.hosted-chat-edit-link svg { width: 15px; height: 15px; flex: none; }
.hosted-compose small { color: var(--ac-muted); }
@media (max-width: 760px) {
  .hosted-chat { --ac-thread-height: clamp(238px, calc(100dvh - 480px), 470px); }
  .hosted-history, .hosted-chat-alert { margin-inline: 11px; }
  .hosted-history .ac-action, .hosted-chat-empty .ac-action, .hosted-chat-edit-link, .hosted-receipt summary { min-height: 44px; }
  .hosted-fields.hosted-chat-select label select { min-height: 44px; font-size: 16px; }
  .hosted-turns { gap: 14px; }
  .hosted-chat-turn + .hosted-chat-turn { padding-top: 14px; }
}
@media (max-width: 460px) {
  .hosted-chat:has(.hosted-save) { --ac-thread-height: clamp(232px, calc(100dvh - 515px), 440px); }
  .hosted-chat .agent-chat-tools:has(.hosted-save) { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .hosted-chat .agent-chat-tools .agent-refresh { width: auto; }
}
@media (prefers-reduced-motion: reduce) { .hosted-receipt-chevron { transition: none; } }
</style>
