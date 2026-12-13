import { expect, test } from '@playwright/test'

const extRegId = 'user-' + 'c'.repeat(32)
const runId = '31a1b2c3-4444-4555-8666-777788880001'
const execId = '31a1b2c3-4444-4555-8666-777788880002'
const adapterType = 'external_http:' + extRegId
const reply = '已收到售后咨询，请提供订单编号。'
const caseTitle = '外部客服助手 试聊用例'
const caseKey = 'EX-U01DEMO'
const clock = '2026-12-10T10:00:00Z'
const bookingVersion = {
  id: 90, version_no: 7, target_id: 1, target: '场地预约实验对象',
  adapter_type: 'langgraph_booking', config_hash: 'a'.repeat(64),
  prompt_hash: 'b'.repeat(64), graph_revision: 'v1', adapter_revision: 'v1',
  model: 'fixture-model', compatible: true, availability: 'compatible',
}

test('U01: refund capture carries the posted order and integer amount at 390px', async ({ page }) => {
  const sid = '31a1b2c3-4444-4555-8666-777788880003'
  let saved: Record<string, unknown> | undefined
  await page.setViewportSize({ width: 390, height: 844 })
  await page.addInitScript(() => localStorage.setItem('agentchaos.theme', 'dark'))
  await page.route('**/api/v1/**', async route => {
    const req = route.request()
    const path = new URL(req.url()).pathname
    const ok = (data: unknown) => route.fulfill({ json: { data } })
    if (path.endsWith('/auth/session')) return ok({
      user_id: 1, username: 'fixture_admin', role: 'admin', csrf_token: 'fixture-csrf',
      idle_seconds: 3600, idle_expires_at: Date.now() / 1000 + 3600,
      absolute_expires_at: Date.now() / 1000 + 7200,
    })
    if (path.endsWith('/refund-interactive/access')) return ok({
      version_id: 40, mode: 'offline_control', model_actions_available: true, reason: '',
      limits: { session_microusd: null, session_calls: null, local_unlimited: true },
    })
    if (path.endsWith(`/refund-interactive/sessions/${sid}`)) return ok({
      session_id: sid, status: 'ready', revision: 2, version_id: 40, mode: 'offline_control',
      created_at: clock, observed_at: clock, read_only: false, processing: false, uncertain: false,
      history_before: null, orders: [], usage: {}, trace: [], pending_draft: null, pending_request: null,
      ledger: [{ id: 'fixture-ledger', order_id: 'O-1001', amount_fen: 12000, status: 'posted' }],
      messages: [
        { role: 'user', content: '核对订单 O-1001 的退款草稿', request_id: 'a' },
        { role: 'user', content: '确认退款', request_id: 'b' },
        { role: 'assistant', content: '已完成模拟入账。', request_id: 'b' },
      ],
    })
    if (path.endsWith('/refund-interactive/cases') && req.method() === 'POST') {
      saved = req.postDataJSON()
      return ok({ id: 502, case_key: 'IR-U01DEMO', title: saved?.title, runnable: true })
    }
    return ok({ items: [], enabled: false })
  })

  await page.goto(`/interactive/refund/${sid}`)
  await page.getByRole('button', { name: '存为用例', exact: true }).click()
  const dialog = page.getByRole('dialog', { name: '将退款对话存为测试用例' })
  await expect(dialog.getByText('已完成模拟入账。')).toBeVisible()
  await expect(dialog.getByLabel('预期模拟退款笔数')).toHaveValue('1')
  await expect(dialog.getByLabel('预期模拟退款总额（分）')).toHaveValue('12000')
  await expect(dialog.getByLabel('预期退款订单号')).toHaveValue('O-1001')
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true)
  const save = dialog.getByRole('button', { name: '保存为测试用例' })
  expect((await save.boundingBox())?.height).toBeGreaterThanOrEqual(44)
  await page.screenshot({ path: test.info().outputPath('refund-capture-390.png'), animations: 'disabled' })
  await save.click()
  await expect(page.getByRole('link', { name: '立即运行此用例 →' })).toHaveAttribute('href', '/workbench?case_id=502')
  expect(saved).toMatchObject({
    source_session_id: sid,
    turns: ['核对订单 O-1001 的退款草稿', '确认退款'],
    assertions: [{ type: 'refund_ledger', count: 1, total_fen: 12000, order_id: 'O-1001' }],
  })
})
const externalVersion = {
  ...bookingVersion, id: 20, version_no: 3, target_id: 20,
  target: '外部客服助手', adapter_type: adapterType, model: 'external',
}

for (const cfg of [
  { name: '1440px light', width: 1440, height: 900, theme: 'light' },
  { name: '390px dark', width: 390, height: 844, theme: 'dark' },
]) {
  test(`U01: external sandbox chat, save-as-case with reply preview, and failure replay loop at ${cfg.name}`, async ({ page }) => {
    await page.setViewportSize({ width: cfg.width, height: cfg.height })
    await page.addInitScript(theme => localStorage.setItem('agentchaos.theme', theme), cfg.theme)

    const sandboxCalls: Record<string, unknown>[] = []
    const pageErrors: string[] = []
    page.on('pageerror', error => pageErrors.push(error.message))
    let savedPayload: Record<string, unknown> | null = null
    let preflight: Record<string, unknown> | null = null
    let commitCalls = 0

    await page.route('**/api/v1/**', async route => {
      const req = route.request()
      const url = new URL(req.url())
      const path = url.pathname
      const ok = (data: unknown) => route.fulfill({ json: { data, request_id: 'u01-fixture' } })

      if (path.endsWith('/auth/session')) {
        return ok({
          user_id: 1,
          username: 'demo_operator',
          role: 'operator',
          csrf_token: 'fixture-csrf',
          idle_seconds: 7200,
          idle_expires_at: Date.now() / 1000 + 7200,
          absolute_expires_at: Date.now() / 1000 + 14400,
        })
      }
      if (path.endsWith('/guidance/context') || path.endsWith('/guidance/actions')) {
        return ok({ items: [], actions: [], context: {} })
      }
      if (path.includes('/copilot/')) {
        return ok({ enabled: false, items: [] })
      }
      if (path.endsWith('/external-agents') && req.method() === 'GET') {
        return ok({
          role: 'operator',
          calls_enabled: true,
          self_service_enabled: true,
          connection_profiles: [],
          items: [
            {
              registered_id: extRegId,
              name: '外部客服助手',
              revision: 'v1',
              enabled: true,
              registered: true,
              billing: 'free',
              author_relation: 'self',
              personal: true,
              protocol: 'http-json',
              readback: false,
            },
          ],
        })
      }
      if (path.endsWith('/external-agents/sandbox/turn') && req.method() === 'POST') {
        const body = req.postDataJSON()
        sandboxCalls.push(body)
        if (sandboxCalls.length === 1) return route.abort('timedout')
        return ok({
          registered_id: extRegId,
          name: '外部客服助手',
          protocol: 'http-json',
          request_id: body.request_id,
          session_id: body.session_id ?? body.request_id,
          status: 'received',
          assistant_text: body.session_id ? '已记录订单，正在核对进度。' : reply,
          conversation_id: 'ext-conv-1',
          retrieved_documents: ['doc-scope-1'],
          latency_ms: 142,
          http_status: 200,
          content_type: 'application/json',
          raw_preview: JSON.stringify({ answer: reply }),
        })
      }
      if (path.endsWith('/external-agents/cases') && req.method() === 'POST') {
        savedPayload = req.postDataJSON()
        return ok({ id: 501, case_key: caseKey, title: caseTitle, runnable: true })
      }
      if (path.endsWith('/workbench/overview')) {
        return ok({
          identity: { username: 'demo_operator', role: 'operator' },
          counts: { runs: 1, run_statuses: { completed: 1 }, development_cases: 1, targets: 2 },
          executor: { paid_calls_enabled: false, worker_liveness: 'alive', concurrency: 1, observed_gateway_modes: [] },
          versions: { items: [bookingVersion], has_more: true, next_cursor: 90, current_config_hash: 'a'.repeat(64) },
        })
      }
      if (path.endsWith('/workbench/versions')) {
        return ok({ items: [externalVersion], has_more: false, next_cursor: null })
      }
      if (path.endsWith('/workbench/cases')) {
        return ok({ items: [{
          id: 501, case_key: caseKey, revision: 1, family_key: caseKey, category: 'normal',
          split: 'dev', content_hash: 'b'.repeat(64), turns: 2, review_status: 'draft', runnable: true,
          adapter_type: adapterType, knowledge_profile: 'not_applicable',
          default_knowledge_compatible: true, guidance: { title: caseTitle, status: 'ready' },
        }], next_cursor: null, has_more: false })
      }
      if (path.endsWith('/workbench/run-plans') && req.method() === 'POST') {
        const { configuration, dispatch } = req.postDataJSON()
        preflight = configuration
        return ok({
          plan_id: null, request_id: configuration.request_id, ready: false,
          expires_at: clock, queue_deadline: clock, blockers: ['替身环境'], checks: [],
          configuration, effective_limits: configuration.limits,
          workflow: { dispatch, differences: [] }, mode_label: '替身预检', boundary: '',
        })
      }
      if (path.endsWith('/workbench/run-plans/commit')) commitCalls++
      if (path.endsWith(`/runs/${runId}/snapshot`)) {
        return ok({
          run_id: runId,
          status: 'completed',
          cursor: '1',
          tail_cursor: '1',
          event_count: 1,
          pending_model_observations: 0,
          manifest_hash: 'a'.repeat(64),
          manifest: {
            adapter_type: adapterType, target_version_id: 20,
            cases: [{ case_revision_id: 501, content: { dataset_split: 'dev', turns: [{ user: '冻结计划中的另一条输入' }] } }],
          },
          budget: {},
          summary: {},
          executions: [
            {
              execution_id: execId,
              case_key: 'EX-FAIL-01',
              case_revision_id: 501,
              repeat_no: 1,
              status: 'failed',
              attempt: 1,
              after: null,
              usage: {},
              error: null,
            },
          ],
        })
      }
      if (path.endsWith(`/runs/${runId}/events`)) {
        return ok({ items: [], next_cursor: null, has_more: false, high_watermark: 1, run_status: 'completed', pending_model_observations: 0 })
      }
      if (path.endsWith(`/executions/${execId}/events`)) {
        const event = (text: string, attempt: number) => ({
          event: { type: 'input.received', execution_id: execId, attempt, payload: { text } },
        })
        return url.searchParams.has('cursor')
          ? ok({ items: [event('能查到预计处理时间吗', 1)], next_cursor: null, has_more: false })
          : ok({ items: [event('其它尝试的输入', 2), event('请核对订单 O-1001 的售后进度', 1)], next_cursor: '2', has_more: true })
      }
      if (path.endsWith(`/runs/${runId}/retrospective`)) {
        return ok(null)
      }
      if (path.endsWith('/workbench/cases/501')) {
        return ok({
          case_revision_id: 501,
          content_hash: 'b'.repeat(64),
          dsl: {
            family_key: caseKey,
            category: 'normal',
            review_status: 'draft',
            adapter_type: adapterType,
          },
          guidance: {
            case_key: caseKey,
            revision: 1,
            title: caseTitle,
            status: 'ready',
            guide_hash: 'c'.repeat(64),
            turns: [{ user: '你好，可以查询售后进度吗' }, { user: '订单编号 O-1001' }],
            prerequisites: { knowledge_profile: 'default', default_knowledge_compatible: true },
          },
        })
      }
      return ok({ items: [], next_cursor: null, has_more: false })
    })

    // Recover the original request after a dropped response, then continue the same session.
    await page.goto('/interactive/external')
    await expect(page.getByRole('heading', { name: '外部客服助手' })).toBeVisible()
    await page.locator('#external-chat-input').fill('你好，可以查询售后进度吗')
    await page.getByRole('button', { name: '发送试聊' }).click()
    await page.getByRole('button', { name: '查证原试聊回执' }).click()
    expect(sandboxCalls[1]).toEqual(sandboxCalls[0])
    await expect(page.getByText(reply, { exact: true })).toBeVisible()
    await expect(page.getByText('142 ms')).toBeVisible()
    await expect(page.getByText('命中文档：doc-scope-1')).toBeVisible()
    await page.locator('#external-chat-input').fill('订单编号 O-1001')
    await page.getByRole('button', { name: '发送试聊' }).click()
    await expect(page.getByText('已记录订单，正在核对进度。', { exact: true })).toBeVisible()
    expect(sandboxCalls[2]).toMatchObject({ session_id: sandboxCalls[0].request_id, expected_revision: 1 })

    // 2. Save as test case with actual reply preview + one-click prefill + direct-run link
    await page.getByRole('button', { name: '存为测试用例' }).click()
    await expect(page.getByText('Agent 实际回复参考（第 2 轮）')).toBeVisible()
    await page.getByRole('button', { name: '基于实际回复预填断言' }).click()
    await page.getByRole('button', { name: '保存外部用例' }).click()
    const runLink = page.getByRole('link', { name: '立即运行此用例 →' })
    await expect(runLink).toHaveAttribute('href', '/workbench?case_id=501')
    expect(savedPayload).toMatchObject({ title: caseTitle, target_kind: adapterType })
    await runLink.click()
    await expect(page.getByLabel('已选用例摘要')).toContainText(caseKey)
    await page.getByRole('button', { name: '上一步', exact: true }).click()
    await expect(page.getByRole('checkbox', { name: `运行用例 ${caseKey}` })).toBeChecked()
    await page.getByRole('button', { name: '下一步：运行条件' }).click()
    await page.getByRole('button', { name: '检查环境与配置' }).click()
    await expect.poll(() => preflight).toMatchObject({ target_version_id: 20, case_revision_ids: [501] })
    expect(commitCalls).toBe(0)

    // 3. Failure-to-debug replay loop from EvidencePage -> ExternalChat (never auto-sends!)
    await page.goto(`/runs/${runId}`)
    await page.getByRole('button', { name: '在交互测试中复现调试 →' }).click()
    await expect(page).toHaveURL(/\/interactive\/external\?/)
    const replayBar = page.getByRole('complementary', { name: '失败复现调试脚本' })
    await expect(replayBar).toBeVisible()
    await expect(replayBar.getByText('EX-FAIL-01 · 共 2 轮')).toBeVisible()
    await replayBar.getByRole('button', { name: '填入第 1 轮' }).click()
    await expect(page.locator('#external-chat-input')).toHaveValue('请核对订单 O-1001 的售后进度')
    await replayBar.getByRole('button', { name: '填入第 2 轮' }).click()
    await expect(page.locator('#external-chat-input')).toHaveValue('能查到预计处理时间吗')
    expect(sandboxCalls).toHaveLength(3)

    // No horizontal overflow
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1)).toBe(true)
    expect(pageErrors).toEqual([])
  })
}
