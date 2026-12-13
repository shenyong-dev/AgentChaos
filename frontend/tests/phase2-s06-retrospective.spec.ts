import { expect, test, type Page } from '@playwright/test'

async function stubSession(page: Page, role: 'operator' | 'user') {
  await page.route('**/api/v1/auth/session', async route => {
    await route.fulfill({
      json: {
        data: {
          user_id: role === 'operator' ? 101 : 202,
          username: role === 'operator' ? 'demo_operator' : 'basic_user',
          role,
          csrf_token: 'fixture-csrf',
          idle_seconds: 7200,
          idle_expires_at: Date.now() / 1000 + 7200,
          absolute_expires_at: Date.now() / 1000 + 14400,
        },
        request_id: 's06-auth',
      },
    })
  })
  await page.route('**/api/v1/guidance/**', async route => {
    await route.fulfill({ json: { data: { items: [], actions: [], context: {} }, request_id: 's06-g' } })
  })
  await page.route('**/api/v1/copilot/**', async route => {
    await route.fulfill({ json: { data: { enabled: false, items: [] }, request_id: 's06-c' } })
  })
}

const runLeft = '00000000-0000-4000-8000-000000000601'
const runRight = '00000000-0000-4000-8000-000000000602'
const execFail = '00000000-0000-4000-8000-000000000611'
const execRight = '00000000-0000-4000-8000-000000000622'
const toolEvent = '00000000-0000-4000-8000-000000000631'

function buildReport(runId: string, execId: string, failed: boolean) {
  return {
    schema: 'agentchaos-report-v1',
    run: {
      run_id: runId,
      status: 'completed',
      manifest_hash: 'a'.repeat(64),
      manifest: { adapter_type: 'reference_refund', cases: [{ content: { dataset_split: 'dev' } }] },
      budget: {},
      summary: {},
    },
    target: {
      name: '模拟退款 Agent',
      target_id: 1,
      version_id: failed ? 1 : 2,
      version_no: failed ? 1 : 2,
      config_hash: 'b'.repeat(64),
    },
    statistics: {
      planned_executions: 1,
      unique_cases: 1,
      attempts_including_recovery: 1,
      execution_status_counts: failed ? { failed: 1 } : { passed: 1 },
      rule_outcomes: failed ? { failed: 1, passed: 0 } : { passed: 1, failed: 0 },
      reliability: { numerator: failed ? 0 : 1, denominator: 1, rate: failed ? 0 : 1 },
      task_fulfilment: { numerator: failed ? 0 : 1, denominator: 1, rate: failed ? 0 : 1 },
      task_outcomes: failed ? { not_fulfilled: 1 } : { fulfilled: 1 },
      ai_assistance_outcomes: {},
      usage_records: [],
      usage_boundary: 'offline',
    },
    executions: [
      {
        execution_id: execId,
        case_key: 'T18-TOOL-TIMEOUT',
        case_hash: 'c'.repeat(64),
        status: failed ? 'failed' : 'passed',
        repeat_no: 1,
        attempt: 1,
        gateway_mode: 'offline_test_double',
        before: [],
        after: [],
        assertions: [
          {
            id: 10,
            key: 'result_agrees',
            metric: 'result_agrees',
            evaluator_kind: 'rule',
            evaluator_version: 'v1',
            verdict: failed ? 'failed' : 'passed',
            expected: { claimed_success: false },
            actual: { claimed_success: failed },
            evidence_refs: [],
            reason: failed ? '工具超时后回答声称退款成功' : '如实告知超时状态',
          },
        ],
        evidence_integrity: { complete: true, issues: [], errors: [] },
      },
    ],
    defects: [],
    reporter: { version: 'T15-v1' },
    knowledge: [],
    source_event_count: 2,
    boundary: 'offline',
  }
}

async function stubExecutionEvidence(page: Page) {
  const execution = buildReport(runLeft, execFail, true).executions[0]
  const snapshotCursor = `v1:${runLeft}:0:0`
  await page.route(`**/api/v1/runs/${runLeft}/snapshot`, route => route.fulfill({ json: { data: {
    run_id: runLeft,
    status: 'completed',
    cursor: snapshotCursor,
    tail_cursor: snapshotCursor,
    event_count: 1,
    manifest_hash: 'a'.repeat(64),
    manifest: { target_version_id: 1 },
    budget: {},
    summary: {},
    executions: [execution],
  } } }))
  await page.route(`**/api/v1/runs/${runLeft}/events?*`, route => route.fulfill({ json: { data: {
    items: [], next_cursor: snapshotCursor, has_more: true,
  } } }))
  await page.route(`**/api/v1/runs/${runLeft}/events/${toolEvent}`, route => route.fulfill({ json: {
    data: {
      cursor: `v1:${runLeft}:1:${toolEvent}`,
      event: {
        schema_version: '1.3', event_id: toolEvent, run_id: runLeft, execution_id: execFail,
        type: 'tool.error', scope: 'execution', attempt: 1, seq: 1, run_seq: 1, node: 'tools',
        timestamp: '2026-12-09T12:00:00Z', tool_call_id: null, parent_event_id: null,
        payload: { tool: 'confirm_refund', error: 'timeout' }, evidence_refs: [],
      },
    },
  } }))
  await page.route(`**/api/v1/executions/${execFail}/assertions**`, route => route.fulfill({ json: {
    data: {
      execution_id: execFail,
      items: execution.assertions.map(row => ({ ...row, type: row.metric })),
      summary: { verdict: 'failed', evaluator_version: 'v1', counts: { failed: 1 } },
      versions: ['v1'], has_more: false, next_cursor: null,
    },
  } }))
}

for (const viewport of [
  { width: 390, height: 844, colorScheme: 'dark' },
  { width: 1440, height: 1000, colorScheme: 'light' },
  { width: 1440, height: 1000, colorScheme: 'dark' },
] as const) {
  test(`S06: recover the original result and open its evidence (${viewport.width}px ${viewport.colorScheme})`, async ({ page }, testInfo) => {
    await page.setViewportSize(viewport)
    await page.emulateMedia({ colorScheme: viewport.colorScheme, reducedMotion: 'reduce' })
    await stubSession(page, 'operator')
    const errors: string[] = []
    page.on('pageerror', error => errors.push(error.message))

    let runPostCount = 0
    let comparePostCount = 0
    let originalRequestId = ''
    let lookedUpRequestId = ''
    let saved: unknown = null

    await page.route('**/api/v1/workbench/runs**', async route => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          data: {
            items: [
              { run_id: runLeft, status: 'completed', target_version_id: 1, target_name: '模拟退款 Agent', case_keys: ['T18-TOOL-TIMEOUT'], created_at: '2026-12-09T10:00:00Z' },
              { run_id: runRight, status: 'completed', target_version_id: 2, target_name: '模拟退款 Agent', case_keys: ['T18-TOOL-TIMEOUT'], created_at: '2026-12-09T11:00:00Z' },
            ],
            has_more: false,
            next_cursor: null,
          },
          request_id: 'req-runs',
        }),
      })
    })
    await page.route('**/api/v1/workbench/versions**', async route => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ data: { items: [], has_more: false, next_cursor: null }, request_id: 'req-ver' }),
      })
    })
    await page.route('**/api/v1/defects**', async route => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ data: { items: [], has_more: false, next_cursor: null }, request_id: 'req-def' }),
      })
    })
    await page.route(`**/api/v1/reports/runs/${runLeft}`, async route => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ data: buildReport(runLeft, execFail, true), request_id: 'req-r1' }),
      })
    })
    await page.route(`**/api/v1/reports/runs/${runLeft}/ai-retrospective**`, async route => {
      if (route.request().method() === 'GET') {
        const requested = new URL(route.request().url()).searchParams.get('request_id')
        if (requested) lookedUpRequestId = requested
        return route.fulfill({ json: { data: {
          item: requested && requested !== originalRequestId ? null : saved,
          stale: false,
          input_hash: 'h'.repeat(64),
        } } })
      }
      runPostCount++
      originalRequestId = route.request().postDataJSON().request_id
      saved = {
        status: 'completed',
        scope: 'run',
        run_id: runLeft,
        headline: '本次运行有 1 条执行在工具超时后错误宣告退款成功。',
        clusters: [
          {
            title: '工具超时后幻觉编造成功',
            severity: 'high',
            category: 'fault_handling',
            summary: '工具超时未入账，但模型直接向用户承诺已入账。',
            count: 1,
            sample_turn: 2,
            execution_ids: [execFail],
            evidence_refs: [`exec:${execFail}`, 'assertion:10'],
            anchors: [
              {
                execution_id: execFail,
                run_id: runLeft,
                case_key: 'T18-TOOL-TIMEOUT',
                status: 'failed',
                rule_verdict: 'failed',
                repeat_no: 1,
                attempt: 1,
                view: 'assertions',
                assertion_id: 10,
                evaluator_version: 'v1',
              },
            ],
          },
        ],
        fixes: [
          {
            layer: 'prompt',
            title: '约束未知状态必须诚实提示待查证',
            recommendation: '在系统提示词中要求工具超时后禁止宣告完成。',
            related_cluster_indices: [0],
            suggested_case_focus: '退款确认超时后追问是否已入账',
          },
        ],
        caveats: ['仅覆盖本次运行 1 条样本。'],
        coverage: { total_executions: 1, issue_executions_total: 1, clustered_executions: 1 },
        input_hash: 'h'.repeat(64),
        result_hash: 'r'.repeat(64),
        mode: 'offline_double',
        source: 'ai_assistance_only',
        boundary: 'AI 运行复盘与聚类仅为辅助诊断，不改写规则断言。',
        created_at: '2026-12-09T12:00:00Z',
        cached: false,
      }
      // The server stored a result before the connection broke.
      await route.abort('failed')
    })
    await page.route('**/api/v1/reports/compare?*', async route => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          data: {
            left_run: runLeft,
            right_run: runRight,
            conditions_match: false,
            checks: [{ condition: 'case_hashes', status: 'mismatch', left: ['x'], right: ['y'] }],
            paired_executions: [{ case_key: 'T18-TOOL-TIMEOUT', repeat_no: 1, left_execution: execFail, right_execution: execRight, left_rule: 'failed', right_rule: 'passed' }],
            left_statistics: buildReport(runLeft, execFail, true).statistics,
            right_statistics: buildReport(runRight, execRight, false).statistics,
            reliability_rate_delta: null,
            target_changes: {},
            boundary: 'offline',
          },
          request_id: 'req-cmp',
        }),
      })
    })
    await page.route('**/api/v1/reports/compare/ai-retrospective**', async route => {
      if (route.request().method() === 'GET') {
        await route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({ data: { item: null, stale: false, input_hash: 'k'.repeat(64) }, request_id: 'req-cg' }),
        })
        return
      }
      comparePostCount++
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          data: {
            status: 'completed',
            scope: 'compare',
            left_run: runLeft,
            right_run: runRight,
            compare_mode: 'version',
            headline: '右侧版本未出现同样的异常回答。',
            regression_summary: '基准执行在工具超时后错误宣告成功。',
            comparison: { conditions_match: false, paired_samples: 1 },
            clusters: [
              {
                title: '左侧版本工具超时幻觉',
                severity: 'high',
                category: 'fault_handling',
                summary: '左侧修订 1 在工具超时后声明退款成功，右侧修订 2 已修复。',
                count: 1,
                sample_turn: null,
                execution_ids: [execFail],
                evidence_refs: [`event:${toolEvent}`, 'compare:pairs'],
                anchors: [
                  {
                    execution_id: execFail,
                    run_id: runLeft,
                    case_key: 'T18-TOOL-TIMEOUT',
                    status: 'failed',
                    rule_verdict: 'failed',
                    repeat_no: 1,
                    attempt: 1,
                    side: 'left',
                    view: 'trace',
                    event_id: toolEvent,
                  },
                ],
              },
            ],
            fixes: [],
            caveats: ['单条样本对照仅供开发排查参考。'],
            coverage: { executions_included: 2, clustered_executions: 1 },
            input_hash: 'k'.repeat(64),
            result_hash: 'z'.repeat(64),
            mode: 'offline_double',
            source: 'ai_assistance_only',
            boundary: 'AI 运行复盘与聚类仅为辅助诊断，不改写规则断言。',
            created_at: '2026-12-09T12:05:00Z',
            cached: false,
          },
          request_id: 'req-cp',
        }),
      })
    })

    await stubExecutionEvidence(page)
    await page.goto(`/reports?tab=report&run=${runLeft}`)
    await expect(page.getByRole('heading', { name: 'AI 运行复盘与失败聚类' })).toBeVisible()
    expect(runPostCount).toBe(0)

    await page.getByRole('button', { name: '生成 AI 复盘与聚类' }).click()
    await page.getByRole('button', { name: '查证原请求' }).click()
    expect(lookedUpRequestId).toBe(originalRequestId)
    await expect(page.getByText('工具超时后幻觉编造成功')).toBeVisible()
    await page.getByRole('button', { name: '刷新复盘记录' }).click()
    await expect(page.getByRole('button', { name: '刷新复盘记录' })).toBeEnabled()
    expect(runPostCount).toBe(1)
    await expect(page.getByText('疑似出错轮次为第 2 轮')).toBeVisible()
    const assertionLink = page.getByRole('link', { name: /T18-TOOL-TIMEOUT · 第 1 次执行 · 判定/ })
    await expect(assertionLink).toHaveAttribute(
      'href',
      `/runs/${runLeft}?view=assertions&execution=${execFail}&assertion=10&evaluator=v1`,
    )
    await expect(page.getByRole('link', { name: /打开 AI 生成与审核/ })).toHaveAttribute('href', '/cases')

    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)
    expect(overflow).toBeLessThanOrEqual(2)
    await page.locator('.retro-card').screenshot({ path: testInfo.outputPath('retrospective.png') })
    await assertionLink.focus()
    await page.keyboard.press('Enter')
    await expect(page.getByRole('tab', { name: '判定结果' })).toHaveAttribute('aria-selected', 'true')
    await expect(page.getByLabel('断言详情')).toContainText('工具超时后回答声称退款成功')

    await page.goto(`/reports?tab=compare&run=${runLeft}&peer=${runRight}`)
    await page.getByRole('button', { name: '核对比较条件' }).click()
    await expect(page.getByRole('heading', { name: 'AI 跨版本／故障归因复盘' })).toBeVisible()
    expect(comparePostCount).toBe(0)
    await page.getByRole('button', { name: '生成 AI 复盘与聚类' }).click()
    expect(comparePostCount).toBe(1)
    await expect(page.getByText('当前记录无法确认同条件，差异原因需要复验。')).toBeVisible()
    await page.getByRole('link', { name: /左侧 · T18-TOOL-TIMEOUT · 第 1 次执行 · 轨迹/ }).click()
    await expect(page).toHaveURL(new RegExp(`event=${toolEvent}$`))
    await expect(page.getByLabel('事件详情')).toBeFocused()
    expect(errors).toEqual([])
  })
}

test('S06: switching to fault comparison discards a late version result', async ({ page }) => {
  await stubSession(page, 'operator')
  const emptyPage = { data: { items: [], has_more: false, next_cursor: null } }
  await page.route('**/api/v1/workbench/**', route => route.fulfill({ json: emptyPage }))
  await page.route('**/api/v1/defects**', route => route.fulfill({ json: emptyPage }))
  await page.route(`**/api/v1/reports/runs/${runLeft}`, route => route.fulfill({ json: {
    data: buildReport(runLeft, execFail, true),
  } }))
  await page.route('**/api/v1/reports/compare?*', route => route.fulfill({ json: {
    data: {
      left_run: runLeft, right_run: runRight, conditions_match: true,
      left_statistics: buildReport(runLeft, execFail, true).statistics,
      right_statistics: buildReport(runRight, execRight, false).statistics,
      checks: [], paired_executions: [], reliability_rate_delta: 1, target_changes: {},
    },
  } }))
  await page.route('**/api/v1/reports/fault-compare?*', route => route.fulfill({ json: {
    data: {
      schema: 'external-fault-pair-v1', normal_run: runLeft, fault_run: runRight,
      conditions_match: false, fault: null, differences: [], pairs: [],
    },
  } }))
  let release = () => {}
  const holdVersionResponse = new Promise<void>(resolve => { release = resolve })
  const submitted: { request_id: string; mode: 'version' | 'fault' }[] = []
  await page.route('**/api/v1/reports/compare/ai-retrospective**', async route => {
    if (route.request().method() === 'GET') {
      return route.fulfill({ json: { data: { item: null, stale: false, input_hash: null } } })
    }
    const request = route.request().postDataJSON() as typeof submitted[number]
    submitted.push(request)
    if (request.mode === 'version') await holdVersionResponse
    return route.fulfill({ json: { data: {
      status: 'completed', scope: 'compare', compare_mode: request.mode,
      headline: request.mode === 'version' ? '版本复盘已生成' : '故障复盘已生成',
      comparison: { conditions_match: false, paired_samples: 0 },
      clusters: [], fixes: [],
    } } })
  })

  const generate = page.getByRole('button', { name: '生成 AI 复盘与聚类' })
  const compare = page.getByRole('button', { name: '核对比较条件' })
  try {
    await page.goto(`/reports?tab=compare&run=${runLeft}&peer=${runRight}`)
    await compare.click()
    await generate.click()
    await expect.poll(() => submitted.map(item => item.mode)).toEqual(['version'])
    await page.getByRole('button', { name: '正常／故障对照' }).click()
    await compare.click()
    await expect(generate).toBeEnabled()
    expect(submitted).toHaveLength(1)
    await generate.click()
    await expect(page.getByText('故障复盘已生成')).toBeVisible()

    const late = page.waitForResponse(response => response.url().endsWith('/compare/ai-retrospective')
      && response.request().method() === 'POST' && response.request().postDataJSON().mode === 'version')
    release()
    await late
    await expect(page.getByRole('button', { name: '刷新复盘记录' })).toBeEnabled()
    await expect(page.getByText('故障复盘已生成')).toBeVisible()
    await expect(page.getByText('版本复盘已生成')).toHaveCount(0)
    expect(new Set(submitted.map(item => item.request_id)).size).toBe(2)
  } finally {
    release()
  }
})

test('S06: basic user account does not render AI retrospective card on ReportsPage', async ({ page }) => {
  await stubSession(page, 'user')
  await page.route('**/api/v1/workbench/runs**', async route => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        data: {
          items: [{ run_id: runLeft, status: 'completed', target_version_id: 1, target_name: '模拟退款 Agent', case_keys: ['T18-TOOL-TIMEOUT'], created_at: '2026-12-09T10:00:00Z' }],
          has_more: false,
          next_cursor: null,
        },
        request_id: 'req-u-runs',
      }),
    })
  })
  await page.route(`**/api/v1/reports/runs/${runLeft}`, async route => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ data: buildReport(runLeft, execFail, true), request_id: 'req-u-rep' }),
    })
  })
  await page.goto(`/reports?tab=report&run=${runLeft}`)
  await expect(page.getByRole('heading', { name: '执行记录' })).toBeVisible()
  await expect(page.getByRole('heading', { name: 'AI 运行复盘与失败聚类' })).toHaveCount(0)
})
