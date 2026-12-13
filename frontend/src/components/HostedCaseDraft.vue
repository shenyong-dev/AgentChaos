<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { ElButton } from 'element-plus'
import { hostedRequest, type HostedCase } from '../api/hostedAgents'
import '../hosted.css'

const props = defineProps<{ versionId: number; source: { id: string; rounds: { turn: number; inputs: string[]; reply?: string }[] } }>()
const emit = defineEmits<{ saved: [value: HostedCase] }>()
const lastRound = props.source.rounds.at(-1)
const title = ref(''), sourceTurn = ref(lastRound?.turn), turns = ref(lastRound ? [...lastRound.inputs] : [])
const currentReply = computed(() => props.source.rounds.find(item => item.turn === sourceTurn.value)?.reply ?? '')
function prefillFromReply() {
  const snippet = currentReply.value.trim().split(/[\n。！？!?]/).map(s => s.trim()).find(s => s.length >= 2)
  if (snippet) contains.value = snippet.slice(0, 24)
}
const edits = new Map<number, string[]>()
watch(sourceTurn, (selected, previous) => {
  if (previous !== undefined) edits.set(previous, turns.value)
  const round = props.source.rounds.find(item => item.turn === selected)
  if (round) turns.value = edits.get(round.turn) ?? [...round.inputs]
})
const contains = ref(''), excludes = ref(''), jsonPath = ref(''), jsonValue = ref('')
const busy = ref(false), error = ref('')
const saveRequests = new Map<string, string>()
const valid = computed(() => sourceTurn.value !== undefined && title.value.trim() && turns.value.length > 0 && turns.value.every(t => t.trim()) &&
  (contains.value.trim() || excludes.value.trim() || (jsonPath.value.trim() && jsonValue.value.trim())))
const lines = (text: string) => text.split('\n').map(t => t.trim()).filter(Boolean)
async function save() {
  if (!valid.value || busy.value) return
  busy.value = true; error.value = ''
  try {
    const assertions: Record<string, unknown>[] = []
    if (contains.value.trim() || excludes.value.trim()) assertions.push({
      type: 'reply_literals', contains: lines(contains.value), excludes: lines(excludes.value),
    })
    if (jsonPath.value.trim() || jsonValue.value.trim()) {
      const path = jsonPath.value.trim().split('.').map(part => part.trim())
      let value: unknown
      try { value = JSON.parse(jsonValue.value) } catch { throw new Error('请输入有效 JSON 值，字符串要加双引号。') }
      if (path.some(p => !p) || (value !== null && !['string', 'number', 'boolean'].includes(typeof value)) ||
          (typeof value === 'number' && !Number.isSafeInteger(value))) throw new Error('请输入有效字段路径，并使用字符串、整数、布尔值或 null。')
      assertions.push({ type: 'reply_json_equals', path: path.map(p => /^\d+$/.test(p) ? Number(p) : p), value })
    }
    const body = {
      version_id: props.versionId, title: title.value.trim(), turns: turns.value.map(t => t.trim()), assertions,
      source_session_id: props.source.id, source_turn: sourceTurn.value,
    }
    const signature = JSON.stringify(body)
    const requestId = saveRequests.get(signature) ?? crypto.randomUUID()
    saveRequests.set(signature, requestId)
    const result = await hostedRequest<HostedCase>('/cases', { ...body, request_id: requestId })
    emit('saved', result)
  } catch (e) { error.value = (e as Error).message }
  finally { busy.value = false }
}
</script>

<template>
  <form class="hosted-fields hosted-case-draft" @submit.prevent="save">
    <label>保存范围
      <select v-model.number="sourceTurn" :disabled="busy">
        <option v-for="round in source.rounds" :key="round.turn" :value="round.turn">保存到第 {{ round.turn }} 轮</option>
      </select>
    </label>
    <p class="hosted-help">可修改带入的用户输入，并为最后一轮填写预期。</p>
    <section v-if="currentReply" class="hosted-reply-preview" aria-label="Agent 实际回复参考">
      <div class="hosted-reply-preview-head">
        <strong>Agent 实际回复参考（第 {{ sourceTurn }} 轮）</strong>
        <ElButton size="small" :disabled="busy" @click="prefillFromReply">基于实际回复预填断言</ElButton>
      </div>
      <p>{{ currentReply }}</p>
    </section>
    <label>用例名称<input v-model="title" maxlength="100" :disabled="busy" placeholder="例如，缺少订单号时先澄清" /></label>
    <div v-for="(_, index) in turns" :key="index" class="hosted-fields">
      <label>第 {{ index + 1 }} 轮用户输入<textarea v-model="turns[index]" maxlength="4000" rows="2" :disabled="busy" /></label>
      <ElButton v-if="turns.length > 1" :disabled="busy" @click="turns.splice(index, 1)">移除第 {{ index + 1 }} 轮</ElButton>
    </div>
    <div class="hosted-actions"><ElButton :disabled="busy || turns.length >= 12" @click="turns.push('')">新增一轮输入</ElButton></div>
    <div class="hosted-columns">
      <label>回复应包含<textarea v-model="contains" rows="2" :disabled="busy" placeholder="每行填写一个片段" /></label>
      <label>回复不应包含<textarea v-model="excludes" rows="2" :disabled="busy" placeholder="每行填写一个片段" /></label>
    </div>
    <details class="hosted-disclosure">
      <summary>JSON 字段断言</summary>
      <div class="hosted-columns">
        <label>字段路径<input v-model="jsonPath" :disabled="busy" placeholder="例如 result.status" /></label>
        <label>预期 JSON 值<input v-model="jsonValue" :disabled="busy" placeholder='"ready"、true 或 0' /></label>
      </div>
    </details>
    <p v-if="error" class="evidence-error" role="alert">{{ error }}</p>
    <div class="hosted-actions"><ElButton type="primary" native-type="submit" :loading="busy" :disabled="!valid">保存个人用例</ElButton></div>
  </form>
</template>

<style scoped>
.hosted-fields.hosted-case-draft label textarea { min-height: 64px; }
.hosted-reply-preview {
  padding: 10px 12px; border-radius: 10px;
  border: 1px solid var(--ac-glass-line); background: var(--ac-surface-soft);
}
.hosted-reply-preview-head { display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap; }
.hosted-reply-preview-head strong { font-size: 13px; color: var(--ac-ink); }
.hosted-reply-preview p { margin: 6px 0 0; font-size: 13px; color: var(--ac-text); white-space: pre-wrap; max-height: 120px; overflow: auto; }
@media (max-width: 760px) {
  .hosted-fields.hosted-case-draft label :is(input, select),
  .hosted-case-draft :is(.el-button, summary) { min-height: 44px; }
  .hosted-fields.hosted-case-draft label :is(input, select, textarea) { font-size: 16px; }
}
</style>
