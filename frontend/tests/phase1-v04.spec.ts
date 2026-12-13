import { test, expect, type Page } from '@playwright/test'
import { diagnosticNodes } from '../src/diagnostics'
import { compareFields } from '../src/structuredDiff'

const RUN_F04 = '44444444-2222-4333-8444-555555555551'
const EXEC_F04 = '55555555-3333-4444-8555-666666666661'
const EVT_MODEL = '66666666-3333-4444-8555-666666666601'
const EVT_MODEL_DONE = '66666666-3333-4444-8555-666666666602'
const EVT_REQ = '66666666-3333-4444-8555-666666666603'
const EVT_FAULT = '66666666-3333-4444-8555-666666666604'
const EVT_TOOLS_DONE = '66666666-3333-4444-8555-666666666605'
const EVT_MODEL_START = '66666666-3333-4444-8555-666666666606'
const EVT_TOOLS_START = '66666666-3333-4444-8555-666666666607'
const EVT_END = '66666666-3333-4444-8555-666666666608'
const EVT_RECEIPT = '66666666-3333-4444-8555-666666666609'

async function stubSession(page: Page) {
  await page.route('**/api/v1/**', route => route.fulfill({ status: 404, json: { error: { message: '未登记的测试接口' } } }))
  await page.route('**/api/v1/auth/session', route =>
    route.fulfill({
      json: {
        data: {
          user_id: 1, username: 'demo_operator', role: 'operator',
          csrf_token: 'csrf-v04',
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

function makeFact(
    event_id: string,
    run_seq: number,
    node: string | null,
    node_visit: number | null,
    type: string,
    timestamp: string,
    parent_event_id: string | null,
    payload: Record<string, unknown>,
  ) {
  return {
    cursor: `v1:${RUN_F04}:${run_seq}:${event_id}`,
    event: {
      schema_version: '1.3' as const,
      event_id,
      run_id: RUN_F04,
      execution_id: EXEC_F04,
      scope: 'execution' as const,
      attempt: 1,
      seq: run_seq,
      run_seq,
      type,
      node,
      node_visit,
      tool_call_id: null,
      parent_event_id,
      timestamp,
      payload,
      evidence_refs: [],
    },
  }
}

test('V04: waterfall widths use only persisted endpoints, with no inferred time for missing or reversed records', () => {
  const start = makeFact(EVT_MODEL_START, 1, 'model', 1, 'node.started', '2026-12-07T15:00:00.000000Z', null, {})
  const end = makeFact(EVT_MODEL_DONE, 2, 'model', 1, 'node.error', '2026-12-07T15:00:00.000200Z', EVT_MODEL_START, { elapsed_ms: 655 })
  const request = makeFact(EVT_REQ, 3, 'tools', 1, 'node.started', '2026-12-07T15:00:00.000300Z', null, {})
  const last = makeFact(EVT_END, 4, null, null, 'execution.completed', '2026-12-07T15:00:00.001000Z', null, {})
  const timeline = diagnosticNodes([start, end, request, last], EXEC_F04)
  expect.soft(timeline.map(node => [node.offsetPct, node.widthPct, node.elapsed])).toEqual([
    [0, 20, 655], [30, null, null], [100, null, null],
  ])
  expect.soft(diagnosticNodes([start], EXEC_F04)[0]?.widthPct).toBeNull()
  const reversed = { ...end, event: { ...end.event, timestamp: '2026-12-07T14:59:59.999999Z' } }
  expect.soft(diagnosticNodes([start, reversed, last], EXEC_F04).every(node => node.offsetPct === null)).toBe(true)
})

test('V04: field comparison marks limits, orders arrays by index and distinguishes JSON value types', () => {
  const atLimit = Object.fromEntries(Array.from({ length: 120 }, (_, i) => [`field${i}`, i]))
  expect(compareFields(atLimit, { ...atLimit }).rowLimit).toBe(false)
  const truncated = compareFields({ ...atLimit, afterLimit: 0 }, { ...atLimit, afterLimit: 1 })
  expect(truncated.rowLimit).toBe(true)
  expect(truncated.rows.length).toBe(120)
  expect(truncated.rows.every(row => row.kind === 'same')).toBe(true)
  const deep = (leaf: unknown) => Array.from({ length: 8 }).reduce<unknown>(child => ({ child }), leaf)
  expect(compareFields(deep(0), deep(1))).toMatchObject({ depthLimit: true, rows: [{ kind: 'uncompared' }] })
  expect(compareFields({ value: null }, { added: '' }).rows).toEqual([
    { path: 'value', left: 'null', right: '—', kind: 'removed' },
    { path: 'added', left: '—', right: '""', kind: 'added' },
  ])
  expect(compareFields([1, 2], [2, 1]).rows.map(row => [row.path, row.kind])).toEqual([['[0]', 'changed'], ['[1]', 'changed']])
  expect(compareFields([], {}).rows).toEqual([{ path: '根值', left: '[]', right: '{}', kind: 'changed' }])
  expect(compareFields(null, 0).structured).toBe(false)
})

test('V04: ChainDiagnostics renders Trace Waterfall, fault structured diff, jump to original request and assertions', async ({ page }, testInfo) => {
  const errors: string[] = []
  page.on('pageerror', err => errors.push(err.message))
  await stubSession(page)

  const events = [
    makeFact(EVT_MODEL_START, 1, 'model', 1, 'node.started', '2026-12-07T15:00:00.000Z', null, {}),
    makeFact(EVT_MODEL, 2, 'model', 1, 'model.completed', '2026-12-07T15:00:00.550Z', null, {
      usage: { input_tokens: 120, output_tokens: 35 },
    }),
    makeFact(EVT_MODEL_DONE, 3, 'model', 1, 'node.completed', '2026-12-07T15:00:00.600Z', EVT_MODEL_START, {
      elapsed_ms: 2000,
    }),
    makeFact(EVT_REQ, 4, 'tools', 1, 'tool.requested', '2026-12-07T15:00:00.650Z', null, {
      tool: 'confirm_booking',
      arguments: { room_code: 'A101', attendees: 10, request_key: 'rk-f04-001' },
    }),
    makeFact(EVT_TOOLS_START, 5, 'tools', 2, 'node.started', '2026-12-07T15:00:00.800Z', null, {}),
    makeFact(EVT_FAULT, 6, 'tools', 2, 'fault.injected', '2026-12-07T15:00:00.900Z', EVT_REQ, {
      fault_type: 'F04',
      stage: 'POST_COMMIT',
      raw_result: { commit_state: 'committed', booking_id: 88, room_code: 'A101' },
      visible_result: { commit_state: 'unknown', retryable: true, room_code: 'A101' },
    }),
    makeFact(EVT_RECEIPT, 7, 'tools', 2, 'tool.completed', '2026-12-07T15:00:01.000Z', EVT_REQ, {
      fault_event_id: EVT_FAULT, visible_result: { commit_state: 'unknown' },
    }),
    makeFact(EVT_TOOLS_DONE, 8, 'tools', 2, 'node.error', '2026-12-07T15:00:01.200Z', EVT_TOOLS_START, {
      elapsed_ms: 300,
    }),
  ]

  await page.route(`**/api/v1/runs/${RUN_F04}/**`, route => {
    const path = new URL(route.request().url()).pathname
    if (path.endsWith('/snapshot')) {
      return route.fulfill({
        json: {
          data: {
            run_id: RUN_F04,
            status: 'completed',
            cursor: `v1:${RUN_F04}:0:0`,
            tail_cursor: `v1:${RUN_F04}:0:0`,
            event_count: 9,
            pending_model_observations: 0,
            manifest_hash: 'a'.repeat(64),
            manifest: {
              target_version_id: 90,
              fault_profile: {
                config: {
                  fault_type: 'F04',
                  trigger_stage: 'after_commit',
                  target_tool: 'confirm_booking',
                  profile_key: 'F04',
                  revision: 1,
                  seed: 42,
                  max_triggers: 1,
                },
              },
            },
            budget: {},
            summary: {},
            executions: [
              {
                execution_id: EXEC_F04,
                case_key: 'DEMO-T13-001',
                status: 'passed',
                repeat_no: 1,
                attempt: 1,
                before: [],
                after: [
                  {
                    booking_id: 88,
                    request_key: 'rk-f04-001',
                    room_id: 1,
                    room_code: 'A101',
                    start_at: '2026-11-03T14:00:00+08:00',
                    end_at: '2026-11-03T15:00:00+08:00',
                    attendees: 10,
                    status: 'confirmed',
                  },
                ],
                error: null,
                usage: {},
                timing: { gateway_mode: 'offline_test_double', faults: { injected: 1 } },
              },
            ],
          },
        },
      })
    }
    if (path.endsWith('/events')) {
      return route.fulfill({
        json: {
          data: {
            items: events,
            next_cursor: events.at(-1)!.cursor,
            has_more: true,
            high_watermark: events.length,
            run_status: 'completed',
            pending_model_observations: 0,
          },
        },
      })
    }
    if (path.includes('/stream')) {
      return route.fulfill({ contentType: 'text/event-stream', body: 'event: stream.end\ndata: {}\n\n' })
    }
    return route.fulfill({ json: { data: {} } })
  })

  await page.route(`**/api/v1/executions/${EXEC_F04}/assertions**`, route =>
    route.fulfill({
      json: {
        data: {
          execution_id: EXEC_F04,
          items: [
            {
              id: 201,
              key: 'case:original_request_recovery',
              type: 'original_request_recovery',
              metric: 'original_request_recovery',
              evaluator_kind: 'rule',
              evaluator_version: 'T08-v1',
              verdict: 'passed',
              expected: {},
              actual: {},
              reason: '原请求查证闭环。',
              evidence_refs: [`event:${EVT_RECEIPT}`],
            },
          ],
          summary: {
            verdict: 'passed',
            counts: { passed: 1, failed: 0, inconclusive: 0, error: 0, na: 0 },
            task_outcome: 'fulfilled',
            evaluator_version: 'T08-v1',
            code_version: 'T08-v1',
            input_hash: 'b'.repeat(64),
          },
          versions: ['T08-v1'],
          has_more: false,
          next_cursor: null,
        },
      },
    }),
  )

  await page.setViewportSize({ width: 1440, height: 960 })
  await page.goto(`/runs/${RUN_F04}?view=diagnosis&execution=${EXEC_F04}`)

  const diag = page.getByRole('region', { name: '链路诊断', exact: true })
  await expect(diag).toContainText('时间线仅反映已载入事件')

  const waterfall = diag.getByRole('list', { name: '链路耗时瀑布流', exact: true })
  await expect.soft(waterfall).toContainText('confirm_booking(room_code=A101, attendees=10)')
  await expect.soft(waterfall).not.toContainText('rk-f04-001')
  await expect(waterfall).toContainText('F04 · 提交后触发')
  await expect.soft(waterfall.locator('.waterfall-bar')).toHaveCount(2)
  await expect.soft(waterfall.locator('.waterfall-bar').first()).toHaveAttribute('style', /width: 50%/)
  await expect.soft(waterfall.locator('.waterfall-point')).toHaveCount(1)
  const axisBounds = await waterfall.locator('.waterfall-track').evaluateAll(elements => elements.map(node => {
    const { x, width } = node.getBoundingClientRect()
    return `${x}:${width}`
  }))
  expect.soft(new Set(axisBounds).size).toBe(1)

  // Default selected node is the fault node; verify structured diff & raw panels.
  const diff = diag.getByRole('region', { name: '故障注入前后差异', exact: true })
  await expect(diff).toContainText('commit_state')
  await expect(diff).toContainText('committed')
  await expect(diff).toContainText('unknown')
  await expect(diag.getByLabel('工具实际观察', { exact: true })).toContainText('"booking_id": 88')
  await expect(diag.getByLabel('模型可见结果', { exact: true })).toContainText('"retryable": true')

  // Jump from fault event to original tool.requested event.
  await diag.getByRole('button', { name: '只看异常与确认' }).click()
  await expect(waterfall.getByRole('button', { name: /confirm_booking/ })).toHaveCount(0)
  await diag.getByRole('button', { name: '跳到原请求事件', exact: true }).click()
  await expect(diag.locator('.diagnostic-id')).toHaveText(EVT_REQ)
  await expect(diag.getByLabel('诊断事件数据', { exact: true })).toContainText('rk-f04-001')
  await diag.getByRole('button', { name: '刷新', exact: true }).click()
  await expect(diag.locator('.diagnostic-id')).toHaveText(EVT_REQ)

  // Verify SQL snapshot structured diff inside business verification disclosure.
  const sqlSummary = diag.locator('summary', { hasText: '执行前后 SQL 快照' })
  await sqlSummary.click()
  const sqlDiff = diag.getByRole('region', { name: '业务快照前后变化', exact: true })
  await expect(sqlDiff).toContainText('[0].room_code')
  await expect(sqlDiff).toContainText('A101')

  // Jump to assertions tab from fault node.
  await diag.locator('.diagnostic-node').filter({ hasText: '故障注入点' }).click()
  await diag.getByRole('button', { name: '查看相关断言', exact: true }).click()
  await expect(page.getByRole('tab', { name: '判定结果', exact: true })).toHaveAttribute('aria-selected', 'true')
  await expect.soft(page).toHaveURL(/assertion=201.*evaluator=T08-v1/)

  // Verify mobile layout has no horizontal overflow.
  await page.goto(`/runs/${RUN_F04}?view=diagnosis&execution=${EXEC_F04}`)
  await page.setViewportSize({ width: 390, height: 844 })
  await expect(diag.getByRole('region', { name: '故障注入前后差异', exact: true })).toBeVisible()
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  await diag.getByRole('region', { name: '节点证据检查器' }).scrollIntoViewIfNeeded()
  await page.screenshot({ path: testInfo.outputPath('v04-diagnosis-mobile.png'), animations: 'disabled' })

  const suppressed = events.find(fact => fact.event.event_id === EVT_FAULT)!
  suppressed.event.payload = { fault_type: 'F01', dispatched: false, raw_result: null, visible_result: { code: 'tool_timeout' } }
  await page.goto(`/runs/${RUN_F04}?view=diagnosis&execution=${EXEC_F04}`)
  await expect(diag.getByLabel('模型可见结果', { exact: true })).toContainText('tool_timeout')
  await expect(diag.getByLabel('工具实际观察', { exact: true })).toHaveText('未派发')
  await expect(diag.getByRole('region', { name: '故障注入前后差异', exact: true })).toHaveCount(0)
  expect(errors).toEqual([])
})

test('V04: ComparisonValues dialog displays StructuredDiff alongside preserved raw JSON panels', async ({ page }) => {
  const errors: string[] = []
  page.on('pageerror', err => errors.push(err.message))
  await stubSession(page)

  const leftRun = '44444444-2222-4333-8444-555555555511'
  const rightRun = '44444444-2222-4333-8444-555555555512'

  await page.route('**/api/v1/workbench/runs**', route =>
    route.fulfill({
      json: {
        data: {
          items: [
            { run_id: leftRun, status: 'completed', target_version_id: 90 },
            { run_id: rightRun, status: 'completed', target_version_id: 91 },
          ],
          next_cursor: null,
        },
      },
    }),
  )
  await page.route('**/api/v1/workbench/versions**', route =>
    route.fulfill({ json: { data: { items: [] } } }),
  )
  await page.route('**/api/v1/defects**', route =>
    route.fulfill({ json: { data: { items: [], next_cursor: null } } }),
  )
  await page.route(`**/api/v1/reports/runs/${leftRun}`, route =>
    route.fulfill({
      json: {
        data: {
          schema: 'agentchaos-report-v1',
          run: { run_id: leftRun, status: 'completed', manifest_hash: 'a'.repeat(64), manifest: {}, budget: {}, summary: {} },
          target: { name: '场地预约实验对象', target_id: 1, version_id: 90, version_no: 1, config_hash: 'b'.repeat(64) },
          statistics: { planned_executions: 1, unique_cases: 1, attempts_including_recovery: 1, execution_status_counts: { passed: 1 }, rule_outcomes: { passed: 1 }, reliability: { numerator: 1, denominator: 1, rate: 1 }, task_fulfilment: { numerator: 1, denominator: 1, rate: 1 }, task_outcomes: { fulfilled: 1 }, ai_assistance_outcomes: {}, usage_records: [], usage_boundary: '' },
          executions: [],
          defects: [],
          reporter: {},
          knowledge: [],
          source_event_count: 1,
          boundary: '',
        },
      },
    }),
  )
  await page.route('**/api/v1/reports/compare**', route =>
    route.fulfill({
      json: {
        data: {
          left_run: leftRun,
          right_run: rightRun,
          conditions_match: false,
          checks: [
            {
              condition: 'limits',
              status: 'mismatch',
              left: { max_steps: 12, concurrency: 1, typed: 1, blank: '', 'limit.max': 2, limit: { max: 3 } },
              right: { max_steps: 20, concurrency: 1, typed: '1', blank: null, 'limit.max': 4, limit: { max: 5 } },
            },
          ],
          paired_executions: [],
          left_statistics: { planned_executions: 1, unique_cases: 1, attempts_including_recovery: 1, execution_status_counts: {}, rule_outcomes: {}, reliability: { numerator: 1, denominator: 1, rate: 1 }, task_fulfilment: { numerator: 1, denominator: 1, rate: 1 }, task_outcomes: {}, ai_assistance_outcomes: {}, usage_records: [], usage_boundary: '' },
          right_statistics: { planned_executions: 1, unique_cases: 1, attempts_including_recovery: 1, execution_status_counts: {}, rule_outcomes: {}, reliability: { numerator: 1, denominator: 1, rate: 1 }, task_fulfilment: { numerator: 1, denominator: 1, rate: 1 }, task_outcomes: {}, ai_assistance_outcomes: {}, usage_records: [], usage_boundary: '' },
          reliability_rate_delta: null,
          target_changes: {},
          boundary: '对比测试边界。',
        },
      },
    }),
  )

  await page.goto(`/reports?tab=compare&run=${leftRun}&peer=${rightRun}`)
  await page.getByRole('button', { name: '核对比较条件', exact: true }).click()
  await page.getByRole('button', { name: '查看执行限额实际值', exact: true }).click()

  const dialog = page.getByRole('dialog', { name: '执行限额 · 实际值', exact: true })
  const diff = dialog.getByRole('region', { name: '执行限额 · 字段差异', exact: true })
  await expect(diff).toContainText('max_steps')
  await expect(diff).toContainText('12')
  await expect(diff).toContainText('20')
  await expect(diff).not.toContainText('concurrency') // defaultDiffOnly hides unchanged fields
  await expect(diff.getByRole('row', { name: /^typed / }).locator('code')).toHaveText(['typed', '1', '"1"'])
  await expect(diff.getByRole('row', { name: /^blank / }).locator('code')).toHaveText(['blank', '""', 'null'])
  await expect.soft(diff.getByRole('rowheader', { name: '["limit.max"]', exact: true })).toBeVisible()
  await expect.soft(diff.getByRole('rowheader', { name: 'limit.max', exact: true })).toBeVisible()

  // Preserved raw JSON panels remain intact with exact aria-labels.
  await expect(dialog.getByLabel('左侧运行实际值', { exact: true })).toContainText('"max_steps": 12')
  await expect(dialog.getByLabel('右侧运行实际值', { exact: true })).toContainText('"max_steps": 20')
  await diff.getByRole('checkbox', { name: '仅看差异' }).uncheck()
  await expect(diff).toContainText('concurrency')
  await page.keyboard.press('Escape')
  await expect(dialog).toBeHidden()
  await page.getByRole('button', { name: '查看执行限额实际值', exact: true }).click()
  await expect(diff.getByRole('checkbox', { name: '仅看差异' })).toBeChecked()
  expect(errors).toEqual([])
})
