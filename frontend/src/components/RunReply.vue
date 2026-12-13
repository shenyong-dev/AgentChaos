<script setup lang="ts">
import { computed } from 'vue'
import { ChevronDown } from '@lucide/vue'

const props = defineProps<{ text: string }>()
const previewLength = 96
const replyText = computed(() => props.text.trim())
const characters = computed(() => Array.from(replyText.value.replace(/\s+/g, ' ')))
const expandable = computed(() => characters.value.length > previewLength || replyText.value.split('\n').length > 3)
const preview = computed(() => characters.value.slice(0, previewLength).join('') + (characters.value.length > previewLength ? '…' : ''))
</script>

<template>
  <details v-if="expandable" class="agent-run-disclosure">
    <summary><span class="agent-run-reply-preview">{{ preview }}</span><span class="agent-run-disclosure-label">查看完整回答 <ChevronDown aria-hidden="true" /></span></summary>
    <p class="agent-run-reply-text">{{ text }}</p>
  </details>
  <p v-else class="agent-run-reply-text">{{ text }}</p>
</template>
