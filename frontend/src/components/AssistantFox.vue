<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import type { CopilotActivity } from '../copilot'

const props = withDefaults(defineProps<{
  pose?: 'awake' | 'alert' | 'ready' | 'inspect' | 'nod'
  blink?: boolean
  activity?: CopilotActivity
}>(), { pose: 'awake' })
const closingEyes = ref(false)
const frame = computed(() => closingEyes.value ? 'blink' : props.pose)

watch(() => props.blink && props.pose === 'awake' && (!props.activity || props.activity === 'idle'), (idle, _, cleanup) => {
  closingEyes.value = false
  if (!idle) return
  const reduced = window.matchMedia('(prefers-reduced-motion: reduce)')
  let finish: ReturnType<typeof setTimeout> | undefined
  const timer = setInterval(() => {
    if (reduced.matches || document.hidden) return
    closingEyes.value = true
    finish = setTimeout(() => { closingEyes.value = false }, 150)
  }, 7800)
  cleanup(() => { clearInterval(timer); clearTimeout(finish) })
}, { immediate: true })
</script>

<template>
  <span class="assistant-fox" :data-pose="frame" :data-activity="activity" aria-hidden="true">
    <span v-if="activity" class="assistant-fox-motion"></span>
  </span>
</template>

<style scoped>
.assistant-fox {
  display: inline-block;
  position: relative;
  flex: none;
  width: var(--fox-size, 42px);
  aspect-ratio: 1;
  transition: transform 150ms var(--ac-ease);
}
.assistant-fox::before, .assistant-fox-motion {
  position: absolute;
  inset: 0;
  background-size: 300% 200%;
  background-repeat: no-repeat;
  transition: opacity 150ms var(--ac-ease);
}
.assistant-fox::before {
  content: '';
  background-image: url('../assets/assistant-fox.webp');
  background-position: inherit;
}
.assistant-fox-motion {
  background-image: url('../assets/assistant-fox-motion.webp');
  background-position: 0 0;
  opacity: 0;
}
.assistant-fox[data-pose=blink] { background-position: 50% 0; }
.assistant-fox[data-pose=alert] { background-position: 100% 0; transform: translateY(-2px) rotate(-3deg); }
.assistant-fox[data-pose=ready] { background-position: 0 100%; transform: translateY(-1px); }
.assistant-fox[data-pose=inspect] { background-position: 50% 100%; transform: translateY(-2px); }
.assistant-fox[data-pose=nod] { background-position: 100% 100%; transform: rotate(3deg); }
.assistant-fox[data-activity]:not([data-activity=idle])::before { opacity: 0; }
.assistant-fox[data-activity]:not([data-activity=idle]) .assistant-fox-motion { opacity: 1; }
.assistant-fox[data-activity=typing] { transform: perspective(160px) rotateY(-8deg) rotate(2deg); }
.assistant-fox[data-activity=sending] { transform: perspective(160px) translateY(-3px) rotateX(-6deg) scale(1.04); }
.assistant-fox[data-activity=sending] .assistant-fox-motion { background-position: 50% 0; }
.assistant-fox[data-activity=thinking] { transform: perspective(160px) rotateY(9deg) rotate(-2deg); }
.assistant-fox[data-activity=thinking] .assistant-fox-motion { background-position: 100% 0; }
.assistant-fox[data-activity=answered] { transform: translateY(-2px) rotate(-4deg); }
.assistant-fox[data-activity=answered] .assistant-fox-motion { background-position: 0 100%; }
.assistant-fox:is([data-activity=failed], [data-activity=uncertain]) { transform: rotate(3deg); }
.assistant-fox:is([data-activity=failed], [data-activity=uncertain]) .assistant-fox-motion { background-position: 50% 100%; }
.assistant-fox[data-activity=checking] { transform: perspective(160px) rotateY(-7deg) translateY(-1px); }
.assistant-fox[data-activity=checking] .assistant-fox-motion { background-position: 100% 100%; }
@media (prefers-reduced-motion: reduce) {
  .assistant-fox[data-pose] { transition: none; transform: none; }
  .assistant-fox::before, .assistant-fox-motion { transition: none; }
  .assistant-fox[data-pose=blink] { background-position: 0 0; }
}
</style>
