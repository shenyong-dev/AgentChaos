import { expect, test, type Cookie, type Page } from '@playwright/test'
import { resolve } from 'node:path'

const enabled = process.env.AC_FOX_ACTIVITY_UI === '1'
const password = process.env.AC_UI_PASSWORD ?? ''
const output = process.env.AC_E2E_EVIDENCE_DIR
const assistantPath = '**/api/v1/copilot/sessions/*/messages'
let cookies: Cookie[] = []

test.beforeAll(async ({ browser, baseURL }) => {
  if (!enabled || !password) return
  const context = await browser.newContext()
  const response = await context.request.post(baseURL + '/api/v1/auth/login', {
    headers: { Origin: baseURL!, 'X-AC-Origin': baseURL! },
    data: { username: 'demo_operator', password },
  })
  expect(response.status()).toBe(200)
  cookies = await context.cookies()
  await context.close()
})

test.beforeEach(async ({ page }) => {
  test.skip(!enabled || !password, 'Requires the local fox activity verification account')
  await page.context().addCookies(cookies)
})

async function open(page: Page, path = '/external-agents') {
  await page.goto(path)
  await page.getByRole('button', { name: '打开测试助手', exact: true }).click()
  const panel = page.getByRole('dialog', { name: '平台测试助手', exact: true })
  return {
    panel,
    mascot: panel.locator('.assistant-window-title .assistant-fox'),
    status: panel.getByRole('status', { name: '小狐狸状态' }),
    draft: panel.getByRole('textbox', { name: '询问测试助手', exact: true }),
    submit: panel.getByRole('button', { name: '询问AI', exact: true }),
  }
}

test('external-agent guide and visible fox follow input, send, wait and verified reply', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 })
  const sessionPages: string[] = []
  const messages: unknown[] = []
  page.on('request', request => {
    if (request.method() === 'POST' && new URL(request.url()).pathname === '/api/v1/copilot/sessions') {
      sessionPages.push(request.postDataJSON().page)
    }
  })
  let finish!: () => void
  const reply = new Promise<void>(resolveReply => { finish = resolveReply })
  await page.route(assistantPath, async route => {
    const request = route.request()
    const body = request.postDataJSON()
    messages.push(body)
    const sid = new URL(request.url()).pathname.split('/')[5]
    await reply
    const source = { source_id: 'external-page-guide-test', title: '外部 Agent 接入 · 使用指南', tool: 'read_guide', content: { page: { title: '外部 Agent 接入', purpose: '选择接入方式' } }, content_hash: 'c'.repeat(64), observed_at: new Date().toISOString(), expires_at: new Date(Date.now() + 30_000).toISOString() }
    return route.fulfill({ json: { data: {
      ...body, session_id: sid, mode: 'offline_control', status: 'completed', sources: [source], trace: [], calls: [],
      answer: { facts: [{ text: '在外部 Agent 接入页选择 Dify 或通用 HTTP。', citations: [source.source_id] }], possible_causes: [], missing_evidence: [], next_steps: [], action_ids: [], certainty: 'limited' },
    } } })
  })
  const { panel, mascot, status, draft, submit } = await open(page)
  try {
    await expect(panel.locator('.copilot-context')).toContainText('外部 Agent 接入')
    await expect(panel.getByRole('button', { name: '接入 Dify', exact: true })).toBeVisible()
    await expect(panel.getByRole('button', { name: '接入通用 HTTP', exact: true })).toBeVisible()
    await expect(panel.locator('.copilot-context')).not.toContainText('项目概览')
    await mascot.evaluate(el => {
      const states: string[] = []
      new MutationObserver(() => states.push(el.getAttribute('data-activity')!))
        .observe(el, { attributes: true, attributeFilter: ['data-activity'] })
      Object.assign(el, { testStates: states })
    })
    await draft.dispatchEvent('compositionstart')
    await expect(status).toHaveText('正在输入')
    await draft.dispatchEvent('compositionend')
    await draft.fill('这页怎么用？')
    await expect(mascot).toHaveAttribute('data-activity', 'typing')
    await expect(panel.locator('.copilot-home .assistant-fox')).toHaveAttribute('data-activity', 'typing')
    expect(sessionPages).toEqual([])
    expect(messages).toEqual([])
    await submit.click()
    await expect(mascot).toHaveAttribute('data-activity', 'thinking')
    await expect(status).toHaveText('正在准备回答')
    await expect(panel.getByRole('button', { name: '等待答复', exact: true })).toBeDisabled()
    const phases = await mascot.evaluate(el => (el as HTMLElement & { testStates: string[] }).testStates)
    expect(phases).toEqual(expect.arrayContaining(['typing', 'sending', 'thinking']))
    expect(phases.indexOf('sending')).toBeLessThan(phases.indexOf('thinking'))
    expect(sessionPages).toEqual(['external-agents'])
    expect(messages).toHaveLength(1)
    if (output) await panel.screenshot({ path: resolve(output, 'fox-thinking-external.png') })
    finish()
    await expect(status).toHaveText('回答已就绪')
    await expect(mascot).toHaveAttribute('data-activity', 'answered')
    await expect(panel.getByText('在外部 Agent 接入页选择 Dify 或通用 HTTP。')).toBeVisible()
    if (output) await panel.screenshot({ path: resolve(output, 'fox-answered-external.png') })
    await expect(mascot).toHaveAttribute('data-activity', 'idle')
  } finally {
    finish()
  }
})

test.describe('touch and reduced-motion feedback', () => {
  test.use({ viewport: { width: 390, height: 844 }, hasTouch: true, reducedMotion: 'reduce' })

  test('uncertain delivery and original receipt have distinct static poses', async ({ page }) => {
    let original: { request_id: string; context_hash: string; question: string }
    await page.route(assistantPath, route => {
      original = route.request().postDataJSON()
      return route.abort()
    })
    let finish!: () => void
    const reply = new Promise<void>(resolveReply => { finish = resolveReply })
    await page.route(`${assistantPath}/*`, async route => {
      const parts = new URL(route.request().url()).pathname.split('/')
      expect(parts.at(-1)).toBe(original.request_id)
      await reply
      return route.fulfill({ json: { data: {
        ...original, session_id: parts[5], mode: 'offline_control', status: 'failed',
        error: '测试回执中的答复未通过格式校验。', sources: [], trace: [], calls: [],
      } } })
    })
    const { panel, mascot, status, draft, submit } = await open(page)
    try {
      await draft.fill('登记后怎么验证？')
      await expect(mascot).toHaveAttribute('data-activity', 'typing')
      expect(await mascot.evaluate(el => getComputedStyle(el).transform)).toBe('none')
      await submit.tap()
      await expect(status).toHaveText('可查询原回执')
      await expect(mascot).toHaveAttribute('data-activity', 'uncertain')
      await panel.getByRole('button', { name: '查询原问题回执' }).tap()
      await expect(mascot).toHaveAttribute('data-activity', 'checking')
      await expect(status).toHaveText('正在查原回执')
      finish()
      await expect(mascot).toHaveAttribute('data-activity', 'failed')
      await expect(status).toHaveText('暂未生成答复')
      expect(await mascot.evaluate(el => getComputedStyle(el).transitionProperty)).toBe('none')
      expect(await panel.evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true)
      if (output) await panel.screenshot({ path: resolve(output, 'fox-receipt-mobile.png') })
    } finally {
      finish()
    }
  })
})
