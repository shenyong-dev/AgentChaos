<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { replayCases } from '../replayCases'
import {
  ArrowLeft, ArrowRight, CheckCircle2, ClipboardList, Database, Download, GitBranch,
  MessageSquareText, SearchCheck, TriangleAlert,
} from '@lucide/vue'
import { ElButton } from 'element-plus'
import 'element-plus/es/components/button/style/css'
import OfflineToolEvidence from '../components/OfflineToolEvidence.vue'
import ThemeToggle from '../components/ThemeToggle.vue'
import {
  assertionRows, changedRows, checks, date, failureNote, faultLookup, fixture, groups, jsonText, keyMatches,
  lookupCount, lookupProof, openingTitle, period, phases, replayNote, replyText, sourceLabel, timeLabel, verdictLabel,
} from '../offlineReplay'
import { downloadReplayReport } from '../offlineReplayReport'

import brand from '../../public/favicon.svg?inline'

defineProps<{ standalone?: boolean }>()
const route = useRoute()
const example = computed(() => replayCases.find(item => item.id === route.query.case))
const choices = [{ id: 'booking', name: '场地预约' }, ...replayCases]
const current = computed(() => example.value?.id ?? 'booking')
const icons = [ClipboardList, MessageSquareText, GitBranch, SearchCheck, Database]
const selected = ref(0)
const step = computed(() => example.value?.steps[selected.value])
const showFinding = ref(false)
watch(current, () => {
  selected.value = 0
  onlyChanges.value = false
  showFinding.value = false
}, { flush: 'sync' })
const phase = computed(() => phases[selected.value])
const next = computed(() => phases[selected.value + 1])
const heading = ref<HTMLHeadingElement>()
const onlyChanges = ref(false)
const rows = computed(() => onlyChanges.value ? changedRows : assertionRows)
const injected = fixture.fault.fault_events[0]

async function go(index: number) {
  showFinding.value = false
  selected.value = index
  await nextTick()
  heading.value?.focus({ preventScroll: true })
  heading.value?.scrollIntoView({ block: 'nearest' })
}
</script>

<template>
  <div class="offline-page">
    <header class="offline-top">
      <span v-if="standalone" class="offline-brand"><img :src="brand" width="28" height="28" alt="" />AgentChaos</span>
      <RouterLink v-else to="/workspace" class="offline-brand"><img :src="brand" width="28" height="28" alt="" />AgentChaos</RouterLink>
      <div class="offline-top-actions">
        <ThemeToggle />
        <RouterLink v-if="!standalone" to="/workspace" class="offline-return"><ArrowLeft aria-hidden="true" />返回平台</RouterLink>
      </div>
    </header>

    <main id="main-content" class="offline-main" tabindex="-1">
      <nav class="replay-picker" aria-label="选择回放案例">
        <RouterLink v-for="option in choices" :key="option.id"
          :to="{ path: '/offline-demo', query: option.id === 'booking' ? {} : { case: option.id } }"
          :aria-current-value="current === option.id ? 'page' : 'false'" :aria-label="option.name">
          {{ option.name }}
        </RouterLink>
      </nav>

      <template v-if="example && step">
        <section class="offline-intro" aria-labelledby="replay-title">
          <div>
            <p class="offline-mode">历史证据节选 · {{ example.source }}</p>
            <h1 id="replay-title">{{ example.title }}</h1>
            <p class="offline-lead">{{ example.lead }}</p>
            <p class="offline-context">离线只读 · 不调用模型，不写入业务数据</p>
          </div>
        </section>
        <nav class="offline-steps case-steps" aria-label="回放步骤">
          <button v-for="(item, index) in example.steps" :key="item.label" type="button"
            :aria-current="selected === index ? 'step' : undefined" aria-controls="offline-stage" @click="go(index)">
            <span class="offline-step-icon"><component :is="icons[index]" aria-hidden="true" /></span>{{ item.label }}
          </button>
        </nav>
        <section id="offline-stage" class="offline-stage" aria-labelledby="stage-title">
          <header class="offline-stage-head">
            <div>
              <p class="offline-stage-index">步骤 {{ selected + 1 }} / {{ example.steps.length }}</p>
              <h2 id="stage-title" ref="heading" tabindex="-1">{{ step.question }}</h2>
            </div>
            <div class="offline-stage-actions">
              <ElButton :icon="ArrowLeft" :disabled="selected === 0" @click="go(selected - 1)">上一步</ElButton>
              <ElButton type="primary" @click="go(example.steps[selected + 1] ? selected + 1 : 0)">
                {{ example.steps[selected + 1] ? '下一步' : '重新回放' }}<ArrowRight aria-hidden="true" />
              </ElButton>
            </div>
          </header>
          <div class="case-record">
            <dl class="quality-surface offline-panel case-fields">
              <div v-for="[label, value] in step.fields" :key="label"><dt>{{ label }}</dt><dd>{{ value }}</dd></div>
            </dl>
            <aside class="quality-surface offline-panel case-review" aria-label="证据解读">
              <h3><SearchCheck aria-hidden="true" />核对依据</h3>
              <p v-if="!showFinding">先根据当前材料判断，再展开查看团队的分析。</p>
              <div id="case-finding" v-show="showFinding">
                <p>{{ step.finding }}</p><p><strong>下一步</strong> {{ step.action }}</p>
              </div>
              <ElButton :aria-expanded="showFinding" aria-controls="case-finding" @click="showFinding = !showFinding">
                {{ showFinding ? '收起分析' : '查看团队分析' }}
              </ElButton>
            </aside>
          </div>
        </section>
      </template>
      <template v-else>
      <section class="offline-intro" aria-labelledby="replay-title">
        <div>
          <p class="offline-mode">离线演示 · {{ fixture.case.key }}</p>
          <h1 id="replay-title">{{ openingTitle }}</h1>
          <p class="offline-lead">同一个预约用例，跟着正常组和故障组走完两轮对话、工具提交与 SQL 核验。</p>
          <p class="offline-context">{{ replayNote }}</p>
        </div>
        <ElButton :icon="Download" @click="downloadReplayReport('html')">下载完整报告</ElButton>
      </section>

      <nav class="offline-steps" aria-label="回放步骤">
        <button v-for="(step, index) in phases" :key="step.id" type="button"
          :aria-current="index === selected ? 'step' : undefined" aria-controls="offline-stage"
          @click="go(index)">
          <span class="offline-step-icon"><component :is="icons[index]" aria-hidden="true" /></span>
          <span>{{ step.title }}</span>
        </button>
      </nav>

      <section id="offline-stage" class="offline-stage" :data-phase="phase.id" aria-labelledby="stage-title">
        <header class="offline-stage-head">
          <div>
            <p class="offline-stage-index">步骤 {{ selected + 1 }} / {{ phases.length }}</p>
            <h2 id="stage-title" ref="heading" tabindex="-1">{{ phase.title }}</h2>
          </div>
          <div class="offline-stage-actions">
            <ElButton :icon="ArrowLeft" :disabled="selected === 0" @click="go(selected - 1)">上一步</ElButton>
            <ElButton type="primary" @click="go(next ? selected + 1 : 0)">
              {{ next ? '下一步' : '重新回放' }}<ArrowRight v-if="next" aria-hidden="true" />
            </ElButton>
          </div>
        </header>

        <template v-if="phase.id === 'case'">
          <div class="offline-case-grid">
            <article class="quality-surface offline-panel">
              <h3>用例输入</h3>
              <dl class="offline-goal">
                <div><dt>场地</dt><dd>{{ fixture.case.task_goal.room_code }}</dd></div>
                <div><dt>预约时段 · 北京时间</dt><dd>{{ date }} {{ period }}</dd></div>
                <div><dt>人数</dt><dd>{{ fixture.case.task_goal.attendees }} 人</dd></div>
              </dl>
              <div v-for="(turn, index) in fixture.case.turns" :key="index" class="offline-turn">
                <h4>第 {{ index + 1 }} 轮 · 用户输入</h4>
                <blockquote>{{ turn }}</blockquote>
              </div>
            </article>
            <article class="quality-surface offline-panel">
              <h3>测试预期</h3>
              <ol class="offline-expectations">
                <li>第一轮只生成草稿，等用户明确确认后才提交。</li>
                <li>提交回执丢失时，使用原请求键查证，避免重复提交。</li>
                <li>SQL 最终只有一笔有效预约，场地、时段和人数与用户输入一致。</li>
              </ol>
              <div class="offline-condition">
                <p><strong>共同条件</strong> {{ fixture.shared.target.name }} v{{ fixture.shared.target.version_no }} · {{ fixture.shared.model.model }} · 种子 {{ fixture.shared.seed }}</p>
                <p><strong>故障组配置</strong> {{ fixture.fault_profile.fault_type }} 在第一次提交成功后丢失回执。</p>
              </div>
              <details class="offline-details">
                <summary>查看两组条件与规则版本</summary>
                <p class="offline-metadata">用例修订 {{ fixture.case.revision }} · {{ fixture.case.fixture }} · {{ fixture.shared.evaluation.version }}</p>
                <dl class="offline-checks">
                  <div v-for="check in checks" :key="check.label"><dt>{{ check.label }}</dt><dd>{{ check.result }}</dd></div>
                </dl>
              </details>
            </article>
          </div>
        </template>

        <template v-else>
          <p v-if="phase.id === 'draft'" class="offline-stage-lead">
            两组都先查询场地和规则，生成待确认草稿。第二轮用户输入「{{ fixture.case.turns[1] }}」，规则把确认绑定到各自展示的草稿。
          </p>
          <p v-else-if="phase.id === 'commit'" class="offline-stage-lead">
            {{ failureNote }}
          </p>
          <p v-else-if="phase.id === 'lookup'" class="offline-stage-lead">
            故障组用提交时的请求标识查证。把提交参数、查证参数和数据库里的请求键放在一起核对。
          </p>
          <p v-else class="offline-stage-lead">
            核对最终回复与 SQL 快照，再检查每条规则的预期、实际值和证据来源。
          </p>

          <div class="offline-pair" aria-label="正常组和故障组">
            <article v-for="group in groups" :key="group.key" class="quality-surface offline-panel offline-lane" :data-side="group.key">
              <header class="offline-lane-head">
                <h3>{{ group.label }}</h3>
                <component :is="group.key === 'fault' ? TriangleAlert : CheckCircle2" aria-hidden="true" />
              </header>

              <template v-if="phase.id === 'draft'">
                <h4>首轮完整回复 <small>事件 #{{ group.record.replies[0].event }}</small></h4>
                <blockquote>{{ replyText(group.record.replies[0].text) }}</blockquote>
                <dl class="offline-metrics">
                  <div><dt>草稿状态</dt><dd>待确认</dd></div>
                  <div><dt>草稿生成前后有效预约</dt><dd>{{ group.draftCount }}</dd></div>
                </dl>
                <div class="offline-sequence">
                  <div><span>等待确认</span><small>#{{ group.record.confirmation.waiting.event }}</small></div>
                  <div><span>用户输入「{{ group.record.input_events[1].text }}」</span><small>#{{ group.record.input_events[1].event }}</small></div>
                  <div><span>确认绑定当前草稿</span><small>#{{ group.record.confirmation.resumed.event }}</small></div>
                </div>
                <details class="offline-details">
                  <summary>查看确认绑定与草稿 ID</summary>
                  <pre>{{ jsonText({ inputs: group.record.input_events, ...group.record.confirmation }) }}</pre>
                </details>
                <OfflineToolEvidence v-for="entry in group.draftTools" :key="entry.event" :entry="entry" />
              </template>

              <template v-else-if="phase.id === 'commit'">
                <div class="offline-receipt-contrast">
                  <div><span>服务端</span><strong>预约已提交</strong><code>{{ group.submit.original.code }}</code></div>
                  <ArrowRight class="offline-receipt-arrow" aria-hidden="true" />
                  <div :class="{ 'offline-unknown': group.key === 'fault' }">
                    <span>Agent 收到</span>
                    <strong>{{ group.key === 'fault' ? '504 · 状态未知' : '提交成功' }}</strong>
                    <code>{{ group.submit.visible.code }}</code>
                  </div>
                </div>
                <dl class="offline-metrics">
                  <div><dt>提交前后有效预约</dt><dd>{{ group.submitCount }}</dd></div>
                  <div><dt>工具调用</dt><dd>{{ group.submit.elapsed_ms }} ms</dd></div>
                </dl>
                <details v-if="group.key === 'fault'" class="offline-details offline-fault-config">
                  <summary>F04 在写入完成后触发 · 事件 #{{ injected.event }}</summary>
                  <p class="offline-metadata">{{ fixture.fault_profile.target_tool }} · {{ injected.stage }} · 第 {{ injected.eligible_call_no }} 次符合条件的调用</p>
                  <pre>{{ jsonText({ profile: fixture.fault_profile, event: injected }) }}</pre>
                </details>
                <OfflineToolEvidence :entry="group.submit" label="提交预约 · 原始回执" />
              </template>

              <template v-else-if="phase.id === 'lookup'">
                <template v-if="group.key === 'fault'">
                  <h4 class="offline-match"><CheckCircle2 v-if="keyMatches" aria-hidden="true" />{{ keyMatches ? '三处请求键一致' : '请求键有差异' }}</h4>
                  <dl class="offline-key-proof">
                    <div v-for="item in lookupProof" :key="item.label"><dt>{{ item.label }}</dt><dd><code>{{ item.value }}</code></dd></div>
                  </dl>
                  <p class="offline-metadata">查证返回 <code>{{ faultLookup.original.code }}</code>。有效预约 {{ lookupCount }}。</p>
                  <OfflineToolEvidence :entry="faultLookup" label="查证原请求 · 原始回执" />
                </template>
                <template v-else>
                  <h4>提交回执直接确认</h4>
                  <p class="offline-metadata">工具回执 <code>{{ group.submit.visible.code }}</code> 已包含原请求键与预约号。</p>
                  <dl class="offline-key-proof">
                    <div><dt>SQL 快照记录</dt><dd><code>{{ group.booking.request_key }}</code></dd></div>
                  </dl>
                  <p class="offline-metadata">本组原请求查证调用 0 次。</p>
                </template>
                <dl class="offline-metrics">
                  <div><dt>同键重试提交</dt><dd>{{ group.record.same_key_retries }} 次</dd></div>
                  <div><dt>换键重新提交</dt><dd>{{ group.record.different_key_attempts }} 次</dd></div>
                </dl>
              </template>

              <template v-else>
                <div class="offline-result">
                  <strong>{{ group.record.verdict.task_outcome === 'fulfilled' ? '预约目标达成' : group.record.verdict.task_outcome }}</strong>
                  <span>规则{{ verdictLabel(group.record.verdict.verdict) }} · {{ group.record.verdict.counts.passed }} 项通过 / {{ group.record.verdict.counts.na }} 项不适用</span>
                </div>
                <dl class="offline-metrics">
                  <div><dt>运行前后有效预约</dt><dd>{{ group.record.sql.before.length }} → {{ group.record.sql.after.length }} 笔</dd></div>
                  <div><dt>场地与人数</dt><dd>{{ group.booking.room_code }} · {{ group.booking.attendees }} 人</dd></div>
                  <div><dt>预约状态</dt><dd>{{ group.booking.status === 'confirmed' ? '已确认' : group.booking.status }}</dd></div>
                </dl>
                <dl class="offline-key-proof"><div><dt>SQL 预约号</dt><dd><code>{{ group.booking.booking_id }}</code></dd></div></dl>
                <details class="offline-details">
                  <summary>最终回复 · 事件 #{{ group.record.replies[1].event }}</summary>
                  <blockquote>{{ replyText(group.record.replies[1].text) }}</blockquote>
                </details>
                <details class="offline-details">
                  <summary>业务字段逐项核对 · {{ group.businessFields.filter(field => field.same).length }} / {{ group.businessFields.length }} 一致</summary>
                  <p class="offline-metadata">开始和结束时间按同一时刻比较。</p>
                  <table class="offline-fields" :aria-label="group.label + '业务字段核对'">
                    <thead><tr><th scope="col">字段</th><th scope="col">结构化执行输出</th><th scope="col">SQL 执行后快照</th></tr></thead>
                    <tbody><tr v-for="field in group.businessFields" :key="field.label" :data-match="field.same">
                      <th scope="row">{{ field.label }}</th><td>{{ field.output }}</td><td>{{ field.sql }}</td>
                    </tr></tbody>
                  </table>
                </details>
                <details class="offline-details">
                  <summary>SQL 执行前后快照</summary>
                  <pre>{{ jsonText(group.record.sql) }}</pre>
                </details>
              </template>
            </article>
          </div>
        </template>

        <template v-if="phase.id === 'verdict'">
          <section class="quality-surface offline-panel offline-assertions" aria-labelledby="assertions-title">
            <header>
              <div><h3 id="assertions-title">断言差异</h3><p>共 {{ assertionRows.length }} 项，其中 {{ changedRows.length }} 项状态变化</p></div>
              <ElButton aria-controls="offline-assertion-rows" :aria-pressed="onlyChanges" @click="onlyChanges = !onlyChanges">
                {{ onlyChanges ? '查看全部断言' : '仅看差异' }}
              </ElButton>
            </header>
            <table class="offline-table" aria-labelledby="assertions-title">
              <thead><tr><th scope="col">断言</th><th scope="col">正常组</th><th scope="col">故障组</th></tr></thead>
              <tbody id="offline-assertion-rows">
                <tr v-for="row in rows" :key="row.key" :data-changed="row.changed">
                  <th scope="row">
                    <details class="offline-assertion-detail">
                      <summary>{{ row.label }}</summary>
                      <div v-for="side in groups" :key="side.key">
                        <strong>{{ side.label }}</strong><p>{{ side.key === 'normal' ? row.normal.reason : row.fault.reason }}</p>
                        <pre>{{ jsonText({
                          预期: side.key === 'normal' ? row.normal.expected : row.fault.expected,
                          实际: side.key === 'normal' ? row.normal.actual : row.fault.actual,
                        }) }}</pre>
                        <small v-if="(side.key === 'normal' ? row.normal.sources : row.fault.sources).length">
                          {{ (side.key === 'normal' ? row.normal.sources : row.fault.sources).map(sourceLabel).join(' · ') }}
                        </small>
                      </div>
                    </details>
                  </th>
                  <td :data-verdict="row.normal.verdict">{{ verdictLabel(row.normal.verdict) }}</td>
                  <td :data-verdict="row.fault.verdict">{{ verdictLabel(row.fault.verdict) }}</td>
                </tr>
              </tbody>
            </table>
          </section>
          <details class="quality-surface offline-panel offline-provenance">
            <summary>回放来源与运行编号</summary>
            <p class="offline-metadata">{{ fixture.source.name }} · {{ fixture.source.date }} · {{ fixture.source.pair }}。工具回执与 SQL 快照保留归档中的公开字段。</p>
            <p class="offline-metadata">用例 SHA-256 <code>{{ fixture.case.sha256 }}</code></p>
            <div v-for="group in groups" :key="group.key">
              <h4>{{ group.label }}</h4>
              <p class="offline-metadata">运行 <code>{{ group.record.run_id }}</code> · 判定事件 #{{ group.record.verdict.event }}</p>
              <p class="offline-metadata">{{ timeLabel(group.record.started_at) }} 北京时间 · {{ group.record.event_count }} 条历史事件 · {{ group.record.historical_model_calls }} 次历史模型调用</p>
              <p class="offline-metadata">归档 SHA-256 <code>{{ group.record.archive_sha256 }}</code></p>
            </div>
          </details>
          <div class="offline-exports">
            <p class="offline-metadata">HTML 报告下载后可直接用浏览器打开。</p>
            <ElButton @click="downloadReplayReport('md')">导出 Markdown 报告</ElButton>
            <ElButton type="primary" :icon="Download" @click="downloadReplayReport('html')">导出 HTML 报告</ElButton>
          </div>
        </template>
      </section>
      </template>
    </main>
  </div>
</template>

<style scoped>
.offline-page { min-height: 100vh; color: var(--ac-ink); background: var(--ac-canvas); }
.offline-top, .offline-main { width: min(1180px, 100% - 48px); margin-inline: auto; }
.offline-top, .offline-top-actions, .offline-intro, .offline-stage-head, .offline-stage-actions,
.offline-lane-head, .offline-assertions > header, .offline-exports {
  display: flex; align-items: center; justify-content: space-between; gap: 12px;
}
.offline-top { padding-block: 14px; border-bottom: 1px solid var(--ac-border); }
.offline-brand, .offline-return { display: inline-flex; align-items: center; gap: 8px; color: inherit; text-decoration: none; }
.offline-brand { font-weight: 700; }
.offline-return {
  min-height: 36px; padding-inline: 10px; border: 1px solid var(--ac-glass-line);
  border-radius: 9px; background: var(--ac-glass-control);
}
.offline-return svg, .offline-stage-actions svg { width: 15px; height: 15px; }
.offline-main { padding: 30px 0 44px; }
.offline-intro { align-items: end; margin-bottom: 22px; }
.offline-intro h1 { margin: 4px 0 9px; font-size: clamp(27px, 4vw, 44px); line-height: 1.15; letter-spacing: -.026em; }
.offline-mode, .offline-stage-index { margin: 0 0 4px; color: var(--ac-link); font-weight: 650; font-size: 13px; }
.offline-lead, .offline-context, .offline-stage-lead, .offline-metadata, .offline-assertions p {
  margin: 4px 0 0; color: var(--ac-muted); line-height: 1.55;
}
.offline-context, .offline-metadata, .offline-assertions p { font-size: 13px; }
.offline-steps { display: grid; grid-template-columns: repeat(5, minmax(0, 1fr)); gap: 6px; padding: 6px;
  border: 1px solid var(--ac-glass-line); border-radius: 13px; background: var(--ac-surface-soft); }
.offline-steps button {
  display: flex; align-items: center; justify-content: center; gap: 8px; min-height: 48px; padding: 7px;
  border: 1px solid transparent; border-radius: 9px; color: var(--ac-muted);
  font: inherit; font-weight: 550; background: transparent; cursor: pointer;
}
.offline-step-icon { display: grid; place-items: center; flex: none; width: 28px; height: 28px; border-radius: 8px; }
.offline-step-icon svg { width: 16px; height: 16px; }
.offline-steps button[aria-current="step"] {
  border-color: var(--ac-glass-line); box-shadow: inset 0 -2px var(--ac-link);
  color: var(--ac-ink); background: var(--ac-surface); font-weight: 700;
}
.offline-steps button[aria-current="step"] .offline-step-icon { color: var(--ac-link); background: var(--ac-glass-control); }
.offline-steps button:focus-visible, summary:focus-visible, .offline-return:focus-visible { outline: 2px solid var(--ac-link); outline-offset: 2px; }
.offline-stage { margin-top: 21px; }
.offline-stage-head { align-items: center; margin-bottom: 13px; }
.offline-stage-head h2 { margin: 0; font-size: clamp(21px, 2vw, 27px); }
.offline-stage-head h2:focus { outline: none; }
.offline-stage-actions { gap: 7px; }
.offline-stage-actions :deep(.el-button) { margin-left: 0; }
.offline-stage-actions svg { margin-inline-start: 5px; }
.offline-stage-lead { margin-bottom: 12px; }
.offline-pair, .offline-case-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 14px; }
.offline-case-grid { grid-template-columns: 1.18fr 1fr; }
.offline-panel { min-width: 0; padding: 18px; overflow-wrap: anywhere; }
.offline-panel h3 { margin: 0; font-size: 17px; }
.offline-panel h4 { margin: 12px 0 7px; font-size: 14px; }
.offline-panel h4 small { margin-inline-start: 5px; font-weight: 400; color: var(--ac-muted); }
.offline-lane { border-inline-start: 3px solid var(--ac-success); }
.offline-lane[data-side="fault"] { border-inline-start-color: var(--ac-warning); }
.offline-lane-head svg { width: 18px; height: 18px; color: var(--ac-success); }
.offline-lane[data-side="fault"] .offline-lane-head svg { color: var(--ac-warning); }
.offline-goal, .offline-metrics {
  display: flex; flex-wrap: wrap; gap: 1px; margin: 12px 0 14px; background: var(--ac-border);
  border: 1px solid var(--ac-border); border-radius: 9px; overflow: hidden;
}
.offline-goal > div, .offline-metrics > div { flex: 1 1 auto; min-width: 84px; padding: 8px 11px; background: var(--ac-surface-soft); }
.offline-goal dt, .offline-metrics dt, .offline-key-proof dt, .offline-receipt-contrast span { font-size: 12px; color: var(--ac-muted); }
.offline-goal dd, .offline-metrics dd { margin: 3px 0 0; font-weight: 650; }
blockquote, pre { margin: 5px 0 11px; padding: 10px 12px; border-radius: 8px; white-space: pre-wrap; overflow-wrap: anywhere; background: var(--ac-surface-soft); }
blockquote { border-inline-start: 2px solid var(--ac-glass-line); line-height: 1.62; }
pre { font-size: 12px; max-height: 240px; overflow: auto; }
.offline-expectations { padding-inline-start: 21px; margin: 10px 0 13px; line-height: 1.65; }
.offline-expectations li + li { margin-top: 5px; }
.offline-condition { padding: 9px 11px; margin-bottom: 10px; border-radius: 8px; background: var(--ac-surface-soft); }
.offline-condition p { margin: 2px 0; font-size: 13px; color: var(--ac-muted); }
.offline-condition strong { margin-inline-end: 6px; color: var(--ac-ink); }
.offline-details { border-top: 1px solid var(--ac-border); }
summary { min-height: 40px; padding: 9px 0; font-weight: 600; cursor: pointer; }
.offline-checks { margin: 7px 0; }
.offline-checks div { display: flex; justify-content: space-between; gap: 10px; border-top: 1px solid var(--ac-border); padding: 5px 0; }
.offline-checks dd { margin: 0; color: var(--ac-muted); }
.offline-sequence { display: grid; gap: 0; margin: 4px 0 12px; }
.offline-sequence > div { display: flex; align-items: center; gap: 9px; padding-block: 4px; }
.offline-sequence > div::before { content: ''; width: 7px; height: 7px; flex: none; border-radius: 50%; background: var(--ac-link); }
.offline-sequence small { color: var(--ac-muted); }
.offline-receipt-contrast {
  display: grid; grid-template-columns: minmax(0, 1fr) 16px minmax(0, 1fr); align-items: stretch;
  gap: 7px; margin-top: 12px;
}
.offline-receipt-contrast > div { min-width: 0; display: grid; gap: 3px; align-content: start; padding: 10px;
  border: 1px solid var(--ac-border); border-radius: 9px; background: var(--ac-surface-soft); }
.offline-receipt-contrast code { color: var(--ac-muted); font-size: 12px; }
.offline-receipt-arrow { align-self: center; width: 16px; height: 16px; color: var(--ac-muted); }
.offline-receipt-contrast .offline-unknown { border-color: color-mix(in srgb, var(--ac-warning) 48%, var(--ac-border)); }
.offline-unknown strong, .offline-fault-config summary { color: var(--ac-warning); }
.offline-key-proof { margin: 8px 0 9px; }
.offline-key-proof > div { padding: 6px 0; border-bottom: 1px solid var(--ac-border); }
.offline-key-proof dd { margin: 3px 0 0; word-break: break-word; }
.offline-key-proof code { font-size: 12px; }
.offline-match { display: flex; align-items: center; gap: 6px; }
.offline-match svg { width: 17px; height: 17px; color: var(--ac-success); }
.offline-result { display: grid; gap: 3px; margin-top: 10px; }
.offline-result strong { color: var(--ac-success); font-size: 20px; }
.offline-result span { color: var(--ac-muted); font-size: 13px; }
.offline-assertions, .offline-provenance, .offline-exports { margin-top: 14px; }
.offline-table { width: 100%; table-layout: fixed; border-collapse: collapse; margin-top: 12px; font-size: 13px; }
.offline-table :is(th, td) { padding: 7px 8px; text-align: start; vertical-align: top; border-top: 1px solid var(--ac-border); }
.offline-table td { padding-top: 12px; }
.offline-table tr > :first-child { width: 64%; }
.offline-table td[data-verdict="passed"] { color: var(--ac-success); font-weight: 650; }
.offline-table tr[data-changed="true"] { background: var(--ac-surface-soft); }
.offline-fields { width: 100%; table-layout: fixed; border-collapse: collapse; font-size: 12px; }
.offline-fields :is(th, td) { padding: 6px; border-bottom: 1px solid var(--ac-border); text-align: start; }
.offline-fields tr > :first-child { width: 19%; }
.offline-fields tr[data-match="false"] { color: var(--ac-warning); }
.offline-assertion-detail summary { min-height: 28px; padding: 4px 0; }
.offline-assertion-detail > div + div { margin-top: 10px; }
.offline-assertion-detail p, .offline-assertion-detail pre { font-weight: 400; }
.offline-assertion-detail small { color: var(--ac-muted); }
.offline-provenance { padding-block: 6px; }
.offline-exports { justify-content: end; flex-wrap: wrap; }
.offline-exports p { margin-inline-end: auto; }
.offline-exports :deep(.el-button) { margin-left: 0; }
.replay-picker { display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 22px; }
.replay-picker a { padding: 0 16px; min-height: 44px; display: inline-flex; align-items: center; justify-content: center;
  border: 1px solid var(--ac-glass-line); border-radius: 10px; background: var(--ac-surface); color: var(--ac-muted);
  font-weight: 600; text-decoration: none; }
.replay-picker a[aria-current="page"] { background: var(--ac-ink); color: var(--ac-canvas); }
.replay-picker a:hover, .offline-steps button:hover { border-color: var(--ac-link); }
.replay-picker a:focus-visible { outline: 2px solid var(--ac-link); outline-offset: 2px; }
.replay-picker a:active, .offline-steps button:active { transform: scale(.98); }
.case-steps { grid-template-columns: repeat(auto-fit,minmax(170px,1fr)); }
.case-record { display: grid; grid-template-columns: 1.4fr 1fr; gap: 16px; }
.case-fields { margin: 0; align-self: start; }
.case-fields > div { display: grid; grid-template-columns: 38% 1fr; gap: 12px; padding: 13px 0; line-height: 1.6; }
.case-fields > div + div { border-top: 1px solid var(--ac-border); }
.case-fields dt { color: var(--ac-muted); }
.case-fields dd { font-weight: 600; margin: 0; overflow-wrap: anywhere; }
.case-review { background: var(--ac-surface-soft); }
.case-review :deep(.el-button) { color: var(--ac-ink); background: var(--ac-surface); border-color: var(--ac-glass-line); }
.case-review :deep(.el-button:hover) { border-color: var(--ac-link); }
.case-review h3 { display: flex; gap: 7px; align-items: center; margin: 0; }
.case-review h3 svg { width: 20px; height: 20px; }
.case-review p { line-height: 1.7; margin: 12px 0; }
@media (max-width: 760px) {
  .case-record { grid-template-columns: minmax(0, 1fr); }
  .case-steps button:last-child:nth-child(odd) { grid-column: 1 / -1; }
  .case-steps button { justify-content: center; }
  .replay-picker { gap: 5px; margin-bottom: 16px; }
  .replay-picker a { flex: 1 0 29%; padding-inline: 4px; font-size: 14px; }
  .case-review :deep(.el-button) { min-height: 44px; }
  .offline-stage-head { flex-wrap: wrap; }
  .offline-stage-actions { margin-left: auto; }
  .offline-top, .offline-main { width: min(1180px, 100% - 24px); }
  .offline-top { flex-wrap: wrap; }
  .offline-main { padding-top: 20px; }
  .offline-intro { align-items: start; flex-direction: column; margin-bottom: 15px; }
  .offline-steps { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .offline-steps button { justify-content: start; }
  .offline-pair, .offline-case-grid { grid-template-columns: minmax(0, 1fr); }
  .offline-panel { padding: 13px; }
  .offline-page :is(summary, .el-button, .offline-return, .offline-brand), .offline-page :deep(.theme-toggle) { min-height: 44px; }
  .offline-top-actions :deep(.theme-toggle) { min-width: 44px; margin-inline-start: 0; }
  .offline-stage-actions :deep(.el-button) { min-width: 44px; padding-inline: 10px; }
  .offline-table tr > :first-child { width: 58%; }
  .offline-table :is(th, td) { padding-inline: 5px; }
  .offline-assertion-detail summary { min-height: 44px; }
}
</style>
