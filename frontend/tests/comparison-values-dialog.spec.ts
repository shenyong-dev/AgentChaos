import { test, expect, type Page } from '@playwright/test'

const enabled = process.env.AC_COMPARISON_DIALOG_UI === '1'
const left = '11111111-1111-4111-8111-111111111111', right = '22222222-2222-4222-8222-222222222222'
const pairs = [1, 2].map(repeat_no => ({
  case_key: 'T13-B003', repeat_no, left_execution: 'left-' + repeat_no, right_execution: 'right-' + repeat_no,
  left_rule: 'passed', right_rule: 'failed',
}))
test.beforeEach(() => test.skip(!enabled, 'Explicit offline comparison transport controls'))
async function setup(page: Page, mode = 'version') {
  const writes: string[] = []
  const checks = [
    { condition: 'limits', status: 'mismatch', left: { concurrency: 1, details: Array.from({ length: 150 }, (_, i) => ({ step: i, value: '原始长值'.repeat(30) })) }, right: { concurrency: 2, literal: '<img src=x onerror=alert(1)>' } },
    { condition: 'knowledge', status: 'missing', left: null, right: 0 },
  ]
  await page.route('**/api/v1/**', r => {
    const path = new URL(r.request().url()).pathname, reply = (data: unknown) => r.fulfill({ json: { data } })
    if (r.request().method() !== 'GET') { writes.push(path); return r.abort() }
    if (path.endsWith('/auth/session')) return reply({ user_id: 1, username: 'explicit-ui-user', role: 'operator', csrf_token: 'explicit-ui-csrf', idle_expires_at: Date.now() / 1000 + 3600, absolute_expires_at: Date.now() / 1000 + 7200, idle_seconds: 3600 })
    if (path.endsWith('/workbench/runs')) return reply({ items: [left, right].map(run_id => ({ run_id, status: 'completed', target_version_id: 1 })), has_more: false, next_cursor: null })
    if (path.endsWith('/workbench/versions') || path.endsWith('/defects')) return reply({ items: [], has_more: false, next_cursor: null })
    if (path.includes('/reports/runs/')) return r.fulfill({ status: 409, json: { error: { message: '明确离线传输控制，仅验证比较弹窗。' } } })
    if (path.endsWith('/reports/compare')) return reply({ left_run: left, right_run: right, conditions_match: false, checks, left_statistics: { reliability: { numerator: 1, denominator: 1 } }, right_statistics: { reliability: { numerator: 0, denominator: 1 } }, paired_executions: pairs })
    if (path.endsWith('/reports/fault-compare')) return reply({ normal_run: left, fault_run: right, conditions_match: false, checks, pairs: [], boundary: '明确离线传输控制，不代表模型质量。', summary: { complete: 0, paired: 0, triggered: 0, unpaired: 0, outcomes: {} } })
    return r.abort()
  })
  await page.goto(`/reports?tab=compare&mode=${mode}&run=${left}&peer=${right}`)
  await page.getByRole('button', { name: '核对比较条件', exact: true }).click()
  return { writes, checks }
}

function evidence(run: string) {
  const failed = run === right
  const status = failed ? 'failed' : 'passed'
  return { run: { run_id: run }, executions: pairs.map(pair => ({
    ...pair, execution_id: failed ? pair.right_execution : pair.left_execution, status, attempt: 1,
    evidence_integrity: { complete: true, issues: [], errors: [] }, before: [], after: [],
    assertions: [{ id: 1, evaluator_kind: 'rule', evaluator_version: 'v1', verdict: status, metric: 'booking_count',
      expected: 1, actual: { value: failed ? 0 : 1 }, reason: '判定记录 ' + pair.repeat_no + status, evidence_refs: [] }],
  })) }
}

test('原位查看同轮两侧证据，关闭恢复焦点，完整链路指向所选执行', async ({ page }) => {
  const { writes } = await setup(page)
  const initial = page.url()
  await page.route('**/reports/runs/*', route => route.fulfill({ json: {
    data: evidence(route.request().url().endsWith(left) ? left : right),
  } }))
  const button = page.getByRole('button', { name: '右侧证据', exact: true }).nth(1)
  await button.press('Enter')
  const dialog = page.getByRole('dialog', { name: '执行证据', exact: true })
  await expect(dialog).toContainText('判定记录 2failed')
  await expect(dialog).not.toContainText('判定记录 1failed')
  await expect(dialog.getByText('0', { exact: true })).toBeVisible()
  await dialog.getByRole('button', { name: /左侧证据/ }).click()
  await expect(dialog).toContainText('判定记录 2passed')
  await expect(dialog.getByRole('link', { name: '查看完整链路' })).toHaveAttribute('href', `/runs/${left}?view=diagnosis&execution=left-2`)
  await page.keyboard.press('Escape')
  await expect(button).toBeFocused()
  expect(page.url()).toBe(initial)
  expect(writes).toEqual([])
})

test('拒绝错轮证据，重试后只显示当前侧，切换运行即关闭', async ({ page }) => {
  await setup(page)
  let reads = 0
  await page.route('**/reports/runs/*', route => {
    const data = evidence(right)
    if (++reads === 1) data.executions[0]!.repeat_no = 2
    return route.fulfill({ json: { data } })
  })
  await page.getByRole('button', { name: '右侧证据', exact: true }).first().click()
  const dialog = page.getByRole('dialog', { name: '执行证据', exact: true })
  await expect(dialog.getByRole('alert')).toContainText('证据与当前配对不一致')
  await expect(dialog).not.toContainText('判定记录')
  await dialog.getByRole('button', { name: '重试' }).click()
  await expect(dialog).toContainText('判定记录 1failed')
  await page.evaluate(() => { history.pushState({}, '', '/reports?tab=defects'); dispatchEvent(new PopStateEvent('popstate')) })
  await expect(dialog).toHaveCount(0)
})

test('比较后判定变化时先重新比较，避免展示矛盾的证据', async ({ page }) => {
  await setup(page)
  await page.route('**/reports/runs/*', route => {
    const data = evidence(right)
    data.executions[0]!.assertions[0]!.verdict = 'passed'
    return route.fulfill({ json: { data } })
  })
  await page.getByRole('button', { name: '右侧证据', exact: true }).first().click()
  const dialog = page.getByRole('dialog', { name: '执行证据', exact: true })
  await expect(dialog.getByRole('alert')).toContainText('当前规则判定与比较结果不一致')
  await expect(dialog).not.toContainText('判定记录')
  const reload = page.waitForResponse(response => response.url().includes('/reports/compare'))
  await dialog.getByRole('button', { name: '重新比较' }).click()
  await reload
  await expect(dialog).toHaveCount(0)
  await expect(page.getByRole('region', { name: '配对执行' })).toBeVisible()
})

test('手机端快速切换时不会显示上一次的迟到证据', async ({ browser, baseURL }) => {
  const page = await browser.newPage({ baseURL, hasTouch: true, reducedMotion: 'reduce', viewport: { width: 320, height: 680 } })
  try {
    const { writes } = await setup(page)
    let release!: () => void
    const pending = new Promise<void>(resolve => { release = resolve })
    await page.route('**/reports/runs/*', async route => {
      const delayed = route.request().url().endsWith(right)
      if (delayed) await pending
      await route.fulfill({ json: { data: evidence(delayed ? right : left) } })
    })
    const table = page.getByRole('region', { name: '配对执行' })
    const button = table.getByRole('button', { name: '右侧证据' }).first()
    await button.tap()
    const dialog = page.getByRole('dialog', { name: '执行证据', exact: true })
    await expect(dialog.getByRole('status')).toContainText('读取右侧')
    await dialog.getByRole('button', { name: /左侧证据/ }).tap()
    await expect(dialog).toContainText('判定记录 1passed')
    release()
    await dialog.getByText('执行前后业务快照').tap()
    await expect(dialog).not.toContainText('判定记录 1failed')
    expect(await dialog.evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true)
    await dialog.getByRole('button', { name: '关闭', exact: true }).tap()
    await expect(dialog).not.toBeVisible()
    expect(writes).toEqual([])
  } finally { await page.close() }
})
for (const [width, theme] of [[1440, 'light'], [390, 'dark']] as const) test(`modal comparison does not expand table, ${width} ${theme}`, async ({ page }, testInfo) => {
  await page.setViewportSize({ width, height: 900 })
  await page.addInitScript(t => localStorage.setItem('agentchaos.theme', t), theme)
  const { writes, checks } = await setup(page)
  const row = page.locator('tr').filter({ has: page.getByRole('button', { name: '查看执行限额实际值', exact: true }) })
  const button = row.getByRole('button')
  const before = await row.boundingBox(); expect(before).not.toBeNull()
  await button.focus(); await button.press('Enter')
  const dialog = page.getByRole('dialog', { name: '执行限额 · 实际值', exact: true })
  await expect(dialog).toBeVisible()
  await expect.poll(async () => (await dialog.boundingBox())?.y ?? -1).toBeGreaterThanOrEqual(0)
  await expect(dialog.getByRole('region', { name: '左侧运行', exact: true })).toContainText(left)
  await expect(dialog.getByRole('region', { name: '右侧运行', exact: true })).toContainText(right)
  const actual = dialog.getByLabel('左侧运行实际值', { exact: true })
  expect(JSON.parse(await actual.textContent() ?? '')).toEqual(checks[0]!.left)
  expect(JSON.parse(await dialog.getByLabel('右侧运行实际值').textContent() ?? '')).toEqual(checks[0]!.right)
  await expect(dialog.locator('img')).toHaveCount(0)
  expect((await row.boundingBox())!.height).toBe(before!.height)
  const box = await dialog.boundingBox(); expect(box!.width).toBeLessThanOrEqual(width)
  expect(box!.y).toBeGreaterThanOrEqual(0); expect(box!.y + box!.height).toBeLessThanOrEqual(901)
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  await actual.focus(); await actual.press('PageDown')
  await expect.poll(() => actual.evaluate(el => el.scrollTop)).toBeGreaterThan(0)
  await page.screenshot({ path: testInfo.outputPath(`modal-${width}.png`), animations: 'disabled' })
  await page.keyboard.press('Escape'); await expect(dialog).not.toBeVisible(); await expect(button).toBeFocused()
  expect((await row.boundingBox())!.height).toBe(before!.height)
  expect(writes).toEqual([])
})
test('null and zero stay distinct, close button returns focus', async ({ page }) => {
  const { writes } = await setup(page)
  const button = page.getByRole('button', { name: /查看.*knowledge.*实际值/ })
  await button.click()
  const dialog = page.getByRole('dialog')
  await expect(dialog.getByLabel('左侧运行实际值')).toHaveText('null')
  await expect(dialog.getByLabel('右侧运行实际值')).toHaveText('0')
  await dialog.getByRole('button', { name: '关闭', exact: true }).click()
  await expect(dialog).not.toBeVisible(); await expect(button).toBeFocused()
  expect(writes).toEqual([])
})
test('fault comparison shares modal with normal and fault labels', async ({ page }) => {
  const { writes } = await setup(page, 'fault')
  await page.getByText('比较条件与实际记录', { exact: true }).click()
  await page.getByRole('button', { name: '查看limits实际值', exact: true }).click()
  const dialog = page.getByRole('dialog', { name: 'limits · 实际值', exact: true })
  await expect(dialog.getByLabel('正常运行实际值')).toContainText('concurrency')
  await expect(dialog.getByLabel('故障运行实际值')).toContainText('concurrency')
  await expect(dialog.getByRole('region', { name: '正常运行', exact: true })).toContainText(left)
  expect(writes).toEqual([])
})
test('changing compared run removes old values and modal', async ({ page }) => {
  const { writes } = await setup(page)
  await page.getByRole('button', { name: '查看执行限额实际值', exact: true }).click()
  await expect(page.getByRole('dialog')).toBeVisible()
  await page.evaluate(() => { history.pushState({}, '', '/reports?tab=compare&run=33333333-3333-4333-8333-333333333333'); dispatchEvent(new PopStateEvent('popstate')) })
  await expect(page.getByRole('dialog')).toHaveCount(0)
  expect(writes).toEqual([])
})
