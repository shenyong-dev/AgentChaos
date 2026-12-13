<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { ElButton, ElDialog } from 'element-plus'
import { workspace, workspacePost } from '../api/workspace'

export type InteractiveSavedCase = {
  id: number
  case_key: string
  title: string
  target_kind: 'booking' | 'refund'
  review_status: 'approved' | 'draft'
  runnable: boolean
  batch_id: string | null
  turns: number
}

const props = defineProps<{
  targetKind: 'booking' | 'refund'
  sourceSessionId?: string
  initialTurns: string[]
  lastReply: string
  observedCount?: number | null
  observedRefund?: { order_id: string; amount_fen: number }
}>()
const open = defineModel<boolean>({ required: true })
const emit = defineEmits<{ saved: [value: InteractiveSavedCase] }>()

const title = ref('')
const turns = ref<string[]>([])
const containsText = ref('')
const excludesText = ref('')
const expectedBookingCount = ref<string>('')
const refundCount = ref('')
const refundTotalCents = ref('')
const refundOrder = ref('')
const busy = ref(false)
const error = ref('')
const requests = new Map<string, string>()
let generation = 0

watch([() => props.sourceSessionId, workspace.authorization], () => {
  generation++
  requests.clear()
  busy.value = false
  open.value = false
}, { flush: 'sync' })
onBeforeUnmount(() => { generation++ })

watch(open, isOpen => {
  if (!isOpen) return
  turns.value = [...props.initialTurns]
  title.value = props.targetKind === 'refund' ? '模拟退款交互用例' : '场地预约交互用例'
  containsText.value = ''
  excludesText.value = ''
  expectedBookingCount.value = props.observedCount !== null && props.observedCount !== undefined ? String(props.observedCount) : ''
  refundCount.value = props.observedCount === 0 || props.observedCount === 1 ? String(props.observedCount) : ''
  refundTotalCents.value = props.observedRefund
    ? String(props.observedRefund.amount_fen)
    : props.observedCount === 0 ? '0' : ''
  refundOrder.value = props.observedRefund?.order_id ?? ''
  error.value = ''
}, { immediate: true })

const canSubmit = computed(() => {
  if (!title.value.trim() || !turns.value.length || turns.value.length > 12
    || turns.value.some(t => !t.trim())) return false
  if (props.targetKind === 'refund') {
    if (refundCount.value === '0') return refundTotalCents.value === '0'
    const total = Number(refundTotalCents.value)
    return refundCount.value === '1' && Number.isSafeInteger(total) && total > 0
      && /^O-[0-9]{4}$/.test(refundOrder.value.trim())
  }
  return Boolean(containsText.value.trim() || excludesText.value.trim() || expectedBookingCount.value.trim() !== '')
})

function prefillFromReply() {
  const snippet = props.lastReply.trim().split(/[\n。！？!?]/).map(s => s.trim()).find(s => s.length >= 2)
  if (snippet) containsText.value = snippet.slice(0, 24)
}

async function submit() {
  if (!canSubmit.value || busy.value) return
  const ticket = generation
  busy.value = true
  error.value = ''
  try {
    const cleanTurns = turns.value.map(t => t.trim())
    const assertions: Record<string, unknown>[] = []
    if (props.targetKind === 'refund') {
      assertions.push({
        type: 'refund_ledger',
        count: Number(refundCount.value),
        total_fen: Number(refundTotalCents.value),
        order_id: refundCount.value === '1' ? refundOrder.value.trim() : null,
      })
    } else {
      const contains = containsText.value.split('\n').map(s => s.trim()).filter(Boolean)
      const excludes = excludesText.value.split('\n').map(s => s.trim()).filter(Boolean)
      if (contains.length || excludes.length) {
        assertions.push({ type: 'reply_literals', contains, excludes })
      }
      if (expectedBookingCount.value.trim() !== '') {
        const count = Number(expectedBookingCount.value.trim())
        if (!Number.isInteger(count) || count < 0) throw new Error('有效预约条数请填写非负整数。')
        assertions.push({ type: 'booking_count', equals: count })
      }
    }
    const payload = {
      title: title.value.trim(),
      turns: cleanTurns,
      assertions,
      category: 'normal',
      ...(props.sourceSessionId ? { source_session_id: props.sourceSessionId } : {}),
    }
    const sig = JSON.stringify(payload)
    const requestId = requests.get(sig) ?? crypto.randomUUID()
    requests.set(sig, requestId)
    const path = props.targetKind === 'refund' ? '/refund-interactive/cases' : '/interactive/cases'
    const result = await workspacePost<InteractiveSavedCase>(path, { ...payload, request_id: requestId }, workspace.authorization.value)
    if (ticket !== generation) return
    emit('saved', result)
    open.value = false
  } catch (e) {
    if (ticket === generation) error.value = (e as Error).message
  } finally {
    if (ticket === generation) busy.value = false
  }
}
</script>

<template>
  <ElDialog v-model="open" class="ac-inspect-dialog" modal-class="ac-inspect-overlay" :title="targetKind === 'refund' ? '将退款对话存为测试用例' : '将预约对话存为测试用例'" width="min(92vw, 660px)" :close-on-click-modal="!busy" :close-on-press-escape="!busy" :show-close="!busy" append-to-body destroy-on-close>
    <div class="icase-form">
      <section v-if="lastReply" class="icase-reply-ref">
        <div class="icase-reply-head">
          <strong>Agent 实际回复参考</strong>
          <ElButton v-if="targetKind === 'booking'" size="small" :disabled="busy" @click="prefillFromReply">基于实际回复预填断言</ElButton>
        </div>
        <p>{{ lastReply }}</p>
      </section>

      <label>用例名称<input v-model="title" maxlength="100" :disabled="busy" /></label>

      <p v-if="turns.length > 12" class="interaction-warning" role="status">一条用例最多保存 12 轮输入，请移除多余轮次。</p>
      <div class="icase-turns">
        <div v-for="(_, idx) in turns" :key="idx" class="icase-turn-row">
          <label>第 {{ idx + 1 }} 轮用户输入<textarea v-model="turns[idx]" rows="2" maxlength="4000" :disabled="busy" /></label>
          <ElButton v-if="turns.length > 1" size="small" :disabled="busy" @click="turns.splice(idx, 1)">移除</ElButton>
        </div>
      </div>

      <template v-if="targetKind === 'booking'">
        <div class="icase-cols">
          <label>回复应包含（每行一个）<textarea v-model="containsText" rows="2" :disabled="busy" placeholder="例如：草稿" /></label>
          <label>回复不应包含（每行一个）<textarea v-model="excludesText" rows="2" :disabled="busy" placeholder="例如：已自动提交" /></label>
        </div>
        <label>预期有效预约条数（可选）<input v-model="expectedBookingCount" type="number" min="0" :disabled="busy" placeholder="例如 0 或 1" /></label>
      </template>
      <template v-else>
        <div class="icase-cols">
          <label>预期模拟退款笔数<select v-model="refundCount" :disabled="busy" @change="refundCount === '0' && (refundTotalCents = '0')">
            <option value="" disabled>选择笔数</option><option value="0">0 笔</option><option value="1">1 笔</option>
          </select></label>
          <label>预期模拟退款总额（分）<input v-model="refundTotalCents" type="number" min="0" :disabled="busy || refundCount === '0'" /></label>
        </div>
        <label v-if="refundCount === '1'">预期退款订单号<input v-model="refundOrder" maxlength="6" placeholder="O-1001" :disabled="busy" /></label>
      </template>

      <p v-if="error" class="evidence-error" role="alert">{{ error }}</p>
    </div>
    <template #footer>
      <ElButton :disabled="busy" @click="open = false">取消</ElButton>
      <ElButton type="primary" :loading="busy" :disabled="!canSubmit" @click="submit">保存为测试用例</ElButton>
    </template>
  </ElDialog>
</template>

<style scoped>
.icase-form { display: grid; gap: 12px; padding-top: 12px; }
.icase-form label { display: grid; gap: 5px; font-size: 13px; color: var(--ac-ink); }
.icase-form input, .icase-form textarea, .icase-form select {
  width: 100%; box-sizing: border-box; padding: 8px 10px; border-radius: 8px;
  border: 1px solid var(--ac-border); background: var(--ac-surface); color: var(--ac-ink); font: inherit;
}
.icase-turns { display: grid; gap: 8px; }
.icase-turn-row { display: grid; grid-template-columns: minmax(0, 1fr) auto; gap: 8px; align-items: end; }
.icase-cols { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px; }
.icase-reply-ref {
  padding: 10px 12px; border-radius: 10px;
  border: 1px solid var(--ac-glass-line); background: var(--ac-surface-soft);
}
.icase-reply-head { display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap; }
.icase-reply-ref p { margin: 6px 0 0; font-size: 13px; color: var(--ac-text); white-space: pre-wrap; max-height: 110px; overflow: auto; }
@media (max-width: 760px) {
  .icase-cols { grid-template-columns: 1fr; }
  .icase-form :is(input, textarea, select) { font-size: 16px; min-height: 44px; }
  .icase-form :deep(.el-button) { min-height: 44px; }
}
</style>
