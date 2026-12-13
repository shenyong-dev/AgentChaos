import { expect, test, type Page } from '@playwright/test'
import { resolve } from 'node:path'
import type { CopilotSession, CopilotTurn } from '../src/copilot'

const hash = 'a'.repeat(64)
const caseKey = 'T13-N010'
const publicQuestion = '梅雨季一般在什么时候？'
const publicURL = 'https://zh.wikipedia.org/wiki/%E6%A2%85%E9%9B%A8'
const stamp = new Date().toISOString()
const expires = new Date(Date.now() + 120_000).toISOString()
const runID = '43ac3505-c9ce-41ce-ac7c-0f33f9b51e55'
const evidence = process.env.AC_E2E_EVIDENCE_DIR

async function fixture(page: Page) {
  const questions: string[] = [], errors: string[] = []
  const sessions = new Map<string, CopilotSession>(), receipts = new Map<string, CopilotTurn>()
  const state = { archive: false }
  page.on('pageerror', error => errors.push(error.message))
  await page.route('**/api/v1/**', async route => {
    const request = route.request(), path = new URL(request.url()).pathname
    const method = request.method()
    const reply = (data: unknown) => route.fulfill({ json: { data, request_id: 'copilot-browser-control' } })
    if (path.endsWith('/auth/session')) return reply({
      user_id: 741, username: 'copilot-fixture', role: 'operator', csrf_token: 'fixture-csrf',
      idle_seconds: 1500, idle_expires_at: Date.now() / 1000 + 1500, absolute_expires_at: Date.now() / 1000 + 1500,
    })
    if (path.endsWith('/copilot/access')) return reply({
      enabled: true, tasks_enabled: true, web_search: true, reason: '', budget: {},
      configuration: { config_hash: hash, model: 'fixture' }, limits: { turn_calls: 3, session_calls: 12 },
    })
    if (path.endsWith('/copilot/sessions') && method === 'POST') {
      const { page, object_kind, object_id, comparison_run_id } = request.postDataJSON()
      const session = { session_id: crypto.randomUUID(), context_hash: hash, configuration_hash: hash,
        context: { page, object_kind, object_id, comparison_run_id } }
      sessions.set(session.session_id, session)
      return reply(session)
    }
    const messageRoute = path.match(/\/copilot\/sessions\/([^/]+)(?:\/messages(?:\/([^/]+))?)?$/)
    if (messageRoute) {
      const [, id, receipt] = messageRoute
      if (method === 'GET') return reply(receipt ? receipts.get(receipt) : { ...sessions.get(id), history_only: state.archive })
      const { question, request_id } = request.postDataJSON()
      questions.push(question)
      const turn: CopilotTurn = { request_id, session_id: id, context_hash: hash, question,
        status: 'completed', mode: 'deterministic', answer: null, sources: [], trace: [], calls: [] }
      if (question === '帮我运行用例') {
        turn.task = { kind: 'run', state: 'needs_input', active: false, summary: '请告诉我测试对象。' }
      } else if (question === '场地预约') {
        expect(questions[0]).toBe('帮我运行用例')
        turn.task = { kind: 'run', state: 'needs_input', active: false,
          summary: '已选定场地预约（版本 93）。请选一条开发用例。', candidates: [{ id: 17, key: caseKey, title: '核对预约条件' }] }
      } else if (question === caseKey) {
        turn.task = { kind: 'run', state: 'queued', active: true, summary: '运行已创建，正在等待执行器。', run_id: runID }
      } else if (question === publicQuestion) {
        turn.answer_scope = 'web'
        turn.sources = [{ source_id: 'web-fixture', title: '梅雨', tool: 'search_web', content_hash: hash,
          observed_at: stamp, expires_at: expires, content: { kind: 'public_reference', publisher: '中文维基百科',
            url: publicURL, text: '梅雨多见于初夏。' } }]
        turn.answer = { facts: [{ text: '梅雨多见于初夏，具体时间随地区而异。', citations: ['web-fixture'] }],
          possible_causes: [], missing_evidence: [], next_steps: [], action_ids: [], certainty: 'limited' }
      }
      receipts.set(request_id, turn)
      return reply(turn)
    }
    return route.fulfill({ status: 404, json: { error: { code: 'fixture_no_data', message: '浏览器独立测试数据。' } } })
  })
  return { questions, errors, sessions, state }
}

async function openFox(page: Page) {
  await page.getByRole('button', { name: '打开测试助手', exact: true }).click()
  const fox = page.getByRole('dialog', { name: '平台测试助手' })
  await expect(fox).toBeVisible()
  return fox
}

test('target reply resumes the same task after returning and choosing stays in chat', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 })
  const mock = await fixture(page)
  await page.goto('/targets')
  const fox = await openFox(page), input = fox.getByRole('textbox', { name: '询问测试助手' })
  const send = fox.getByRole('button', { name: '发送给小狐狸' })
  await input.fill('帮我运行用例')
  await send.click()
  await expect(fox).toContainText('请告诉我测试对象。')
  await page.getByRole('button', { name: '关闭测试助手', exact: true }).click()
  await page.goto('/environment')
  await page.goto('/targets')
  await openFox(page)
  await expect(fox).toContainText('已恢复原对话。')
  await input.fill('场地预约')
  await input.press('Control+Enter')
  await expect(fox).toContainText('已选定场地预约（版本 93）')
  const choose = fox.getByRole('button', { name: '选用 ' + caseKey })
  if (evidence) await page.screenshot({ path: resolve(evidence, 'fox-continuation-desktop.png'), animations: 'disabled' })
  await choose.click()
  await expect(input).toHaveValue(caseKey)
  await expect(input).toBeFocused()
  expect(mock.questions).toEqual(['帮我运行用例', '场地预约'])
  await send.click()
  await expect(fox.getByRole('link', { name: '查看运行证据' })).toHaveAttribute('href', '/runs/' + runID)
  expect(mock.sessions.size).toBe(1)
  expect(mock.errors).toEqual([])
})

test.describe('ordinary question on narrow screens', () => {
  test.use({ viewport: { width: 390, height: 844 }, hasTouch: true, reducedMotion: 'reduce' })

  test('one message can return an online answer, with a usable citation and old history', async ({ page }) => {
    const mock = await fixture(page)
    const browser = page.context()
    await browser.route(publicURL, route => {
      expect(route.request().headers()).not.toHaveProperty('referer')
      return route.fulfill({ body: 'Public source navigation control' })
    })
    await page.goto('/workspace')
    const fox = await openFox(page)
    await expect(fox.getByRole('button', { name: /查官方资料|联网查/ })).toHaveCount(0)
    await fox.getByRole('textbox', { name: '询问测试助手' }).fill(publicQuestion)
    await fox.getByRole('button', { name: '发送给小狐狸' }).tap()
    await expect(fox).toContainText('梅雨多见于初夏，具体时间随地区而异。')
    expect(mock.questions).toEqual([publicQuestion])
    const citation = fox.getByRole('button', { name: '查看引用：梅雨' })
    await citation.focus()
    await citation.press('Enter')
    const source = fox.getByRole('region', { name: '引用证据' })
    await expect(source).toBeFocused()
    const link = source.getByRole('link', { name: '打开来源原文' })
    await expect(link).toHaveAttribute('href', publicURL)
    expect(await source.evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true)
    if (evidence) await page.screenshot({ path: resolve(evidence, 'fox-web-citation-mobile.png') })
    await source.press('Escape')
    await expect(source).toHaveCount(0)
    await expect(citation).toBeFocused()
    await citation.tap()
    await expect(source).toBeFocused()
    const next = browser.waitForEvent('page')
    await link.tap()
    const popup = await next
    await expect(popup).toHaveURL(publicURL)
    await popup.close()
    await page.bringToFront()
    await source.getByRole('button', { name: '收起证据' }).tap()
    await expect(source).toHaveCount(0)
    await expect(citation).toBeFocused()
    mock.state.archive = true
    await page.reload()
    const archived = await openFox(page)
    await expect(archived).toContainText('历史讨论 · 只读快照')
    await expect(archived).toContainText('梅雨多见于初夏，具体时间随地区而异。')
    await expect(archived.getByRole('textbox', { name: '询问测试助手' })).toHaveCount(0)
    await archived.getByRole('button', { name: '返回当前对话' }).tap()
    await expect(archived.getByRole('textbox', { name: '询问测试助手' })).toBeEnabled()
    expect(mock.errors).toEqual([])
  })
})

test('protected labeling pages have no conversation composer', async ({ page }) => {
  const mock = await fixture(page)
  await page.goto('/judging')
  const fox = await openFox(page)
  await expect(fox).toContainText('独立标注保持独立')
  await expect(fox.getByRole('textbox', { name: '询问测试助手' })).toHaveCount(0)
  expect(mock.questions).toEqual([])
})
