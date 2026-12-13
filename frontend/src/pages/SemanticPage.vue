<script setup lang="ts">
import { useGuideSelection } from '../guidance'
import { computed, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElInput, ElButton } from 'element-plus'
import { workspace } from '../api/workspace'
import SemanticPanel from '../components/SemanticPanel.vue'
import { ArrowLeft, Search } from '@element-plus/icons-vue'
import { moduleIcons } from '../icons'
const route = useRoute(), router = useRouter()
const executionId = computed(() => String(route.params.executionId ?? ''))
const enteredExecution = ref(executionId.value)
watch(executionId, id => { enteredExecution.value = id })
const resultHash = computed(() => route.query.result === undefined ? undefined :
  typeof route.query.result === 'string' ? route.query.result : null)
useGuideSelection(() => executionId.value ? { kind: 'execution', id: executionId.value } : undefined)
const authorization = computed(() => workspace.authorization.value)
function loadExecution() {
  const id = enteredExecution.value.trim()
  if (id) void router.replace({ params: { executionId: id } })
}
</script>
<template>
  <section class="semantic-page quality-page quality-panel">
    <header class="quality-heading">
      <div class="quality-title"><span class="quality-glyph"><component :is="moduleIcons.semantic" aria-hidden="true" /></span><h1>独立语义复核</h1></div>
      <RouterLink class="ac-action" to="/judging"><ArrowLeft aria-hidden="true" />返回辅助评价与校准</RouterLink>
    </header>
    <form class="semantic-login quality-toolbar" @submit.prevent="loadExecution">
      <label>执行 ID
        <ElInput v-model="enteredExecution" aria-label="执行ID" placeholder="粘贴要复核的执行 ID" autocomplete="off" :spellcheck="false" />
      </label>
      <ElButton type="primary" :icon="Search" native-type="submit" :disabled="!enteredExecution.trim()">载入执行</ElButton>
    </form>
    <template v-if="authorization && executionId">
      <p class="semantic-current">当前执行 <code>{{ executionId }}</code></p>
      <SemanticPanel :execution-id="executionId" :authorization="authorization" :result-hash="resultHash" standalone />
    </template>
    <div v-else-if="authorization" class="quality-empty">
      <h2>选择要复核的执行</h2>
      <p>从运行证据页复制执行 ID，即可查看已有评价和人工复核。</p>
      <RouterLink class="ac-action" to="/workbench">打开测试工作台</RouterLink>
    </div>
  </section>
</template>
<style scoped>
.semantic-login label { display: grid; gap: 5px; color: var(--ac-muted); font-size: 12px; flex: 1 1 285px; max-width: 570px; }
.semantic-current { display: flex; flex-wrap: wrap; align-items: baseline; gap: 4px 8px; margin: 12px 0 9px; color: var(--ac-muted); font-size: 12px; }
.semantic-current code { color: var(--ac-ink); font-family: var(--ac-mono); overflow-wrap: anywhere; }
@media (max-width: 760px) { .semantic-login label { flex-basis: 100%; } }
</style>
