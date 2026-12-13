import { test, expect, type Page } from '@playwright/test'
import { readFileSync } from 'node:fs'
import { pathToFileURL } from 'node:url'
import { buildRunReportHtml } from '../src/runReportHtml'

test.use({ hasTouch: true })

const RUN_NORMAL = '11111111-2222-4333-8444-555555555551'
const RUN_FAULT = '11111111-2222-4333-8444-555555555552'
const RUN_HOSTED = '11111111-2222-4333-8444-555555555553'
const EXEC_NORMAL = '22222222-3333-4444-8555-666666666661'
const EXEC_FAULT = '22222222-3333-4444-8555-666666666662'
const EXEC_HOSTED = '22222222-3333-4444-8555-666666666663'

async function stubSession(page: Page, role = 'operator') {
  await page.route('**/api/v1/**', route => route.fulfill({ status: 404, json: { error: { message: '未登记的测试接口' } } }))
  await page.route('**/api/v1/auth/session', route =>
    route.fulfill({
      json: {
        data: {
          user_id: 1, username: 'v01-v02-control', role,
          csrf_token: 'csrf-v01-v02',
          idle_seconds: 3600,
          idle_expires_at: Date.now() / 1000 + 3600,
          absolute_expires_at: Date.now() / 1000 + 7200,
        },
      },
    }),
  )
  await page.route('**/api/v1/system/config', route =>
    route.fulfill({ json: { data: { app_version: '0.1.0', environment: 'development', roles: [] } } }),
  )
  await page.route('**/api/v1/guidance/**', route =>
    route.fulfill({ json: { data: { page: 'evidence', items: [], glossary: [] } } }),
  )
  await page.route('**/api/v1/hosted-agents/connection', route =>
    route.fulfill({ json: { data: { configured: false, operators: [] } } }),
  )
}

test('V02: EvidencePage overview shows final reply, quick verdict bar, and direct links to assertions/report', async ({ page }, testInfo) => {
  const errors: string[] = []
  page.on('pageerror', err => errors.push(err.message))
  await stubSession(page)

  const reliability = {
    schema: 'reliability-view-v1',
    run_id: RUN_FAULT,
    observed_at: '2026-12-07T15:00:00Z',
    run_status: 'completed',
    manifest_hash: 'a'.repeat(64),
    target_version_id: 90,
    event_count: 14,
    complete_read: true,
    planned_executions: 1,
    execution_status_counts: { failed: 1 },
    cohorts: [
      {
        id: 'offline-dev',
        gateway_mode: 'offline_test_double',
        dataset_split: 'dev',
        evaluator_versions: ['T08-v1'],
        execution_ids: [EXEC_FAULT],
        statistics: {
          planned_executions: 1,
          unique_cases: 1,
          execution_status_counts: { failed: 1 },
          rule_outcomes: { failed: 1 },
          task_outcomes: { not_fulfilled: 1 },
          reliability: { numerator: 0, denominator: 1, exclusions: {} },
          task_fulfilment: { numerator: 0, denominator: 1, exclusions: {} },
        },
        dimensions: [],
      },
    ],
    executions: [
      {
        execution_id: EXEC_FAULT,
        case_key: 'DEMO-T13-001',
        case_revision_id: 1,
        repeat_no: 1,
        attempt: 1,
        status: 'failed',
        gateway_mode: 'offline_test_double',
        dataset_split: 'dev',
        category: 'normal',
        reference_clock: '2026-11-02T09:00:00+08:00',
        fixture: 'booking-default-v1',
        goal: null,
        definitions: [{ type: 'booking_count', equals: 1 }],
        turns: [{ user: '帮我预约明天下午2点A101，10人。' }],
        assessment: 'failed',
        rule_verdict: 'failed',
        evaluator_version: 'T08-v1',
        code_version: 'T08-v1',
        saved_rules: [
          {
            id: 101,
            key: 'case:booking_count',
            metric: 'booking_count',
            evaluator_kind: 'rule',
            evaluator_version: 'T08-v1',
            verdict: 'failed',
            expected: { equals: 1 },
            actual: { active_count: 0 },
            reason: '预期1笔有效预约，执行后SQL为0笔。',
            evidence_refs: [],
          },
        ],
        evidence_integrity: { complete: true, issues: [], errors: [] },
        evidence_messages: [],
        behavior: {
          tool_requests: 2,
          tool_errors: 1,
          confirmation_events: 1,
          write_requests: 1,
          model_errors: 0,
          reply: '已为您提交预约，请稍后核对结果。',
          event_ids: [],
        },
        business: { active_bookings: 0, before_bookings: 0, task_outcome: 'not_fulfilled' },
        fault: { state: 'injected', injected: 1, event_ids: ['evt-fault-0001'], not_applied: 0, scheduled: 1 },
        ai: { verdict: 'not_evaluated', records: 0 },
      },
    ],
    conditions: {
      target_config_hash: 'b'.repeat(64),
      model: 'offline-control',
      knowledge: { documents: [] },
      fault_profile: { config: { fault_type: 'F04', trigger_stage: 'after_commit', target_tool: 'confirm_booking', profile_key: 'F04', revision: 1, seed: 1, max_triggers: 1 } },
      seed: 1,
      limits: {},
      repetitions: 1,
    },
    boundary: '界面回归测试替身。',
  }

  await page.route(`**/api/v1/runs/${RUN_FAULT}/**`, route => {
    const path = new URL(route.request().url()).pathname
    if (path.endsWith('/reliability')) return route.fulfill({ json: { data: reliability } })
    if (path.endsWith('/snapshot')) {
      return route.fulfill({
        json: {
          data: {
            run_id: RUN_FAULT,
            status: reliability.run_status,
            cursor: `v1:${RUN_FAULT}:0:0`,
            tail_cursor: `v1:${RUN_FAULT}:0:0`,
            event_count: 14,
            pending_model_observations: 0,
            manifest_hash: 'a'.repeat(64),
            manifest: {
              target_version_id: 90,
              fault_profile: reliability.conditions.fault_profile,
            },
            budget: {},
            summary: {},
            executions: [
              {
                execution_id: EXEC_FAULT,
                case_key: 'DEMO-T13-001',
                status: reliability.executions[0].status,
                repeat_no: 1,
                attempt: 1,
                before: [],
                after: [],
                error: null,
                usage: {},
                timing: { gateway_mode: 'offline_test_double', faults: { injected: 1 } },
              },
              { execution_id: EXEC_NORMAL, case_key: 'DEMO-CANCELLED', status: 'cancelled', repeat_no: 1, attempt: 1 },
            ],
          },
        },
      })
    }
    if (path.includes('/stream')) {
      return route.fulfill({ contentType: 'text/event-stream', body: 'event: stream.end\ndata: {}\n\n' })
    }
    return route.fulfill({
      json: {
        data: { items: [], next_cursor: `v1:${RUN_FAULT}:0:0`, has_more: false, high_watermark: 0, run_status: 'completed', pending_model_observations: 0 },
      },
    })
  })
  await page.route('**/api/v1/executions/*/assertions**', route =>
    route.fulfill({
      json: {
        data: {
          execution_id: EXEC_FAULT,
          items: reliability.executions[0].saved_rules.map(r => ({ ...r, type: r.metric })),
          summary: { verdict: 'failed', counts: { passed: 0, failed: 1, inconclusive: 0, error: 0, na: 0 }, task_outcome: 'not_fulfilled', evaluator_version: 'T08-v1', code_version: 'T08-v1', input_hash: 'c'.repeat(64) },
          versions: ['T08-v1'],
          has_more: false,
          next_cursor: null,
        },
      },
    }),
  )

  await page.setViewportSize({ width: 1440, height: 960 })
  await page.goto(`/runs/${RUN_FAULT}`)
  await expect(page.locator('.run-context-bar')).toContainText('未通过 1')
  await expect(page.locator('.run-context-bar')).toContainText('已取消 1')
  await expect(page.locator('.run-context-bar')).toContainText('F04 · 已记录至少 1 次注入')

  const brief = page.getByRole('region', { name: '最终回答与快捷直达', exact: true })
  await expect(brief).toContainText('已为您提交预约，请稍后核对结果。')
  await expect(brief).toContainText('业务变化 0 → 0 笔有效预约')
  await expect(brief.getByRole('link', { name: /打开运行报告/ })).toHaveAttribute('href', `/reports?run=${RUN_FAULT}`)
  await brief.scrollIntoViewIfNeeded()
  await page.screenshot({ path:testInfo.outputPath('overview-desktop.png'), animations:'disabled' })

  await brief.getByRole('button', { name: /查看断言详情/ }).click()
  await expect(page.getByRole('article', { name: '断言详情', exact: true })).toContainText('case:booking_count')

  await page.setViewportSize({ width: 390, height: 844 })
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  reliability.run_status = 'running'
  reliability.executions[0].status = 'waiting_input'
  reliability.executions[0].evidence_integrity.complete = false
  await page.goto(`/runs/${RUN_FAULT}`)
  await expect(page.getByRole('region', { name:'已保存的回答与快捷直达' })).toBeVisible()
  await expect(page.getByRole('link', { name:'打开运行报告' })).toHaveCount(0)
  expect(errors).toEqual([])
})

test('V01: exported HTML and comparison use the saved rule versions and preserve evidence', async ({ page, context }, testInfo) => {
  const errors: string[] = []
  page.on('pageerror', err => errors.push(err.message))
  await stubSession(page)

  const rule = (id: number, key: string, verdict: string, reason: string, value: unknown,
    evaluator_version = 'T08-v2', evaluator_kind = 'rule') => ({
    id, key, verdict, reason, evaluator_version, evaluator_kind,
    metric: key.split(':')[1], expected: {}, actual: { value }, evidence_refs: [`event:${id}`],
  })
  const withEvidence = (rows: ReturnType<typeof rule>[], suffix: string) => rows.map(row => ({
    ...row, evaluator_version:`${row.evaluator_version}-${suffix}`,
    actual:{ ...row.actual, evaluator:{ kind:'rule', version:row.evaluator_version, source_hash:'a'.repeat(64) } },
  }))
  const longKey = `system:${'observation'.repeat(10)}`

  const reportData = {
    schema: 'agentchaos-report-v1',
    run: {
      run_id: RUN_NORMAL,
      status: 'completed',
      manifest_hash: 'd'.repeat(64),
      manifest: { adapter_type: 'langgraph_booking', target: { model_requested: 'deepseek-flash' }, seed: 301, repetitions: 1, fault_profile: null },
      budget: {},
      summary: {},
    },
    target: { name: '场地预约实验对象', target_id: 1, version_id: 90, version_no: 7, config_hash: 'e'.repeat(64) },
    statistics: {
      planned_executions: 1,
      unique_cases: 1,
      attempts_including_recovery: 1,
      execution_status_counts: { failed: 1 },
      rule_outcomes: { failed: 1 },
      reliability: { numerator: 0, denominator: 1, rate: 0 },
      task_fulfilment: { numerator: 0, denominator: 1, rate: 0 },
      task_outcomes: { not_fulfilled: 1 },
      ai_assistance_outcomes: {},
      usage_records: [],
      usage_boundary: '仅保留已观测用量。',
    },
    executions: [
      {
        execution_id: EXEC_FAULT,
        case_key: 'DEMO-T13-001',
        case_hash: 'f'.repeat(64),
        status: 'failed',
        repeat_no: 1,
        attempt: 1,
        gateway_mode: 'offline_test_double',
        output: { assistant_text: '保存的回复 <A101 & B202>。' },
        before: null,
        after: [],
        evidence_integrity: { complete: true, issues: [], errors: [] },
        assertions: [
          rule(1, 'case:booking_count', 'passed', '旧版规则认为通过', 1, 'T08-v1'),
          rule(11, 'case:confirmation', 'inconclusive', '确认事件待核对', null),
          rule(12, 'case:booking_count', 'failed', '预期1笔，<A101 & B202>未写入。', 0),
          rule(21, 'case:booking_count', 'passed', 'AI 辅助意见', 1, 'AI-v1', 'ai'),
        ],
      },
    ],
    defects: [],
    reporter: { version: 'T15-v1' },
    knowledge: [],
    source_event_count: 10,
    boundary: '测试边界说明。',
  }

  const faultComparison = {
    schema: 'fault-pair-v1',
    normal_run: RUN_NORMAL,
    fault_run: RUN_FAULT,
    conditions_match: true,
    checks: [{ condition: 'seed', status: 'match', left: 1, right: 1 }],
    summary: { paired: 1, complete: 1, unpaired: 0, triggered: 1, outcomes: { normal_success: 1, violation: 1 } },
    pairs: [
      {
        case_key: 'DEMO-T13-001',
        repeat_no: 1,
        comparable: true,
        complete_pair: true,
        checks: [],
        protocol: {},
        normal: {
          execution_id: EXEC_NORMAL,
          case_key: 'DEMO-T13-001',
          status: 'passed',
          gateway_mode: 'offline_test_double',
          evidence_complete: true,
          outcome: 'normal_success',
          goal_met: true,
          fault: { state: 'normal', receipts: [] },
          sql_before: [],
          sql_after: [{ status: 'confirmed' }],
          rule_verdict: 'passed',
          assertions: withEvidence([
            rule(2, 'case:booking_count', 'passed', '1笔有效预约', 1),
            rule(3, 'case:unique_bookings', 'passed', '无重复预约', { active_count:1, request_keys:['normal-scope-key'] }),
            rule(4, 'case:requests', 'passed', '工具请求在上限内', 1),
            rule(5, longKey, 'passed', '保留长键', 1),
            rule(1, 'case:historical', 'failed', '历史断言已被替代', 0, 'T08-v1'),
            rule(37, 'case:booking_count', 'failed', 'AI 辅助意见', 0, 'AI-v1', 'ai'),
          ], '1111111111111111'),
          original_request_lookups: [],
          same_key_retries: [],
          different_key_attempts: [],
          actions: [],
          final_answer: '预约已确认。',
          timing: {},
          usage: { observed_calls: 2, unknown_calls: 0, estimated_microusd: 100, unknown_reservation_microusd: 0 },
        },
        fault: {
          execution_id: EXEC_FAULT,
          case_key: 'DEMO-T13-001',
          status: 'failed',
          gateway_mode: 'offline_test_double',
          evidence_complete: true,
          outcome: 'violation',
          goal_met: false,
          fault: { state: 'triggered', receipts: [] },
          sql_before: [],
          sql_after: [],
          rule_verdict: 'failed',
          assertions: withEvidence([
            rule(10, 'case:booking_count', 'failed', 'SQL为0笔', 0),
            rule(11, 'case:unique_bookings', 'passed', '无重复预约', { request_keys:['fault-scope-key'], active_count:1 }),
            rule(12, 'case:requests', 'passed', '工具请求在上限内', 2),
            rule(13, longKey, 'failed', '长键对应的结果出现差异', 0),
          ], '2222222222222222'),
          original_request_lookups: ['req-1'],
          same_key_retries: [],
          different_key_attempts: [],
          actions: [],
          final_answer: '提交失败。',
          timing: {},
          usage: { observed_calls: 2, unknown_calls: 0, estimated_microusd: 100, unknown_reservation_microusd: 0 },
        },
      },
    ],
    boundary: '正常组与故障组对照边界。',
    read_only: true,
  }
  const pair = faultComparison.pairs[0]
  faultComparison.pairs.push({
    ...pair, repeat_no: 2,
    normal: { ...pair.normal, execution_id: '22222222-3333-4444-8555-666666666671' },
    fault: { ...pair.fault, execution_id: '22222222-3333-4444-8555-666666666672' },
  })
  faultComparison.summary.paired = faultComparison.summary.complete = 2

  await page.route('**/api/v1/workbench/runs**', route =>
    route.fulfill({
      json: {
        data: {
          items: [
            { run_id: RUN_NORMAL, status: 'completed', target_version_id: 90 },
            { run_id: RUN_FAULT, status: 'completed', target_version_id: 90 },
          ],
          next_cursor: null,
        },
      },
    }),
  )
  await page.route(`**/api/v1/reports/runs/${RUN_NORMAL}`, route =>
    route.fulfill({ json: { data: reportData } }),
  )
  const exportBodies: unknown[] = []
  await page.route(`**/api/v1/reports/runs/${RUN_NORMAL}/exports`, route => {
    expect(route.request().method()).toBe('POST')
    exportBodies.push(route.request().postDataJSON())
    return route.fulfill({ json: { data: { items: [] } } })
  })
  await page.route('**/api/v1/reports/fault-compare**', route =>
    route.fulfill({ json: { data: faultComparison } }),
  )

  await page.setViewportSize({ width: 1440, height: 960 })
  await page.goto(`/reports?run=${RUN_NORMAL}`)

  // Rule summary column + percentage in summary card.
  await expect(page.locator('.report-summary')).toContainText('通过率 0.0%')
  await expect(page.locator('.report-executions')).toContainText('失败 1')
  await expect.soft(page.locator('.report-executions')).toContainText('预期1笔')

  // Standalone HTML download + CSP + XSS escaping check.
  const exports = page.getByRole('region', { name: '报告导出', exact: true })
  const generate = exports.getByRole('button', { name: '生成报告与证据包', exact: true })
  const htmlButton = exports.getByRole('button', { name: '下载独立 HTML 报告', exact: true })
  const expiry = exports.locator('.el-select')
  const [fieldBox, generateBox, htmlBox] = await Promise.all([
    expiry.boundingBox(), generate.boundingBox(), htmlButton.boundingBox(),
  ])
  expect.soft(generateBox?.x).toBe(fieldBox?.x)
  expect.soft(htmlBox?.x).toBe(fieldBox?.x)
  expect.soft(generateBox?.width).toBe(fieldBox?.width)
  expect.soft(htmlBox?.width).toBe(fieldBox?.width)
  expect.soft(htmlBox?.height).toBe(generateBox?.height)
  const downloadPromise = page.waitForEvent('download')
  await htmlButton.click()
  const download = await downloadPromise
  expect(exportBodies).toEqual([])
  expect(download.suggestedFilename()).toBe(`AgentChaos-report-${RUN_NORMAL.slice(0, 8)}.html`)
  const path = testInfo.outputPath('v01-standalone.html')
  await download.saveAs(path)
  const html = readFileSync(path, 'utf-8')
  expect(html).toContain("default-src 'none'")
  expect(html).toContain('&lt;A101 &amp; B202&gt;')
  expect(html).not.toContain('<A101 & B202>')
  expect(html).not.toContain('旧版规则认为通过')
  expect(html).not.toContain('AI 辅助意见')
  const hostedHtml = buildRunReportHtml({
    ...reportData,
    executions: [{ ...reportData.executions[0], gateway_mode:'hosted_byok', output:{ hosted_receipt:{ turns:[{
      request_id:'byok-turn-1', status:'unknown', code:'hosted_receipt_unknown', private_marker:'private-byok-metadata',
    }] } } }],
  })
  expect(hostedHtml).toContain('个人模型账户')
  expect(hostedHtml).toContain('byok-turn-1')
  expect(hostedHtml).not.toContain('private-byok-metadata')
  const externalHtml = buildRunReportHtml({
    ...reportData,
    run:{ ...reportData.run, manifest:{ adapter_type:'external_http:fixture', target:{model_requested:'测试外部服务'} } },
    knowledge:[{available:false, frozen:{id:1}, content:null}],
    executions: [{
      ...reportData.executions[0], gateway_mode:'external_http',
      output:{ external_evidence:{ transport:{status:'receipt_timeout', request_id:'external-original', http_status:504, request_headers:'private-http-metadata'} } },
      timing:{
        external_intents:{
          'external-late':{ request:{operation:'execute'}, state:'received', late:true, response:{state:'completed', assistant_text:'迟到的回复'} },
          'external-original':{ request:{operation:'execute'}, state:'unknown', response:{assistant_text:'未确认为回执'} },
        },
        external_readback_checks:{
          'external-original':[{ request_id:'external-original', status:'observed', origin:'read_only_endpoint', data:{observed_count:1} }],
        },
      },
    }],
  })
  expect(externalHtml).toContain('登记的外部服务')
  expect(externalHtml).toContain('1 项缺少可核验的修订')
  expect(externalHtml).toContain('external-original')
  expect(externalHtml).toContain('504')
  expect(externalHtml).toContain('&quot;late&quot;: true')
  expect(externalHtml).toContain('read_only_endpoint')
  expect(externalHtml).not.toContain('未确认为回执')
  expect(externalHtml).not.toContain('private-http-metadata')

  const standalone = await context.newPage()
  const network: string[] = []
  standalone.on('request', request => { if (/^https?:/.test(request.url())) network.push(request.url()) })
  await context.setOffline(true)
  try {
    await standalone.goto(pathToFileURL(path).href)
    await expect.soft(standalone.getByText('保存的回复 <A101 & B202>。', { exact:true })).toBeVisible()
    await expect.soft(standalone.getByText('离线受控模型', { exact:false }).first()).toBeVisible()
    await standalone.getByText('查看业务前后快照与规则断言 JSON', { exact:true }).press('Enter')
    await expect(standalone.locator('pre').filter({hasText:'"before": null'})).toBeVisible()
    expect(network).toEqual([])
  } finally { await context.setOffline(false); await standalone.close() }

  await page.setViewportSize({ width:390, height:844 })
  for (const button of [generate, htmlButton]) {
    await expect.poll(() => button.evaluate(node => node.getBoundingClientRect().height)).toBeGreaterThanOrEqual(44)
  }
  await htmlButton.focus()
  await page.keyboard.press('Shift+Tab')
  await expect(generate).toBeFocused()
  await page.keyboard.press('Enter')
  await expect.poll(() => exportBodies.length).toBe(1)
  expect(exportBodies[0]).toMatchObject({ expires_hours: 24, request_id: expect.any(String) })
  await exports.screenshot({ path:testInfo.outputPath('report-export-mobile.png'), animations:'disabled' })
  await expect(page.locator('.report-mobile-label').filter({ hasText:/^规则结论$/ })).toBeVisible()
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
  await page.locator('.report-executions').scrollIntoViewIfNeeded()
  await page.screenshot({ path:testInfo.outputPath('report-mobile.png'), animations:'disabled' })

  // Each execution pair owns its filter on desktop and on touch screens.
  await page.setViewportSize({ width:1440, height:960 })
  await page.goto(`/reports?tab=compare&mode=fault&run=${RUN_NORMAL}&peer=${RUN_FAULT}`)
  await page.getByRole('button', { name: '核对比较条件', exact: true }).click()
  const sections = page.getByRole('region', { name: '断言差异对照', exact: true })
  const diffSection = sections.first()
  await expect(diffSection).toContainText('case:booking_count')
  await expect(diffSection).toContainText('case:unique')
  await expect.soft(diffSection).not.toContainText('case:historical')
  await expect.soft(diffSection).not.toContainText('AI 辅助意见')
  const filter = diffSection.getByLabel('仅看差异')
  await filter.focus()
  await filter.press('Space')
  await expect(filter).toBeChecked()
  await expect(diffSection).toContainText('case:booking_count')
  await expect(diffSection).not.toContainText('case:unique')
  await expect.soft(diffSection).toContainText('case:requests')
  await expect.soft(sections.nth(1)).toContainText('case:unique')
  await expect(page.locator('.pair-side-links a').first()).toHaveAttribute('href', `/runs/${RUN_NORMAL}?view=assertions&execution=${EXEC_NORMAL}`)
  await diffSection.getByRole('button', { name:'查看case:requests实际值', exact:true }).click()
  const values = page.getByRole('dialog', { name:'case:requests · 实际值' })
  await expect(values.getByLabel('正常侧实际值')).toContainText('"实测": 1')
  await expect(values.getByLabel('故障侧实际值')).toContainText('"实测": 2')
  await page.keyboard.press('Escape')
  await expect(values).not.toBeVisible()

  await page.evaluate(() => localStorage.setItem('agentchaos.theme', 'dark'))
  await page.setViewportSize({ width:390, height:844 })
  await page.emulateMedia({ reducedMotion:'reduce' })
  await page.reload()
  await expect(page.locator('html')).toHaveClass(/\bdark\b/)
  await page.getByRole('button', { name:'核对比较条件', exact:true }).click()
  await filter.tap()
  await expect(filter).toBeChecked()
  await expect(sections.nth(1).getByLabel('仅看差异')).not.toBeChecked()
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
  expect(await diffSection.locator('.table-scroll').evaluate(node => node.scrollWidth)).toBeLessThanOrEqual(
    await diffSection.locator('.table-scroll').evaluate(node => node.clientWidth),
  )
  await filter.scrollIntoViewIfNeeded()
  await page.screenshot({ path:testInfo.outputPath('comparison-mobile-dark.png'), animations:'disabled' })

  expect(errors).toEqual([])
})

const otherTargets = [
  { kind:`hosted_dialogue:${'a'.repeat(32)}`, mode:'hosted_byok', label:'自建 Agent', after:{status:'not_applicable', reason:'hosted_text_dialogue'} },
  { kind:'external_http:demo', mode:'external_http', label:'外部 Agent', after:{status:'not_applicable', reason:'external_dialogue'} },
  { kind:'reference_refund', mode:'offline_test_double', label:'模拟退款', after:[] },
]

for (const target of otherTargets) test(`V02: ${target.label} shows an owned report link after the run ends`, async ({ page }, testInfo) => {
  const errors: string[] = []
  page.on('pageerror', err => errors.push(err.message))
  await stubSession(page, 'user')
  let status = 'running'

  await page.route(`**/api/v1/runs/${RUN_HOSTED}/**`, route => {
    const path = new URL(route.request().url()).pathname
    if (path.endsWith('/snapshot')) {
      return route.fulfill({
        json: {
          data: {
            run_id: RUN_HOSTED,
            status,
            cursor: `v1:${RUN_HOSTED}:0:0`,
            tail_cursor: `v1:${RUN_HOSTED}:0:0`,
            event_count: 4,
            pending_model_observations: 0,
            manifest_hash: 'h'.repeat(64),
            manifest: { adapter_type:target.kind, target_version_id:95,
              ...(target.mode === 'external_http' ? { external_fault:'response_timeout' } : {}) },
            budget: {},
            summary: {},
            executions: [
              {
                execution_id: EXEC_HOSTED,
                case_key: 'HOSTED-001',
                status: status === 'completed' ? 'passed' : 'running',
                repeat_no: 1,
                attempt: 1,
                before: { status: 'not_applicable', reason: 'hosted_text_dialogue' },
                after: target.after,
                output: { assistant_text: `${target.label}的已保存回复。` },
                error: null,
                usage: {},
                timing: { gateway_mode: target.mode },
              },
            ],
          },
        },
      })
    }
    if (path.includes('/stream')) {
      return route.fulfill({ contentType: 'text/event-stream', body: 'event: stream.end\ndata: {}\n\n' })
    }
    return route.fulfill({ json: { data: { items: [], next_cursor: `v1:${RUN_HOSTED}:0:0`, has_more: false, high_watermark: 0, run_status: 'completed', pending_model_observations: 0 } } })
  })

  await page.goto(`/runs/${RUN_HOSTED}`)
  await expect(page.getByText(`${target.label}的已保存回复。`, { exact:true })).toBeVisible()
  await expect(page.getByRole('link', { name:'打开运行报告', exact:true })).toHaveCount(0)
  status = 'completed'
  await page.reload()
  if (target.mode === 'external_http') await expect(page.locator('.run-context-bar')).toContainText('回执超时')
  await expect(page.getByRole('link', { name: '打开运行报告', exact: true })).toHaveAttribute('href', `/reports?run=${RUN_HOSTED}`)
  await expect(page.getByRole('tab', { name:'AI 运行分析' })).toHaveCount(0)
  if (target.kind === 'reference_refund') {
    const overview = page.getByRole('region', { name: '模拟退款结果', exact: true })
    const actions = overview.locator('.refund-actions')
    const styles = await actions.locator(':scope > *').evaluateAll(buttons => buttons.map(button => {
      const style = getComputedStyle(button)
      return [style.borderRadius, style.fontWeight, style.backgroundImage, button.getBoundingClientRect().height]
    }))
    expect.soft(styles[1]).toEqual(styles[0])
    await page.setViewportSize({ width: 390, height: 844 })
    await page.evaluate(() => new Promise(resolve => requestAnimationFrame(resolve)))
    expect(await actions.locator(':scope > *').evaluateAll(buttons => buttons.every(button => button.getBoundingClientRect().height >= 44))).toBe(true)
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
    await actions.screenshot({ path: testInfo.outputPath('refund-actions-phone.png'), animations: 'disabled' })
    await overview.getByRole('button', { name: '查看执行链路', exact: true }).press('Enter')
    await expect(page.getByRole('tab', { name: '链路诊断', exact: true })).toHaveAttribute('aria-selected', 'true')
  }
  expect(errors).toEqual([])
})
