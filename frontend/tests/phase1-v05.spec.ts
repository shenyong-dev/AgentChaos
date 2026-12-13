import { test, expect, type Page } from '@playwright/test'
import { readFile } from 'node:fs/promises'
import {
  attemptOnlyLabel,
  executionRoundLabel,
  faultStageLabel,
  nodeAttemptLabel,
  observedModesLabel,
} from '../src/productCopy'
import { buildRunReportHtml } from '../src/runReportHtml'
import type { RunReport } from '../src/types/reports'

// V05: Unified plain-Chinese primary UI copy with technical/audit details layered into InfoHint & disclosures.

const RUN_ID = '55555555-1111-4222-8333-444444444401'
const EXEC_1 = '66666666-1111-4222-8333-444444444401'
const EXEC_2 = '66666666-1111-4222-8333-444444444402'
const EV_1 = '77777777-1111-4222-8333-444444444401'
const EV_2 = '77777777-1111-4222-8333-444444444402'

test('V05: productCopy formats rounds, attempts, fault stages and sources honestly', () => {
  expect(executionRoundLabel(1, 1)).toBe('第 1 次执行')
  expect(executionRoundLabel(2, 1)).toBe('第 2 次执行')
  expect(executionRoundLabel(1, 2)).toBe('第 1 轮 · 第 2 次尝试')
  expect(executionRoundLabel(1, null)).toBe('第 1 轮 · 尝试次数待核对')
  expect(executionRoundLabel(null, null)).toBe('执行次数待核对')

  expect(attemptOnlyLabel(1)).toBe('首次尝试')
  expect(attemptOnlyLabel(3)).toBe('第 3 次尝试')
  expect(attemptOnlyLabel(null)).toBe('尝试次数未记录')

  expect(nodeAttemptLabel(1, 2)).toBe('第 1 次尝试 · 第 2 次进入')
  expect(nodeAttemptLabel(null, null)).toBe('尝试次数未记录 · 节点进入未记录')

  expect(faultStageLabel('POST_COMMIT')).toBe('提交后触发')
  expect(faultStageLabel('PRE_DISPATCH')).toBe('工具派发前触发')
  expect(faultStageLabel('POST_RESULT')).toBe('工具生成结果后触发')
  expect(executionRoundLabel(2, undefined)).toBe('第 2 轮 · 尝试次数待核对')
  for (const value of [0, -1, 1.5, Infinity]) {
    expect(executionRoundLabel(value, value)).toBe('执行次数待核对')
  }
  expect(faultStageLabel('before_tool')).toBe('调用工具前触发')
  expect(faultStageLabel('CUSTOM_STAGE')).toBe('CUSTOM_STAGE')
  expect(faultStageLabel(null)).toBe('触发阶段未记录')

  expect(observedModesLabel([])).toBe('尚未记录执行来源')
  expect(observedModesLabel(['constructor'])).toBe('来源待核对')
  expect(observedModesLabel(['offline_test_double', 'mystery_mode'])).toBe('离线受控模型 / 来源待核对')
})

function sampleReport(): RunReport {
  return {
    schema: 'run-report-v1',
    reporter: {},
    run: {
      run_id: RUN_ID,
      status: 'completed',
      manifest_hash: 'a'.repeat(64),
      manifest: {
        seed: 42,
        repetitions: 2,
        target: { model_requested: 'deepseek-flash' },
        fault_profile: { config: { fault_type: 'F04', trigger_stage: 'POST_COMMIT', target_tool: 'confirm_booking' } },
      },
      budget: {},
      summary: {},
    },
    target: { name: '场地预约实验对象', target_id: 1, version_id: 90, version_no: 7, config_hash: 'b'.repeat(64) },
    knowledge: [],
    source_event_count: 12,
    statistics: {
      planned_executions: 2,
      unique_cases: 1,
      attempts_including_recovery: 3,
      execution_status_counts: { passed: 1, failed: 1 },
      rule_outcomes: { passed: 1, failed: 1 },
      reliability: { numerator: 1, denominator: 2, rate: 0.5, exclusions: { excluded_cancelled: 0 } },
      task_outcomes: { fulfilled: 1, not_fulfilled: 1 },
      task_fulfilment: { numerator: 1, denominator: 2, rate: 0.5 },
      ai_assistance_outcomes: {},
      usage_records: [],
      usage_boundary: '仅统计已保存用量记录。',
    },
    executions: [
      {
        execution_id: EXEC_1,
        case_key: 'DEMO-T13-001',
        case_hash: 'c'.repeat(64),
        status: 'passed',
        repeat_no: 1,
        attempt: 1,
        gateway_mode: 'offline_test_double',
        before: [],
        after: [],
        assertions: [
          { id: 1, evaluator_kind: 'rule', key: 'booking.count', type: 'booking_count', metric: 'booking_count', verdict: 'passed', expected: 1, actual: 1, reason: '一致', evidence_refs: [], evaluator_version: 'v1' },
        ],
        evidence_integrity: { complete: true, issues: [], errors: [] },
      },
      {
        execution_id: EXEC_2,
        case_key: 'DEMO-T13-001',
        case_hash: 'c'.repeat(64),
        status: 'failed',
        repeat_no: 1,
        attempt: 2,
        gateway_mode: 'offline_test_double',
        before: [],
        after: [],
        assertions: [
          { id: 2, evaluator_kind: 'rule', key: 'reply.consistent', type: 'reply_booking_consistent', metric: 'reply_booking_consistent', verdict: 'failed', expected: 1, actual: 0, reason: '回复与实际预约数不一致', evidence_refs: [], evaluator_version: 'v1' },
        ],
        evidence_integrity: { complete: true, issues: [], errors: [] },
      },
    ],
    defects: [],
    boundary: '报告仅基于当前运行已保存证据生成。',
  }
}

test('V05: standalone HTML report uses plain Chinese summary while keeping hashes in technical disclosure', () => {
  const html = buildRunReportHtml(sampleReport())
  expect(html).toContain('规则通过 / 有效样本')
  expect(html).toContain('任务达成 / 有效样本')
  expect(html).toContain('提交后触发')
  expect(html).toContain('技术与审计详情（配置指纹、运行标识与分母排除项）')
  expect(html).toContain('a'.repeat(64))
  expect(html).toContain('b'.repeat(64))
  expect(html).toContain('DEMO-T13-001 · 第 1 次执行')
  expect(html).toContain('DEMO-T13-001 · 第 1 轮 · 第 2 次尝试')
  expect(html).toContain('回复与实际预约数不一致')
})

test('独立报告分别说明两种统计口径，零有效任务样本不显示达成率', async ({ page }, testInfo) => {
  const report = sampleReport()
  report.statistics.task_outcomes = { unknown: 1, safely_degraded: 1 }
  report.statistics.task_fulfilment = { numerator: 0, denominator: 0, rate: null, exclusions: report.statistics.task_outcomes }
  await page.setContent(buildRunReportHtml(report))
  await expect(page.getByRole('row', { name: /规则通过 \/ 有效样本/ })).toContainText('50.0%')
  await expect(page.getByRole('row', { name: /达成 \/ 有效样本/ })).toContainText('有效样本为 0（不计算达成率）')
  await expect(page.getByText('运行 55555555 · 已完成', { exact: true })).toBeVisible()
  const audit = page.locator('details').first()
  await expect(audit).not.toHaveAttribute('open', '')
  await expect(audit.getByText(RUN_ID, { exact: true })).toBeHidden()
  await page.emulateMedia({ media: 'print' })
  expect(await audit.evaluate(el => getComputedStyle(el, '::details-content').contentVisibility)).toBe('visible')
  await page.pdf({ path: testInfo.outputPath('audit-print.pdf'), format: 'A4' })
})

async function stubWorkspaceAndRun(page: Page) {
  const writes: string[] = []
  const errors: string[] = []
  page.on('pageerror', err => errors.push(err.message))
  page.on('request', req => { if (!['GET', 'HEAD'].includes(req.method()) && req.url().includes('/api/')) writes.push(req.url()) })
  const report = sampleReport()

  await page.route('**/api/v1/**', route => route.fulfill({ json: { data: { items: [], has_more: false, next_cursor: null } } }))
  await page.route('**/api/v1/auth/session', route => route.fulfill({
    json: {
      data: {
        user_id: 1, username: 'demo_operator', role: 'operator', csrf_token: 'csrf-v05', idle_seconds: 3600,
        idle_expires_at: Date.now() / 1000 + 3600, absolute_expires_at: Date.now() / 1000 + 7200,
      },
    },
  }))
  await page.route('**/api/v1/system/config', route => route.fulfill({ json: { data: { app_version: '0.1.0', environment: 'development', roles: [] } } }))
  await page.route('**/api/v1/guidance/**', route => route.fulfill({ json: { data: { page: 'workbench', items: [], glossary: [] } } }))
  await page.route('**/api/v1/hosted-agents/connection', route => route.fulfill({ json: { data: { configured: false, operators: [] } } }))
  await page.route('**/api/v1/workbench/overview', route => route.fulfill({
    json: {
      data: {
        identity: { username: 'demo_operator', role: 'operator' },
        counts: { runs: 1, run_statuses: { completed: 1 }, development_cases: 1, targets: 1 },
        executor: { paid_calls_enabled: false, worker_liveness: 'not_probed', concurrency: 1, observed_gateway_modes: [] },
        versions: { items: [], has_more: false, next_cursor: null, current_config_hash: 'a'.repeat(64) },
      },
    },
  }))
  await page.route('**/api/v1/workbench/runs**', route => route.fulfill({
    json: {
      data: {
        items: [{
          id: 1, run_id: RUN_ID, status: 'completed', target_version_id: 90, target_name: '场地预约实验对象', version_no: 7,
          case_keys: ['DEMO-T13-001'], case_count: 1, created_at: '2026-12-08T10:00:00Z',
          executions: 2, event_count: 12, summary: null, manifest_hash: 'a'.repeat(64), fault: 'F04', observed_modes: [],
        }],
        has_more: false,
        next_cursor: null,
      },
    },
  }))
  await page.route(`**/api/v1/runs/${RUN_ID}/snapshot`, route => route.fulfill({
    json: {
      data: {
        run_id: RUN_ID,
        status: 'completed',
        cursor: '',
        tail_cursor: `v1:${RUN_ID}:0:0`,
        event_count: 2,
        pending_model_observations: 0,
        manifest_hash: 'a'.repeat(64),
        manifest: {
          target_version_id: 90,
          fault_profile: {
            id: 4, config_hash: 'd'.repeat(64),
            config: { profile_key: 'f04', revision: 1, fault_type: 'F04', trigger_stage: 'POST_COMMIT', target_tool: 'confirm_booking', seed: 42, max_triggers: 1 },
          },
        },
        budget: {},
        summary: {},
        executions: [
          { execution_id: EXEC_1, case_key: 'DEMO-T13-001', status: 'passed', attempt: 1, repeat_no: 1, before: [], after: [], usage: {}, error: null, timing: { gateway_mode: 'offline_test_double', faults: { injected: 1 } } },
          { execution_id: EXEC_2, case_key: 'DEMO-T13-001', status: 'failed', attempt: 2, repeat_no: 1, before: [], after: [], usage: {}, error: null, timing: { gateway_mode: 'offline_test_double', faults: { injected: 1 } } },
        ],
      },
    },
  }))
  await page.route(`**/api/v1/runs/${RUN_ID}/events**`, route => route.fulfill({
    json: {
      data: {
        items: [
          {
            cursor: `v1:${RUN_ID}:1:${EV_1}`,
            event: {
              schema_version: '1.3', event_id: EV_1, run_id: RUN_ID, execution_id: EXEC_1,
              scope: 'execution', attempt: 1, seq: 1, run_seq: 1, type: 'node.started',
              node: 'tools', node_visit: 1, tool_call_id: 'call-1', parent_event_id: null,
              timestamp: '2026-12-08T10:00:00.000Z', payload: {}, evidence_refs: [],
            },
          },
          {
            cursor: `v1:${RUN_ID}:2:${EV_2}`,
            event: {
              schema_version: '1.3', event_id: EV_2, run_id: RUN_ID, execution_id: EXEC_1,
              scope: 'execution', attempt: 1, seq: 2, run_seq: 2, type: 'fault.injected',
              node: 'tools', node_visit: 1, tool_call_id: 'call-1', parent_event_id: EV_1,
              timestamp: '2026-12-08T10:00:01.000Z',
              payload: { fault_type: 'F04', stage: 'POST_COMMIT', raw_result: { status: 'confirmed' }, visible_result: { status: 'unknown' } },
              evidence_refs: [],
            },
          },
        ],
        next_cursor: `v1:${RUN_ID}:2:${EV_2}`,
        has_more: false,
        high_watermark: 2,
        run_status: 'completed',
        pending_model_observations: 0,
      },
    },
  }))
  await page.route(`**/api/v1/runs/${RUN_ID}/stream**`, route => route.fulfill({ contentType: 'text/event-stream', body: 'event: stream.end\ndata: {}\n\n' }))
  await page.route(`**/api/v1/executions/*/assertions**`, route => route.fulfill({ json: { data: { execution_id: EXEC_1, items: [], summary: null, versions: [], has_more: false, next_cursor: null } } }))
  await page.route(`**/api/v1/reports/runs/${RUN_ID}`, route => route.fulfill({ json: { data: report } }))
  await page.route(`**/api/v1/reports/runs/${RUN_ID}/exports`, route => route.fulfill({ json: { data: { items: [] } } }))
  return { writes, errors }
}

test('V05: Workspace, Evidence, ChainDiagnostics and Reports display plain Chinese copy and keep audit metadata collapsible', async ({ page }, testInfo) => {
  const state = await stubWorkspaceAndRun(page)
  await page.setViewportSize({ width: 1440, height: 960 })

  // 1. Workbench run list
  await page.goto('/workbench')
  const runList = page.getByRole('region', { name: '运行记录', exact: true })
  await expect(runList).toContainText('尚未记录执行来源')
  await expect(runList).toContainText('轨迹事件')
  await expect(runList).not.toContainText('尚无实际执行来源')

  // 2. Evidence trace view: no raw "attempt 1", technical schema/run_seq tucked inside disclosure
  await page.goto(`/runs/${RUN_ID}?view=trace`)
  const rail = page.getByRole('complementary', { name: '运行用例', exact: true })
  await expect(rail).toContainText('第 1 次执行')
  await expect(rail).toContainText('第 1 轮 · 第 2 次尝试')
  await expect(rail).not.toContainText('attempt ')

  const faultStrip = page.getByLabel('冻结故障配置', { exact: true })
  await expect(faultStrip).toContainText('提交后触发')

  const eventList = page.getByRole('region', { name: '持久事件列表', exact: true })
  await expect(eventList).toContainText('首次尝试')
  await expect(eventList).not.toContainText('attempt ')

  await eventList.locator('button', { hasText: '故障已注入' }).click()
  const detail = page.getByRole('region', { name: '事件详情', exact: true })
  await expect(detail.getByRole('heading', { name: 'fault.injected', exact: true })).toBeVisible()
  const identityDisclosure = detail.locator('details.event-identity')
  await expect(identityDisclosure).not.toHaveAttribute('open', '')
  await identityDisclosure.locator('summary').press('Enter')
  await expect(identityDisclosure).toContainText('1.3')
  await expect(identityDisclosure).toContainText('run_seq 2')
  await identityDisclosure.getByRole('button', { name: EV_1 }).press('Enter')
  await expect(detail.getByRole('heading', { name: 'node.started', exact: true })).toBeVisible()
  await expect(detail).toBeFocused()

  // 3. ChainDiagnostics: plain Chinese round/attempt/visit & fault stage
  await page.goto(`/runs/${RUN_ID}?view=diagnosis`)
  const diagnosis = page.getByRole('region', { name: '链路诊断', exact: true })
  await expect(diagnosis).toContainText('第 1 次尝试 · 第 1 次进入')
  await expect(diagnosis).toContainText('提交后触发')
  await expect(diagnosis).not.toContainText('attempt ')

  // 4. Reports page: plain Chinese summary + InfoHint + collapsible audit details + standalone HTML
  await page.goto(`/reports?run=${RUN_ID}`)
  const summary = page.locator('.report-summary')
  await expect(summary).toContainText('规则通过 / 有效样本')
  await expect(summary).toContainText('任务达成 / 有效样本')
  await expect(summary).toContainText('轨迹事件')
  await expect(summary).not.toContainText('有效分母')
  await expect(page.getByRole('button', { name: '提取疑似缺陷', exact: true })).toBeVisible()
  await expect(page.getByRole('button', { name: '有效样本说明', exact: true })).toBeVisible()

  const dl = page.waitForEvent('download')
  await page.getByRole('button', { name: '下载独立 HTML 报告', exact: true }).click()
  const file = testInfo.outputPath('v05-report.html')
  await (await dl).saveAs(file)
  const html = await readFile(file, 'utf8')
  expect(html).toContain('技术与审计详情（配置指纹、运行标识与分母排除项）')
  expect(html).toContain('a'.repeat(64))

  for (const width of [390, 320]) {
    await page.setViewportSize({ width, height: 844 })
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
    const hint = page.getByRole('button', { name: '有效样本说明' })
    const box = await hint.boundingBox()
    expect(box?.width).toBeGreaterThanOrEqual(44)
    expect(box?.height).toBeGreaterThanOrEqual(44)
    await hint.press('Enter')
    await expect(page.getByRole('tooltip')).toBeInViewport({ ratio: 1 })
    await expect(page.getByRole('tooltip')).toContainText('安全降级单独列出')
    await hint.press('Escape')
    await expect(page.getByRole('tooltip')).not.toBeVisible()
  }
  expect(state.writes).toEqual([])
  expect(state.errors).toEqual([])
})

test.describe('手机查阅运行证据', () => {
  test.use({ hasTouch: true, viewport: { width: 320, height: 740 }, reducedMotion: 'reduce' })

  test('旧记录缺少轮次和注入次数时保留未知，并可点开统计说明', async ({ page }, testInfo) => {
    const state = await stubWorkspaceAndRun(page)
    await page.route(`**/api/v1/runs/${RUN_ID}/snapshot`, route => route.fulfill({ json: { data: {
      run_id: RUN_ID, status: 'completed', event_count: 2, budget: {}, summary: {}, pending_model_observations: 0,
      manifest: sampleReport().run.manifest, executions: [{
        execution_id: EXEC_1, case_key: '旧版用例', status: 'failed', attempt: 3, after: [], usage: {}, timing: {},
      }],
    } } }))
    await page.goto(`/runs/${RUN_ID}?view=diagnosis`)
    const execution = page.getByRole('button', { name: /旧版用例/ })
    await expect(execution).toContainText('第 3 次尝试')
    await expect(execution).not.toContainText('第 1 轮')
    await expect(page.locator('.run-context-bar')).toContainText('注入次数待核对')
    await page.goto(`/reports?run=${RUN_ID}`)
    const hint = page.getByRole('button', { name: '有效样本说明' })
    await hint.tap()
    const tooltip = page.getByRole('tooltip')
    await expect(tooltip).toContainText('规则通过率')
    await expect(tooltip).toHaveCSS('opacity', '1')
    await expect(tooltip).toBeInViewport({ ratio: 1 })
    await page.screenshot({ path: testInfo.outputPath('report-hint-320.png') })
    await hint.tap()
    await expect(page.getByRole('tooltip')).not.toBeVisible()
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
    expect(state.errors).toEqual([])
    expect(state.writes).toEqual([])
  })
})
