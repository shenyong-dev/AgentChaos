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
  display: flex; align-items: center; gap: 14px; min-height: 90px; padding: 11px 15px; margin-bottom: 14px;
  border: 1px solid var(--ac-glass-line); border-radius: 18px;
  background:
    radial-gradient(120% 140% at 6% 18%, color-mix(in srgb, var(--ac-glass-lilac) 72%, transparent), transparent 58%),
    radial-gradient(110% 130% at 96% 0%, color-mix(in srgb, var(--ac-glass-sky) 54%, transparent), transparent 60%),
    var(--ac-surface);
  box-shadow: inset 0 1px var(--ac-glass-edge), var(--ac-shadow);
}
.copilot-home-portrait {
  display: grid; place-items: center; flex: none; width: 68px; height: 66px; --fox-size: 64px;
  border: 1px solid var(--ac-glass-line); border-radius: 18px;
  background: var(--ac-glass-control);
  box-shadow: inset 0 1px var(--ac-glass-edge), 0 2px 8px rgb(20 35 62 / 6%);
}
.copilot-home-intro { flex: 1; min-width: 0; }
.copilot-home-intro h3 { margin: 0 0 6px; color: var(--ac-ink); font-size: clamp(17px, 4cqi, 22px); font-weight: 700; letter-spacing: -.015em; line-height: 1.3; }
.copilot-home-status {
  display: inline-flex; align-items: center; gap: 6px; padding: 2px 10px;
  border: 1px solid var(--ac-glass-line); border-radius: 999px;
  background: color-mix(in srgb, var(--ac-surface) 80%, var(--ac-glass-hover));
  color: var(--ac-muted); font-size: 11.5px; font-weight: 560; line-height: 1.5;
}
.copilot-home-status::before { width: 6px; height: 6px; border-radius: 50%; background: currentColor; content: ''; }
.copilot-home-status.is-available { color: var(--ac-text); }
.copilot-home-status.is-available::before { background: var(--ac-success); box-shadow: 0 0 0 3px color-mix(in srgb, var(--ac-success) 18%, transparent); }

.copilot-task-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px; }
.copilot-task-grid > button {
  display: flex; align-items: flex-start; gap: 9px; min-width: 0; min-height: 78px; padding: 12px;
  border: 1px solid var(--ac-glass-line); border-radius: 15px;
  background: linear-gradient(145deg, color-mix(in srgb, var(--ac-glass-sky) 22%, var(--ac-surface)), color-mix(in srgb, var(--ac-surface-soft) 64%, var(--ac-surface)));
  box-shadow: inset 0 1px var(--ac-glass-edge), 0 1px 3px rgb(20 35 62 / 4%);
  color: var(--ac-ink); text-align: start; font: inherit; cursor: pointer;
  transition: transform 160ms var(--ac-ease), border-color 160ms var(--ac-ease), background 160ms var(--ac-ease), box-shadow 160ms var(--ac-ease);
}
.copilot-task-grid > button:hover:enabled {
  border-color: var(--ac-border-hover);
  background: linear-gradient(145deg, color-mix(in srgb, var(--ac-glass-hover) 88%, var(--ac-surface)), var(--ac-surface));
  box-shadow: inset 0 1px var(--ac-glass-edge), var(--ac-shadow-hover);
}
.copilot-task-grid > button:active:enabled { transform: scale(.985); }
.copilot-task-icon {
  display: grid; place-items: center; flex: none; width: 32px; height: 32px;
  border: 1px solid color-mix(in srgb, var(--ac-glass-line) 80%, transparent); border-radius: 10px;
  background: var(--ac-accent-soft); color: var(--ac-link);
  box-shadow: inset 0 1px var(--ac-glass-edge);
}
.copilot-task-grid > button:nth-child(2) .copilot-task-icon {
  background: color-mix(in srgb, var(--ac-glass-lilac) 62%, var(--ac-surface));
  border-color: color-mix(in srgb, var(--ac-glass-lilac) 85%, var(--ac-glass-line));
}
.copilot-task-grid > button:nth-child(3) .copilot-task-icon {
  background: var(--el-color-success-light-9);
  border-color: var(--el-color-success-light-8);
  color: var(--ac-success);
}
.copilot-task-grid > button:nth-child(4) .copilot-task-icon {
  background: var(--el-color-warning-light-9);
  border-color: var(--el-color-warning-light-8);
  color: var(--ac-warning);
}
.copilot-task-icon svg { width: 16px; height: 16px; }
.copilot-task-text { flex: 1; min-width: 0; }
.copilot-task-text strong { display: block; font-size: 13.5px; line-height: 1.4; font-weight: 660; letter-spacing: -.01em; }
.copilot-task-text > span { display: block; margin-top: 3px; color: var(--ac-muted); font-size: 12px; line-height: 1.48; text-wrap: pretty; }
.copilot-task-arrow { flex: none; width: 12px; height: 12px; margin-top: 4px; color: var(--ac-muted); transition: transform 160ms var(--ac-ease), color 160ms var(--ac-ease); }
.copilot-task-grid > button:hover:enabled .copilot-task-arrow { color: var(--ac-link); transform: translateX(2.5px); }

.copilot-home-questions { display: flex; flex-wrap: wrap; gap: 8px; margin: 13px 0 17px; }
.copilot-home-questions button {
  min-height: 32px; padding: 5px 14px;
  border: 1px solid var(--ac-glass-line); border-radius: 999px;
  background: linear-gradient(135deg, color-mix(in srgb, var(--ac-glass-lilac) 30%, var(--ac-surface)), color-mix(in srgb, var(--ac-accent-soft) 62%, var(--ac-surface)));
  box-shadow: inset 0 1px var(--ac-glass-edge);
  color: var(--ac-ink); font: inherit; font-size: 12.5px; font-weight: 530; cursor: pointer;
  transition: background 150ms var(--ac-ease), border-color 150ms var(--ac-ease), color 150ms var(--ac-ease), transform 150ms var(--ac-ease);
}
.copilot-home-questions button:hover:enabled { border-color: var(--ac-border-hover); background: var(--ac-glass-hover); color: var(--ac-link); }
.copilot-home-questions button:active:enabled { transform: scale(.98); }

.copilot-home-links h3, .copilot-home-recent h3 { margin: 0; color: var(--ac-muted); font-size: 12px; font-weight: 660; letter-spacing: .02em; }
.copilot-home-links > div { display: flex; flex-wrap: wrap; gap: 7px; margin-top: 8px; }
.copilot-home-links button {
  display: inline-flex; align-items: center; gap: 6px; min-height: 32px; padding: 5px 12px;
  border: 1px solid var(--ac-glass-line); border-radius: 10px;
  background: var(--ac-glass-control);
  box-shadow: inset 0 1px var(--ac-glass-edge), 0 1px 2px rgb(20 35 62 / 3%);
  color: var(--ac-ink); font: inherit; font-size: 12.5px; font-weight: 540; cursor: pointer;
  transition: background 150ms var(--ac-ease), border-color 150ms var(--ac-ease), transform 150ms var(--ac-ease);
}
.copilot-home-links button:hover:enabled { border-color: var(--ac-border-hover); background: var(--ac-glass-hover); }
.copilot-home-links button:active:enabled { transform: scale(.98); }
.copilot-home-links svg { width: 12px; height: 12px; color: var(--ac-link); transition: transform 150ms var(--ac-ease); }
.copilot-home-links button:hover:enabled svg { transform: translateX(2px); }

.copilot-home-recent {
  display: grid; gap: 7px;
  margin-top: 18px; padding-top: 15px;
  border-top: 1px solid color-mix(in srgb, var(--ac-glass-line) 70%, transparent);
}
.copilot-home-recent header { margin-bottom: 2px; }
.copilot-home-recent > button {
  display: grid; grid-template-columns: auto minmax(0, 1fr) auto; align-items: center; gap: 10px;
  width: 100%; min-height: 52px; padding: 9px 12px;
  border: 1px solid color-mix(in srgb, var(--ac-glass-line) 76%, transparent); border-radius: 13px;
  background: linear-gradient(145deg, color-mix(in srgb, var(--ac-accent-soft) 44%, var(--ac-surface)), var(--ac-surface-soft));
  box-shadow: inset 0 1px var(--ac-glass-edge);
  color: var(--ac-ink); font: inherit; font-size: 12.5px; text-align: start; cursor: pointer;
  transition: background 150ms var(--ac-ease), border-color 150ms var(--ac-ease), box-shadow 150ms var(--ac-ease), transform 150ms var(--ac-ease);
}
.copilot-home-recent > button:hover:enabled {
  border-color: var(--ac-border-hover);
  background: linear-gradient(145deg, var(--ac-glass-hover), var(--ac-surface));
  box-shadow: inset 0 1px var(--ac-glass-edge), 0 2px 10px rgb(20 38 70 / 5%);
}
.copilot-home-recent > button:active:enabled { transform: scale(.99); }
.copilot-home-recent > button > span { flex: 1; min-width: 0; font-weight: 550; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.copilot-home-recent > button > span > small { display: block; margin-top: 3px; font-weight: 450; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.copilot-home-recent svg {
  flex: none; width: 15px; height: 15px; padding: 6px; box-sizing: content-box;
  border-radius: 9px; background: color-mix(in srgb, var(--ac-accent-soft) 82%, var(--ac-surface)); color: var(--ac-link);
}
.copilot-home-recent small { flex: none; color: var(--ac-muted); font-size: 11.5px; }
.copilot-home-recent > button > small {
  padding: 2px 9px; border: 1px solid var(--ac-glass-line); border-radius: 999px;
  background: var(--ac-surface); font-size: 11px; font-weight: 560; font-variant-numeric: tabular-nums;
}
button:disabled { cursor: not-allowed; opacity: .55; }
button:focus-visible { outline: 2px solid var(--ac-link); outline-offset: 2px; }
@media (max-width: 760px) {
  .copilot-home-questions button, .copilot-home-links button, .copilot-home-recent > button { min-height: 44px; }
  .copilot-home-scope { min-height: 72px; gap: 10px; padding: 9px 11px; border-radius: 15px; }
  .copilot-home-scope :deep(.info-hint) { min-width: 44px; min-height: 44px; }
  .copilot-home-portrait { width: 52px; height: 50px; border-radius: 14px; --fox-size: 48px; }
  .copilot-task-grid { gap: 8px; }
  .copilot-task-grid > button { min-height: 74px; padding: 10px; gap: 8px; border-radius: 13px; }
  .copilot-task-icon { width: 30px; height: 30px; border-radius: 9px; }
  .copilot-task-icon svg { width: 15px; height: 15px; }
  .copilot-task-arrow { display: none; }
}
@media (prefers-reduced-motion: reduce) {
  .copilot-task-grid > button, .copilot-task-arrow, .copilot-home-questions button,
  .copilot-home-links button, .copilot-home-links svg, .copilot-home-recent > button { transition: none; }
  .copilot-task-grid > button:active:enabled, .copilot-home-questions button:active:enabled,
  .copilot-home-links button:active:enabled, .copilot-home-recent > button:active:enabled,
  .copilot-task-grid > button:hover:enabled .copilot-task-arrow, .copilot-home-links button:hover:enabled svg { transform: none; }
}
</style>
