<script setup lang="ts">
import { computed } from 'vue'
import { ArrowRight, Clock } from '@element-plus/icons-vue'
import { CloudCog, Network } from '@lucide/vue'
import { moduleIcons } from '../icons'
import { catalog, type PageID, type Selection } from '../guidance'
import type { CopilotAccess, CopilotActivity } from '../copilot'
import InfoHint from './InfoHint.vue'
import AssistantFox from './AssistantFox.vue'

const props = defineProps<{
  page: PageID; activity: CopilotActivity; selected?: Selection; comparison?: string
  access?: CopilotAccess; checking: boolean; fresh: boolean; locked: boolean
  prompts: string[]; quickActions: string[]
  recent: { id: string; title: string; scopeLabel: string; count: number; recordedAt: number; hasPending: boolean }[]
}>()
const emit = defineEmits<{ draft: [question: string]; navigate: [action: string]; review: [id: string] }>()
const execution = computed(() => ['run','execution'].includes(props.selected?.kind ?? ''))
const tasks = computed(() => props.page === 'external-agents' ? [
  { title: '接入 Dify', icon: CloudCog, hint: '应用 API 地址、密钥与必填字段',
    question: '如何在外部 Agent 接入页登记 Dify？请说明应用 API 地址、识别必填字段和手动填写 inputs 的步骤。' },
  { title: '接入通用 HTTP', icon: Network, hint: '域名验证、消息字段与回复路径',
    question: '如何在外部 Agent 接入页登记通用 HTTP？请说明域名验证、消息字段、回复路径和多轮会话怎么配置。' },
] : [
  { title: props.selected?.kind === 'case' ? '使用这条用例' : '开始一项测试', icon: moduleIcons.workbench,
    hint: props.selected?.kind === 'case' ? '先理解预期，再准备运行条件' : '用例、版本、预检与确认步骤',
    question: props.selected?.kind === 'case' ? '解释当前选中的开发用例的目的和独立预期，再列出使用这条修订新建运行所需的条件。只提供步骤，不创建或执行运行。' : '我想从开发用例开始完成一次测试。请按顺序说明选择用例、兼容版本、检查环境、预检和确认创建运行的步骤，并指出当前应先打开哪个入口。' },
  { title: '排查环境阻塞', icon: moduleIcons.environment, hint: '服务、执行器、角色与额度',
    question: '请检查当前环境中阻止测试的项目，区分实际观察、缺少回执和仍待确认的信息，按先后顺序给出排查步骤。只读检查，不修改配置或启动服务。' },
  { title: execution.value ? '解释当前执行' : '读懂测试结果', icon: moduleIcons.evidence,
    hint: execution.value ? '对照SQL、断言和工具事件' : '分清执行状态、业务事实与评价',
    question: execution.value ? '根据当前选中的开发执行证据，分别说明规则结论、SQL事实、可能原因和建议下一步；缺少的证据标为未知，不根据回答措辞推断成功。' : '如何区分运行完成、规则通过、任务达成和AI辅助评价？查看失败执行时应该先核对哪些证据？我尚未选择执行，请先说明查看路径，不推断具体运行结果。' },
  { title: '核对比较条件', icon: moduleIcons.compare, hint: props.comparison ? '已选择两个运行，逐项核对差异' : '输入、种子、知识、故障与限制',
    question: props.comparison ? '核对当前明确选择的两个开发运行的比较条件，列出相同项、不同项和缺失证据，再说明这些结果能支持什么结论。不要把条件不一致说成改进。' : '两个版本的运行需要满足哪些条件才能比较？请给出输入、种子、知识、故障、预算和执行模式的核对清单。尚未选择两个运行，不对实际优劣下结论。' },
])
const status = computed(() => {
  if (props.activity === 'uncertain') return '原回执待查'
  if (['sending', 'thinking', 'checking'].includes(props.activity)) return '处理中'
  return props.checking ? '正在核对' : !props.access ? '状态待确认' : !props.fresh ? '状态待刷新' : props.access.enabled ? 'AI可询问' : props.access.tasks_enabled ? '可发送测试指令' : '暂不可调用'
})
</script>

<template>
  <div class="copilot-home">
    <div class="copilot-home-scope">
      <span class="copilot-home-portrait"><AssistantFox pose="ready" :activity="activity" /></span>
      <div class="copilot-home-intro">
        <h3>想先查哪一步？</h3>
        <span class="copilot-home-status" :class="{ 'is-available': fresh && (access?.enabled || access?.tasks_enabled) }">{{ status }}</span>
      </div>
      <InfoHint label="助手首页操作" text="快捷提问会填入输入框，发送前可以编辑。返回原页面可以恢复对话，也可以从最近讨论回看原回执。" />
    </div>
    <div class="copilot-task-grid" aria-label="助手任务">
      <button v-for="task in tasks" :key="task.title" type="button" :aria-label="task.title" :disabled="locked" @click="emit('draft',task.question)">
        <span class="copilot-task-icon"><component :is="task.icon" aria-hidden="true" /></span>
        <span class="copilot-task-text"><strong>{{ task.title }}</strong><span>{{ task.hint }}</span></span><ArrowRight class="copilot-task-arrow" aria-hidden="true" />
      </button>
    </div>
    <div class="copilot-home-questions" aria-label="常用问题"><button v-for="text in prompts" :key="text" type="button" :disabled="locked" @click="emit('draft',text)">{{ text }}</button></div>
    <section v-if="quickActions.length" class="copilot-home-links" aria-label="快捷入口"><h3>快捷入口</h3><div><button v-for="id in quickActions" :key="id" type="button" :disabled="locked" @click="emit('navigate',id)">{{ catalog.actions[id]?.label }}<ArrowRight aria-hidden="true" /></button></div></section>
    <section v-if="recent.length" class="copilot-home-recent" aria-label="最近讨论"><header><h3>最近讨论</h3></header><button v-for="item in recent" :key="item.id" type="button" :disabled="locked" @click="emit('review',item.id)"><Clock aria-hidden="true" /><span>{{ item.title }}<small>{{ item.scopeLabel }}</small></span><small>{{ item.hasPending ? '回执待查' : `${item.count} 轮` }}</small></button></section>
  </div>
</template>

<style scoped>
.copilot-home { width: 100%; max-width: 788px; margin: 0 auto 24px; }
.copilot-home-scope {
  display: flex; align-items: center; gap: 13px; min-height: 88px; padding: 8px 12px; margin-bottom: 12px;
  border: 1px solid var(--ac-glass-line); border-radius: 15px;
  background: radial-gradient(ellipse at 9% 28%, color-mix(in srgb, var(--ac-glass-lilac) 75%, transparent), transparent 64%), var(--ac-surface-soft);
  box-shadow: inset 0 1px var(--ac-glass-edge);
}
.copilot-home-portrait {
  display: grid; place-items: center; flex: none; width: 69px; height: 67px; --fox-size: 65px;
  border: 1px solid var(--ac-glass-line); border-radius: 19px; background: var(--ac-glass-control);
}
.copilot-home-intro { flex: 1; min-width: 0; }
.copilot-home-intro h3 { margin: 0 0 5px; color: var(--ac-ink); font-size: clamp(17px, 4cqi, 23px); line-height: 1.3; }
.copilot-home-status { display: inline-flex; align-items: center; gap: 5px; color: var(--ac-muted); font-size: 12px; }
.copilot-home-status::before { width: 6px; height: 6px; border-radius: 50%; background: currentColor; content: ''; }
.copilot-home-status.is-available::before { background: var(--ac-success); }
.copilot-task-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px; }
.copilot-task-grid > button {
  display: flex; align-items: flex-start; gap: 8px; min-width: 0; min-height: 78px; padding: 10px;
  border: 1px solid var(--ac-glass-line); border-radius: 11px; background: var(--ac-surface);
  color: var(--ac-ink); text-align: start; font: inherit; cursor: pointer; transition: transform 150ms var(--ac-ease);
}
.copilot-task-grid > button:hover:enabled { border-color: var(--ac-link); background: var(--ac-glass-control); }
.copilot-task-grid > button:active:enabled { transform: scale(.98); }
.copilot-task-icon { display: grid; place-items: center; flex: none; width: 27px; height: 27px; border-radius: 8px; background: var(--ac-glass-hover); color: var(--ac-link); }
.copilot-task-icon svg { width: 16px; height: 16px; }
.copilot-task-text { flex: 1; min-width: 0; }
.copilot-task-text strong { display: block; font-size: 13px; line-height: 1.45; font-weight: 650; }
.copilot-task-text > span { display: block; margin-top: 4px; color: var(--ac-muted); font-size: 11px; line-height: 1.55; }
.copilot-task-arrow { flex: none; width: 13px; height: 13px; margin-top: 5px; color: var(--ac-muted); }
.copilot-home-questions { display: flex; flex-wrap: wrap; gap: 6px; margin: 12px 0 15px; }
.copilot-home-questions button { min-height: 28px; padding: 4px 9px; border: 1px solid var(--ac-glass-line); border-radius: 8px; background: var(--ac-surface); color: var(--ac-text); font: inherit; font-size: 12px; cursor: pointer; }
.copilot-home-questions button:hover:enabled { background: var(--ac-glass-hover); }
.copilot-home-links h3,.copilot-home-recent h3 { margin: 0; color: var(--ac-text); font-size: 13px; font-weight: 650; }
.copilot-home-links > div { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 7px; }
.copilot-home-links button { display: inline-flex; align-items: center; gap: 5px; min-height: 27px; padding: 4px 8px; border: 1px solid var(--ac-border); border-radius: 7px; background: var(--ac-surface); color: var(--ac-text); font: inherit; font-size: 12px; cursor: pointer; }
.copilot-home-links button:hover:enabled { background: var(--ac-glass-hover); }
.copilot-home-links svg { width: 12px; height: 12px; }
.copilot-home-recent { margin-top: 15px; padding-top: 13px; border-top: 1px solid var(--ac-border); }
.copilot-home-recent header { margin-bottom: 5px; }
.copilot-home-recent > button { display: flex; align-items: center; gap: 8px; width: 100%; min-height: 38px; padding: 6px 3px; border: 0; border-bottom: 1px solid var(--ac-border); background: transparent; color: var(--ac-text); font: inherit; font-size: 12px; text-align: start; cursor: pointer; }
.copilot-home-recent > button:hover:enabled { background: var(--ac-glass-hover); }
.copilot-home-recent > button > span { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.copilot-home-recent > button > span > small { display: block; margin-top: 2px; }
.copilot-home-recent svg { flex: none; width: 15px; height: 15px; color: var(--ac-muted); }
.copilot-home-recent small { flex: none; color: var(--ac-muted); font-size: 11px; }
button:disabled { cursor: not-allowed; opacity: .55; }
button:focus-visible { outline: 2px solid var(--ac-link); outline-offset: 2px; }
@media (max-width: 760px) {
  .copilot-home-questions button,.copilot-home-links button,.copilot-home-recent > button { min-height: 44px; }
  .copilot-home-scope { min-height: 69px; gap: 9px; padding: 7px 9px; }
  .copilot-home-scope :deep(.info-hint) { min-width: 44px; min-height: 44px; }
  .copilot-home-portrait { width: 52px; height: 50px; border-radius: 13px; --fox-size: 48px; }
  .copilot-task-grid > button { min-height: 68px; padding: 7px; gap: 5px; }
  .copilot-task-arrow { display: none; }
}
@media (prefers-reduced-motion: reduce) {
  .copilot-task-grid > button { transition: none; }
  .copilot-task-grid > button:active:enabled { transform: none; }
}
</style>
