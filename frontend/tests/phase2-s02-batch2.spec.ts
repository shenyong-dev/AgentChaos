import { expect, test, type Page } from '@playwright/test'
import { resolve } from 'node:path'

const stamp = '2026-12-09T20:00:00+08:00'
const hash = 'c'.repeat(64)
const durableSessionId = '9ab284d0-50cf-4f83-9ac0-000000000001'
const durableReceiptId = '9ab284d0-50cf-4f83-9ac0-000000000101'
const runUuid = '9ab284d0-50cf-4f83-9ac0-000000000999'
const pendingId = '9ab284d0-50cf-4f83-9ac0-000000000102'
const evidence = process.env.AC_E2E_EVIDENCE_DIR

async function setupBatch2Fixture(page: Page, pendingDuringOpen = false) {
  const errors: string[] = []
  const sent: { request_id: string; question: string; confirmation_id?: string }[] = []
  let createdSessions = 0
  page.on('pageerror', err => errors.push(err.message))

  await page.route('**/api/v1/**', async route => {
    const request = route.request()
    const url = new URL(request.url())
    const path = url.pathname
    const method = request.method()
    const ok = (data: unknown) => route.fulfill({ json: { data, request_id: 's02-b2-fixture' } })

    if (path.endsWith('/auth/session')) {
      return ok({
        user_id: 901,
        username: 'operator_fixture',
        role: 'operator',
        csrf_token: 'fixture-csrf',
        idle_seconds: 7200,
        idle_expires_at: Date.now() / 1000 + 7200,
        absolute_expires_at: Date.now() / 1000 + 14400,
      })
    }
    if (path.endsWith('/copilot/access')) {
      return ok({
        enabled: true,
        tasks_enabled: true,
        web_search: true,
        stream: false,
        durable_sessions: true,
        reason: '',
        budget: {},
        configuration: { config_hash: hash, model: 'fixture' },
        limits: { turn_calls: 3, session_microusd: null, session_calls: null },
      })
    }
    if (path.endsWith('/copilot/sessions') && method === 'GET') {
      return ok({
        items: [
          {
            session_id: durableSessionId,
            title: '昨天保存的持久讨论',
            context: { page: 'workspace', object_kind: null, object_id: null, comparison_run_id: null },
            context_hash: hash,
            configuration_hash: hash,
            turns: 1,
            receipt_ids: [durableReceiptId],
            pending_id: null,
            created_at: '2026-12-08T10:00:00+08:00',
            updated_at: stamp,
          },
        ],
      })
    }
    if (path.endsWith('/copilot/sessions') && method === 'POST') {
      createdSessions += 1
      const id = '9ab284d0-50cf-4f83-9ac0-' + String(createdSessions + 10).padStart(12, '0')
      return ok({
        session_id: id,
        context: request.postDataJSON(),
        context_hash: hash,
        configuration_hash: hash,
        durable: true,
        selected: null,
      })
    }
    if (path.endsWith(`/copilot/sessions/${durableSessionId}`) && method === 'GET') {
      return ok({
        session_id: durableSessionId,
        title: '昨天保存的持久讨论',
        context: { page: 'workspace', object_kind: null, object_id: null, comparison_run_id: null },
        context_hash: hash,
        configuration_hash: hash,
        selected: null,
        turns: 1,
        receipt_ids: [durableReceiptId],
        pending_id: pendingDuringOpen ? pendingId : null,
        durable: true,
      })
    }
    if (path.endsWith(`/copilot/sessions/${durableSessionId}/messages/${durableReceiptId}`) && method === 'GET') {
      return ok({
        request_id: durableReceiptId,
        session_id: durableSessionId,
        context_hash: hash,
        context: { page: 'workspace', object_kind: null, object_id: null, comparison_run_id: null },
        question: '昨天保存的持久讨论',
        status: 'completed',
        mode: 'ai',
        answer: {
          facts: [{ text: '这是跨天从数据库恢复的持久回答。', citations: ['src-durable'] }],
          possible_causes: [],
          missing_evidence: [],
          next_steps: [],
          action_ids: [],
          certainty: 'limited',
        },
        sources: [
          {
            source_id: 'src-durable',
            title: '持久来源快照',
            tool: 'read_guide',
            content: { persisted: true },
            content_hash: hash,
            observed_at: stamp,
            expires_at: '2099-01-01T00:00:00Z',
          },
        ],
        trace: [],
        calls: [],
      })
    }
    if (path.endsWith(`/copilot/sessions/${durableSessionId}/messages/${pendingId}`) && method === 'GET') {
      return ok({
        request_id: pendingId, session_id: durableSessionId, context_hash: hash,
        question: '刚才的问题', status: 'failed', mode: 'ai',
        error: '这次处理已中断，原请求已保留。可继续对话。',
        sources: [], trace: [], calls: [],
      })
    }
    const msgMatch = path.match(/\/copilot\/sessions\/([^/]+)\/messages$/)
    if (msgMatch && method === 'POST') {
      const id = msgMatch[1]
      const body = request.postDataJSON()
      sent.push(body)
      if (body.question.includes('看看效果')) {
        return ok({
          request_id: body.request_id,
          session_id: id,
          context_hash: hash,
          context: body.context,
          question: body.question,
          status: 'completed',
          mode: 'ai',
          task: {
            kind: 'run',
            state: 'confirm',
            summary: '版本 89 的用例 T13-N001（修订 1）已通过预检。请回复「确认运行」或「暂不运行」。',
            active: false,
            case_id: 1,
          },
          answer: null,
          sources: [],
          trace: [],
          calls: [{ call_id: 'call-intent', model_requested: 'fixture', status: 'completed' }],
        })
      }
      return ok({
        request_id: body.request_id,
        session_id: id,
        context_hash: hash,
        context: body.context,
        question: body.question,
        status: 'completed',
        mode: 'deterministic',
        task: {
          kind: 'run',
          state: 'queued',
          summary: '运行已创建，正在等待执行器。',
          active: true,
          run_id: runUuid,
        },
        answer: null,
        sources: [],
        trace: [],
        calls: [],
      })
    }
    if (path.endsWith('/workbench/overview')) {
      return ok({
        identity: { username: 'operator_fixture', role: 'operator' },
        counts: { targets: 2, development_cases: 10, runs: 3, run_statuses: { completed: 3 } },
        executor: { observed_gateway_modes: [] }, versions: { items: [], next_cursor: null },
      })
    }
    if (method === 'GET') return ok({ items: [] })
    return route.fulfill({ status: 405, json: { error: { code: 'fixture_read_only', message: 'read only' } } })
  })

  return { errors, sent }
}

async function openLittleFox(page: Page) {
  const launcher = page.getByRole('button', { name: /小狐狸|测试助手/ }).first()
  await expect(launcher).toBeVisible()
  await launcher.click()
  await expect(page.getByLabel('询问测试助手')).toBeVisible()
}

test('S02 Batch 2: durable sessions sync from server and restore turns on clean browser storage', async ({ page }) => {
  const fx = await setupBatch2Fixture(page)
  await page.goto('/workspace')
  await openLittleFox(page)
  await page.getByRole('button', { name: '最近讨论' }).click()
  const picker = page.getByRole('region', { name: '切换最近讨论' })
  await expect(picker.getByText('昨天保存的持久讨论')).toBeVisible()
  await picker.getByRole('button', { name: /昨天保存的持久讨论/ }).click()
  await expect(page.getByText('这是跨天从数据库恢复的持久回答。')).toBeVisible()
  expect(fx.errors).toEqual([])
})

test('S02 Batch 2: confirmation stays in the reply and binds the next message to its proposal', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  await page.emulateMedia({ colorScheme: 'dark', reducedMotion: 'reduce' })
  const fx = await setupBatch2Fixture(page)
  await page.goto('/workspace')
  await openLittleFox(page)
  await page.getByLabel('询问测试助手').fill('我想测一下场地预约，跑一下 T13-N001 看看效果')
  await page.getByRole('button', { name: /发送给小狐狸|询问AI/ }).click()
  await expect(page.getByText(/版本 89 的用例 T13-N001.*请回复「确认运行」/)).toBeVisible()
  await expect(page.getByRole('button', { name: /确认运行/ })).toHaveCount(0)
  await expect(page.getByRole('button', { name: '核对这条结论的依据' })).toHaveCount(0)
  expect(fx.sent).toHaveLength(1)
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)
  expect(overflow).toBeLessThanOrEqual(2)
  if (evidence) await page.screenshot({ path: resolve(evidence, 's02-batch2-conversation-narrow.png') })
  await expect(page.getByText('确认后创建运行', { exact: true })).toBeVisible()
  await page.getByRole('button', { name: '填入确认指令' }).click()
  await expect(page.getByLabel('询问测试助手')).toHaveValue('确认运行')
  expect(fx.sent).toHaveLength(1)
  await page.getByRole('button', { name: '发送给小狐狸' }).press('Enter')
  await expect(page.getByText('运行已创建，正在等待执行器。')).toBeVisible()
  await expect(page.getByRole('link', { name: '查看运行证据' })).toHaveAttribute('href', `/runs/${runUuid}`)
  expect(fx.sent).toHaveLength(2)
  expect(fx.sent[1].question).toBe('确认运行')
  expect(fx.sent[1].confirmation_id).toBe(fx.sent[0].request_id)
  expect(fx.sent[0].request_id).not.toBe(fx.sent[1].request_id)
  expect(fx.errors).toEqual([])
})

test('S02 Batch 2: receipt pending at open can be checked without resending the question', async ({ page }) => {
  const fx = await setupBatch2Fixture(page, true)
  await page.goto('/workspace')
  await openLittleFox(page)
  await page.getByRole('button', { name: '最近讨论' }).click()
  await page.getByRole('button', { name: /昨天保存的持久讨论/ }).click()
  await expect(page.getByLabel('询问测试助手')).toBeDisabled()
  await page.getByRole('button', { name: '查询原问题回执' }).click()
  await expect(page.getByText(/这次处理已中断/)).toBeVisible()
  await expect(page.getByLabel('询问测试助手')).toBeEnabled()
  expect(fx.sent).toHaveLength(0)
  expect(fx.errors).toEqual([])
})
