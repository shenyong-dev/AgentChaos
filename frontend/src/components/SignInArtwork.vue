<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue'
import loginPrism from '../assets/sign-in-prism.webp'

defineProps<{ pending: boolean }>()

const stage = ref<HTMLDivElement>(), artwork = ref<HTMLDivElement>()
const spotlight = ref<HTMLDivElement>(), flash = ref<HTMLDivElement>()
const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)')
const finePointer = window.matchMedia('(hover: hover) and (pointer: fine)')
const tracks = [
  { name: 'outer', lights: [[21, 5], [126, 4], [217, 5], [306, 4]] },
  { name: 'inner', lights: [[67, 4], [173, 5], [293, 4]] },
] as const
let frame = 0, pointerX = 0, pointerY = 0
let pulse: Animation | undefined

function followPointer(event: PointerEvent) {
  if (reducedMotion.matches || !finePointer.matches || event.pointerType === 'touch') return
  pointerX = event.clientX
  pointerY = event.clientY
  if (frame) return
  frame = requestAnimationFrame(() => {
    frame = 0
    if (!stage.value || !artwork.value || !spotlight.value) return
    const { left, top, width, height } = stage.value.getBoundingClientRect()
    if (!width || !height) return
    const x = pointerX - left, y = pointerY - top
    const horizontal = x / width - .5, vertical = y / height - .5
    artwork.value.style.transform = `translate3d(${horizontal * -15}px, ${vertical * -12}px, 0)`
    spotlight.value.style.transform = `translate3d(${x}px, ${y}px, 0) translate(-50%, -50%)`
    stage.value.setAttribute('data-tracking', '')
  })
}

function resetTracking() {
  cancelAnimationFrame(frame)
  frame = 0
  stage.value?.removeAttribute('data-tracking')
  artwork.value?.style.removeProperty('transform')
}

function lightPulse(event: PointerEvent) {
  if (reducedMotion.matches || event.button !== 0 || !stage.value || !flash.value) return
  const { left, top } = stage.value.getBoundingClientRect()
  const point = `translate3d(${event.clientX - left}px, ${event.clientY - top}px, 0) translate(-50%, -50%)`
  const easing = getComputedStyle(stage.value).getPropertyValue('--ac-ease').trim()
  pulse?.cancel()
  pulse = flash.value.animate([
    { transform: `${point} scale(.84)`, opacity: .76 },
    { transform: `${point} scale(1.2)`, opacity: 0 },
  ], { duration: 180, easing })
}

function stopEffects() {
  resetTracking()
  pulse?.cancel()
}
onMounted(() => reducedMotion.addEventListener('change', stopEffects))
onBeforeUnmount(() => {
  reducedMotion.removeEventListener('change', stopEffects)
  stopEffects()
})
</script>

<template>
  <div ref="stage" class="sign-in-brand" :data-verifying="pending || undefined"
    @pointerenter.passive="followPointer"
    @pointermove.passive="followPointer" @pointerleave="resetTracking" @pointercancel="resetTracking" @pointerdown.passive="lightPulse">
    <div ref="artwork" class="sign-in-art" aria-hidden="true"><img :src="loginPrism" alt="" decoding="async" fetchpriority="high" /></div>
    <div class="sign-in-particles" aria-hidden="true">
      <div v-for="track in tracks" :key="track.name" class="sign-in-orbit" :class="`sign-in-orbit--${track.name}`">
        <i v-for="[angle, size] in track.lights" :key="angle" :style="{ '--particle-angle': `${angle}deg`, '--particle-size': `${size}px` }"></i>
      </div>
    </div>
    <div ref="spotlight" class="sign-in-spotlight" aria-hidden="true"></div>
    <div ref="flash" class="sign-in-flash" aria-hidden="true"></div>
  </div>
</template>

<style scoped>
.sign-in-brand {
  --sign-in-orbit-line: color-mix(in srgb, var(--ac-link) 25%, transparent);
  position: relative; grid-area: art; isolation: isolate; min-width: 0; aspect-ratio: 1.05;
}
.sign-in-brand::before, .sign-in-brand::after { content: ''; position: absolute; pointer-events: none; z-index: -2; }
.sign-in-brand::before {
  inset: 9% -5% 6%;
  background: radial-gradient(ellipse at center, color-mix(in srgb, var(--ac-glass-sky) 70%, transparent), transparent 69%);
  opacity: .58; transition: opacity 180ms var(--ac-ease);
}
.sign-in-brand[data-verifying]::before { opacity: 1; }
.sign-in-brand::after {
  inset: 72% 11% 4%;
  background: radial-gradient(ellipse at center, color-mix(in srgb, var(--ac-link) 19%, transparent), transparent 67%);
}
.sign-in-art, .sign-in-particles {
  position: absolute; z-index: -1; pointer-events: none;
}
.sign-in-art { inset: -2% -4% 1%; transition: transform 180ms var(--ac-ease); }
.sign-in-art img { display: block; width: 100%; height: 100%; object-fit: contain; }
.sign-in-particles { inset: 0; }
.sign-in-orbit {
  position: absolute; top: 53%; left: 50%; width: 92%; aspect-ratio: 1; border: 1px solid var(--sign-in-orbit-line);
  border-radius: 50%; transform: translate(-50%, -50%) rotate(-27deg) scaleY(.61);
}
.sign-in-orbit--inner {
  top: 56%; width: 74%; transform: translate(-50%, -50%) rotate(20deg) scaleY(.52);
  border-color: transparent var(--sign-in-orbit-line) var(--sign-in-orbit-line) transparent;
}
.sign-in-orbit i {
  position: absolute; inset: 0; transform: rotate(var(--particle-angle));
  animation: sign-in-orbit 15s linear infinite;
}
.sign-in-orbit--inner i { animation-duration: 11s; animation-direction: reverse; }
.sign-in-orbit i::before {
  content: ''; position: absolute; top: 50%; left: 100%; width: var(--particle-size); height: calc(var(--particle-size) * 1.6);
  border-radius: 75%; transform: translate(-50%, -50%);
  background: #f5fbff; box-shadow: 0 0 0 1px #6394f9a8, 0 0 7px 2px #6394f9a1;
}
.sign-in-orbit--inner i::before {
  background: #eefcfc; box-shadow: 0 0 0 1px #4fb6c89c, 0 0 6px 2px #4fb6c88e;
}
.sign-in-brand[data-tracking] .sign-in-orbit i { animation-play-state: paused; }
@keyframes sign-in-orbit {
  from { transform: rotate(var(--particle-angle)); }
  to { transform: rotate(calc(var(--particle-angle) + 1turn)); }
}
.sign-in-spotlight, .sign-in-flash {
  position: absolute; top: 0; left: 0; pointer-events: none;
  aspect-ratio: 1; border-radius: 50%; mix-blend-mode: screen; opacity: 0;
}
.sign-in-spotlight {
  width: clamp(175px, 24vw, 340px);
  background: radial-gradient(circle closest-side, #d7efffb3, #7fafff42 43%, transparent);
  transition: opacity 165ms var(--ac-ease);
}
.sign-in-brand[data-tracking] .sign-in-spotlight { opacity: 1; }
.sign-in-flash {
  width: 152px;
  background: radial-gradient(circle closest-side, #e6f5ffa8, #8eb4ff58 53%, transparent);
}
@media (max-width: 760px) {
  .sign-in-brand { height: clamp(161px, 46vw, 204px); aspect-ratio: auto; }
  .sign-in-art { inset: -5% 4% -4%; }
  .sign-in-orbit { width: min(88%, 224px); }
  .sign-in-orbit--inner { width: min(74%, 183px); }
}
@media (max-width: 760px) and (max-height: 660px) {
  .sign-in-brand { height: 134px; }
  .sign-in-orbit { width: min(77%, 178px); }
  .sign-in-orbit--inner { width: min(67%, 151px); }
}
@media (prefers-reduced-motion: reduce) {
  .sign-in-art, .sign-in-brand::before { transition: none; }
  .sign-in-orbit i { animation: none; }
  .sign-in-spotlight, .sign-in-flash { display: none; }
}
</style>
