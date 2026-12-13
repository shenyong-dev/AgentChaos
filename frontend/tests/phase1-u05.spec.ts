import { test, expect, type Page } from '@playwright/test'

// Workspace navigation, route scroll restoration and the login offline demo entry.

const team = process.env.AC_U05_TEAM_UI === '1'

async function stub(page: Page, signedIn = true, role = 'operator') {
  const writes: string[] = []
  const errors: string[] = []
  page.on('pageerror', error => errors.push(error.stack ?? error.message))
  page.on('request', request => { if (!['GET', 'HEAD'].includes(request.method()) && request.url().includes('/api/')) writes.push(request.url()) })
  await page.route('**/api/v1/**', route => route.fulfill({ json: { data: { items: [], has_more: false, next_cursor: null } } }))
  await page.route('**/api/v1/auth/session', route => signedIn
    ? route.fulfill({ json: { data: {
      user_id: 1, username: 'u05-control', role, csrf_token: 'csrf-u05', idle_seconds: 3600,
      idle_expires_at: Date.now() / 1000 + 3600, absolute_expires_at: Date.now() / 1000 + 7200,
    } } })
    : route.fulfill({ status: 401, json: { error: { code: 'not_authenticated', message: '请先登录。' } } }))
  await page.route('**/api/v1/system/config', route => route.fulfill({ json: { data: { app_version: '0.1.0', environment: team ? 'production' : 'development', roles: [] } } }))
  await page.route('**/api/v1/guidance/**', route => route.fulfill({ json: { data: { page: 'workspace', items: [], glossary: [] } } }))
  await page.route('**/api/v1/hosted-agents/connection', route => route.fulfill({ json: { data: { configured: false, operators: [] } } }))
  await page.route('**/api/v1/external-agents', route => route.fulfill({ json: { data: { role, calls_enabled: true, self_service_enabled: true, items: [] } } }))
  await page.route('**/api/v1/workbench/overview', route => route.fulfill({ json: { data: {
    identity: { username: 'u05-control', role },
    counts: { runs: 0, run_statuses: {}, development_cases: 0, targets: 0 },
    executor: { paid_calls_enabled: false, worker_liveness: 'not_probed', concurrency: 1, observed_gateway_modes: [] },
    versions: { items: [], has_more: false, next_cursor: null, current_config_hash: 'a'.repeat(64) },
  } } }))
  return { writes, errors }
}

test('对象与版本 has a separate sidebar and quick navigation entry', async ({ page }, testInfo) => {
  const state = await stub(page)
  await page.setViewportSize({ width: 1440, height: 900 })
  await page.goto('/workspace')
  const sidebar = page.getByRole('navigation', { name: '主导航', exact: true })
  const versions = sidebar.getByRole('link', { name: '对象与版本', exact: true })
  const management = sidebar.getByRole('link', { name: 'Agent 管理', exact: true })
  await expect(management).toBeVisible()
  await expect(versions).toBeVisible()
  await expect(page.getByRole('link', { name: '运行离线演示', exact: true })).toBeVisible()
  await expect(page.locator('.sidebar-footer-label')).toHaveText(team ? '团队云端' : '本地开发环境')

  await management.click()
  await expect(page).toHaveURL(/\/external-agents$/)
  const tabs = page.getByRole('navigation', { name: 'Agent 管理页面', exact: true })
  await expect(tabs.getByRole('link')).toHaveText(['外部接入', '自建 Agent'])
  await expect(tabs).toHaveCSS('border-radius', '13px')
  expect(await tabs.evaluate(nav => {
    const header = nav.closest('header')
    const title = header?.querySelector('h1')
    if (!header || !title) return false
    const tabBounds = nav.getBoundingClientRect()
    const titleBounds = title.getBoundingClientRect()
    const center = (bounds: DOMRect) => bounds.top + bounds.height / 2
    const rightInset = header.getBoundingClientRect().right - tabBounds.right
    return Math.abs(center(tabBounds) - center(titleBounds)) < 2
      && tabBounds.left > titleBounds.right && rightInset > 0 && rightInset < 28
  })).toBe(true)
  await page.screenshot({ path: testInfo.outputPath('agent-management-desktop.png'), animations: 'disabled' })

  await versions.click()
  await expect(page).toHaveURL(/\/targets$/)
  await expect(page.getByRole('heading', { name: '对象与版本', level: 1, exact: true })).toBeVisible()
  await expect(versions).toHaveAttribute('aria-current', 'page')
  await expect(management).not.toHaveAttribute('aria-current', 'page')
  await expect(page.getByRole('banner', { name: '顶部工具栏' }).getByText('对象与版本', { exact: true })).toBeVisible()
  await expect(tabs).toHaveCount(0)
  await page.screenshot({ path: testInfo.outputPath('targets-desktop.png'), animations: 'disabled' })

  await page.keyboard.press('Control+k')
  const quick = page.getByRole('dialog', { name: '快速跳转', exact: true })
  await quick.getByRole('textbox', { name: '搜索页面' }).fill('Agent 管理')
  await expect(quick.getByRole('button', { name: /^外部接入/ })).toBeVisible()
  await quick.getByRole('textbox', { name: '搜索页面' }).fill('对象与版本')
  await expect(quick.getByRole('button', { name: /^对象与版本/ })).toHaveCount(1)
  await quick.getByRole('textbox', { name: '搜索页面' }).press('Enter')
  await expect(quick).not.toBeVisible()
  await expect(page).toHaveURL(/\/targets$/)

  await management.click()
  await page.emulateMedia({ colorScheme: 'dark', reducedMotion: 'reduce' })
  await page.setViewportSize({ width: 320, height: 760 })
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark')
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBe(320)
  expect(await tabs.getByRole('link').evaluateAll(links => new Set(links.map(link => link.getBoundingClientRect().top)).size)).toBe(1)
  expect(await tabs.getByRole('link').evaluateAll(links => links.every(link => link.getBoundingClientRect().height >= 44))).toBe(true)
  await tabs.screenshot({ path: testInfo.outputPath('agent-nav-phone.png'), animations: 'disabled' })
  await page.getByRole('button', { name: '打开导航', exact: true }).click()
  await versions.click()
  await expect(page).toHaveURL(/\/targets$/)
  await expect(page.getByRole('heading', { name: '对象与版本', level: 1, exact: true })).toBeVisible()
  expect(state.writes).toEqual([])
  expect(state.errors).toEqual([])
})

for (const role of ['user', 'reviewer', 'admin']) test(`U05: ${role} sees permitted management sections and the version deep link`, async ({ page }) => {
  const state = await stub(page, true, role)
  await page.route('**/api/v1/workbench/version-registration/targets', route => route.fulfill({ json: {
    data: { items: [{ id: 1, name: '场地预约实验对象', adapter_type: 'langgraph_booking' }] },
  } }))
  await page.goto('/agents')
  await expect(page).toHaveURL(/\/external-agents$/)
  const sections = page.getByRole('navigation', { name: 'Agent 管理页面', exact: true })
  await expect(sections.getByRole('link')).toHaveText(role === 'reviewer'
    ? ['外部接入'] : ['外部接入', '自建 Agent'])
  await expect(sections.getByRole('link', { name: '外部接入', exact: true })).toHaveAttribute('aria-current', 'page')
  const versions = page.getByRole('navigation', { name: '主导航', exact: true }).getByRole('link', { name: '对象与版本', exact: true })
  await versions.press('Enter')
  await expect(page).toHaveURL(/\/targets$/)
  await expect(page.getByRole('heading', { name: '当前源码登记', exact: true })).toHaveCount(role === 'admin' ? 1 : 0)
  await page.goto('/TARGETS/')
  await expect(page.getByRole('heading', { name: '对象与版本', level: 1, exact: true })).toBeVisible()
  await expect(versions).toHaveAttribute('aria-current', 'page')
  if (role !== 'user') {
    await page.getByRole('button', { name: '打开页面使用指引', exact: true }).click()
    const guide = page.getByRole('dialog', { name: '页面使用指引', exact: true })
    await expect(guide.getByRole('heading', { name: '对象与版本', exact: true })).toBeVisible()
    await page.keyboard.press('Escape')
  }
  if (role === 'reviewer') {
    await page.getByRole('button', { name: '快速跳转页面', exact: true }).click()
    const quick = page.getByRole('dialog', { name: '快速跳转', exact: true })
    await quick.getByRole('textbox', { name: '搜索页面' }).fill('Agent 管理')
    await expect(quick.getByRole('button', { name: /^自建 Agent/ })).toHaveCount(0)
    await page.goto('/hosted-agents')
    await expect(page.getByRole('heading', { name: '当前账号无权访问此页面' })).toBeVisible()
  }
  expect(state.writes).toEqual([])
  expect(state.errors).toEqual([])
})

for (const intervene of [false, true]) test(`U05: ${intervene ? 'manual scroll cancels' : 'back restores'} a delayed use-case list`, async ({ page }) => {
  const state = await stub(page)
  await page.clock.install()
  const items = Array.from({ length: 20 }, (_, index) => ({
    id: index + 1, case_key: `U05-CASE-${index + 1}`, revision: 1,
    category: 'normal', split: 'dev', review_status: 'approved', default_knowledge_compatible: true,
    knowledge_profile: 'base', adapter_type: 'langgraph_booking', runnable: true, turns: 2,
    guidance: { title: `滚动恢复用例 ${index + 1}`, status: 'available' },
  }))
  let reads = 0, releaseCases!: () => void
  const pendingCases = new Promise<void>(resolve => { releaseCases = resolve })
  await page.route('**/api/v1/workbench/cases?**', async route => {
    reads++
    if (reads === 2) await pendingCases
    return route.fulfill({ json: { data: { items, has_more: false, next_cursor: null } } })
  })
  await page.setViewportSize({ width: 1280, height: 600 })
  await page.goto('/library')
  const table = page.getByRole('table', { name: '开发用例', exact: true })
  await expect(table.getByRole('row')).toHaveCount(21)
  await page.evaluate(() => window.scrollTo(0, 900))
  await expect.poll(() => page.evaluate(() => Math.round(scrollY))).toBe(900)

  await page.getByRole('navigation', { name: '主导航', exact: true }).getByRole('link', { name: '测试工作台', exact: true }).click()
  await expect(page).toHaveURL(/\/workbench$/)
  await expect.poll(() => page.evaluate(() => Math.round(scrollY))).toBe(0)

  try {
    await page.goBack()
    await expect(page).toHaveURL(/\/library$/)
    await expect.poll(() => reads).toBe(2)
    await expect(table).toHaveCount(0)
    expect(await page.evaluate(() => document.documentElement.scrollHeight - innerHeight)).toBeLessThan(900)
    if (intervene) await page.mouse.wheel(0, 80)
    else await page.clock.runFor(3500)
  } finally {
    releaseCases()
  }
  await expect(table.getByRole('row')).toHaveCount(21)
  if (intervene) await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))))
  await expect.poll(() => page.evaluate(() => Math.round(scrollY))).toBe(intervene ? 0 : 900)
  await page.goForward()
  await expect(page).toHaveURL(/\/workbench$/)
  await expect.poll(() => page.evaluate(() => Math.round(scrollY))).toBe(0)
  expect(state.writes).toEqual([])
  expect(state.errors).toEqual([])
})

test('U05: a report refreshing the same URL keeps the pending history restoration', async ({ page }) => {
  const state = await stub(page)
  const run = '54545454-4444-4444-8444-111111111111'
  const executions = Array.from({ length: 16 }, (_, index) => ({
    execution_id: `control-${index + 1}`, case_key: `U05-REPORT-${index + 1}`, status: 'passed',
    attempt: 1, repeat_no: 1, gateway_mode: 'offline_test_double', assertions: [],
    evidence_integrity: { complete: true, issues: [], errors: [] },
  }))
  let reads = 0, releaseReport!: () => void
  const pendingReport = new Promise<void>(resolve => { releaseReport = resolve })
  await page.route('**/api/v1/reports/runs/' + run, async route => {
    if (++reads === 2) await pendingReport
    return route.fulfill({ json: { data: {
      run: { run_id: run, status: 'completed' }, executions, defects: [], knowledge: [],
      source_event_count: 16,
      statistics: { planned_executions: 16, unique_cases: 16, attempts_including_recovery: 16 },
    } } })
  })
  await page.setViewportSize({ width: 1280, height: 600 })
  await page.goto('/reports?run=' + run)
  const table = page.getByRole('table', { name: '报告执行记录', exact: true })
  await expect(table.getByRole('row')).toHaveCount(17)
  await page.evaluate(() => window.scrollTo(0, 900))
  await expect.poll(() => page.evaluate(() => Math.round(scrollY))).toBe(900)
  await page.getByRole('navigation', { name: '主导航', exact: true }).getByRole('link', { name: '测试工作台', exact: true }).click()
  await expect(page).toHaveURL(/\/workbench$/)

  try {
    await page.goBack()
    await expect(page).toHaveURL('/reports?run=' + run)
    await expect.poll(() => reads).toBe(2)
    await expect(table).toHaveCount(0)
  } finally {
    releaseReport()
  }
  await expect(table.getByRole('row')).toHaveCount(17)
  await expect.poll(() => page.evaluate(() => Math.round(scrollY))).toBe(900)
  await page.getByRole('tab', { name: '运行报告', exact: true }).dispatchEvent('click')
  await expect(page).toHaveURL(/tab=report/)
  await expect.poll(() => page.evaluate(() => Math.round(scrollY))).toBe(900)
  expect(state.writes).toEqual([])
  expect(state.errors).toEqual([])
})

test('U05: guidance focuses the Worker section and back restores where the user left it', async ({ page }) => {
  const state = await stub(page)
  const checked = new Date().toISOString(), expires = new Date(Date.now() + 60_000).toISOString()
  await page.route('**/api/v1/health', route => route.fulfill({ json: { request_id: 'u05-health', data: { status: 'ok', checked_at: checked, checks: [] } } }))
  await page.route('**/api/v1/system/readiness', route => route.fulfill({ json: { request_id: 'u05-readiness', data: {
    checked_at: checked, expires_at: expires, checks: [],
    operations: Array.from({ length: 8 }, (_, index) => ({
      id: `operation-${index}`, label: `受控就绪项 ${index + 1}`, status: 'blocked',
      required_checks: [], blockers: [], note: '测试环境检查', destination: '/workbench',
    })),
  } } }))
  await page.setViewportSize({ width: 1024, height: 480 })
  await page.goto('/runs')
  await page.getByRole('button', { name: '打开页面使用指引', exact: true }).click()
  const guide = page.getByRole('dialog', { name: '页面使用指引', exact: true })
  await guide.getByRole('tab', { name: '下一步', exact: true }).click()
  await guide.getByRole('button', { name: '查看Worker与调度器检查', exact: true }).click()
  await expect(page).toHaveURL(/\/environment#worker-operations$/)
  const worker = page.getByRole('region', { name: 'Worker日常使用', exact: true })
  await expect(worker).toBeFocused()
  await expect(worker.getByRole('heading', { name: 'Worker 与 Dispatcher' })).toBeInViewport()
  await expect(page.locator('.operation-list').getByText('受控就绪项 8', { exact: true })).toBeVisible()
  await page.evaluate(() => window.scrollTo(0, document.documentElement.scrollHeight))
  const before = await page.evaluate(() => Math.round(scrollY))
  expect(before).toBeGreaterThan(280)

  // Playwright's pointer click can scroll the sidebar item into view before navigating.
  await page.getByRole('navigation', { name: '主导航', exact: true }).getByRole('link', { name: '测试工作台', exact: true }).dispatchEvent('click')
  await expect(page).toHaveURL(/\/runs$/)
  await page.goBack()
  await expect(page).toHaveURL(/\/environment#worker-operations$/)
  await expect.poll(() => page.evaluate(() => Math.round(scrollY))).toBe(before)
  await expect(worker).not.toBeFocused()
  expect(state.writes).toEqual([])
  expect(state.errors).toEqual([])
})

test('U05: a delayed run snapshot preserves and focuses the execution-controls anchor', async ({ page }) => {
  const state = await stub(page)
  const run = '45454545-4444-4444-8444-111111111111'
  const cursor = `v1:${run}:0:0`
  let releaseSnapshot!: () => void
  const pendingSnapshot = new Promise<void>(resolve => { releaseSnapshot = resolve })
  await page.route(`**/api/v1/runs/${run}/**`, async route => {
    const path = new URL(route.request().url()).pathname
    if (path.endsWith('/snapshot')) {
      await pendingSnapshot
      return route.fulfill({ json: { data: {
        run_id: run, status: 'completed', cursor, tail_cursor: cursor, event_count: 0,
        manifest: { adapter_type: 'langgraph_booking', target_version_id: 31 },
        budget: {}, summary: {}, executions: [], pending_model_observations: 0,
      } } })
    }
    if (path.endsWith('/stream')) return route.fulfill({ contentType: 'text/event-stream', body: 'event: stream.end\ndata: {}\n\n' })
    return route.fulfill({ json: { data: { items: [], next_cursor: cursor, has_more: false, high_watermark: 0, run_status: 'completed' } } })
  })
  const url = `/runs/${run}?view=trace#execution-controls`
  await page.setViewportSize({ width: 390, height: 680 })
  try {
    await page.goto(url)
    await expect(page.locator('#execution-controls')).toHaveCount(0)
  } finally {
    releaseSnapshot()
  }
  const controls = page.locator('#execution-controls')
  await expect(controls).toBeFocused()
  await expect(page).toHaveURL(url)
  const box = await controls.boundingBox()
  const toolbar = await page.getByRole('banner', { name: '顶部工具栏' }).boundingBox()
  expect(box && toolbar && box.y >= toolbar.y + toolbar.height).toBe(true)
  expect(state.writes).toEqual([])
  expect(state.errors).toEqual([])
})

test('U05: sign-in respects the deployment mode and the offline demo makes no API requests', async ({ page }) => {
  const state = await stub(page, false)
  await page.goto('/workspace')
  const demo = page.getByRole('link', { name: '运行离线演示' })
  await expect(page.getByRole('button', { name: '登录平台', exact: true })).toBeVisible()
  if (team) {
    await expect(demo).toHaveCount(0)
  } else {
    await expect(demo).toBeVisible()
  }
  let apiAfterClick = 0
  page.on('request', request => { if (request.url().includes('/api/')) apiAfterClick++ })
  if (team) await page.goto('/offline-demo')
  else await demo.click()
  await expect(page).toHaveURL(/\/offline-demo$/)
  await expect(page.locator('.offline-mode')).toBeVisible()
  expect(apiAfterClick).toBe(0)
  const restoring = page.waitForRequest('**/api/v1/auth/session')
  await page.getByRole('link', { name: '返回平台', exact: true }).click()
  await restoring
  await expect(page.getByRole('button', { name: '登录平台', exact: true })).toBeVisible()
  if (team) await expect(demo).toHaveCount(0)
  expect(state.writes).toEqual([])
  expect(state.errors).toEqual([])
})

test('section links resume the last permitted subpage without reopening one-off actions', async ({ page }) => {
  const state = await stub(page)
  const nav = page.getByRole('navigation', { name: '主导航', exact: true })
  const go = async (name: string) => {
    const link = nav.getByRole('link', { name, exact: true })
    await link.click()
    await expect(link).toHaveAttribute('aria-current', 'page')
  }
  await page.route('**/api/v1/hosted-agents', route => route.fulfill({ json: { data: {
    connection: { connected: false, provider: 'deepseek', models: [] }, operators: [], vault_ready: false, versions: [],
  } } }))
  await page.goto('/hosted-agents')
  await go('开发用例库')
  await go('Agent 管理')
  await expect(page).toHaveURL(/\/hosted-agents$/)
  await page.getByRole('link', { name: '外部接入', exact: true }).click()
  await expect(page).toHaveURL('/external-agents')
  await go('开发用例库')
  await go('Agent 管理')
  await expect(page).toHaveURL(/\/external-agents$/)
  await page.goto('/reports/research?section=retrieval')
  await go('测试工作台')
  await page.keyboard.press('Control+k')
  const search = page.getByRole('textbox', { name: '搜索页面' })
  await search.fill('缺陷与报告')
  await search.press('Enter')
  await expect(page).toHaveURL('/reports/research?section=retrieval')
  await page.goBack()
  await expect(page).toHaveURL('/workbench')
  await page.goForward()
  await expect(page).toHaveURL('/reports/research?section=retrieval')
  await page.route('**/workbench/runs/example/reproduction', route => route.fulfill({
    status: 404, json: { error: { message: '找不到来源运行' } },
  }))
  await page.goto('/workbench?source=example&action=copy&pair=1')
  const wizard = page.getByRole('dialog')
  await wizard.getByRole('button', { name: '关闭', exact: true }).click()
  await go('开发用例库')
  await go('测试工作台')
  await expect(page).toHaveURL('/workbench')
  await expect(wizard).toHaveCount(0)
  expect(state.writes).toEqual([])
  expect(state.errors).toEqual([])
})

test('touch navigation returns to the last Agent test page', async ({ browser }) => {
  const page = await browser.newPage({ viewport: { width: 390, height: 844 }, hasTouch: true, reducedMotion: 'reduce' })
  const state = await stub(page)
  await page.goto('/interactive/external?service=demo&replay=once')
  for (const name of ['对象与版本', 'Agent 测试']) {
    await page.getByRole('button', { name: '打开导航', exact: true }).tap()
    await page.getByRole('navigation', { name: '主导航' }).getByRole('link', { name, exact: true }).tap()
    await expect(page.getByRole('button', { name: '关闭导航' })).toBeHidden()
  }
  await expect(page).toHaveURL('/interactive/external?service=demo')
  expect(state.writes).toEqual([])
  expect(state.errors).toEqual([])
  await page.close()
})

test('section return restores a filtered second page and waits for the list before scrolling', async ({ page }) => {
  const state = await stub(page)
  const nav = page.getByRole('navigation', { name: '主导航', exact: true })
  const requests: string[] = []
  let release = () => {}
  const hold = new Promise<void>(resolve => { release = resolve })
  await page.route('**/workbench/cases?*', async route => {
    const url = new URL(route.request().url())
    const second = url.searchParams.get('cursor') === '20'
    requests.push(url.search)
    if (requests.length === 4) await hold
    const items = Array.from({ length: 20 }, (_, i) => ({
      id: i + (second ? 21 : 1), case_key: 'N-' + i, revision: 1, category: 'normal', split: 'dev',
      default_knowledge_compatible: true, knowledge_profile: 'base', adapter_type: 'langgraph_booking',
      runnable: true, turns: 1, guidance: { title: '筛选用例' + i, status: 'available' },
    }))
    await route.fulfill({ json: { data: { items, has_more: !second, next_cursor: second ? null : 20 } } })
  })
  await page.setViewportSize({ width: 1440, height: 600 })
  await page.goto('/library')
  const search = page.getByRole('textbox', { name: '搜索用例编号' })
  await expect(page.getByText(/第 1 页/)).toBeVisible()
  await search.fill('N-')
  await search.press('Enter')
  await expect.poll(() => requests.length).toBe(2)
  await page.getByRole('button', { name: '下一页' }).click()
  await expect(page.getByText(/第 2 页/)).toBeVisible()
  await page.evaluate(() => window.scrollTo(0, 720))
  await nav.getByRole('link', { name: '测试工作台' }).click()
  await expect(page.getByRole('textbox', { name: '搜索运行标识' })).toHaveValue('')
  await nav.getByRole('link', { name: '开发用例库' }).press('Enter')
  try {
    await expect(search).toHaveValue('N-')
    await expect.poll(() => requests.length).toBe(4)
    expect(requests[3]).toEqual(requests[2])
  } finally { release() }
  await expect(page.getByText(/第 2 页/)).toBeVisible()
  await expect.poll(() => page.evaluate(() => Math.round(scrollY))).toBe(720)
  expect(state.errors).toEqual([])
})

test('logout clears all section links even when the next user has the same role', async ({ page }) => {
  await stub(page)
  await page.route('**/auth/logout', r => r.fulfill({ json: { data: {} } }))
  await page.route('**/auth/login', r => r.fulfill({ json: { data: {
    user_id: 2, username: 'second', role: 'operator', csrf_token: 'new-token', idle_seconds: 3600,
    idle_expires_at: Date.now() / 1000 + 3600, absolute_expires_at: Date.now() / 1000 + 7200,
  } } }))
  await page.goto('/reports/research?section=receipts')
  const nav = page.getByRole('navigation', { name: '主导航', exact: true })
  await nav.getByRole('link', { name: '测试工作台' }).click()
  const reports = nav.getByRole('link', { name: '缺陷与报告' })
  await expect(reports).toHaveAttribute('href', '/reports/research?section=receipts')
  await page.getByRole('button', { name: '退出 / 切换账号' }).click()
  await page.locator('#platform-username').fill('second')
  await page.locator('#platform-password').fill('offline-control')
  await page.locator('.sign-in-submit').click()
  await expect(reports).toHaveAttribute('href', '/reports')
})
