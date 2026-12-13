<script setup lang="ts">
import { ref, watch } from 'vue'
import { ElButton } from 'element-plus'
import type { ReplayDraft } from '../replayDraft'

const props = defineProps<{ draft: ReplayDraft; disabled?: boolean }>()
const emit = defineEmits<{ fill: [text: string, index: number]; dismiss: [] }>()
const nextIndex = ref(0)

watch(() => props.draft.executionId, () => { nextIndex.value = 0 })

function applyTurn(index: number) {
  const text = props.draft.turns[index]
  if (!text) return
  emit('fill', text, index)
  nextIndex.value = Math.min(index + 1, props.draft.turns.length - 1)
}
</script>

<template>
  <aside class="replay-script-bar" aria-label="失败复现调试脚本">
    <div class="replay-head">
      <div class="replay-title">
        <strong>失败复现脚本</strong>
        <span>{{ draft.caseKey || '来源执行' }} · 共 {{ draft.turns.length }} 轮</span>
      </div>
      <div class="replay-head-actions">
        <RouterLink
          v-if="draft.runId"
          class="ac-action replay-origin-link"
          :to="`/runs/${draft.runId}?view=assertions&execution=${draft.executionId}`"
        >返回原执行证据 →</RouterLink>
        <button type="button" class="replay-dismiss" @click="emit('dismiss')">清除脚本</button>
      </div>
    </div>
    <div class="replay-steps" role="group" aria-label="按轮次填入输入框">
      <ElButton
        v-for="(turn, idx) in draft.turns"
        :key="idx"
        size="small"
        :type="idx === nextIndex ? 'primary' : 'default'"
        :disabled="disabled"
        :title="turn"
        @click="applyTurn(idx)"
      >填入第 {{ idx + 1 }} 轮</ElButton>
    </div>
    <p class="replay-hint">{{ draft.source === 'observed' ? '取自本次执行已接收的输入。' : '取自原运行冻结的用例。' }}填入后请核对并手动发送。</p>
  </aside>
</template>

<style scoped>
.replay-script-bar {
  display: grid;
  gap: 8px;
  margin: 10px 17px 0;
  padding: 10px 12px;
  border-radius: 12px;
  border: 1px solid var(--ac-glass-line);
  background: var(--ac-surface-soft);
}
.replay-head, .replay-title, .replay-head-actions, .replay-steps {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.replay-head { justify-content: space-between; }
.replay-title strong { font-size: 13px; color: var(--ac-ink); }
.replay-title span, .replay-hint { font-size: 12px; color: var(--ac-muted); margin: 0; }
.replay-origin-link { min-height: 28px; padding: 3px 9px; font-size: 12px; }
.replay-dismiss {
  border: 1px solid var(--ac-border);
  border-radius: 8px;
  background: var(--ac-surface);
  color: var(--ac-muted);
  font-size: 12px;
  padding: 4px 8px;
  cursor: pointer;
}
.replay-dismiss:hover { color: var(--ac-ink); }
.replay-steps :deep(.el-button + .el-button) { margin-left: 0; }
@media (max-width: 760px) {
  .replay-origin-link, .replay-dismiss, .replay-steps :deep(.el-button) { min-height: 44px; }
}
</style>
