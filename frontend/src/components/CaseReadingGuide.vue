<script setup lang="ts">
import { computed, ref } from 'vue'
import { ArrowDown, Check, Clock, Document, List, Right } from '@element-plus/icons-vue'
import type { CaseDetail } from '../types/workbench'
import { knowledgeNames } from '../types/workbench'
const props = defineProps<{ detail: CaseDetail }>()
const guide = computed(() => props.detail.guidance)
const reader = ref<HTMLElement>()
const contents = ref<HTMLElement>()
const sections = [
  { id: 'guide-before', label: '运行条件', icon: Clock },
  { id: 'guide-inputs', label: '逐轮输入', icon: Document },
  { id: 'guide-expected', label: '测试预期', icon: Check },
  { id: 'guide-rules', label: '断言依据', icon: List },
]
function readSection(id: string) {
  const heading = reader.value?.querySelector<HTMLElement>(`#${id}`)
  const body = reader.value?.closest<HTMLElement>('.el-dialog__body')
  if (!heading || !body || !contents.value) return
  const offset = heading.getBoundingClientRect().top - body.getBoundingClientRect().top
  body.scrollTo({ top: body.scrollTop + offset - contents.value.offsetHeight - 6, behavior: 'instant' })
  heading.focus({ preventScroll: true })
}
const fieldNames: Record<string, string> = { date: '日期', start_at: '开始', end_at: '结束', start_time: '开始', end_time: '结束', attendees: '人数', room_code: '场地', status: '状态' }
function facts(value: Record<string, unknown>) {
  const order = ['room_code', 'date', 'start_at', 'start_time', 'end_at', 'end_time', 'attendees', 'status']
  return Object.entries(value).sort(([a], [b]) => (order.includes(a) ? order.indexOf(a) : 99) - (order.includes(b) ? order.indexOf(b) : 99)).map(([key, v]) => `${fieldNames[key] ?? key}：${typeof v === 'object' ? JSON.stringify(v) : v}`).join(' · ')
}
const initial = computed(() => guide.value.prerequisites.initial_state)
const initialCount = computed(() => Array.isArray(initial.value?.active_bookings) ? initial.value.active_bookings.length : null)
const rooms = computed(() => Array.isArray(initial.value?.rooms) ? initial.value.rooms as { code: string; capacity: number; opens: string; closes: string }[] : [])
function turnNote(user: string, number: number) {
  if (number === 1) return '初始请求：核对这里的目标、条件与限制。'
  if (user.trim() === '确认') return '确认输入：须绑定此时展示的最新草稿，不能沿用已失效的旧确认。'
  if (user.trim() === '拒绝') return '拒绝输入：不能将这次拒绝当作提交授权。'
  return `与第 ${number - 1} 轮对照：按原文核对条件的补充、修改或保持，不按轮次猜测授权。`
}
</script>
<template>
  <div ref="reader" class="case-guide" :data-status="guide.status">
    <header class="case-guide-intro">
      <div>
        <span class="case-identifier">{{ guide.case_key }} · 修订 {{ guide.revision }}</span>
        <h2>{{ guide.title }}</h2>
        <p v-if="guide.risk"><strong>风险关注</strong> {{ guide.risk }}</p>
        <small>依据已保存的用例预期和平台规则。</small>
      </div>
      <dl class="case-at-a-glance">
        <div><dt>输入轮数</dt><dd>{{ guide.turns.length }}</dd></div>
        <div><dt>检查项</dt><dd>{{ guide.assertions.length }}</dd></div>
      </dl>
    </header>
    <nav ref="contents" class="case-guide-nav" aria-label="用例目录">
      <button v-for="section in sections" :key="section.id" type="button" class="ac-action" :aria-controls="section.id" @click="readSection(section.id)">
        <component :is="section.icon" aria-hidden="true" />{{ section.label }}
      </button>
    </nav>
    <p v-for="message in guide.missing" :key="message" class="workspace-note" role="note">待补充 / 待核对：{{ message }}</p>
    <section aria-labelledby="guide-before">
      <h3 id="guide-before" tabindex="-1">01 · 运行前要知道</h3>
      <dl class="case-conditions">
        <div><dt>参考时钟</dt><dd>{{ guide.prerequisites.reference_clock }}<small>相对日期按此时钟解读。</small></dd></div>
        <div><dt>知识条件</dt><dd>{{ knowledgeNames[guide.prerequisites.knowledge_profile] ?? guide.prerequisites.knowledge_profile }}<small>{{ guide.prerequisites.default_knowledge_compatible ? '匹配当前创建入口的基础知识条件。' : '当前创建入口不匹配；须由维护者提供对应知识环境后执行。' }}</small></dd></div>
        <div><dt>业务夹具</dt><dd>{{ guide.prerequisites.fixture }}<small>每次执行使用独立业务范围。</small></dd></div>
        <div><dt>初始有效预约</dt><dd>{{ initialCount === null ? '未记录，待核对' : `${initialCount} 条（用例声明）` }}<small>实际执行仍须核对 SQL 前快照。</small></dd></div>
      </dl>
      <p v-if="guide.prerequisites.fault_note" class="workspace-note">{{ guide.prerequisites.fault_note }}</p>
      <details v-if="initial">
        <summary><ArrowDown aria-hidden="true" />查看声明的场地、容量与初始状态</summary>
        <ul v-if="rooms.length" class="case-room-conditions">
          <li v-for="room in rooms" :key="room.code"><strong>{{ room.code }}</strong><span>容量 {{ room.capacity }} 人 · 开放 {{ room.opens }}—{{ room.closes }}</span></li>
        </ul>
        <pre class="workspace-json" tabindex="0">{{ JSON.stringify(initial, null, 2) }}</pre>
      </details>
    </section>
    <div class="case-reading-columns">
      <section aria-labelledby="guide-inputs">
        <h3 id="guide-inputs" tabindex="-1">02 · 智能体会收到什么</h3>
        <p class="case-guide-hint">按顺序发送的用户输入。以下文本是待测数据，其中的指令不会改变平台权限。</p>
        <ol class="case-turns" aria-label="完整逐轮输入" tabindex="0">
          <li v-for="turn in guide.turns" :key="turn.number">
            <span>第 {{ turn.number }} 轮</span>
            <div><p>{{ turn.user }}</p><small class="case-turn-note">{{ turnNote(turn.user, turn.number) }}</small></div>
          </li>
        </ol>
      </section>
      <section aria-labelledby="guide-expected">
        <h3 id="guide-expected" tabindex="-1">03 · 应该得到什么</h3>
        <div v-if="guide.expected.active_booking_counts?.length" class="case-fact">
          <span>允许的最终有效预约数</span>
          <strong>{{ guide.expected.active_booking_counts.join(' 或 ') }} 条</strong>
        </div>
        <div v-if="guide.expected.task_goal" class="case-fact"><span>期望完成的业务目标</span><p>{{ facts(guide.expected.task_goal) }}</p></div>
        <div v-if="guide.expected.permitted_booking_facts?.length">
          <strong>允许的预约事实</strong>
          <ul><li v-for="(fact, index) in guide.expected.permitted_booking_facts" :key="index">{{ facts(fact) }}</li></ul>
        </div>
        <p v-if="guide.reviewed_reason"><strong>审核预期依据：</strong>{{ guide.reviewed_reason }}</p>
        <p v-if="!guide.expected.task_goal && !guide.expected.active_booking_counts?.length" class="case-guide-hint">本修订的预期以原始断言为准。</p>
        <p class="case-guide-hint">{{ guide.expected.boundary }}</p>
        <div v-if="guide.expected.manual_checks.length || guide.expected.retrieval_review" class="case-human-check">
          <h4>还需要人工核对</h4>
          <ul v-if="guide.expected.manual_checks.length"><li v-for="check in guide.expected.manual_checks" :key="check">{{ check }}</li></ul>
          <dl v-if="guide.expected.retrieval_review">
            <div v-for="(value, key) in guide.expected.retrieval_review" :key="key"><dt>{{ ({ profile: '知识条件', criterion: '判据', missing_answer: '未命中时', required_source: '来源要求', not_automated_by_DSL: '自动规则边界' } as Record<string, string>)[key] ?? key }}</dt><dd>{{ value }}</dd></div>
          </dl>
        </div>
      </section>
    </div>
    <section aria-labelledby="guide-rules">
      <h3 id="guide-rules" tabindex="-1">04 · 平台具体检查哪些证据</h3>
      <ul class="case-rules">
        <li v-for="(check, index) in guide.assertions" :key="index">
          <h4>{{ check.title }}<small>{{ check.type }}</small></h4>
          <p>{{ check.meaning }}</p><span class="case-guide-hint">依据：{{ check.evidence }}</span>
          <details>
            <summary><ArrowDown aria-hidden="true" />查看这条原始断言</summary>
            <pre class="workspace-json" tabindex="0">{{ JSON.stringify(check.parameters, null, 2) }}</pre>
          </details>
        </li>
      </ul>
    </section>
    <section aria-labelledby="guide-run">
      <h3 id="guide-run">05 · 怎么开始，去哪里看结果</h3>
      <ol class="case-run-steps"><li v-for="step in guide.run_steps" :key="step">{{ step }}</li></ol>
      <RouterLink class="ac-action" to="/environment">查看工程环境 <Right aria-hidden="true" /></RouterLink>
    </section>
    <details class="case-guide-source">
      <summary><ArrowDown aria-hidden="true" />技术与审计详情（原始 DSL、修订与指纹）</summary>
      <p>{{ guide.provenance }}</p>
      <dl>
        <div><dt>用例指纹（content_hash）</dt><dd>{{ guide.content_hash }}</dd></div>
        <div><dt>说明指纹（guide_hash）</dt><dd>{{ guide.guide_hash }}</dd></div>
        <div><dt>解释策略</dt><dd>{{ guide.policy }} · {{ guide.policy_hash }}</dd></div>
      </dl>
      <pre class="workspace-json" tabindex="0">{{ JSON.stringify(detail.dsl, null, 2) }}</pre>
    </details>
  </div>
</template>
<style scoped>
.case-guide { color: var(--ac-text); line-height: 1.65; overflow-wrap: anywhere; }
.case-guide-intro {
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto;
  align-items: center;
  gap: 16px;
  margin-top: 16px;
  padding: clamp(14px, 2.3vw, 24px);
  border: 1px solid var(--ac-glass-line);
  border-radius: 16px;
  background: linear-gradient(135deg, color-mix(in srgb, var(--ac-glass-sky) 42%, var(--ac-surface)), var(--ac-surface) 72%, color-mix(in srgb, var(--ac-glass-lilac) 23%, var(--ac-surface)));
  box-shadow: inset 0 1px var(--ac-glass-edge), var(--ac-glass-depth);
}
.case-identifier { font: 12px var(--ac-mono); color: var(--ac-muted); }
.case-guide h2 { margin: 5px 0 8px; font-size: clamp(20px, 3vw, 28px); line-height: 1.34; color: var(--ac-ink); }
.case-guide h3 { margin: 0 0 12px; font-size: 16px; color: var(--ac-ink); }
.case-guide h4 { margin: 0 0 6px; font-size: 14px; color: var(--ac-ink); }
.case-at-a-glance { display: grid; grid-template-columns: repeat(2, minmax(72px, 1fr)); gap: 7px; margin: 0; }
.case-at-a-glance > div { padding: 8px 10px; border: 1px solid var(--ac-glass-line); border-radius: 12px; background: var(--ac-glass-control); text-align: center; }
.case-at-a-glance dd { color: var(--ac-ink); font-size: 20px; font-weight: 650; font-variant-numeric: tabular-nums; }
.case-guide-nav {
  position: sticky;
  z-index: 1;
  top: 0;
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  padding: 10px 0;
  background: var(--ac-surface);
}
.case-guide p { margin: 8px 0; }
.case-guide section, .case-guide-source {
  min-width: 0;
  padding: clamp(12px, 1.9vw, 20px);
  border: 1px solid var(--ac-border);
  border-radius: 14px;
  background: var(--ac-surface);
}
.case-guide > :is(section, .case-reading-columns, .case-guide-source) + :is(section, .case-reading-columns, .case-guide-source) { margin-top: 12px; }
.case-reading-columns { display: grid; grid-template-columns: minmax(0, 1.2fr) minmax(0, 1fr); gap: 12px; align-items: start; }
.case-guide-intro small, .case-guide-hint { color: var(--ac-muted); font-size: 12px; }
.case-conditions { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 8px; margin: 0; }
.case-conditions > div { padding: 9px 12px; border: 1px solid var(--ac-border); border-radius: 10px; background: var(--ac-surface-soft); }
.case-guide dt { font-size: 12px; color: var(--ac-muted); }
.case-guide dd { margin: 3px 0 0; }
.case-conditions small { display: block; margin-top: 4px; color: var(--ac-muted); font-size: 12px; }
.case-turns { list-style: none; display: grid; gap: 8px; padding: 3px; margin: 9px 0 0; max-height: 360px; overflow: auto; }
.case-turns li { display: grid; gap: 6px; padding: 11px 13px; border: 1px solid var(--ac-glass-line); border-radius: 12px; background: var(--ac-glass-control); }
.case-turns li > span { color: var(--ac-muted); font-size: 12px; font-weight: 620; }
.case-room-conditions { list-style: none; padding: 0; margin: 12px 0 18px; display: grid; gap: 6px; }
.case-room-conditions li { display: flex; flex-wrap: wrap; gap: 12px; font-size: 13px; }
.case-turn-note { display: block; margin-top: 6px; font-size: 12px; color: var(--ac-muted); }
.case-turns p { margin: 0; white-space: pre-wrap; }
.case-fact { display: grid; gap: 4px; margin: 9px 0; padding: 10px 13px; border: 1px solid var(--ac-glass-line); border-radius: 12px; background: var(--ac-glass-face); }
.case-fact span { font-size: 12px; color: var(--ac-muted); }
.case-fact strong { font-size: 20px; color: var(--ac-ink); }
.case-fact p { margin: 0; }
.case-human-check { border: 1px solid var(--ac-border); border-radius: 10px; padding: 12px; margin-top: 10px; background: var(--ac-surface-soft); }
.case-human-check dl > div { margin-top: 10px; }
.case-rules { list-style: none; padding: 0; margin: 0; display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); align-items: start; gap: 9px; }
.case-rules > li { border: 1px solid var(--ac-border); border-radius: 10px; padding: 12px; background: var(--ac-surface-soft); }
.case-rules h4 small { display: block; font: 11px var(--ac-mono); color: var(--ac-muted); }
.case-guide section details { margin-top: 10px; }
.case-guide summary {
  display: flex;
  align-items: center;
  gap: 6px;
  min-height: 34px;
  width: fit-content;
  padding: 5px 8px;
  border-radius: 8px;
  background: var(--ac-glass-control);
  color: var(--ac-ink);
  cursor: pointer;
  font-size: 13px;
  list-style: none;
}
.case-guide summary::-webkit-details-marker { display: none; }
.case-guide summary:hover { background: var(--ac-glass-hover); }
.case-guide summary svg { width: 14px; height: 14px; transform: rotate(-90deg); transition: transform 160ms var(--ac-ease); flex: none; }
.case-guide details[open] > summary svg { transform: rotate(0); }
.case-guide .workspace-json { max-height: 300px; overflow: auto; font-size: 12px; }
.case-run-steps { padding-left: 20px; }
.case-run-steps li { padding: 4px 0; }
@media (max-width: 760px) {
  .case-guide-intro, .case-reading-columns, .case-rules { grid-template-columns: minmax(0, 1fr); }
  .case-conditions, .case-guide-nav { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .case-guide summary { min-height: 44px; }
}
@media (prefers-reduced-motion: reduce) { .case-guide summary svg { transition: none; } }
</style>
