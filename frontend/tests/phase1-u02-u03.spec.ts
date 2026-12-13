import { test, expect, type Page } from '@playwright/test'
import type { CaseRow, FaultRow, VersionRow } from '../src/types/workbench'
import { selectControl } from './select-control'

const RUN_1 = '99999999-2222-4333-8444-555555555501'
const RUN_2 = '99999999-2222-4333-8444-555555555502'

async function stubCommon(page: Page, { extraCases = [], extraVersions = [], extraFaults = [] }: {
  extraCases?: Partial<CaseRow>[]; extraVersions?: Partial<VersionRow>[]; extraFaults?: Partial<FaultRow>[]
} = {}) {
  await page.route('**/api/v1/**', route => route.fulfill({ status: 404, json: { error: { message: '未登记的测试接口' } } }))
  await page.route('**/api/v1/auth/session', route =>
    route.fulfill({
      json: {
        data: {
          user_id: 1, username: 'demo_operator', role: 'operator',
          csrf_token: 'csrf-u02-u03',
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
    route.fulfill({ json: { data: { page: 'workbench', items: [], glossary: [] } } }),
  )
  await page.route('**/api/v1/hosted-agents/connection', route =>
    route.fulfill({ json: { data: { configured: false, operators: [] } } }),
  )
  await page.route('**/api/v1/defects?**', route =>
    route.fulfill({ json: { data: { items: [], has_more: false, next_cursor: null } } }),
  )
  await page.route('**/api/v1/workbench/versions?**', route =>
    route.fulfill({ json: { data: { items: extraVersions, has_more: false, next_cursor: null } } }),
  )
  await page.route('**/api/v1/workbench/overview', route =>
    route.fulfill({
      json: {
        data: {
          identity: { username: 'demo_operator', role: 'operator' },
          counts: { runs: 2, run_statuses: { completed: 2 }, development_cases: 2, targets: 1 },
          executor: { paid_calls_enabled: false, worker_liveness: 'alive', concurrency: 1, observed_gateway_modes: ['offline_test_double'] },
          versions: {
            items: [
              {
                id: 90,
                version_no: 7,
                target_id: 1,
                target: '场地预约实验对象',
                adapter_type: 'langgraph_booking',
                config_hash: 'a'.repeat(64),
                prompt_hash: 'b'.repeat(64),
                graph_revision: 'v1',
                adapter_revision: 'v1',
                model: 'deepseek-flash',
                compatible: true,
                availability: 'compatible',
              },
              ...extraVersions,
            ],
            has_more: false,
            next_cursor: null,
            current_config_hash: 'a'.repeat(64),
          },
        },
      },
    }),
  )
  await page.route('**/api/v1/fault-profiles**', route =>
    route.fulfill({
      json: {
        data: {
          items: [
            { id: 1, config_hash: 'c'.repeat(64), enabled_for_test: true, profile_key: 'f01', revision: 1, fault_type: 'F01', trigger_stage: 'before_tool', target_tool: 'confirm_booking' },
            { id: 4, config_hash: 'd'.repeat(64), enabled_for_test: true, profile_key: 'f04', revision: 1, fault_type: 'F04', trigger_stage: 'after_commit', target_tool: 'confirm_booking' },
            ...extraFaults,
          ],
          has_more: false,
          next_cursor: null,
        },
      },
    }),
  )
  await page.route('**/api/v1/workbench/cases**', route =>
    route.fulfill({
      json: {
        data: {
          items: [
            {
              id: 101,
              case_key: 'DEMO-T13-001',
              revision: 1,
              family_key: 'f1',
              category: 'normal',
              split: 'dev',
              content_hash: 'e'.repeat(64),
              turns: 2,
              review_status: 'approved',
              runnable: true,
              adapter_type: 'langgraph_booking',
              knowledge_profile: 'base',
              default_knowledge_compatible: true,
              guidance: { title: '标准场地预约确认', risk: '确认绑定', status: 'available' },
            },
            {
              id: 102,
              case_key: 'DEMO-T13-002',
              revision: 1,
              family_key: 'f2',
              category: 'tool_execution',
              split: 'dev',
              content_hash: 'f'.repeat(64),
              turns: 2,
              review_status: 'approved',
              runnable: true,
              adapter_type: 'langgraph_booking',
              knowledge_profile: 'base',
              default_knowledge_compatible: true,
              guidance: { title: '容量边界核验', risk: '人数超限', status: 'available' },
            },
            ...extraCases.map(row => ({
              review_status: 'approved', runnable: true, default_knowledge_compatible: true, turns: 2,
              revision: 1, category: 'normal', knowledge_profile: 'base', split: 'dev', content_hash: '9'.repeat(64),
              ...row,
            })),
          ],
          has_more: false,
          next_cursor: null,
        },
      },
    }),
  )
}

test('U03: WorkspacePage and ReportsPage show readable run titles and forward multi-field search queries', async ({ page }, testInfo) => {
  const errors: string[] = []
  page.on('pageerror', err => errors.push(err.message))
  await stubCommon(page)

  const queries: string[] = []
  const longName = '非常长的自建 Agent 版本名称'.repeat(10)
  await page.route('**/api/v1/reports/runs/' + RUN_1, route =>
    route.fulfill({ json: { data: { run: { run_id: RUN_1 }, executions: [], knowledge: [] } } }),
  )
  await page.route('**/api/v1/workbench/runs**', route => {
    const params = new URL(route.request().url()).searchParams
    const q = params.get('q') ?? ''
    queries.push(q)
    const all = [
      {
        id: 10,
        run_id: RUN_1,
        status: 'completed',
        display_status: 'passed',
        target_version_id: 90,
        target_name: '场地预约实验对象',
        version_no: 7,
        case_keys: ['DEMO-T13-001'],
        case_count: 1,
        created_at: '2026-12-08T04:00:00Z',
        executions: 1,
        event_count: 12,
        summary: {},
        manifest_hash: 'a'.repeat(64),
        fault: 'F04',
        observed_modes: ['offline_test_double'],
      },
      {
        id: 11,
        run_id: RUN_2,
        status: 'completed',
        display_status: 'has_failed',
        target_version_id: 90,
        target_name: longName,
        version_no: 3,
        case_keys: ['T18-NORMAL', 'T18-OVER'],
        case_count: 2,
        created_at: '2026-12-08T04:10:00Z',
        executions: 2,
        event_count: 16,
        summary: {},
        manifest_hash: 'b'.repeat(64),
        fault: null,
        observed_modes: ['offline_test_double'],
      },
    ]
    const items = q
      ? all.filter(r => `${r.target_name} ${r.case_keys.join(' ')} ${r.fault ?? ''} ${r.run_id}`.includes(q))
      : all
    if (q === 'F04' && params.get('limit') === '20') {
      const next = params.get('cursor') === '10'
      return route.fulfill({ json: { data: {
        items: next ? [{ ...all[0], run_id: '99999999-2222-4333-8444-555555555509', case_keys: ['OLDEST-F04'] }] : items,
        has_more: !next, next_cursor: next ? null : 10,
      } } })
    }
    return route.fulfill({ json: { data: { items, has_more: false, next_cursor: null } } })
  })

  await page.setViewportSize({ width: 1440, height: 960 })
  await page.goto('/workbench')
  const list = page.getByRole('region', { name: '运行记录', exact: true })
  await expect(list).toContainText('场地预约实验对象 V7 · DEMO-T13-001 · F04')
  await expect(list).toContainText(`${longName} V3 · T18-NORMAL 等 2 条用例`)

  const search = page.getByLabel('搜索运行标识', { exact: true })
  await search.fill('F04')
  await page.getByRole('button', { name: '筛选', exact: true }).click()
  await expect(list).toContainText('场地预约实验对象 V7 · DEMO-T13-001 · F04')
  await expect(list).not.toContainText(longName)
  expect(queries).toContain('F04')
  await search.fill('尚未提交的搜索词')
  await page.getByRole('button', { name: '下一页', exact: true }).click()
  await expect(list).toContainText('OLDEST-F04')
  expect(queries.at(-1)).toBe('F04')
  await page.setViewportSize({ width: 390, height: 844 })
  await page.goto(`/reports?tab=compare&run=${RUN_1}&peer=${RUN_2}`)
  const left = page.getByRole('combobox', { name: '选择报告运行', exact: true })
  const right = page.getByRole('combobox', { name: '选择对比运行', exact: true })
  await right.click()
  await right.fill('T18-OVER')
  await expect.poll(() => queries.includes('T18-OVER')).toBe(true)
  const option = page.getByRole('listbox', { name: '选择对比运行', exact: true }).getByRole('option').filter({ hasText: RUN_2 })
  await expect(option).toContainText(`${longName} V3`)
  await expect(page.getByRole('listbox', { name: '选择对比运行', exact: true }).getByRole('option')).toHaveCount(1)
  const bounds = await option.boundingBox()
  expect(bounds && bounds.x >= 0 && bounds.x + bounds.width <= 390).toBe(true)
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  await option.screenshot({ path: testInfo.outputPath('report-search-phone.png'), animations: 'disabled' })
  await right.press('Escape')
  await right.press('Escape')
  await expect(right).toHaveAttribute('aria-expanded', 'false')
  await left.click({ timeout: 5000 })
  await left.fill(RUN_1)
  await expect.poll(() => queries.includes(RUN_1)).toBe(true)
  await expect(page.getByRole('listbox', { name: '选择报告运行', exact: true }).getByRole('option').filter({ hasText: RUN_1 })).toContainText('场地预约实验对象 V7')
  await expect(page.locator('.reports-page').getByRole('alert')).toHaveCount(0)

  await stubSnapshot(page, RUN_2)
  await page.goto('/runs')
  const chooser = page.getByRole('combobox', { name: '搜索已有运行' })
  await chooser.click()
  const evidenceSearch = page.waitForResponse(response =>
    new URL(response.url()).searchParams.get('q') === 'T18-OVER')
  await chooser.fill('T18-OVER')
  await evidenceSearch
  await expect(page.getByRole('listbox', { name: '搜索已有运行' }).getByRole('option')).toHaveCount(1)
  const evidenceOption = page.getByRole('option').filter({ hasText: RUN_2 })
  await expect(evidenceOption).toContainText(`${longName} V3`)
  await page.screenshot({ path: testInfo.outputPath('evidence-search-phone.png'), animations: 'disabled' })
  await chooser.press('ArrowDown')
  await chooser.press('Enter')
  await expect(page.getByRole('textbox', { name: '运行 UUID' })).toHaveValue(RUN_2)
  await page.getByRole('button', { name: '载入最近事件' }).click()
  await expect(page).toHaveURL(`/runs/${RUN_2}`)
  await expect(page.getByRole('link', { name: '复制并修改' })).toBeVisible()
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  expect(errors).toEqual([])
})

async function stubSnapshot(page: Page, id: string, pair?: { role: 'normal' | 'fault'; peer_run_id: string }) {
  const cursor = `v1:${id}:0:0`
  await page.route(`**/api/v1/runs/${id}/snapshot`, route => route.fulfill({ json: { data: {
    run_id: id, status: 'completed', tail_cursor: cursor, event_count: 0, executions: [],
    manifest: { target_version_id: 90, workflow: pair ? { fault_pair: pair } : undefined },
  } } }))
  await page.route(`**/api/v1/runs/${id}/events?*`, route => route.fulfill({ json: { data: {
    items: [], next_cursor: cursor, has_more: true,
  } } }))
}

test('fault preset commits both runs in one confirmation and links their evidence', async ({ page }, testInfo) => {
  await stubCommon(page)
  await page.route('**/api/v1/workbench/run-plans', route => {
    const body = route.request().postDataJSON()
    expect(body.normal_request_id).toMatch(/^[a-f0-9-]{36}$/)
    expect(body.normal_request_id).not.toBe(body.configuration.request_id)
    expect(body.configuration.fault_profile_id).toBe(4)
    return route.fulfill({ json: { data: {
      plan_id: 'mock-pair', request_id: body.configuration.request_id, normal_request_id: body.normal_request_id,
      expires_at: new Date(Date.now() + 60_000).toISOString(), queue_deadline: new Date(Date.now() + 180_000).toISOString(),
      ready: true, blockers: [], checks: [], configuration: body.configuration, effective_limits: body.configuration.limits,
      workflow: { dispatch: body.dispatch, differences: [] }, mode_label: '离线夹具', boundary: '只验证向导与导航。',
    } } })
  })
  let commits = 0
  await page.route('**/api/v1/workbench/run-plans/commit', async route => {
    commits++
    const body = route.request().postDataJSON()
    expect(body.plan_id).toBe('mock-pair')
    return route.fulfill({ json: { data: { run_id: body.request_id, normal_run_id: normal } } })
  })
  await page.setViewportSize({ width: 1440, height: 960 })
  await page.goto('/library')
  await page.getByRole('checkbox', { name: '选择 DEMO-T13-001', exact: true }).check()
  await page.getByRole('button', { name: '使用已选 1 条新建运行', exact: true }).click()
  const dialog = page.getByRole('dialog', { name: '新建运行' })
  await expect(dialog.getByRole('heading', { name: '核对版本、故障与运行限制' })).toBeVisible()
  await dialog.getByRole('button', { name: /故障容错对照/ }).click()
  await expect(dialog.getByRole('checkbox', { name: '同时创建正常组并配对' })).toBeChecked()

  const preflight = page.waitForResponse('**/api/v1/workbench/run-plans')
  await dialog.getByRole('button', { name: '检查环境与配置' }).click()
  const { data } = await (await preflight).json()
  const normal: string = data.normal_request_id, fault: string = data.request_id
  await stubSnapshot(page, fault, { role: 'fault', peer_run_id: normal })
  await stubSnapshot(page, normal, { role: 'normal', peer_run_id: fault })
  await expect(dialog.getByText('正常组和故障组各 1 条执行')).toBeVisible()
  expect(commits).toBe(0)
  await page.screenshot({ path: testInfo.outputPath('fault-pair-desktop.png'), animations: 'disabled' })
  await dialog.getByRole('button', { name: '确认创建两组' }).click()
  await expect(page).toHaveURL(`/runs/${fault}`)
  const peer = page.getByRole('link', { name: '查看配对正常组' })
  await expect(peer).toHaveAttribute('href', `/runs/${normal}`)
  await expect(page.getByRole('link', { name: '进入故障对照' })).toHaveAttribute('href',
    `/reports?tab=compare&mode=fault&run=${normal}&peer=${fault}`)
  await peer.click()
  await expect(page.getByRole('link', { name: '查看配对故障组' })).toHaveAttribute('href', `/runs/${fault}`)
  expect(commits).toBe(1)
})

test('U02: Library batch button opens RunWizard and scenario presets fill fault, repetitions, and baseline cleanly', async ({ page }) => {
  const errors: string[] = []
  page.on('pageerror', err => errors.push(err.message))
  await stubCommon(page)
  const previews: Record<string, any>[] = [], commits: Record<string, string>[] = []
  let releasePreview: () => void = () => {}
  const pausedPreview = new Promise<void>(resolve => { releasePreview = resolve })
  await page.route('**/api/v1/workbench/run-plans', async route => {
    const body = route.request().postDataJSON()
    previews.push(body.configuration)
    if (previews.length === 1) await pausedPreview
    const ready = previews.length !== 2
    return route.fulfill({ json: { data: {
      plan_id: ready ? `mock-plan-${previews.length}` : null, request_id: body.configuration.request_id,
      expires_at: new Date(Date.now() + 60_000).toISOString(), queue_deadline: new Date(Date.now() + 180_000).toISOString(),
      ready, blockers: ready ? [] : ['worker'], checks: ready ? [] : [{ id: 'worker', label: 'Worker', message: '等待 Worker 就绪', next_step: '复核环境' }],
      configuration: body.configuration, effective_limits: body.configuration.limits,
      workflow: { dispatch: body.dispatch, differences: [] }, mode_label: '离线夹具', boundary: '仅验证向导提交顺序。',
    } } })
  })
  await page.route('**/api/v1/workbench/run-plans/commit', route => {
    commits.push(route.request().postDataJSON())
    return route.fulfill({ json: { data: { run_id: RUN_1 } } })
  })

  await page.setViewportSize({ width: 1440, height: 960 })
  await page.goto('/library')
  await page.getByRole('checkbox', { name: '选择 DEMO-T13-001', exact: true }).check()
  await page.getByRole('checkbox', { name: '选择 DEMO-T13-002', exact: true }).check()

  const batchBtn = page.getByRole('button', { name: '使用已选 2 条新建运行', exact: true })
  await expect(batchBtn).toBeVisible()
  await batchBtn.click()

  const dialog = page.getByRole('dialog', { name: '新建运行', exact: true })
  await expect(dialog).toBeVisible()
  await expect(dialog.getByRole('heading', { name: '核对版本、故障与运行限制' })).toBeVisible()

  await expect(dialog.getByLabel('已选用例摘要')).toContainText('DEMO-T13-002')
  await dialog.getByRole('button', { name: '上一步', exact: true }).click()
  await expect(dialog.getByRole('checkbox', { name: '运行用例 DEMO-T13-001' })).toBeChecked()
  await dialog.getByRole('button', { name: '下一步：运行条件' }).click()
  const presets = dialog.getByRole('region', { name: '运行场景预设', exact: true })
  await expect(presets).toBeVisible()

  // Apply fault tolerance preset (picks F04 automatically)
  await presets.getByRole('button', { name: /故障容错对照/ }).click()
  await expect(presets.getByRole('button', { name: /故障容错对照/ })).toHaveAttribute('aria-pressed', 'true')
  await expect(dialog).toContainText('预约已提交，但 Agent 收不到成功回执')
  await dialog.getByLabel('执行时限', { exact: true }).fill('270')
  await expect.soft(presets.getByRole('button', { name: /故障容错对照/ })).toHaveAttribute('aria-pressed', 'false', { timeout: 1500 })

  // Apply stability x3 preset
  await presets.getByRole('button', { name: /稳定性复测/ }).click()
  await expect(presets.getByRole('button', { name: /稳定性复测/ })).toHaveAttribute('aria-pressed', 'true')
  await expect(dialog.getByLabel('重复次数', { exact: true })).toHaveValue('3')
  await dialog.getByLabel('并发上限', { exact: true }).fill('2')
  await expect.soft(presets.getByRole('button', { name: /稳定性复测/ })).toHaveAttribute('aria-pressed', 'false', { timeout: 1500 })

  // Apply quick baseline preset
  await presets.getByRole('button', { name: /快速基线/ }).click()
  await expect(presets.getByRole('button', { name: /快速基线/ })).toHaveAttribute('aria-pressed', 'true')
  await expect(dialog.getByLabel('重复次数', { exact: true })).toHaveValue('1')
  await expect(dialog.getByLabel('执行时限', { exact: true })).toHaveValue('180')

  await page.setViewportSize({ width: 390, height: 844 })
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  expect(previews).toHaveLength(0)
  const preflight = dialog.getByRole('button', { name: '检查环境与配置', exact: true })
  await preflight.click()
  await expect.poll(() => previews.length).toBe(1)
  try {
    await dialog.getByLabel('执行时限', { exact: true }).fill('190')
  } finally {
    releasePreview()
  }
  await expect(dialog.getByText('正在检查环境与配置…', { exact: true })).toHaveCount(0)
  await expect.soft(dialog.getByRole('region', { name: '运行场景预设', exact: true })).toBeVisible({ timeout: 1500 })
  expect(commits).toHaveLength(0)
  await preflight.click()
  await expect(dialog.getByRole('heading', { name: '条件未就绪，尚未创建运行', exact: true })).toBeVisible()
  const confirm = dialog.getByRole('button', { name: '确认并创建运行', exact: true })
  await expect(confirm).toHaveCount(0)
  await preflight.click()
  await expect(confirm).toBeEnabled()
  expect(previews[2]).toMatchObject({ case_revision_ids: [101, 102], repetitions: 1, fault_profile_id: null, limits: { timeout_seconds: 190, concurrency: 1 } })
  expect(commits).toHaveLength(0)
  await confirm.click()
  await page.waitForURL(`**/runs/${RUN_1}`)
  expect(commits).toEqual([{ request_id: previews[2]!.request_id, plan_id: 'mock-plan-3' }])
  expect(errors).toEqual([])
})

test('U02: mixed selections are visible before preflight and can be narrowed explicitly', async ({ page }) => {
  await stubCommon(page, {
    extraCases: [{ id: 201, case_key: 'REFUND-ONE', adapter_type: 'reference_refund' }],
    extraVersions: [{ id: 91, target_id: 2, target: '模拟退款', version_no: 1, adapter_type: 'reference_refund', compatible: true }],
  })
  await page.goto('/library')
  await page.getByRole('checkbox', { name: '选择 DEMO-T13-001', exact: true }).check()
  await page.getByRole('checkbox', { name: '选择 REFUND-ONE', exact: true }).check()
  await page.getByRole('button', { name: '使用已选 2 条新建运行', exact: true }).click()
  const dialog = page.getByRole('dialog', { name: '新建运行', exact: true })
  const next = dialog.getByRole('button', { name: '下一步：运行条件', exact: true })
  await expect(next).toBeDisabled({ timeout: 1500 })
  await dialog.getByRole('button', { name: '移除不可用用例', exact: true }).click()
  await expect(dialog).toContainText('已选 1 条')
  await expect(next).toBeEnabled()
  await dialog.getByRole('button', { name: '关闭', exact: true }).last().click()
  await expect(page.getByRole('checkbox', { name: '选择 REFUND-ONE', exact: true })).toBeChecked()
})

test('hosted tool requests count toward the 120-call limit and each target offers its fault preset', async ({ page }) => {
  const hosted = `hosted_dialogue:${'b'.repeat(32)}`
  await stubCommon(page, {
    extraCases: [
      { id: 201, case_key: 'HOSTED-TWELVE', adapter_type: hosted, turns: 12 },
      { id: 202, case_key: 'HOSTED-FOUR', adapter_type: hosted, turns: 4 },
      { id: 203, case_key: 'HOSTED-ONE', adapter_type: hosted, turns: 1 },
      { id: 204, case_key: 'HTTP-ONE', adapter_type: 'external_http:http-fixture' },
      { id: 205, case_key: 'REFUND-ONE', adapter_type: 'reference_refund' },
    ],
    extraVersions: [
      { id: 93, target_id: 2, target: '当前个人 Agent', version_no: 2, adapter_type: hosted, compatible: true, capabilities: { tools: true } },
      { id: 92, target_id: 2, target: '旧个人 Agent', version_no: 1, adapter_type: hosted, compatible: true },
      { id: 94, target_id: 3, target: '可注入故障的 HTTP Agent', version_no: 1, adapter_type: 'external_http:http-fixture', compatible: true, capabilities: { http_faults: true } },
      { id: 96, target_id: 3, target: '仅对话的 HTTP 版本', version_no: 2, adapter_type: 'external_http:http-fixture', compatible: true },
      { id: 95, target_id: 4, target: '模拟退款', version_no: 1, adapter_type: 'reference_refund', compatible: true },
    ],
    extraFaults: [{ id: 14, profile_key: 'refund-f04', revision: 1, enabled_for_test: true, fault_type: 'F04', trigger_stage: 'POST_COMMIT', target_tool: 'confirm_refund' }],
  })
  await page.goto('/library')
  await page.getByRole('button', { name: '新建运行', exact: true }).click()
  const dialog = page.getByRole('dialog', { name: '新建运行', exact: true })
  const next = dialog.getByRole('button', { name: '下一步：运行条件', exact: true })
  const back = dialog.getByRole('button', { name: '上一步', exact: true })
  const stability = dialog.getByRole('button', { name: /稳定性复测/ })
  const fault = dialog.getByRole('button', { name: /故障容错对照/ })
  const choose = (label: string) => selectControl(page, dialog.getByRole('combobox', { name: '测试对象领域', exact: true }), { label })
  const pick = (key: string) => dialog.getByRole('checkbox', { name: `运行用例 ${key}`, exact: true })
  await choose('当前个人 Agent')
  for (const key of ['HOSTED-TWELVE', 'HOSTED-FOUR', 'HOSTED-ONE']) await pick(key).check()
  await next.click()
  await expect(stability).toHaveCount(0)
  await expect(fault).toBeVisible()
  await back.click()
  await pick('HOSTED-FOUR').uncheck()
  await next.click()
  await stability.press('Enter')
  await expect(stability).toHaveAttribute('aria-pressed', 'true')
  await expect(dialog.getByLabel('并发上限', { exact: true })).toBeEnabled()
  await expect(dialog.getByLabel('并发上限', { exact: true })).toHaveAttribute('max', '3')
  await expect(dialog.getByRole('complementary', { name: '本次配置' })).toContainText('个人模型账户')
  await back.click()
  await choose('可注入故障的 HTTP Agent')
  await pick('HTTP-ONE').check()
  await next.click()
  await fault.click()
  await expect(dialog).toContainText('模拟平台未收到回执')
  await selectControl(page, dialog.getByRole('combobox', { name: '对象版本', exact: true }), { label: '仅对话的 HTTP 版本' })
  await expect(fault).toHaveCount(0)
  await expect(dialog).toContainText('所选版本不支持原故障，请重新选择故障配置')
  const preflight = dialog.getByRole('button', { name: '检查环境与配置', exact: true })
  await expect(preflight).toBeDisabled()
  await selectControl(page, dialog.getByRole('combobox', { name: '故障配置', exact: true }), { label: '无故障控制组' })
  await expect(preflight).toBeEnabled()
  await back.click()
  await choose('订单售后与模拟退款')
  await pick('REFUND-ONE').check()
  await next.click()
  await fault.click()
  await expect(dialog).toContainText('退款已提交，但 Agent 收不到成功回执')
})

test('reuse a run for a fault pair without changing limits or submitting it', async ({ page }) => {
  await stubCommon(page)
  const config = {
    request_id: RUN_2, target_version_id: 90, case_revision_ids: [101], repetitions: 3, seed: 13579,
    limits: { concurrency: 2, timeout_seconds: 270, max_steps: 90, max_model_calls: 18, max_tokens: 500000 },
    budgets: { agent_microusd: 75000, case_generator_microusd: 0, judge_microusd: 0 }, fault_profile_id: null,
  }
  await page.route('**/workbench/runs/*/reproduction', route => route.fulfill({ json: { data: {
    source_run_id: RUN_1, configuration: config, target_id: 1, cases: [], gateway_modes: [], boundary: '来源记录',
  } } }))
  const writes: string[] = []
  page.on('request', req => { if (req.method() === 'POST') writes.push(new URL(req.url()).pathname) })
  await page.goto('/workbench?source=' + RUN_1 + '&action=copy&pair=1')
  const dialog = page.getByRole('dialog')
  const pair = dialog.getByRole('checkbox', { name: '同时创建正常组并配对' })
  await expect(pair).toBeChecked()
  await expect(dialog.getByText('每组 3 次执行，共 6 次')).toBeVisible()
  await pair.uncheck()
  await expect(dialog.getByRole('button', { name: '检查环境与配置' })).toBeDisabled()
  await expect(dialog.getByText(/请勾选/)).toBeVisible()
  await expect(dialog.getByRole('button', { name: /快速基线/ })).toHaveCount(0)
  await pair.check()
  await expect(dialog.getByRole('button', { name: '检查环境与配置' })).toBeEnabled()
  await page.goto('/workbench?source=' + RUN_1 + '&action=copy')
  await dialog.getByRole('button', { name: '下一步：运行条件' }).click()
  const preset = dialog.getByRole('button', { name: /故障容错对照/ })
  await expect(preset).toHaveAttribute('aria-pressed', 'false')
  await preset.click()
  await expect(pair).toBeChecked()
  expect(writes).toEqual([])
  const request = page.waitForRequest('**/workbench/run-plans')
  await dialog.getByRole('button', { name: '检查环境与配置' }).click()
  const payload = (await request).postDataJSON()
  expect(payload).toMatchObject({ source_run_id: RUN_1, action: 'copy', configuration: { ...config, fault_profile_id: 4 } })
  expect(payload.normal_request_id).toBeTruthy()
  expect(payload.normal_request_id).not.toEqual(payload.configuration.request_id)
  expect(writes).toEqual(['/api/v1/workbench/run-plans'])
})
