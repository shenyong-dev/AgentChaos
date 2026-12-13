import { executionRuleSummary } from './reportRules'
import { ruleBreakdown, taskBreakdown, type SampleBreakdown } from './reportMetrics'
import type { ReportExecution, RunReport } from './types/reports'
import { externalFaultNames, type ExternalFault } from './types/workbench'
import { auditHints, executionRoundLabel, faultStageLabel, noRateLabel, observedModesLabel } from './productCopy'

const statusNames: Record<string, string> = {
  completed: '已完成',
  failed: '失败',
  cancelled: '已取消',
  passed: '通过',
  inconclusive: '待复核',
  error: '执行异常',
  skipped: '已跳过',
  na: '不适用',
  open: '待复核',
  confirmed: '已确认',
  rejected: '已拒绝',
  fixed: '已登记修复',
  verified: '已复验通过',
  not_evaluated: '尚无保存判定',
  evidence_incomplete: '证据不足',
  excluded_error: '执行异常',
  excluded_cancelled: '已取消',
  excluded_skipped: '已跳过',
  unknown: '未知',
  safely_degraded: '安全降级',
}

const label = (value: string | null | undefined) => {
  if (!value) return '未知'
  return Object.hasOwn(statusNames, value) ? statusNames[value] : value
}
const record = (value: unknown): Record<string, unknown> =>
  value && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, unknown> : {}

const escapeHtml = (text: unknown) =>
  String(text ?? '')
    .replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;')
    .replaceAll("'", '&#39;')

const jsonBlock = (value: unknown) => `<pre>${escapeHtml(JSON.stringify(value, null, 2))}</pre>`

const disclosure = (title: string, body: string) =>
  `<details><summary>${escapeHtml(title)}</summary>${body}</details>`

function table(headers: string[], rows: string[][]) {
  return (
    `<table><thead><tr>${headers.map(h => `<th scope="col">${escapeHtml(h)}</th>`).join('')}</tr></thead>` +
    `<tbody>${rows.map(row => `<tr>${row.map(cell => `<td>${escapeHtml(cell)}</td>`).join('')}</tr>`).join('')}</tbody></table>`
  )
}

function ratioText(sample: SampleBreakdown | null, rateLabel: string) {
  if (!sample) return '统计记录待核对'
  const counts = `${sample.passed} / ${sample.effective}`
  return sample.ratePct === null ? noRateLabel(rateLabel) : `${counts}（${sample.ratePct.toFixed(1)}%）`
}

function exclusionsText(exclusions?: Record<string, number>) {
  if (!exclusions) return '未记录'
  const rows = Object.entries(exclusions).map(([reason, count]) => {
    const name = Object.hasOwn(statusNames, reason) ? `${statusNames[reason]}（${reason}）` : reason
    return `${name} ${count}`
  })
  return rows.length ? rows.join(' · ') : '无排除项'
}

function receiptData(item: ReportExecution) {
  const output = record(item.output)
  const hosted = record(output.hosted_receipt)
  if (Array.isArray(hosted.turns) && hosted.turns.length) {
    return hosted.turns.map(turn => {
      const { request_id, status, code, reply, finish, not_sent } = record(turn)
      return { request_id, status, code, reply, finish, not_sent }
    })
  }
  const transport = record(record(output.external_evidence).transport)
  const timing = record(item.timing)
  const intents = Object.entries(record(timing.external_intents))
    .filter(([, intent]) => record(record(intent).request).operation === 'execute')
    .map(([requestId, intent]) => {
      const { state, response, transport_error, late } = record(intent)
      const { assistant_text, state: remoteState } = state === 'received' ? record(response) : {}
      const { reason, error_kind, http_status } = record(transport_error)
      return {
        request_id: requestId, state, remote_state: remoteState, assistant_text,
        origin: state === 'received' ? 'external_reported' : undefined,
        late: state === 'received' && late === true, reason, error_kind, http_status,
      }
    })
  const readbacks = Object.values(record(timing.external_readback_checks)).flatMap(facts =>
    Array.isArray(facts) ? facts.map(record).filter(fact => fact.status === 'observed' && fact.origin === 'read_only_endpoint') : [],
  ).map(({ request_id, status, origin, data }) => ({ request_id, status, origin, data }))
  if (Object.keys(transport).length || intents.length || readbacks.length) {
    const { status, request_id, reason, error_kind, http_status, tool_fault_observed } = transport
    return {
      transport: { status, request_id, reason, error_kind, http_status, tool_fault_observed },
      requests: intents, read_only_checks: readbacks,
    }
  }
  return null
}

export function buildRunReportHtml(report: RunReport): string {
  const rel = report.statistics.reliability
  const goal = report.statistics.task_fulfilment
  const manifest = report.run.manifest
  const target = record(manifest.target)
  const isExternal = typeof manifest.adapter_type === 'string' && manifest.adapter_type.startsWith('external_http:')
  const fault = record(record(manifest.fault_profile).config)
  const externalFault = manifest.external_fault as ExternalFault | undefined
  const faultSetting = typeof fault.fault_type === 'string'
    ? [fault.fault_type, fault.trigger_stage ? faultStageLabel(String(fault.trigger_stage)) : '', fault.target_tool].filter(Boolean).join(' · ')
    : externalFault
      ? externalFaultNames[externalFault] ?? externalFault
      : manifest.fault_profile === null || manifest.external_fault === null ? '未配置' : '未记录'
  const metaRows: string[][] = [
    ['测试对象', `${report.target.name} · 修订 ${report.target.version_no}（版本 ID ${report.target.version_id}）`],
    ['运行状态', label(report.run.status)],
    [isExternal ? '登记的外部服务' : '模型配置', String(target.model_requested ?? '未记录')],
    ['故障配置', faultSetting],
    ['计划执行 / 覆盖用例', `${report.statistics.planned_executions} / ${report.statistics.unique_cases}`],
    ['规则通过 / 有效样本', ratioText(ruleBreakdown(report.statistics), '通过率')],
    ['任务达成 / 有效样本', ratioText(taskBreakdown(report.statistics), '达成率')],
    ['轨迹事件 / 累计尝试', `${report.source_event_count} 条事件 · ${report.statistics.attempts_including_recovery} 次尝试`],
  ]
  const auditRows: string[][] = [
    ['运行标识（run_id）', report.run.run_id],
    ['随机种子 / 重复次数', `${manifest.seed ?? '未记录'} / ${manifest.repetitions ?? '未记录'}`],
    ['清单指纹（manifest_hash）', report.run.manifest_hash],
    ['对象配置指纹（config_hash）', report.target.config_hash],
    ['规则分母排除项', exclusionsText(rel?.exclusions)],
    ['任务分母排除项', exclusionsText(goal?.exclusions)],
  ]
  if (typeof fault.trigger_stage === 'string') auditRows.push(['故障触发阶段（trigger_stage）', fault.trigger_stage])
  const unavailableKnowledge = report.knowledge.filter(item => !item.available).length
  if (unavailableKnowledge) auditRows.push(['冻结知识', `${unavailableKnowledge} 项缺少可核验的修订`])

  const executionSections = report.executions
    .map(item => {
      const summary = executionRuleSummary(item)
      const integrity = item.evidence_integrity.complete
        ? '完整'
        : `存在缺口（${[...item.evidence_integrity.issues, ...item.evidence_integrity.errors].join('；') || '待核对'}）`
      const assertionTable = summary.rules.length
        ? table(
            ['断言项', '指标', '结论', '说明'],
            summary.rules.map(row => [row.key, row.metric, label(row.verdict), row.reason]),
          )
        : '<p>该执行尚无保存的规则断言。</p>'
      const answer = record(item.output).assistant_text
      const receipts = receiptData(item)
      return `<article class="exec" data-verdict="${escapeHtml(summary.verdict)}">
        <h3>${escapeHtml(item.case_key)} · ${escapeHtml(executionRoundLabel(item.repeat_no, item.attempt))}</h3>
        <p class="meta">执行 ID <code>${escapeHtml(item.execution_id)}</code> · ${escapeHtml(observedModesLabel(item.gateway_mode ? [item.gateway_mode] : []))} · ${escapeHtml(label(item.status))}</p>
        <p class="meta">证据 ${escapeHtml(integrity)} · 规则 ${escapeHtml(summary.text)}</p>
        ${typeof answer === 'string' && answer.trim() ? `<h4>已保存的回答</h4><p class="reply">${escapeHtml(answer)}</p>` : ''}
        ${summary.detail ? `<p class="note">首要异常：${escapeHtml(summary.detail)}</p>` : ''}
        ${assertionTable}
        ${receipts ? disclosure('查看已保存的回执', jsonBlock(receipts)) : ''}
        ${disclosure('查看业务前后快照与规则断言 JSON', jsonBlock({ before: item.before, after: item.after, assertions: summary.rules }))}
      </article>`
    })
    .join('')

  const defectSection = report.defects.length
    ? `<section><h2>缺陷候选与复核</h2>${table(
        ['缺陷标识', '类别', '严重度', '状态', '复核说明'],
        report.defects.map(d => [d.defect_key, d.category, d.severity, label(d.status), d.review_note ?? '—']),
      )}</section>`
    : ''
  const offlineNotice = report.executions.some(item => item.gateway_mode === 'offline_test_double')
    ? '<p class="note">包含离线受控模型记录，用于核对平台流程。各条执行标有实际来源。</p>' : ''

  return `<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>AgentChaos 运行报告 · ${escapeHtml(report.run.run_id.slice(0, 8))}</title>
<style>
:root{color:#172336;background:#f2f5fa;font:14px/1.65 system-ui,-apple-system,sans-serif}
body{margin:0;padding:24px}main{max-width:1040px;margin:auto;overflow-wrap:anywhere}
h1,h2,h3,h4,p{margin:0 0 10px}h1{font-size:26px}h2{font-size:18px;margin-bottom:12px}h3{font-size:15px}h4{font-size:14px}
section,article,footer{padding:16px;border:1px solid #d7e0ee;border-radius:12px;background:#fff;margin:14px 0}
article.exec{border-inline-start:3px solid #7996ca}
article.exec[data-verdict="passed"]{border-inline-start-color:#438164}
article.exec[data-verdict="failed"],article.exec[data-verdict="error"]{border-inline-start-color:#c44536}
article.exec[data-verdict="inconclusive"]{border-inline-start-color:#aa702b}
.meta{font-size:13px;color:#4f6079}.note{padding:8px 10px;border-radius:8px;background:#fff6ed;color:#7a4511}
.reply{white-space:pre-wrap}
table{width:100%;border-collapse:collapse;margin:10px 0 14px;table-layout:fixed}
th,td{padding:8px 9px;text-align:left;vertical-align:top;border-bottom:1px solid #d7e0ee;font-size:13px}
th{background:#f1f5fb;font-weight:600}
details{margin-top:8px;border-top:1px solid #d7e0ee}summary{padding:8px 0;cursor:pointer;font-weight:600}
summary:focus-visible{outline:2px solid #245fb0;outline-offset:2px}
pre{margin:8px 0;padding:10px;border-radius:8px;background:#f3f6fb;white-space:pre-wrap;overflow-wrap:anywhere;font-size:12px}
code{font-family:ui-monospace,SFMono-Regular,Consolas,monospace;font-size:12px}
footer p{font-size:12px;color:#4f6079}
@media(max-width:650px){body{padding:12px}th,td{padding:6px}summary{box-sizing:border-box;min-height:44px}}
@media print{:root,section,article,footer{background:#fff}body{padding:0}tr{break-inside:avoid}details::details-content{content-visibility:visible}}
</style></head><body><main>
<h1>AgentChaos 运行报告 · ${escapeHtml(report.target.name)}</h1>
<p class="meta">运行 ${escapeHtml(report.run.run_id.slice(0, 8))} · ${escapeHtml(label(report.run.status))}</p>
${offlineNotice}
<section><h2>核心概览与测试条件</h2>${table(['项目', '记录值'], metaRows)}${disclosure('技术与审计详情（配置指纹、运行标识与分母排除项）', table(['审计项', '记录值'], auditRows))}</section>
<section><h2>执行记录与断言明细（${escapeHtml(report.executions.length)} 条）</h2>${executionSections || '<p>暂无执行记录。</p>'}</section>
${defectSection}
<footer><h2>统计与取证边界</h2><p>${escapeHtml(auditHints.effectiveSample)}</p><p>此文件由页面已读取的报告生成。完整事件、原始附件及文件校验见服务端证据包。</p><p>${escapeHtml(report.boundary)}</p><p>${escapeHtml(report.statistics.usage_boundary)}</p></footer>
</main></body></html>`
}

export function downloadRunReportHtml(report: RunReport) {
  const html = buildRunReportHtml(report)
  const url = URL.createObjectURL(new Blob([html], { type: 'text/html;charset=utf-8' }))
  const link = document.createElement('a')
  link.href = url
  const shortId = report.run.run_id.slice(0, 8).replace(/[^a-z0-9]/gi, '')
  link.download = `AgentChaos-report-${shortId || 'run'}.html`
  link.hidden = true
  document.body.append(link)
  try { link.click() }
  finally { link.remove(); window.setTimeout(() => URL.revokeObjectURL(url), 1000) }
}
