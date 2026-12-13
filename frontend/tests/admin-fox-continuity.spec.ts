import { expect, test, type Page } from '@playwright/test'
import { resolve } from 'node:path'

const stamp = '2026-11-28T09:30:00+08:00'
const hash = 'a'.repeat(64)
const runId = '345678ad-12ab-4123-8def-345678000001'
const privateQuestion = '如何核对我刚才保存的接入证据？'
const privateAnswer = '打开登记记录，核对来源中保存的外部服务状态。'
const sourceTitle = '已保存的接入页面证据'
const storageKey = 'agentchaos.copilot-links.v1'
const screenshotDir = process.env.AC_UI_SHOTS

async function shot(page: Page, name: string) {
  if (screenshotDir) await page.screenshot({ path: resolve(screenshotDir, name + '.png'), animations: 'disabled' })
}

async function fixture(page: Page, role = 'operator') {
  const paths: { path: string; method: string; query: string }[] = []
  const sessions = new Map<string, object>()
  const receipts = new Map<string, object>()
  const sent: { request_id: string; question: string; context: { page: string } }[] = []
  const faults = { drop: false, receiptMissing: false, forbidden: false, rejectTurn: false, wait: undefined as Promise<void> | undefined }
  const errors: string[] = []
  let owner = role === 'admin' ? 900 : 901, username = role === 'admin' ? 'admin_fixture' : 'operator_fixture'
  let loggedIn = true
  page.on('pageerror', err => errors.push(err.message))
  await page.route('**/api/v1/**', async route => {
    const request = route.request(), url = new URL(request.url())
    const path = url.pathname, method = request.method()
    paths.push({ path, method, query: url.search })
    const ok = (data: unknown) => route.fulfill({ json: { data, request_id: 'browser-fixture' } })
    const fail = (status: number, code: string, message: string) => route.fulfill({ status, json: { error: { code, message } } })
    const identity = () => ({ user_id: owner, username, role, csrf_token: 'fixture-csrf', idle_seconds: 7200,
      idle_expires_at: Date.now() / 1000 + 7200, absolute_expires_at: Date.now() / 1000 + 14400 })
    if (path.endsWith('/auth/session')) return loggedIn ? ok(identity()) : fail(401, 'no_session', '登录服务测试')
    if (path.endsWith('/auth/logout')) { loggedIn = false; return ok({}) }
    if (path.endsWith('/auth/login')) { loggedIn = true; owner++; username = request.postDataJSON().username; return ok(identity()) }
    if (path.endsWith('/copilot/access')) return ok({ enabled:true, reason:'', budget:{}, configuration:{ config_hash:hash, model:'fixture' }, limits:{ turn_calls:3, session_microusd:null, session_calls:null } })
    if (path.endsWith('/copilot/sessions') && method === 'POST') {
      const id = '7ab284d0-50cf-4f83-9ac0-' + String(sessions.size + 1).padStart(12,'0')
      const record = { session_id:id, context:request.postDataJSON(), context_hash:hash, configuration_hash:hash, selected:null }
      sessions.set(id, record)
      return ok(record)
    }
    const conversation = path.match(/\/copilot\/sessions\/([^/]+)(?:\/messages(?:\/([^/]+))?)?$/)
    if (conversation) {
      const [, id, requestId] = conversation
      if (method === 'POST') {
        const body = request.postDataJSON()
        sent.push(body)
        if (faults.rejectTurn) return fail(403, 'copilot_turn_rejected', '当前执行证据不可访问。')
        receipts.set(body.request_id, {
          request_id:body.request_id, session_id:id, context_hash:hash, context:body.context, question:body.question, status:'completed', mode:'offline_control',
          answer:{ facts:[{ text:privateAnswer, citations:['source-fixture'] }], possible_causes:[], missing_evidence:[], next_steps:[], action_ids:['page.environment'], certainty:'limited' },
          sources:[{ source_id:'source-fixture', title:sourceTitle, tool:'read_guide', content:{ purpose:'这是原回执里的可回看证据。' }, content_hash:hash,
            observed_at:stamp, expires_at:stamp, action_id:'page.environment' }],
          calls:[], trace:[],
        })
        if (faults.wait) await faults.wait
        return faults.drop ? route.abort() : ok(receipts.get(body.request_id))
      }
      if (faults.forbidden) return fail(403, 'copilot_session_forbidden', '当前身份不能访问此助手会话。')
      if (requestId) {
        if (faults.receiptMissing) return fail(404, 'copilot_turn_missing', '没有该问题的回执。')
        return ok(receipts.get(requestId))
      }
      return ok(sessions.get(id!))
    }
    if (path.endsWith('/guidance/actions') && url.searchParams.get('action_id') === 'page.environment') return ok({
      page:url.searchParams.get('page'), catalog_hash:url.searchParams.get('catalog_hash'),
      action_id:'page.environment', kind:'navigate_only', expires_at:new Date(Date.now()+30_000).toISOString(),
      route:{ path:'/environment', query:{}, hash:'' },
    })
    if (method !== 'GET') return fail(405, 'fixture_read_only', '浏览器替身拒绝业务写入。')
    if (path.endsWith('/admin/summary')) return ok({ accounts:4, roles:{ user:2 }, targets:3, runs:18, interactive_configured:true, batch_configured:false })
    if (path.endsWith('/admin/accounts')) return ok({ next_cursor:null, items:[
      { id:900, username:'admin_fixture', role:'admin', enabled:true },
      { id:905, username:'operator_fixture', role:'operator', enabled:true },
      { id:906, username:'reviewer_fixture', role:'reviewer', enabled:false },
      { id:907, username:'new_tester_fixture', role:'user', enabled:true },
    ].filter(row => row.username.includes(url.searchParams.get('query') ?? '')) })
    if (path.endsWith('/admin/login-events')) return ok({ next_cursor:null, items:[
      { id:'event-fixture', created_at:stamp, username:'operator_fixture', role:'operator', outcome:'success', reason:null,
        ip_address:'192.0.2.5', location:'示例地区', location_source:'local', user_agent:'Mozilla/5.0 (Windows) Chrome/124.0', request_id:'request-fixture' },
    ] })
    if (path.endsWith('/admin/sessions')) return ok({ next_cursor:null, items:[
      { id:'current-fixture', username:'admin_fixture', role:'admin', created_at:1795825800, idle_expires_at:1795832900, current:true },
      { id:'session-fixture', username:'operator_fixture', role:'operator', created_at:1795825800, idle_expires_at:1795832900, current:false },
    ] })
    if (path.endsWith('/admin/runs')) return ok({ next_cursor:null, items:[
      { run_id:runId, owner:'operator_fixture', target:'场地预约参考 Agent', status:'running', started_at:stamp, finished_at:null },
    ] })
    if (path.endsWith('/admin/runs/' + runId)) return ok({ status:'running', executions:[{ execution_id:'execution-fixture', case_key:'BOOK-001', status:'running', attempt:1 }] })
    return fail(404, 'fixture_no_data', '此浏览器场景无需读取该接口。')
  })
  return { paths, errors, sent, faults, sessions }
}

async function openFox(page: Page) {
  await page.getByRole('button', { name:'打开测试助手', exact:true }).click()
  const dialog = page.getByRole('dialog', { name:'平台测试助手', exact:true })
  await expect(dialog).toBeVisible()
  return dialog
}

async function changePage(page: Page, name: string) {
  const close = page.getByRole('button', { name:'关闭测试助手', exact:true })
  if (await close.isVisible()) await close.click()
  await page.getByRole('link', { name, exact:true }).first().click()
}

test('admin tools present accounts, audit, sessions and run controls at 1440 and 390', async ({ page }) => {
  await page.setViewportSize({ width:1440, height:900 })
  const mock = await fixture(page, 'admin')
  await page.goto('/admin')
  await expect(page.getByRole('heading', { name:'平台管理', exact:true })).toBeVisible()
  await expect(page.getByRole('table', { name:'账号列表' })).toContainText('admin_fixture')
  const modelConfig = page.getByRole('region', { name:'平台模型配置' })
  await expect(modelConfig.getByText('Agent 对话已配置')).toBeVisible()
  await expect(modelConfig.getByText('批量测试待配置')).toBeVisible()
  await expect(page.getByRole('switch', { name:/真实模型调用/ })).toHaveCount(0)
  await shot(page,'admin-accounts-desktop')
  const input = page.getByRole('textbox', { name:'搜索账号' })
  await input.fill('operator')
  await input.press('Enter')
  await expect(page.getByRole('table', { name:'账号列表' }).getByRole('row')).toHaveCount(2)
  await page.getByRole('button', { name:'添加账号' }).click()
  await expect(page.getByRole('dialog', { name:'添加账号' })).toBeVisible()
  await page.getByRole('button', { name:'取消', exact:true }).click()
  await page.getByRole('button', { name:'登录日志 · operator_fixture' }).click()
  await expect(page.getByRole('tab', { name:'登录日志' })).toHaveAttribute('aria-selected','true')
  expect(mock.paths.some(item => item.path.endsWith('/admin/login-events') && item.query.includes('user_id=905'))).toBe(true)
  await page.getByRole('button', { name:'查看登录明细 · operator_fixture' }).click()
  await expect(page.getByRole('dialog', { name:'登录明细' })).toContainText('192.0.2.5')
  await page.getByRole('dialog', { name:'登录明细' }).getByRole('button', { name:'关闭', exact:true }).click()
  await shot(page,'admin-audit-desktop')
  for (const width of [861, 900, 1090]) {
    await page.setViewportSize({ width, height:850 })
    const table = await page.getByRole('table', { name:'登录记录' }).boundingBox()
    const action = await page.getByRole('button', { name:'查看登录明细 · operator_fixture' }).boundingBox()
    expect(action!.x + action!.width).toBeLessThanOrEqual(table!.x + table!.width + 1)
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(width)
  }
  await page.setViewportSize({ width:390, height:844 })
  await page.getByRole('tab', { name:'用户管理' }).click()
  await expect(modelConfig.getByText('Agent 对话已配置')).toBeVisible()
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(390)
  await shot(page,'admin-accounts-mobile')
  await page.getByRole('tab', { name:'登录会话' }).click()
  await expect(page.getByRole('table', { name:'在线会话' })).toContainText('当前会话')
  await page.getByRole('button', { name:'撤销登录' }).click()
  await expect(page.getByRole('dialog', { name:'确认操作' })).toContainText('这次登录会失效')
  await page.getByRole('button', { name:'取消', exact:true }).click()
  await page.getByRole('tab', { name:'全站运行' }).click()
  await expect(page.getByRole('table', { name:'测试运行' })).toContainText('场地预约参考 Agent')
  await expect(page.getByRole('button', { name:'查看执行' })).toBeVisible()
  await shot(page,'admin-runs-mobile')
  await page.getByRole('button', { name:'查看执行' }).click()
  await expect(page.getByRole('dialog', { name:'运行执行明细' })).toContainText('BOOK-001')
  await page.keyboard.press('Escape')
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(390)
  expect(mock.paths.filter(item => item.method !== 'GET')).toEqual([])
  expect(mock.errors).toEqual([])
})

test('returns to the original question, opens cross-page evidence and restores after refresh using GET', async ({ page }) => {
  await page.setViewportSize({ width:1440, height:900 })
  const mock = await fixture(page)
  await page.goto('/external-agents')
  const panel = await openFox(page)
  await panel.getByRole('textbox', { name:'询问测试助手' }).fill(privateQuestion)
  await panel.getByRole('button', { name:'询问AI', exact:true }).click()
  await expect(panel).toContainText(privateAnswer)
  const stored = await page.evaluate(key => sessionStorage.getItem(key), storageKey)
  expect(stored).not.toContain(privateQuestion)
  expect(stored).not.toContain(privateAnswer)
  expect(stored).not.toContain('fixture-csrf')
  await changePage(page, '工程环境')
  await openFox(page)
  await expect(panel.locator('.copilot-context-name')).toContainText('工程环境')
  await expect(panel.locator('.copilot-question')).toHaveText(privateQuestion)
  await expect(panel.getByRole('textbox', { name:'询问测试助手' })).toBeEnabled()
  await panel.getByRole('button', { name:'新建对话', exact:true }).click()
  await panel.getByRole('textbox', { name:'询问测试助手' }).fill('单独的一段新对话')
  await panel.getByRole('button', { name:'询问AI', exact:true }).click()
  await expect(panel.locator('.copilot-question')).toHaveText('单独的一段新对话')
  await panel.getByRole('button', { name:'最近讨论', exact:true }).click()
  await shot(page,'fox-recent-desktop')
  await panel.getByRole('region', { name:'切换最近讨论' }).getByRole('button', { name:new RegExp(privateQuestion.slice(0,8)) }).click()
  await expect(panel.locator('.copilot-question')).toHaveText(privateQuestion)
  await expect(panel.getByRole('textbox', { name:'询问测试助手' })).toBeEnabled()
  await panel.getByRole('button', { name:/查看引用.*已保存的接入页面证据/ }).click()
  await expect(panel.getByRole('region', { name:'引用证据' })).toContainText('这是原回执里的可回看证据。')
  await panel.getByRole('button', { name:'打开原页面', exact:true }).click()
  await expect(panel).toBeHidden()
  expect(mock.paths.some(item => item.path.endsWith('/guidance/actions') && item.query.includes('page=external-agents'))).toBe(true)
  await changePage(page, '项目概览')
  await openFox(page)
  await expect(panel.locator('.copilot-question')).toHaveText(privateQuestion)
  await page.reload()
  await openFox(page)
  await expect(panel).toContainText(privateAnswer)
  const post = mock.paths.filter(item => item.method === 'POST' && item.path.includes('/copilot/'))
  expect(post).toHaveLength(4)
  await panel.getByRole('textbox', { name:'询问测试助手' }).fill('现在呢？')
  await panel.getByRole('button', { name:'询问AI', exact:true }).click()
  await expect(panel.locator('.copilot-question').last()).toHaveText('现在呢？')
  const posts = mock.paths.filter(item => item.method === 'POST' && item.path.endsWith('/messages'))
  expect(posts[2]!.path).toBe(posts[0]!.path)
  expect(mock.sent.map(item => item.context.page)).toEqual(['external-agents', 'environment', 'workspace'])
  expect(mock.paths.some(item => item.method === 'GET' && item.path.endsWith('/messages/' + mock.sent[0]!.request_id))).toBe(true)
  expect(mock.errors).toEqual([])
})

test('Fox shows the sent question and an indeterminate reply without a duplicate message', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 })
  const mock = await fixture(page)
  let finish!: () => void
  mock.faults.wait = new Promise<void>(resolve => { finish = resolve })
  try {
    await page.goto('/external-agents')
    const panel = await openFox(page)
    await expect(panel.getByRole('button', { name: '接入 Dify', exact: true })).toBeVisible()
    if (screenshotDir) await panel.screenshot({ path: resolve(screenshotDir, 'fox-reworked-home.png'), animations: 'disabled' })
    const input = panel.getByRole('textbox', { name: '询问测试助手' })
    await input.fill(privateQuestion)
    await input.press('Control+Enter')
    await expect(panel.locator('.copilot-pending-question')).toHaveText(privateQuestion)
    await expect(input).toHaveValue('')
    const reply = panel.getByRole('status').filter({ hasText: '等待小狐狸回复' })
    await expect(reply).toBeVisible()
    await expect(reply.locator('.agent-pending-wave i').first()).toHaveCSS('animation-name', /agent-pending-pulse/)
    await expect(panel.getByRole('button', { name: '等待答复', exact: true })).toBeDisabled()
    if (screenshotDir) await panel.screenshot({ path: resolve(screenshotDir, 'fox-reworked-waiting.png'), animations: 'disabled' })
    await page.setViewportSize({ width: 390, height: 830 })
    await page.emulateMedia({ reducedMotion: 'reduce' })
    await expect(reply.locator('.agent-pending-wave i').first()).toHaveCSS('animation-name', 'none')
    expect(await panel.evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true)
    finish()
    await expect(reply).toHaveCount(0)
    await expect(panel.locator('.copilot-pending-question')).toHaveCount(0)
    await expect(panel.locator('.copilot-question')).toHaveText(privateQuestion)
    await expect(panel).toContainText(privateAnswer)
    await shot(page, 'fox-reworked-reply-phone')
    expect(mock.sent).toHaveLength(1)
    expect(mock.errors).toEqual([])
  } finally {
    finish()
  }
})

test('pending request can be read after a refresh and a missing receipt can be left without resending', async ({ page }) => {
  const mock = await fixture(page)
  mock.faults.drop = true
  await page.goto('/external-agents')
  const panel = await openFox(page)
  await panel.getByRole('textbox', { name:'询问测试助手' }).fill('一次中断的原问题')
  await panel.getByRole('button', { name:'询问AI', exact:true }).click()
  await expect(panel.getByRole('button', { name:'查询原问题回执' })).toBeVisible()
  await page.reload()
  await openFox(page)
  await expect(panel.getByRole('button', { name:'查询原问题回执' })).toBeVisible()
  await expect(panel.getByRole('button', { name:'按原标识重试' })).toHaveCount(0)
  mock.faults.receiptMissing = true
  await panel.getByRole('button', { name:'查询原问题回执' }).click()
  await panel.getByRole('button', { name:'结束等待' }).click()
  await expect(panel.getByRole('textbox', { name:'询问测试助手' })).toBeEnabled()
  mock.faults.receiptMissing = false
  await panel.getByRole('region', { name:'最近讨论', exact:true }).getByRole('button').click()
  await expect(panel.locator('.copilot-question')).toHaveText('一次中断的原问题')
  expect(mock.sent).toHaveLength(1)
})

test('a page permission rejection keeps the discussion and lets the user move the draft', async ({ page }) => {
  const mock = await fixture(page)
  await page.goto('/external-agents')
  const panel = await openFox(page), input = panel.getByRole('textbox', { name:'询问测试助手' })
  const send = panel.getByRole('button', { name:'询问AI', exact:true })
  await input.fill(privateQuestion)
  await send.click()
  await expect(panel).toContainText(privateAnswer)
  await changePage(page, '工程环境')
  await openFox(page)
  mock.faults.rejectTurn = true
  await input.fill('现在呢？')
  await send.click()
  await expect(panel.getByRole('alert')).toContainText('当前执行证据不可访问。')
  await expect(input).toHaveValue('现在呢？')
  await expect(input).toBeEnabled()
  await expect(panel.getByRole('button', { name:'查询原问题回执' })).toHaveCount(0)
  mock.faults.rejectTurn = false
  await changePage(page, '项目概览')
  await openFox(page)
  await send.click()
  await expect(panel.locator('.copilot-question')).toHaveText([privateQuestion, '现在呢？'])
  expect(mock.sessions.size).toBe(1)
})

test('switching from booking to refund keeps the same discussion and unsent draft', async ({ page }) => {
  const mock = await fixture(page)
  await page.goto('/interactive')
  const panel = await openFox(page)
  await panel.getByRole('textbox', { name:'询问测试助手' }).fill('只核对场地预约的问题')
  await panel.getByRole('button', { name:'询问AI', exact:true }).click()
  await expect(panel.locator('.copilot-question')).toHaveText('只核对场地预约的问题')
  const input = panel.getByRole('textbox', { name:'询问测试助手' })
  await input.fill('切页之后还在的草稿')
  await page.getByRole('button', { name:'关闭测试助手', exact:true }).click()
  await page.locator('main').getByRole('button', { name:'场地预约' }).click()
  await page.getByRole('menuitem', { name:'模拟订单与退款', exact:true }).click()
  await expect(page).toHaveURL(/\/interactive\/refund/)
  await openFox(page)
  await expect(input).toHaveValue('切页之后还在的草稿')
  await expect(panel.locator('.copilot-question')).toHaveText('只核对场地预约的问题')
  await expect(panel.locator('.copilot-context-name')).toContainText('模拟订单与退款')
  expect(mock.paths.filter(item => item.method === 'GET' && item.path.includes('/copilot/sessions/'))).toEqual([])
  await panel.getByRole('button', { name:'询问AI', exact:true }).click()
  await expect(panel.locator('.copilot-question').last()).toHaveText('切页之后还在的草稿')
  expect(mock.sessions.size).toBe(1)
})

test('denied history stays hidden and signing out clears the local index', async ({ page }) => {
  const mock = await fixture(page)
  await page.goto('/external-agents')
  const panel = await openFox(page)
  await panel.getByRole('textbox', { name:'询问测试助手' }).fill(privateQuestion)
  await panel.getByRole('button', { name:'询问AI', exact:true }).click()
  await expect(panel.locator('.copilot-question')).toHaveText(privateQuestion)
  mock.faults.forbidden = true
  await page.reload()
  await openFox(page)
  await expect(panel.getByRole('alert')).toContainText('当前身份不能访问')
  await expect(panel.locator('.copilot-question')).toHaveCount(0)
  await expect(panel.getByRole('button', { name:'询问AI', exact:true })).toBeDisabled()
  await page.getByRole('button', { name:'关闭测试助手', exact:true }).click()
  await page.getByRole('button', { name:'退出 / 切换账号', exact:true }).click()
  await expect.poll(() => page.evaluate(key => sessionStorage.getItem(key), storageKey)).toBe(null)
  expect(mock.sent).toHaveLength(1)
})

test('one minute of foreground dwell gives a single local-only admin clue', async ({ page }) => {
  await page.setViewportSize({ width:1440, height:900 })
  await page.clock.install()
  const mock = await fixture(page,'admin')
  await page.goto('/admin/')
  const launcher = page.getByRole('button', { name:'打开平台管理指引' })
  await expect(launcher).toBeVisible()
  const hint = page.getByRole('region', { name:'小狐狸提示' })
  await page.clock.fastForward(45_000)
  await expect(hint).toHaveCount(0)
  const visibility = (hidden: boolean) => page.evaluate(value => {
    Object.defineProperty(document,'hidden',{ value, configurable:true })
    document.dispatchEvent(new Event('visibilitychange'))
  }, hidden)
  await visibility(true)
  await page.clock.fastForward(120_000)
  await expect(hint).toHaveCount(0)
  await visibility(false)
  await page.clock.fastForward(10_000)
  await expect(hint).toHaveCount(0)
  await page.clock.fastForward(6_000)
  await expect(hint).toContainText('需要排查登录或运行吗')
  await expect(launcher.locator('.assistant-fox')).toHaveAttribute('data-pose','nod')
  await page.clock.runFor(320)
  await expect(hint).toHaveCSS('opacity','1')
  await shot(page,'fox-admin-reminder')
  await hint.getByRole('button',{name:'关闭这条提示'}).click()
  await page.clock.fastForward(61_000)
  await expect(hint).toHaveCount(0)
  await launcher.click()
  await expect(page.getByRole('dialog',{name:'平台管理指引'})).toContainText('排查登录问题')
  expect(mock.paths.filter(item => item.path.includes('/copilot/'))).toEqual([])
  expect(mock.errors).toEqual([])
})

test('reduced motion keeps the static reminder and the bell switch cancels the next timer', async ({ page }) => {
  await page.emulateMedia({ reducedMotion:'reduce' })
  await page.clock.install()
  const mock = await fixture(page,'admin')
  await page.goto('/admin')
  const launcher = page.getByRole('button', { name:'打开平台管理指引' })
  await expect(launcher).toBeVisible()
  await page.clock.fastForward(61_000)
  const hint = page.getByRole('region', { name:'小狐狸提示' })
  await expect(hint).toBeVisible()
  expect(await launcher.locator('.assistant-fox').evaluate(fox => getComputedStyle(fox).animationName)).toBe('none')
  await hint.getByRole('button', { name:'查看指引' }).click()
  const panel = page.getByRole('dialog', { name:'平台管理指引' })
  await panel.getByRole('button', { name:'主动提示' }).click()
  await expect(panel.getByRole('button', { name:'主动提示' })).toHaveAttribute('aria-pressed','false')
  await panel.getByRole('button', { name:'关闭测试助手' }).click()
  await page.getByRole('link', { name:'Agent 管理', exact:true }).click()
  await expect(page.getByRole('button', { name:'打开测试助手', exact:true })).toBeVisible()
  await page.clock.fastForward(61_000)
  await expect(hint).toHaveCount(0)
  expect(mock.paths.filter(item => item.path.includes('/copilot/'))).toEqual([])
})

test('a non-admin cannot mount either assistant or management data on the admin route alias', async ({ page }) => {
  const mock = await fixture(page)
  await page.goto('/ADMIN/')
  await expect(page.getByRole('heading',{name:'当前账号无权访问此页面'})).toBeVisible()
  await expect(page.getByRole('button',{name:/打开.*助手|打开平台管理指引/})).toHaveCount(0)
  expect(mock.paths.filter(item => /\/admin\/|\/copilot\//.test(item.path))).toEqual([])
})
