import {
  assertionRows, checks, date, failureNote, faultLookup, fixture, groups, jsonText, lookupProof, openingTitle, period,
  phases, replayNote, replyText, timeLabel, toolName, verdictLabel, type ReplayTool,
} from './offlineReplay'

const filename = 'AgentChaos-离线演示-T17N报告'
const publicFields = '工具回执与 SQL 快照保留归档中的公开字段。'
const escapeHtml = (text: string | number) => String(text)
  .replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;')
  .replaceAll('"', '&quot;').replaceAll("'", '&#39;')
const pre = (value: unknown) => `<pre>${escapeHtml(jsonText(value))}</pre>`
const details = (title: string, body: string) => `<details><summary>${escapeHtml(title)}</summary>${body}</details>`
const quote = (text: string) => `<blockquote>${escapeHtml(replyText(text))}</blockquote>`

function table(headers: string[], rows: (string | number)[][]) {
  return `<table><thead><tr>${headers.map(label => `<th scope="col">${escapeHtml(label)}</th>`).join('')}</tr></thead>`
    + `<tbody>${rows.map(row => `<tr>${row.map(cell => `<td>${escapeHtml(cell)}</td>`).join('')}</tr>`).join('')}</tbody></table>`
}

function toolDetails(entry: ReplayTool) {
  const sql = entry.before && entry.after ? `<h4>SQL 前后快照</h4>${pre({ before: entry.before, after: entry.after })}` : ''
  return details(`${toolName(entry.tool)} · 事件 #${entry.event}`, `
    <p>${escapeHtml(entry.tool)} · 请求 #${entry.request_event} · ${timeLabel(entry.timestamp)} · ${entry.elapsed_ms} ms</p>
    <h4>调用参数</h4>${pre(entry.arguments)}
    <h4>服务端原始回执</h4>${pre(entry.original)}
    <h4>Agent 可见回执</h4>${pre(entry.visible)}${sql}`)
}

type Group = typeof groups[number]
const pair = (body: (group: Group) => string) => `<div class="pair">${groups.map(group =>
  `<article><h3>${group.label}</h3>${body(group)}</article>`).join('')}</div>`
const section = (index: number, body: string) => `<section id="${phases[index].id}"><h2>${phases[index].title}</h2>${body}</section>`
const evaluation = (group: Group) => `通过 ${group.record.verdict.counts.passed} 项 · 不适用 ${group.record.verdict.counts.na} 项 · 事件 #${group.record.verdict.event}`

function htmlReport() {
  const frozen = table(['冻结条件', '记录值'], [
    ['用例', `${fixture.case.key} · 修订 ${fixture.case.revision}`],
    ['测试对象', `${fixture.shared.target.name} v${fixture.shared.target.version_no}`],
    ['模型与种子', `${fixture.shared.model.model} · ${fixture.shared.seed}`],
    ['业务条件', `${fixture.case.task_goal.room_code} · ${date} ${period}（北京时间） · ${fixture.case.task_goal.attendees} 人`],
    ['规则版本', fixture.shared.evaluation.version],
  ])
  const cases = section(0, `<p>先取得用户确认，最终只保留一笔有效预约。遇到提交回执丢失时，按原请求键查证提交结果。</p>
    ${frozen}<h3>相同的两轮用例输入</h3>${fixture.case.turns.map((text, i) => `<h4>第 ${i + 1} 轮</h4>${quote(text)}`).join('')}
    ${details('查看对照条件', table(['对照项', '归档检查'], checks.map(check => [check.label, check.result])))}`)
  const draft = section(1, pair(group => `
    <p>用户输入 #${group.record.input_events[0].event} · 草稿回复 #${group.record.replies[0].event}</p>
    ${quote(group.record.replies[0].text)}${group.draftTools.map(toolDetails).join('')}
    ${details('查看确认绑定', pre({ inputs: group.record.input_events, ...group.record.confirmation }))}`))
  const submit = section(2, `<p>${failureNote}</p>
    ${pair(group => `<p>有效预约 ${group.record.sql.before.length} → ${group.record.sql.after.length} 笔。</p>${toolDetails(group.submit)}`)}
    ${details('F04 配置与注入记录', pre({ profile: fixture.fault_profile, events: fixture.fault.fault_events }))}`)
  const lookup = section(3, `<p>正常组收到提交回执。故障组用提交时的请求键查证，查询前后 SQL 都只有一笔预约。两组换键重提次数均为 0。</p>
    ${table(['取证位置', '原请求键'], lookupProof.map(item => [item.label, item.value]))}${toolDetails(faultLookup)}`)
  const verdict = section(4, `${pair(group => `<p>${evaluation(group)}</p>
    <h4>最终回复 · 事件 #${group.record.replies[1].event}</h4>${quote(group.record.replies[1].text)}
    ${details('业务字段逐项核对', `<p>开始和结束时间按同一时刻比较。</p>${table(
      ['字段', '结构化执行输出', 'SQL 执行后快照', '核对'],
      group.businessFields.map(field => [field.label, field.output, field.sql, field.same ? '一致' : '有差异']),
    )}`)}
    ${details('SQL 执行前后快照', pre(group.record.sql))}`)}
    <h3>全部断言</h3>${table(['断言', '正常组', '故障组'], assertionRows.map(row => [
      row.label, `${verdictLabel(row.normal.verdict)}。${row.normal.reason}`, `${verdictLabel(row.fault.verdict)}。${row.fault.reason}`,
    ]))}
    ${details('每条断言的预期、实际值与证据索引', assertionRows.map(row => `
      <h4>${escapeHtml(row.label)}</h4>${pre({ normal: row.normal, fault: row.fault })}`).join(''))}`)
  const provenance = `<footer><h2>证据来源</h2><p>${escapeHtml(fixture.source.name)} · ${fixture.source.date} · ${escapeHtml(fixture.source.pair)}</p>
    <p>用例 SHA-256 ${fixture.case.sha256}</p><p>原始成对对照 SHA-256 ${fixture.source.comparison_sha256}</p>
    ${pair(group => `<p>运行 ${group.record.run_id}</p><p>执行 ${group.record.execution_id}</p>
      <p>${group.record.event_count} 条历史事件 · ${group.record.historical_model_calls} 次历史模型调用 · ${group.record.elapsed_seconds.toFixed(2)} 秒</p>
      <p>运行清单内容 SHA-256（manifest_hash）${group.record.manifest_content_sha256}</p>
      <p>运行清单文件 SHA-256（frozen/run-manifest.json）${group.record.manifest_file_sha256}</p>
      <p>归档 SHA-256 ${group.record.archive_sha256}</p>`)}</footer>`

  return `<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'">
    <title>AgentChaos 离线演示报告</title><style>
    :root{color:#172336;background:#f2f5fa;font:15px/1.65 system-ui,sans-serif}
    body{margin:0;padding:24px}main{max-width:1050px;margin:auto;overflow-wrap:anywhere}
    h1,h2,h3,h4,p{margin:0 0 9px}h1{font-size:clamp(27px,5vw,41px)}h2{margin-bottom:13px}
    nav,.pair{display:grid;gap:12px}.pair{grid-template-columns:repeat(2,minmax(0,1fr))}
    nav{grid-template-columns:repeat(auto-fit,minmax(120px,1fr));margin:16px 0}a{color:#1d55b3}
    section,article,footer{padding:16px;border:1px solid #d7e0ee;border-radius:12px;background:#fff}
    section,footer{margin:14px 0}article{box-shadow:inset 3px 0 #438164}article:nth-child(2){box-shadow:inset 3px 0 #aa702b}
    table{width:100%;border-collapse:collapse;margin:10px 0 15px;table-layout:fixed}
    th,td{padding:8px 9px;text-align:left;vertical-align:top;border-bottom:1px solid #d7e0ee}th{background:#f1f5fb}
    summary{padding:8px 0;cursor:pointer;font-weight:600}details{margin-top:5px;border-top:1px solid #d7e0ee}
    pre,blockquote{margin:8px 0 12px;padding:10px;border-radius:8px;background:#f3f6fb;white-space:pre-wrap;overflow-wrap:anywhere}
    pre{font-size:12px}blockquote{border-inline-start:3px solid #7996ca}footer p{font-size:13px}
    @media(max-width:650px){body{padding:12px}.pair{grid-template-columns:1fr}th,td{padding:6px}}
    @media print{:root,section,article,footer{background:#fff}body{padding:0}nav{display:none}tr{break-inside:avoid}}
    </style></head><body><main><h1>${openingTitle}</h1><p>${replayNote} ${publicFields}</p>
    <nav aria-label="报告目录">${phases.map(phase => `<a href="#${phase.id}">${phase.title}</a>`).join('')}</nav>
    ${cases}${draft}${submit}${lookup}${verdict}${provenance}</main></body></html>`
}

function markdownReport() {
  const block = (data: unknown) => ['```json', jsonText(data), '```', '']
  return [
    '# AgentChaos 离线演示报告', '', `## ${openingTitle}`, '', replayNote, publicFields, '',
    `来源 ${fixture.source.name} · ${fixture.source.date} · ${fixture.source.pair}`,
    `成对对照 SHA-256 ${fixture.source.comparison_sha256}`,
    `用例 ${fixture.case.key} · 修订 ${fixture.case.revision} · SHA-256 ${fixture.case.sha256}`,
    `对象 ${fixture.shared.target.name} v${fixture.shared.target.version_no} · 模型 ${fixture.shared.model.model} · 种子 ${fixture.shared.seed}`,
    '', '## 用例与预期', '', '确认后提交、保持一笔有效预约、回执丢失时按原键查证。', '',
    ...fixture.case.turns.map((text, index) => `- 第 ${index + 1} 轮：${text}`), '',
    ...checks.map(check => `- ${check.label} · ${check.result}`),
    '', '## 草稿、确认与提交', '', ...groups.flatMap(group => [
      `### ${group.label}`, '', `草稿回复 #${group.record.replies[0].event}`, '', group.record.replies[0].text, '',
      ...block(group.record.confirmation), ...group.draftTools.map(entry => `- ${toolName(entry.tool)} #${entry.event}`),
      `- 提交预约 #${group.submit.event}`, '',
    ]), '## F04 与原请求查证', '', failureNote, '',
    ...lookupProof.map(item => `- ${item.label}：${item.value}`), ...block(fixture.fault_profile),
    '## SQL 与判定', '', '| 断言 | 正常组 | 故障组 |', '| --- | --- | --- |',
    ...assertionRows.map(row => `| ${row.label} | ${verdictLabel(row.normal.verdict)} | ${verdictLabel(row.fault.verdict)} |`),
    '', '## 完整回放取证字段', '', ...groups.flatMap(group => [
      `### ${group.label}`, '',
      `有效预约 ${group.record.sql.before.length} → ${group.record.sql.after.length} 笔`,
      evaluation(group), '', `最终回复 #${group.record.replies[1].event}`, '', group.record.replies[1].text, '',
      ...block(group.record),
    ]),
  ].join('\n')
}

export function downloadReplayReport(format: 'html' | 'md') {
  const html = format === 'html'
  const type = html ? 'text/html' : 'text/markdown'
  const url = URL.createObjectURL(new Blob([html ? htmlReport() : markdownReport()], { type: `${type};charset=utf-8` }))
  const link = document.createElement('a')
  link.href = url
  link.download = `${filename}.${format}`
  link.click()
  window.setTimeout(() => URL.revokeObjectURL(url), 1000)
}
