import { test, expect, type Page } from '@playwright/test'
import { readFile } from 'node:fs/promises'
import { formatDeltaPct, ruleBreakdown, taskBreakdown, versionChanges } from '../src/reportMetrics'
import type { ReportStatistics } from '../src/types/reports'

const RUN_LEFT = '77777777-2222-4333-8444-555555555501'
const RUN_RIGHT = '77777777-2222-4333-8444-555555555502'
const RUN_UNKNOWN = '77777777-2222-4333-8444-555555555503'
const RUN_MISMATCH = '77777777-2222-4333-8444-555555555504'
const RUN_INCOMPLETE = '77777777-2222-4333-8444-555555555505'
const EXEC_1 = '88888888-3333-4444-8555-666666666601'

async function stubSession(page: Page) {
  await page.route('**/api/v1/**', route => route.fulfill({ status: 404, json: { error: { message: '当前仅提供测试夹具接口。' } } }))
  await page.route('**/api/v1/auth/session', route =>
    route.fulfill({
      json: {
        data: {
          user_id: 1, username: 'v03-fixture-operator', role: 'operator',
          csrf_token: 'csrf-v03',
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
    route.fulfill({ json: { data: { page: 'reports', items: [], glossary: [] } } }),
  )
  await page.route('**/api/v1/hosted-agents/connection', route =>
    route.fulfill({ json: { data: { configured: false, operators: [] } } }),
  )
  await page.route('**/api/v1/workbench/versions**', route =>
    route.fulfill({ json: { data: { items: [] } } }),
  )
  await page.route('**/api/v1/defects**', route =>
    route.fulfill({ json: { data: { items: [], next_cursor: null } } }),
  )
}

const leftStats: ReportStatistics = {
  planned_executions: 6,
  unique_cases: 6,
  attempts_including_recovery: 6,
  execution_status_counts: { passed: 2, failed: 2, inconclusive: 1, cancelled: 1 },
  rule_outcomes: { passed: 2, failed: 2, inconclusive: 1, excluded_cancelled: 1 },
  reliability: { numerator: 2, denominator: 4, rate: 0.5 },
  task_fulfilment: { numerator: 2, denominator: 3, rate: 2 / 3 },
  task_outcomes: { fulfilled: 2, not_fulfilled: 1, unknown: 1, safely_degraded: 1, excluded_cancelled: 1 },
  ai_assistance_outcomes: {},
  usage_records: [],
  usage_boundary: '仅保留已观测用量。',
}

test('V03: breakdown preserves every execution and withholds inconsistent or missing statistics', () => {
  const stats: ReportStatistics = {
    ...leftStats, planned_executions: 10,
    rule_outcomes: { passed: 1, failed: 1, inconclusive: 1, error: 1, evidence_incomplete: 1, not_evaluated: 1, future: 1, na: 1, excluded_running: 1, excluded_error: 1 },
    reliability: { numerator: 1, denominator: 2, rate: 0.5 },
    task_outcomes: { fulfilled: 1, not_fulfilled: 1, unknown: 2, evidence_incomplete: 1, safely_degraded: 2, excluded_running: 1, excluded_error: 1, future: 1 },
    task_fulfilment: { numerator: 1, denominator: 2, rate: 0.5 },
  }
  expect(ruleBreakdown(stats)).toMatchObject({ passed: 1, failed: 1, uncertain: 5, excluded: 3, effective: 2, total: 10, ratePct: 50 })
  expect(taskBreakdown(stats)).toMatchObject({ passed: 1, failed: 1, uncertain: 4, excluded: 4, effective: 2, total: 10, ratePct: 50 })
  expect.soft(ruleBreakdown({ ...stats, planned_executions: 11 })).toBeNull()
  expect.soft(ruleBreakdown({ ...stats, reliability: { numerator: 0, denominator: 0, rate: null } })).toBeNull()
  expect.soft(ruleBreakdown({ ...stats, reliability: { ...stats.reliability, rate: 0.9 } })).toBeNull()
  expect.soft(ruleBreakdown({ ...stats, rule_outcomes: { ...stats.rule_outcomes, na: -1 } })).toBeNull()
  expect.soft(taskBreakdown({ ...stats, task_outcomes: { ...stats.task_outcomes, future: 1.5 } })).toBeNull()
  expect.soft(ruleBreakdown({ ...stats, rule_outcomes: undefined } as unknown as ReportStatistics)).toBeNull()
  expect(ruleBreakdown({ ...stats, planned_executions: 0, rule_outcomes: {}, reliability: { numerator: 0, denominator: 0, rate: null } })).toMatchObject({ effective: 0, total: 0, ratePct: null })
  expect.soft(formatDeltaPct(0.0004)).toEqual({ text: '上升不足 0.1 个百分点', tone: 'positive' })
  expect.soft(formatDeltaPct(-0.0004)).toEqual({ text: '下降不足 0.1 个百分点', tone: 'negative' })
  expect(formatDeltaPct(0)).toEqual({ text: '0.0 个百分点（持平）', tone: 'neutral' })
})

test('V03: report renders audited counts and only compares known, consistent rates', async ({ page }, testInfo) => {
  const errors: string[] = []
  page.on('pageerror', err => errors.push(err.message))
  await stubSession(page)

  const rightStats = {
    ...leftStats,
    rule_outcomes: { passed: 3, failed: 1, evidence_incomplete: 1, excluded_error: 1 },
    reliability: { numerator: 3, denominator: 4, rate: 0.75 },
  }
  const zeroStats = {
    ...leftStats,
    rule_outcomes: { inconclusive: 6 },
    reliability: { numerator: 0, denominator: 0, rate: null },
  }
  let reportStats = leftStats
  let rightComparison: ReportStatistics = rightStats
  let reportedDelta = 0.25
  let conditionsConflict = false

  await page.route('**/api/v1/workbench/runs**', route =>
    route.fulfill({
      json: {
        data: {
          items: [
            { run_id: RUN_LEFT, status: 'completed', target_version_id: 90 },
            { run_id: RUN_RIGHT, status: 'completed', target_version_id: 91 },
            { run_id: RUN_UNKNOWN, status: 'completed', target_version_id: 92 },
            { run_id: RUN_MISMATCH, status: 'completed', target_version_id: 93 },
            { run_id: RUN_INCOMPLETE, status: 'completed', target_version_id: 94 },
          ],
          next_cursor: null,
        },
      },
    }),
  )
  await page.route(`**/api/v1/reports/runs/${RUN_LEFT}`, route =>
    route.fulfill({
      json: {
        data: {
          schema: 'agentchaos-report-v1',
          run: { run_id: RUN_LEFT, status: 'completed', manifest_hash: 'a'.repeat(64), manifest: {}, budget: {}, summary: {} },
          target: { name: '场地预约实验对象', target_id: 1, version_id: 90, version_no: 1, config_hash: 'b'.repeat(64) },
          statistics: reportStats,
          executions: [],
          defects: [],
          reporter: {},
          knowledge: [],
          source_event_count: 20,
          boundary: '边界声明。',
        },
      },
    }),
  )
  let comparisons = 0
  await page.route('**/api/v1/reports/compare?*', route => {
    comparisons++
    const url = new URL(route.request().url())
    const right = url.searchParams.get('right')
    return route.fulfill({
      json: {
        data: {
          left_run: RUN_LEFT,
          right_run: right,
          conditions_match: right !== RUN_MISMATCH,
          checks: [{ condition: 'seed', status: conditionsConflict || right === RUN_MISMATCH ? 'mismatch' : 'match', left: 1, right: right === RUN_MISMATCH ? 2 : 1 }],
          paired_executions: [],
          left_statistics: leftStats,
          right_statistics: right === RUN_UNKNOWN ? zeroStats : right === RUN_INCOMPLETE ? { ...rightStats, planned_executions: 8 } : rightComparison,
          reliability_rate_delta: reportedDelta,
          target_changes: {},
          boundary: '测试边界。',
        },
      },
    })
  })

  // 1. Single run report breakdown
  await page.setViewportSize({ width: 1440, height: 960 })
  await page.goto(`/reports?run=${RUN_LEFT}`)
  const ruleBar = page.getByRole('region', { name: '规则判定分布', exact: true })
  await expect(ruleBar).toContainText('50.0%（有效 2 / 4）')
  await expect(ruleBar).toContainText('证据不足')
  await expect(ruleBar).toContainText('未完成／排除')
  const taskBar = page.getByRole('region', { name: '任务目标分布', exact: true })
  await expect.soft(taskBar).toContainText('达成率', { timeout: 1500 })
  await expect(ruleBar.getByRole('img')).toHaveAccessibleName(/通过 2，未通过 2，待判定／证据不足 1，未完成／排除 1/)
  await page.locator('.report-breakdown-grid').screenshot({ path: testInfo.outputPath('report-breakdown-light.png'), animations: 'disabled' })

  // 2. Matched comparison with non-zero denominators shows +25.0% delta
  await page.goto(`/reports?tab=compare&run=${RUN_LEFT}&peer=${RUN_LEFT}`)
  await expect(page.getByLabel('比较条件预览')).toContainText('请选择两次不同的运行')
  await expect(page.getByRole('button', { name: '核对比较条件' })).toBeDisabled()
  expect(comparisons).toBe(0)
  // A delayed version preview must not replace the fault preview after switching modes.
  let release = () => {}
  const wait = new Promise<void>(resolve => { release = resolve })
  await page.route('**/api/v1/reports/compare?*', async route => {
    await wait
    await route.fallback()
  }, { times: 1 })
  await page.route('**/api/v1/reports/fault-compare?*', route => route.fulfill({ json: {
    data: { normal_run: RUN_LEFT, fault_run: RUN_RIGHT, conditions_match: false, differences: ['target_version_id'] },
  } }))
  const delayed = page.waitForResponse('**/api/v1/reports/compare?*')
  await page.goto(`/reports?tab=compare&run=${RUN_LEFT}&peer=${RUN_RIGHT}`)
  const preview = page.getByLabel('比较条件预览')
  await expect(preview).toContainText('正在核对')
  await page.getByRole('button', { name: '正常／故障对照' }).click()
  await expect(preview).toContainText('对象版本')
  release()
  await (await delayed).finished()
  await expect(preview).toContainText('对象版本')
  const compare = async (id: string) => {
    const before = comparisons
    await page.goto(`/reports?tab=compare&run=${RUN_LEFT}&peer=${id}`)
    if (id === RUN_MISMATCH || conditionsConflict) {
      await expect(page.getByLabel('比较条件预览')).toContainText('随机种子')
      await expect(page.getByText('条件核对', { exact: true })).toHaveCount(0)
    }
    await page.getByRole('button', { name: '核对比较条件', exact: true }).click()
    await expect(page.getByRole('heading', { name: '条件核对', exact: true })).toBeVisible()
    expect(comparisons).toBe(before + 1)
  }
  const delta = page.getByLabel('同条件有效通过率变化', { exact: true })
  await compare(RUN_RIGHT)
  await expect.soft(delta).toContainText('+25.0 个百分点', { timeout: 1500 })
  await expect(page.getByText('两侧分别按各自的有效样本计算，纳入的执行可能不同。')).toBeVisible()
  await expect(page.getByRole('region', { name: '左侧样本构成', exact: true })).toContainText('50.0%（有效 2 / 4）')
  await expect(page.getByRole('region', { name: '右侧样本构成', exact: true })).toContainText('75.0%（有效 3 / 4）')

  // 3. Matched comparison where right side has denominator 0 hides delta & avoids fake rate
  await compare(RUN_UNKNOWN)
  await expect.soft(delta).toHaveCount(0, { timeout: 1500 })
  const right = page.getByRole('region', { name: '右侧样本构成', exact: true })
  await expect(right).toContainText('有效样本为 0（不计算通过率）')
  await expect(right.getByRole('img')).toHaveAccessibleName(/证据不足 6/)
  await expect(right.locator('.sample-breakdown-bar i')).toHaveCount(1)
  await expect(right.locator('.sample-breakdown-bar i')).toHaveAttribute('data-kind', 'uncertain')
  await compare(RUN_MISMATCH)
  await expect(delta).toHaveCount(0)
  await expect(page.getByRole('heading', { name: '不能作为同条件对照', exact: true })).toBeVisible()
  conditionsConflict = true
  await compare(RUN_RIGHT)
  await expect.soft(delta).toHaveCount(0, { timeout: 1500 })
  conditionsConflict = false
  await compare(RUN_INCOMPLETE)
  await expect.soft(delta).toHaveCount(0, { timeout: 1500 })
  await expect.soft(right).toContainText('统计记录待核对', { timeout: 1500 })
  await expect.soft(right.getByRole('img')).toHaveCount(0, { timeout: 1500 })
  reportedDelta = -0.25
  await compare(RUN_RIGHT)
  await expect.soft(delta).toHaveCount(0, { timeout: 1500 })
  rightComparison = { ...leftStats, rule_outcomes: { passed: 1, failed: 3, inconclusive: 1, excluded_cancelled: 1 }, reliability: { numerator: 1, denominator: 4, rate: 0.25 } }
  await compare(RUN_RIGHT)
  await expect.soft(delta).toContainText('-25.0 个百分点', { timeout: 1500 })

  reportStats = { ...leftStats, reliability: { numerator: 4, denominator: 4, rate: 1 } }
  await page.goto(`/reports?run=${RUN_LEFT}`)
  await expect.soft(ruleBar).toContainText('统计记录待核对', { timeout: 1500 })
  await expect.soft(ruleBar.getByRole('img')).toHaveCount(0, { timeout: 1500 })
  await expect.soft(page.locator('.report-summary')).not.toContainText('100.0%')
  const download = page.waitForEvent('download')
  await page.getByRole('button', { name: '下载独立 HTML 报告', exact: true }).click()
  const exported = testInfo.outputPath('report-invalid-statistics.html')
  await (await download).saveAs(exported)
  const html = await readFile(exported, 'utf8')
  expect.soft(html).toContain('统计记录待核对')
  expect.soft(html).not.toContain('100.0%')

  reportStats = {
    ...leftStats, planned_executions: 1000,
    rule_outcomes: { passed: 999, failed: 1 }, reliability: { numerator: 999, denominator: 1000, rate: 0.999 },
    task_outcomes: { unknown: 1000 }, task_fulfilment: { numerator: 0, denominator: 0, rate: null },
  }
  await page.goto(`/reports?run=${RUN_LEFT}`)
  const rare = ruleBar.locator('.sample-breakdown-bar i[data-kind="failed"]')
  await expect(rare).toBeVisible()
  const fraction = await rare.evaluate(node => node.getBoundingClientRect().width / node.parentElement!.getBoundingClientRect().width)
  expect.soft(fraction).toBeCloseTo(0.001, 4)
  reportStats = leftStats

  await page.addInitScript(() => localStorage.setItem('agentchaos.theme', 'dark'))
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await page.setViewportSize({ width: 390, height: 844 })
  await compare(RUN_UNKNOWN)
  await expect(page.locator('html')).toHaveClass(/dark/)
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  await page.locator('.report-comparison-counts').evaluate(node => node.scrollIntoView({ block: 'center' }))
  await page.locator('.report-comparison-counts').screenshot({ path: testInfo.outputPath('comparison-sample-counts-dark.png'), animations: 'disabled' })
  expect(errors).toEqual([])
})

test('V03: ReliabilityOverview only renders dimension progress bar when effective denominator > 0', async ({ page }) => {
  const errors: string[] = []
  page.on('pageerror', err => errors.push(err.message))
  await stubSession(page)

  const reliability = {
    schema: 'reliability-view-v1',
    run_id: RUN_LEFT,
    observed_at: '2026-12-08T04:00:00Z',
    run_status: 'completed',
    manifest_hash: 'a'.repeat(64),
    target_version_id: 90,
    event_count: 6,
    complete_read: true,
    planned_executions: 1,
    execution_status_counts: { passed: 1 },
    cohorts: [
      {
        id: 'dev-offline',
        gateway_mode: 'offline_test_double',
        dataset_split: 'dev',
        evaluator_versions: ['T08-v1'],
        execution_ids: [EXEC_1],
        statistics: {
          planned_executions: 1,
          unique_cases: 1,
          execution_status_counts: { passed: 1 },
          rule_outcomes: { passed: 1 },
          task_outcomes: { fulfilled: 1 },
          reliability: { numerator: 1, denominator: 1, exclusions: {} },
          task_fulfilment: { numerator: 1, denominator: 1, exclusions: {} },
        },
        dimensions: [
          { id: 'tools', title: '工具契约', definition: '工具参数契约', counts: { passed: 1 }, denominator: 1, samples: [] },
          { id: 'recovery', title: '未知提交查证', definition: '原键查证', counts: { inconclusive: 1 }, denominator: 0, samples: [] },
          { id: 'drift', title: '统计不一致维度', definition: '不完整的统计记录', counts: { passed: 2, failed: 1 }, denominator: 1, samples: [] },
          { id: 'untested', title: '未测试维度', definition: '暂无有效样本', counts: { untested: 1 }, denominator: 0, samples: [] },
          { id: 'failed', title: '未通过维度', definition: '有证据的失败', counts: { failed: 1 }, denominator: 1, samples: [] },
        ],
      },
    ],
    executions: [
      {
        execution_id: EXEC_1,
        case_key: 'DEMO-T13-001',
        case_revision_id: 1,
        repeat_no: 1,
        attempt: 1,
        status: 'passed',
        gateway_mode: 'offline_test_double',
        dataset_split: 'dev',
        category: 'normal',
        reference_clock: '2026-11-02T09:00:00+08:00',
        fixture: 'booking-default-v1',
        goal: null,
        definitions: [],
        turns: [{ user: '测试' }],
        assessment: 'passed',
        rule_verdict: 'passed',
        evaluator_version: 'T08-v1',
        code_version: 'T08-v1',
        saved_rules: [],
        evidence_integrity: { complete: true, issues: [], errors: [] },
        evidence_messages: [],
        behavior: { tool_requests: 1, tool_errors: 0, confirmation_events: 0, write_requests: 0, model_errors: 0, reply: '完成。', event_ids: [] },
        business: { active_bookings: 1, before_bookings: 0, task_outcome: 'fulfilled' },
        fault: { state: 'control', injected: 0, event_ids: [], not_applied: 0, scheduled: 0 },
        ai: { verdict: 'not_evaluated', records: 0 },
      },
    ],
    conditions: { target_config_hash: 'b'.repeat(64), model: 'offline', knowledge: { documents: [] }, fault_profile: null, seed: 1, limits: {}, repetitions: 1 },
    boundary: '测试替身。',
  }

  await page.route(`**/api/v1/runs/${RUN_LEFT}/**`, route => {
    const path = new URL(route.request().url()).pathname
    if (path.endsWith('/reliability')) return route.fulfill({ json: { data: reliability } })
    if (path.endsWith('/snapshot')) {
      return route.fulfill({
        json: {
          data: {
            run_id: RUN_LEFT,
            status: 'completed',
            cursor: `v1:${RUN_LEFT}:0:0`,
            tail_cursor: `v1:${RUN_LEFT}:0:0`,
            event_count: 0,
            pending_model_observations: 0,
            manifest_hash: 'a'.repeat(64),
            manifest: { target_version_id: 90 },
            budget: {},
            summary: {},
            executions: [{ execution_id: EXEC_1, case_key: 'DEMO-T13-001', status: 'passed', repeat_no: 1, attempt: 1, before: [], after: [], error: null, usage: {}, timing: { gateway_mode: 'offline_test_double' } }],
          },
        },
      })
    }
    if (path.includes('/stream')) return route.fulfill({ contentType: 'text/event-stream', body: 'event: stream.end\ndata: {}\n\n' })
    return route.fulfill({ json: { data: { items: [], next_cursor: `v1:${RUN_LEFT}:0:0`, has_more: false, high_watermark: 0, run_status: 'completed', pending_model_observations: 0 } } })
  })

  await page.goto(`/runs/${RUN_LEFT}`)
  const dims = page.locator('.reliability-dimensions')
  await expect(dims.locator('button').nth(0).locator('.dimension-bar')).toHaveCount(1)
  await expect(dims.locator('button').nth(1).locator('.dimension-bar')).toHaveCount(0)
  await expect.soft(dims.locator('button').nth(2).locator('.dimension-bar')).toHaveCount(0, { timeout: 1500 })
  await expect.soft(dims.locator('button').nth(2)).toContainText('统计记录待核对', { timeout: 1500 })
  await expect(dims.locator('button').nth(3)).toContainText('未测试')
  await expect(dims.locator('button').nth(4)).toContainText('0 / 1')
  await expect(dims.locator('button').nth(4).locator('.dimension-bar i')).toHaveAttribute('style', /width: 0%/)
  await dims.locator('button').nth(0).press('Enter')
  await expect(page.getByRole('region', { name: '维度样本依据', exact: true })).toBeVisible()
  expect(errors).toEqual([])
})

async function reportHistory(page: Page) {
  await stubSession(page)
  const runs = [RUN_LEFT, RUN_RIGHT].map((run_id, i) => ({ run_id, status: 'completed', target_version_id: 90 + i }))
  await page.route('**/api/v1/workbench/runs**', r => r.fulfill({ json: { data: { items: runs, next_cursor: null } } }))
  for (const run of runs) {
    await page.route('**/api/v1/reports/runs/' + run.run_id, r => r.fulfill({ json: { data: {
      schema: 'agentchaos-report-v1', run: { ...run, manifest_hash: 'a'.repeat(64), manifest: {}, budget: {}, summary: {} },
      target: { name: '场地预约', target_id: 1, version_id: run.target_version_id, version_no: 1, config_hash: 'b'.repeat(64) },
      statistics: leftStats, executions: [], defects: [], reporter: {}, knowledge: [], source_event_count: 20, boundary: '测试',
    } } }))
  }
}

test('报告趋势按需读取，错误可重试，零通过与无样本分开，切换报告清除旧定位', async ({ page }) => {
  await reportHistory(page)
  let calls = 0
  await page.route('**/api/v1/reports/runs/*/trends', r => {
    if (++calls === 1) return r.fulfill({ status: 503, json: { error: { message: '稍后重试' } } })
    const points = [RUN_LEFT, RUN_RIGHT].map((run_id, i) => ({
      run_id, version_no: i + 1, created_at: '2026-12-12T08:00:00Z',
      reliability: { numerator: 0, denominator: i, rate: i ? 0 : null }, task_fulfilment: { numerator: 1, denominator: 1, rate: 1 },
      executions: [{ execution_id: EXEC_1.slice(0, -1) + i, case_key: 'A', repeat_no: 1, rule: i ? 'failed' : 'excluded', faults: { F04: 'event-' + i } }],
    }))
    return r.fulfill({ json: { data: { target_id: 1, points: r.request().url().includes(RUN_LEFT) ? points.slice(0, 1) : points } } })
  })
  await page.goto('/reports?run=' + RUN_LEFT)
  const card = page.locator('.trends')
  await expect(card).toBeVisible()
  expect(calls).toBe(0)
  await card.locator('.trend-toggle').press('Enter')
  await card.getByRole('button', { name: '重试' }).click()
  await expect(card).toContainText('无有效样本')
  await card.locator('.fault-row').click()
  await expect(card.locator('.detail-list a')).toHaveAttribute('href', /event=event-0/)
  const ink = await card.locator('.trend-toggle strong').evaluate(el => getComputedStyle(el).color)
  for (const selector of ['.trend-toggle span', '.trend-switch [aria-pressed=true]', '.fault-row', '.detail-list .ac-action']) {
    await expect(card.locator(selector)).toHaveCSS('color', ink)
  }
  await page.getByRole('combobox', { name: '选择报告运行' }).click()
  await page.locator('.report-run-dropdown [role=option]').nth(1).click()
  await expect(card.locator('.plot-row').nth(1)).toContainText('0.0%')
  await expect(card.locator('.plot-row').nth(1)).toHaveAttribute('aria-pressed', 'true')
  await expect(card.locator('.detail-list a')).toHaveAttribute('href', /view=assertions/)
  expect(page.url()).not.toContain('faultKind')
})

test('版本退化只统计共同有效的配对，同修订保留普通差值', async ({ page }, info) => {
  await reportHistory(page)
  const base = { target_id: 1, version_id: 90, version_no: 1 }
  const pairs = ['passed', 'passed', 'failed', 'excluded'].map((left_rule, i) => ({
    case_key: 'BOOK-01', repeat_no: i + 1, left_execution: 'base-' + i, right_execution: 'peer-' + i,
    left_rule, right_rule: i < 2 ? 'failed' : 'passed', left_eligible: i < 3, right_eligible: true,
  }))
  const comparison = {
    left_run: RUN_LEFT, right_run: RUN_RIGHT, conditions_match: true, checks: [{ condition: 'seed', status: 'match', left: 1, right: 1 }],
    versions: [base, { target_id: 1, version_id: 91, version_no: 2 }], paired_executions: pairs,
    left_statistics: { ...leftStats, planned_executions: 4, rule_outcomes: { passed: 2, failed: 1, excluded_cancelled: 1 }, reliability: { numerator: 2, denominator: 3, rate: 2 / 3 } },
    right_statistics: { ...leftStats, planned_executions: 4, rule_outcomes: { passed: 2, failed: 2 } },
    reliability_rate_delta: 0.5 - 2 / 3, target_changes: {}, boundary: '测试',
  }
  await page.route('**/api/v1/reports/compare?*', r => r.fulfill({ json: { data: comparison } }))
  const compare = async () => {
    await page.goto('/reports?tab=compare&mode=version&run=' + RUN_LEFT + '&peer=' + RUN_RIGHT)
    await page.getByRole('button', { name: '核对比较条件', exact: true }).click()
  }
  const card = page.getByRole('region', { name: '版本退化分析' })
  // Both sides have measurable rates, but the effective case sets do not overlap.
  const disjoint = {
    ...comparison,
    left_statistics: { ...leftStats, planned_executions: 4, rule_outcomes: { passed: 2, excluded_cancelled: 2 }, reliability: { numerator: 2, denominator: 2, rate: 1 } },
    right_statistics: { ...leftStats, planned_executions: 4, rule_outcomes: { failed: 2, excluded_cancelled: 2 }, reliability: { numerator: 0, denominator: 2, rate: 0 } },
    paired_executions: pairs.map((row, i) => ({
      ...row, left_rule: i < 2 ? 'passed' : 'excluded', left_eligible: i < 2,
      right_rule: i < 2 ? 'excluded' : 'failed', right_eligible: i >= 2,
    })),
    reliability_rate_delta: -1,
  }
  expect(versionChanges(disjoint)).toBeNull()
  expect(versionChanges({ ...comparison, conditions_match: false })).toBeNull()
  expect(versionChanges({ ...comparison, checks: [] })).toBeNull()
  expect(versionChanges({ ...comparison, reliability_rate_delta: 0 })).toBeNull()
  await compare()
  await expect(card).toContainText('有效配对 3 / 4')
  await expect(card).toContainText('-33.3 个百分点')
  await card.locator('summary').first().press('Enter')
  await expect(card.getByText('基准断言').first()).toHaveAttribute('href', /execution=base-0/)
  await expect(card.getByText('对比断言').nth(1)).toHaveAttribute('href', /execution=peer-1/)
  for (const width of [1440, 320]) {
    await page.setViewportSize({ width, height: 900 })
    await card.screenshot({ path: info.outputPath('paired-' + width + '.png') })
    expect(await card.evaluate(e => e.scrollWidth <= e.clientWidth + 1)).toBe(true)
  }
  pairs[1]!.left_execution = pairs[0]!.left_execution
  await compare()
  await expect(card).toContainText('不计算版本退化幅度')
  comparison.versions[1] = base
  await compare()
  await expect(card).toContainText('相同修订')
  await expect(page.getByLabel('同条件有效通过率变化')).toContainText('-16.7 个百分点')
})
