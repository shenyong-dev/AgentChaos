import { expect, test, type Page } from '@playwright/test'
import { resolve } from 'node:path'

const stamp = '2026-12-09T10:00:00+08:00'
const hash = 'b'.repeat(64)
const fixtureRun = 'd3b2f1f2-45fa-497e-8000-000000000123'
const evidence = process.env.AC_E2E_EVIDENCE_DIR

async function setupFixture(
  page: Page,
  options: {
    role?: 'operator' | 'user'
    streamMode?: 'sse' | 'fallback404' | 'missingSession' | 'interrupted' | 'failedThenSuccess' | 'failedTask'
  } = {},
) {
  const role = options.role ?? 'operator'
  const streamMode = options.streamMode ?? 'sse'
  const errors: string[] = []
  const streamRequests: { request_id: string; question: string; context: Record<string, unknown> }[] = []
  const syncRequests: { request_id: string; question: string }[] = []
  const receiptRequests: string[] = []
  let storedReceipt: unknown
  let sessionSeq = 0
  let releaseStream: (() => void) | undefined
  const streamGate = new Promise<void>(resolve => { releaseStream = resolve })

  page.on('pageerror', err => errors.push(err.message))
  await page.route('**/api/v1/**', async route => {
    const request = route.request()
    const url = new URL(request.url())
    const path = url.pathname
    const method = request.method()
    const ok = (data: unknown) => route.fulfill({ json: { data, request_id: 's02-fixture' } })

    if (path.endsWith('/auth/session')) {
      return ok({
        user_id: role === 'user' ? 910 : 901,
        username: role === 'user' ? 'basic_fixture' : 'operator_fixture',
        role,
        csrf_token: 'fixture-csrf',
        idle_seconds: 7200,
        idle_expires_at: Date.now() / 1000 + 7200,
        absolute_expires_at: Date.now() / 1000 + 14400,
      })
    }
    if (path.endsWith('/copilot/access')) {
      return ok({
        enabled: true,
        tasks_enabled: role !== 'user',
        web_search: true,
        stream: true,
        reason: '',
        budget: {},
        configuration: { config_hash: hash, model: 'fixture' },
        limits: { turn_calls: 3, session_microusd: null, session_calls: null },
      })
    }
    if (path.endsWith('/copilot/sessions') && method === 'POST') {
      sessionSeq += 1
      const id = '8ab284d0-50cf-4f83-9ac0-' + String(sessionSeq).padStart(12, '0')
      return ok({
        session_id: id,
        context: request.postDataJSON(),
        context_hash: hash,
        configuration_hash: hash,
        selected: null,
      })
    }
    const streamMatch = path.match(/\/copilot\/sessions\/([^/]+)\/messages\/stream$/)
    if (streamMatch && method === 'POST') {
      const id = streamMatch[1]
      const body = request.postDataJSON()
      streamRequests.push(body)
      if (streamMode === 'fallback404') {
        return route.fulfill({ status: 404, json: { error: { code: 'http_404', message: '请求的资源不可用。' } } })
      }
      if (streamMode === 'missingSession') {
        return route.fulfill({ status: 404, json: { error: { code: 'copilot_session_missing', message: '助手会话已过期。' } } })
      }
      if (['failedThenSuccess', 'failedTask'].includes(streamMode) && streamRequests.length === 1) {
        const failedTurn = {
          request_id: body.request_id,
          session_id: id,
          context_hash: hash,
          context: body.context,
          question: body.question,
          status: 'failed',
          mode: 'ai',
          error: streamMode === 'failedTask' ? '运行回执待核对。' : '公开检索暂时不可用。',
          retryable_question: streamMode === 'failedThenSuccess' || undefined,
          answer: null,
          sources: [],
          trace: [],
          calls: [{ call_id: 'call-fail', model_requested: 'fixture', status: 'error' }],
        }
        const sse = [
          `event: stage\ndata: ${JSON.stringify({ stage: 'routing', label: '理解问题与判断范围' })}`,
          `event: done\ndata: ${JSON.stringify({ data: failedTurn, request_id: 's02-fixture' })}`,
        ].join('\n\n') + '\n\n'
        return route.fulfill({
          status: 200,
          headers: { 'Content-Type': 'text/event-stream; charset=utf-8' },
          body: sse,
        })
      }
      if (streamMode === 'sse') {
        await streamGate
      }
      const turn = {
        request_id: body.request_id,
        session_id: id,
        context_hash: hash,
        context: body.context,
        question: body.question,
        status: 'completed',
        mode: 'ai',
        answer: {
          facts: [{ text: '已完成项目运行与失败项核对。', citations: ['src-s02'] }],
          possible_causes: [],
          missing_evidence: [],
          next_steps: [],
          action_ids: [],
          certainty: 'limited',
        },
        sources: [
          {
            source_id: 'src-s02',
            title: '项目概览 · 近期运行与高频失败项',
            tool: 'query_project_insights',
            content: { approved_dev_cases_total: 12 },
            content_hash: hash,
            observed_at: stamp,
            expires_at: '2099-01-01T00:00:00Z',
          },
        ],
        trace: [
          {
            tool: 'query_project_insights',
            label: '汇总当前账号近期开发运行与高频失败项',
            source_id: 'src-s02',
            status: 'read',
          },
        ],
        calls: [{ call_id: 'call-ok', model_requested: 'fixture', status: 'completed' }],
      }
      storedReceipt = turn
      const sse = [
        `event: stage\ndata: ${JSON.stringify({ stage: 'routing', label: '理解问题与判断范围' })}`,
        `event: tool\ndata: ${JSON.stringify({ tool: 'query_project_insights', label: '汇总当前账号近期开发运行与高频失败项', status: 'running' })}`,
        `event: tool\ndata: ${JSON.stringify({ tool: 'query_project_insights', label: '汇总当前账号近期开发运行与高频失败项', status: 'done' })}`,
        `event: stage\ndata: ${JSON.stringify({ stage: 'verifying', label: '核对引用与回执' })}`,
        `event: done\ndata: ${JSON.stringify({ data: turn, request_id: 's02-fixture' })}`,
      ].slice(0, streamMode === 'interrupted' ? 2 : undefined).join('\r\n\r\n').replace(/(?<!\r)\n/g, '\r\n') + '\r\n\r\n'
      return route.fulfill({
        status: 200,
        headers: { 'Content-Type': 'text/event-stream; charset=utf-8' },
        body: sse,
      })
    }
    const receiptMatch = path.match(/\/copilot\/sessions\/[^/]+\/messages\/([^/]+)$/)
    if (receiptMatch && method === 'GET') {
      receiptRequests.push(receiptMatch[1])
      return ok(storedReceipt)
    }
    const syncMatch = path.match(/\/copilot\/sessions\/([^/]+)\/messages$/)
    if (syncMatch && method === 'POST') {
      const id = syncMatch[1]
      const body = request.postDataJSON()
      syncRequests.push(body)
      return ok({
        request_id: body.request_id,
        session_id: id,
        context_hash: hash,
        context: body.context,
        question: body.question,
        status: 'completed',
        mode: 'offline_control',
        answer: {
          facts: [{ text: '已通过同步回退通道完成回答。', citations: ['src-sync'] }],
          possible_causes: [],
          missing_evidence: [],
          next_steps: [],
          action_ids: [],
          certainty: 'limited',
        },
        sources: [
          {
            source_id: 'src-sync',
            title: '同步回退来源',
            tool: 'read_guide',
            content: { ok: true },
            content_hash: hash,
            observed_at: stamp,
            expires_at: '2099-01-01T00:00:00Z',
          },
        ],
        trace: [],
        calls: [],
      })
    }
    if (path.endsWith('/workbench/overview')) {
      return ok({
        identity: { username: role === 'user' ? 'basic_fixture' : 'operator_fixture', role },
        counts: { targets: 2, development_cases: 10, runs: 3, run_statuses: { completed: 3 } },
        executor: { observed_gateway_modes: [] }, versions: { items: [], next_cursor: null },
      })
    }
    if (path.endsWith('/workbench/runs')) return ok({ items: [], next_cursor: null })
    if (path.endsWith('/workbench/versions')) return ok({ items: [], next_cursor: null })
    if (path.endsWith('/workbench/cases')) return ok({ items: [], has_more: false })
    if (path.endsWith(`/runs/${fixtureRun}/snapshot`)) return ok({
      run_id: fixtureRun, status: 'completed', manifest: { target_version_id: 1 },
      event_seq: 0, executions: [], latest_cursor: '',
    })
    if (path.endsWith('/hosted-agents')) return ok({ connection: null, versions: [], chats: [] })
    if (path.endsWith('/external-agents')) return ok({ items: [], self_service_available: false })
    if (method === 'GET') return ok({ items: [] })
    return route.fulfill({ status: 405, json: { error: { code: 'fixture_read_only', message: 'read only' } } })
  })

  return { errors, streamRequests, syncRequests, receiptRequests, releaseStream: () => releaseStream?.() }
}

async function openLittleFox(page: Page) {
  const launcher = page.getByRole('button', { name: /小狐狸|测试助手/ }).first()
  await expect(launcher).toBeVisible()
  await launcher.click()
  await expect(page.getByLabel('询问测试助手')).toBeVisible()
}

test('S02: SSE stream renders verified answer and citations cleanly', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 })
  const fx = await setupFixture(page, { streamMode: 'sse' })
  await page.goto('/workspace')
  await openLittleFox(page)
  await page.getByLabel('询问测试助手').fill('你可以干什么呀')
  await page.getByRole('button', { name: /发送给小狐狸|询问AI/ }).click()
  await expect(page.locator('.copilot-waiting')).toBeVisible()
  fx.releaseStream()
  await expect(page.getByText('已完成项目运行与失败项核对。')).toBeVisible()
  await expect(page.locator('.copilot-citation').first()).toHaveText('[1]')
  if (evidence) await page.screenshot({ path: resolve(evidence, 's02-verified-answer-desktop.png') })
  expect(fx.streamRequests).toHaveLength(1)
  expect(fx.errors).toEqual([])
})

test('S02: 404 on /messages/stream transparently falls back to sync /messages', async ({ page }) => {
  const fx = await setupFixture(page, { streamMode: 'fallback404' })
  await page.goto('/workspace')
  await openLittleFox(page)
  await page.getByLabel('询问测试助手').fill('这页怎么用？')
  await page.getByRole('button', { name: /发送给小狐狸|询问AI/ }).click()
  await expect(page.getByText('已通过同步回退通道完成回答。')).toBeVisible()
  expect(fx.streamRequests).toHaveLength(1)
  expect(fx.syncRequests).toHaveLength(1)
  expect(fx.streamRequests[0].request_id).toBe(fx.syncRequests[0].request_id)
  expect(fx.errors).toEqual([])
})

test('S02: retrying a read-only answer fills a draft and keeps the original receipt', async ({ page }) => {
  const fx = await setupFixture(page, { streamMode: 'failedThenSuccess' })
  await page.goto('/workspace')
  await openLittleFox(page)
  await page.getByLabel('询问测试助手').fill('梅雨季一般在什么时候')
  await page.getByRole('button', { name: /发送给小狐狸|询问AI/ }).click()
  await expect(page.getByText('公开检索暂时不可用。')).toBeVisible()
  const retryBtn = page.getByRole('button', { name: '重新提问' })
  await expect(retryBtn).toBeVisible()
  await retryBtn.click()
  await expect(page.getByLabel('询问测试助手')).toHaveValue('梅雨季一般在什么时候')
  await expect(page.getByLabel('询问测试助手')).toBeFocused()
  expect(fx.streamRequests).toHaveLength(1)
  await page.getByRole('button', { name: /发送给小狐狸|询问AI/ }).click()
  await expect(page.getByText('已完成项目运行与失败项核对。')).toBeVisible()
  expect(fx.streamRequests).toHaveLength(2)
  expect(fx.streamRequests[0].request_id).not.toBe(fx.streamRequests[1].request_id)
  // Original failed turn stays preserved in the thread.
  await expect(page.getByText('公开检索暂时不可用。')).toBeVisible()
  expect(fx.errors).toEqual([])
})

test('S02: ordinary user can send a question from owned run details on a 390px viewport', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  const fx = await setupFixture(page, { role: 'user', streamMode: 'fallback404' })
  await page.goto(`/runs/${fixtureRun}`)
  await expect(page.getByRole('tab', { name: '链路诊断' })).toBeVisible()
  await openLittleFox(page)
  await page.getByLabel('询问测试助手').fill('合肥这个城市怎么样')
  await page.getByRole('button', { name: '发送给小狐狸' }).click()
  await expect(page.getByText('已通过同步回退通道完成回答。')).toBeVisible()
  expect(fx.streamRequests[0].context).toMatchObject({ page: 'runs', object_kind: null, object_id: null })
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)
  expect(overflow).toBeLessThanOrEqual(2)
  if (evidence) await page.screenshot({ path: resolve(evidence, 's02-basic-run-question-mobile.png') })
  expect(fx.errors).toEqual([])
})

test('S02: interrupted stream checks the original receipt and creates no second turn', async ({ page }) => {
  const fx = await setupFixture(page, { streamMode: 'interrupted' })
  await page.goto('/workspace')
  await openLittleFox(page)
  await page.getByLabel('询问测试助手').fill('帮我运行当前用例')
  await page.getByRole('button', { name: '发送给小狐狸' }).click()
  await expect(page.getByText(/回答流提前中断/)).toBeVisible()
  await page.getByRole('button', { name: '查询原问题回执' }).click()
  await expect(page.getByText('已完成项目运行与失败项核对。')).toBeVisible()
  expect(fx.receiptRequests).toEqual([fx.streamRequests[0].request_id])
  expect(fx.streamRequests).toHaveLength(1)
  expect(fx.syncRequests).toHaveLength(0)
})

test('S02: missing session is not replayed through the legacy endpoint', async ({ page }) => {
  const fx = await setupFixture(page, { streamMode: 'missingSession' })
  await page.goto('/workspace')
  await openLittleFox(page)
  await page.getByLabel('询问测试助手').fill('帮我运行当前用例')
  await page.getByRole('button', { name: '发送给小狐狸' }).click()
  await expect(page.getByText(/助手会话已过期/)).toBeVisible()
  expect(fx.streamRequests).toHaveLength(1)
  expect(fx.syncRequests).toHaveLength(0)
})

test('S02: failed run receipt cannot start a fresh question from its result', async ({ page }) => {
  await setupFixture(page, { streamMode: 'failedTask' })
  await page.goto('/workspace')
  await openLittleFox(page)
  await page.getByLabel('询问测试助手').fill('帮我运行当前用例')
  await page.getByRole('button', { name: '发送给小狐狸' }).click()
  await expect(page.getByText('运行回执待核对。')).toBeVisible()
  await expect(page.getByRole('button', { name: '重新提问' })).toHaveCount(0)
})

test('S02: complete stream receipt renders before EOF and partial model text stays hidden', async ({ page }) => {
  await setupFixture(page)
  await page.addInitScript(() => {
    const fetchRequest = window.fetch.bind(window)
    window.fetch = async (input, init) => {
      const url = typeof input === 'string' ? input : ''
      if (!url.endsWith('/messages/stream')) return fetchRequest(input, init)
      const encoder = new TextEncoder()
      const body = JSON.parse(String(init?.body))
      const data = {
        ...body, session_id: url.split('/').at(-3), status: 'completed', mode: 'ai',
        sources: [], trace: [], calls: [],
        answer: {
          facts: [{ text: '已核对当前回执。', citations: [] }],
          possible_causes: [], missing_evidence: [], next_steps: [], action_ids: [], certainty: 'limited',
        },
      }
      const stream = new ReadableStream({
        start(controller) {
          const frames = ': keepalive\r\n\r\n' +
            'event: tool\r\ndata: {"tool":"read_guide","label":"读取页面指引","status":"running"}\r\n\r\n' +
            'event: unverified\r\ndata: "未核验草稿"\r\n\r\n'
          const bytes = encoder.encode(frames)
          const chinese = bytes.findIndex(byte => byte > 127)
          controller.enqueue(bytes.slice(0, chinese + 1))
          controller.enqueue(bytes.slice(chinese + 1))
          document.addEventListener('s02-test-send-receipt', () => {
            controller.enqueue(encoder.encode(`event: done\r\ndata: ${JSON.stringify({ data })}\r\n\r\n`))
          }, { once: true })
        },
        cancel() { document.documentElement.dataset.s02TestStreamClosed = 'true' },
      })
      return new Response(stream, { headers: { 'Content-Type': 'text/event-stream' } })
    }
  })
  await page.goto('/workspace')
  await openLittleFox(page)
  await page.getByLabel('询问测试助手').fill('这页怎么用？')
  await page.getByRole('button', { name: '发送给小狐狸' }).click()
  await expect(page.getByRole('list', { name: '本轮只读取证进度' })).toContainText('读取页面指引')
  await expect(page.getByText('未核验草稿')).toHaveCount(0)
  if (evidence) await page.screenshot({ path: resolve(evidence, 's02-live-progress-desktop.png') })
  await page.evaluate(() => document.dispatchEvent(new Event('s02-test-send-receipt')))
  await expect(page.getByText('已核对当前回执。')).toBeVisible()
  await expect(page.locator('html')).toHaveAttribute('data-s02-test-stream-closed', 'true')
})
