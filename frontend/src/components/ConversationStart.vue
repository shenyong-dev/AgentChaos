<script setup lang="ts">
import { useId, type Component } from 'vue'
import { TopRight } from '@element-plus/icons-vue'
import { moduleIcons } from '../icons'

defineProps<{
  title: string
  examples: { label: string; hint: string; icon: Component; prompt: string }[]
  disabled: boolean
  tone?: 'refund'
}>()
const emit = defineEmits<{ fill: [prompt: string] }>()
const hintId = useId()
</script>

<template>
  <section class="conversation-start" :data-tone="tone">
    <span class="conversation-start-icon"><component :is="tone === 'refund' ? moduleIcons.refund : moduleIcons.booking" aria-hidden="true" /></span>
    <h3>{{ title }}</h3>
    <p>选择示例后，可以先编辑再发送。</p>
    <div class="conversation-examples">
      <button v-for="(example, index) in examples" :key="example.label" type="button" :aria-label="example.label"
        :aria-describedby="hintId + '-' + index" :disabled="disabled" @click="emit('fill', example.prompt)">
        <span class="conversation-example-icon"><component :is="example.icon" aria-hidden="true" /></span>
        <span class="conversation-example-copy"><strong>{{ example.label }}</strong><small :id="hintId + '-' + index">{{ example.hint }}</small></span>
        <TopRight class="conversation-example-arrow" aria-hidden="true" />
      </button>
    </div>
  </section>
</template>

<style scoped>
.conversation-start { --prompt-tint: var(--ac-glass-sky); width: min(100%, 570px); padding: 10px 0; margin: auto; text-align: center; }
.conversation-start[data-tone=refund] { --prompt-tint: var(--ac-glass-lilac); }
.conversation-start-icon {
  position: relative;
  display: grid;
  place-items: center;
  width: 68px;
  height: 68px;
  margin: 0 auto 19px;
  border: 1px solid var(--ac-glass-line);
  border-radius: 23px;
  background: linear-gradient(142deg, var(--ac-surface), var(--prompt-tint));
  box-shadow: inset 0 1px var(--ac-glass-edge), 0 12px 26px color-mix(in srgb, var(--prompt-tint) 64%, transparent);
  color: var(--ac-link);
  animation: conversation-emblem 240ms var(--ac-ease) both;
}
.conversation-start-icon::after { content: ''; position: absolute; inset: 7px; border: 1px solid var(--ac-glass-edge); border-radius: 17px; pointer-events: none; }
.conversation-start-icon svg { width: 30px; height: 30px; }
.conversation-start h3 { margin: 0; color: var(--ac-ink); font-size: clamp(20px, 2.45vw, 30px); font-weight: 680; letter-spacing: -.035em; line-height: 1.35; }
.conversation-start p { margin: 7px 0 0; color: var(--ac-muted); font-size: 13px; line-height: 1.6; }
.conversation-examples { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; margin-top: 23px; text-align: start; }
.conversation-examples button {
  display: grid;
  grid-template-columns: 34px minmax(0, 1fr) 15px;
  align-items: center;
  gap: 8px;
  min-height: 70px;
  padding: 10px;
  border: 1px solid var(--ac-glass-line);
  border-radius: 13px;
  background: linear-gradient(150deg, var(--ac-surface), color-mix(in srgb, var(--prompt-tint) 30%, var(--ac-surface)));
  box-shadow: inset 0 1px var(--ac-glass-edge), var(--ac-glass-depth);
  color: var(--ac-ink);
  font: inherit;
  text-align: start;
  cursor: pointer;
  transition: transform 150ms var(--ac-ease);
}
.conversation-examples button:hover:not(:disabled) { border-color: var(--ac-link); }
.conversation-examples button:active:not(:disabled) { transform: scale(.98); }
.conversation-examples button:disabled { cursor: not-allowed; opacity: .65; }
.conversation-example-icon { display: grid; place-items: center; width: 34px; height: 34px; border-radius: 9px; background: var(--ac-glass-hover); color: var(--ac-link); }
.conversation-example-icon svg { width: 17px; height: 17px; }
.conversation-example-copy { display: grid; gap: 4px; }
.conversation-example-copy strong { font-size: 13px; font-weight: 630; }
.conversation-example-copy small { color: var(--ac-muted); font-size: 11px; line-height: 1.45; }
.conversation-example-arrow { width: 14px; height: 14px; color: var(--ac-muted); transition: transform 150ms var(--ac-ease); }
@media (hover: hover) and (pointer: fine) {
  .conversation-examples button:hover:not(:disabled) .conversation-example-arrow { transform: translate(2px,-2px); }
}
@media (max-width: 760px) {
  .conversation-start-icon { width: 54px; height: 54px; margin-bottom: 12px; border-radius: 17px; }
  .conversation-start-icon::after { inset: 5px; border-radius: 12px; }
  .conversation-start-icon svg { width: 24px; height: 24px; }
  .conversation-start p { font-size: 12px; }
  .conversation-examples { gap: 7px; margin-top: 13px; }
  .conversation-examples button { grid-template-columns: minmax(0, 1fr) 12px; padding: 8px; min-height: 58px; gap: 4px; }
  .conversation-example-icon { display: none; }
  .conversation-example-copy strong { font-size: 12px; }
  .conversation-example-arrow { width: 12px; height: 12px; }
}
@keyframes conversation-emblem { from { transform: translateY(5px) scale(.96); opacity: .5; } to { transform: none; opacity: 1; } }
@media (prefers-reduced-motion: reduce) {
  .conversation-start-icon { animation: none; }
  .conversation-examples button, .conversation-example-arrow { transition: none; }
  .conversation-examples button:active:not(:disabled), .conversation-examples button:hover:not(:disabled) .conversation-example-arrow { transform: none; }
}
</style>
