import { expect, test } from '@playwright/test'
import { readFile } from 'node:fs/promises'
import { pathToFileURL } from 'node:url'

test('switches evidence cases while offline, resetting findings and progress', async ({ page, context }) => {
  const api: string[] = []
  page.on('request', req => { if (new URL(req.url()).pathname.startsWith('/api/')) api.push(req.url()) })
  await page.goto('/offline-demo?case=refund')
  const picker = page.getByRole('navigation', { name: '选择回放案例' })
  const steps = page.getByRole('navigation', { name: '回放步骤' })
  const active = picker.locator('[aria-current="page"]')
  await expect(active).toHaveText('模拟退款')
  await context.setOffline(true)
  for (const [name, stepCount, proof] of [
    ['模拟退款', 4, 'refund.original_request'], ['自建助手', 3, '聚类覆盖'],
    ['外部接入', 3, '检索与工具记录'], ['多轮改口', 3, '实际人数'], ['评价校准', 3, '复核表单截图']
  ] as const) {
    await picker.getByRole('link', { name }).press('Enter')
    await expect(active).toHaveText(name)
    await expect(steps.getByRole('button')).toHaveCount(stepCount)
    for (let index = 0; index < stepCount; index++) {
      await expect(steps.getByRole('button').nth(index)).toHaveAttribute('aria-current', 'step')
      const toggle = page.getByRole('button', { name: '查看团队分析' })
      await expect(toggle).toHaveAttribute('aria-expanded', 'false')
      await toggle.click()
      await expect(page.locator('#case-finding')).toBeVisible()
      if (index < stepCount - 1) await page.getByRole('button', { name: '下一步' }).click()
    }
    await expect(page.getByText(proof, { exact: true })).toBeVisible()
  }
  await picker.getByRole('link', { name: '场地预约' }).click()
  await expect(page.getByRole('heading', { name: '追查丢失的预约回执' })).toBeVisible()
  await page.goBack()
  await expect(active).toHaveText('评价校准')
  await expect(page.getByText('订单 O301 到哪了？')).toBeVisible()
  expect(api).toEqual([])
})

test('replays both sides through five steps and opens the exported report fully offline', async ({ page, context }, testInfo) => {
  await page.route('**/api/v1/**', route => route.abort())
  await page.goto('/offline-demo')
  await expect(page).toHaveURL(/\/offline-demo$/)
  await expect(page.getByRole('heading', { name: '追查丢失的预约回执' })).toBeVisible()
  await context.setOffline(true)

  const notes = page.getByRole('region', { name: '用例与预期' })
  await expect(notes.getByText('2026-11-08 14:00–15:00')).toBeVisible()
  await expect(notes.getByText('确认', { exact: true })).toBeVisible()
  await notes.getByText('查看两组条件与规则版本').click()
  await expect(notes.getByText('仅故障组启用 F04', { exact: true })).toBeVisible()

  const next = page.getByRole('button', { name: '下一步' })
  await next.click()
  const normal = page.locator('[data-side="normal"]')
  const fault = page.locator('[data-side="fault"]')
  await expect(page.getByRole('heading', { name: '草稿与确认' })).toBeFocused()
  await expect(normal.getByText(/待确认草稿（尚未提交/)).toBeVisible()
  await expect(fault.getByText('0 → 0 笔')).toBeVisible()
  await fault.getByText('查看确认绑定与草稿 ID').click()
  await expect(fault.getByText(/"decision": "confirm"/)).toBeVisible()
  await fault.getByText('检索预约规则', { exact: false }).click()
  await expect(fault.getByText(/"query": "场地预约 时段 人数容量 规则"/).first()).toBeVisible()

  await next.click()
  await expect(normal.getByText('提交成功', { exact: true })).toBeVisible()
  await expect(fault.getByText('504 · 状态未知')).toBeVisible()
  await expect(normal.getByText('0 → 1 笔')).toBeVisible()
  await expect(fault.getByText('0 → 1 笔')).toBeVisible()
  await fault.getByText('提交预约 · 原始回执').click()
  await expect(fault.getByText(/"http_status": 504/)).toBeVisible()
  await expect(fault.locator('details[open]').getByText(/"commit_state": "committed"/)).toBeVisible()

  await next.click()
  await expect(fault.getByText('三处请求键一致')).toBeVisible()
  const proofKeys = await fault.locator('.offline-key-proof code').allTextContents()
  expect(proofKeys).toHaveLength(3)
  expect(new Set(proofKeys).size).toBe(1)
  await fault.getByText('查证原请求 · 原始回执').click()
  await expect(fault.getByText(/"code": "request_found"/).first()).toBeVisible()
  await expect(fault.getByText('本次调用的 SQL 前后快照')).toBeVisible()

  await next.click()
  await expect(page.getByRole('heading', { name: 'SQL 与判定' })).toBeFocused()
  await expect(fault.getByText('10 项通过 / 0 项不适用', { exact: false })).toBeVisible()
  await fault.getByText('业务字段逐项核对 · 6 / 6 一致').click()
  await expect(fault.getByRole('table', { name: '故障组业务字段核对' }).locator('tbody tr[data-match="true"]')).toHaveCount(6)
  const table = page.getByRole('table', { name: '断言差异' })
  await expect(table.locator('tbody tr')).toHaveCount(10)
  await page.getByRole('button', { name: '仅看差异' }).click()
  await expect(table.locator('tbody tr')).toHaveCount(2)
  const recovery = table.getByRole('row').filter({ hasText: '未知提交后的原键查证' })
  await recovery.getByText('未知提交后的原键查证', { exact: true }).click()
  await expect(recovery.getByText(/原请求查证与SQL事实一致/)).toBeVisible()
  await expect(recovery.getByText(/事件 #68.*事件 #77/)).toBeVisible()

  const htmlDownload = page.waitForEvent('download')
  await page.getByRole('button', { name: '导出 HTML 报告' }).click()
  const html = await htmlDownload
  expect(html.suggestedFilename()).toBe('AgentChaos-离线演示-T17N报告.html')
  const reportPath = testInfo.outputPath('offline-replay-report.html')
  await html.saveAs(reportPath)
  const reportPage = await context.newPage()
  const network: string[] = []
  reportPage.on('request', request => {
    if (/^https?:/.test(request.url())) network.push(request.url())
  })
  await reportPage.goto(pathToFileURL(reportPath).href)
  await expect(reportPage.getByRole('heading', { name: '追查丢失的预约回执' })).toBeVisible()
  await expect(reportPage.getByText('全部断言', { exact: true })).toBeVisible()
  await reportPage.locator('#commit article').nth(1).getByText('提交预约 · 事件 #68').click()
  await expect(reportPage.getByText(/"http_status": 504/)).toBeVisible()
  await reportPage.locator('#verdict article').nth(1).getByText('业务字段逐项核对', { exact: true }).click()
  await expect(reportPage.locator('#verdict article').nth(1).getByText('一致', { exact: true })).toHaveCount(6)
  await expect(reportPage.getByText(/原始成对对照 SHA-256/)).toBeVisible()
  await expect(reportPage.getByText(/运行清单内容 SHA-256/)).toHaveCount(2)
  expect(network).toEqual([])

  const mdDownload = page.waitForEvent('download')
  await page.getByRole('button', { name: '导出 Markdown 报告' }).click()
  const md = await mdDownload
  expect(md.suggestedFilename()).toBe('AgentChaos-离线演示-T17N报告.md')
  const report = await readFile(await md.path(), 'utf8')
  expect(report).toContain('本次模型调用 0，业务写入 0')
  expect(report).toContain('| 未知提交后的原键查证 | 不适用 | 通过 |')
  expect(report).toContain('"http_status": 504')
  expect(report).toContain('"code": "request_found"')
  expect(report).toContain(proofKeys[0])
  expect(report.match(/有效预约 0 → 1 笔/g)).toHaveLength(2)
})

test('direct offline route makes no API requests and all steps fit a narrow screen', async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 740 })
  await page.emulateMedia({ colorScheme: 'dark', reducedMotion: 'reduce' })
  const requests: string[] = []
  page.on('request', request => {
    if (new URL(request.url()).pathname.startsWith('/api/')) requests.push(request.url())
  })
  await page.route('**/api/v1/**', route => route.abort())
  await page.goto('/offline-demo')
  await expect(page.getByRole('heading', { name: '追查丢失的预约回执' })).toBeVisible()
  for (const name of ['深色模式', '返回平台', 'AgentChaos']) {
    const target = page.getByRole(name === '深色模式' ? 'button' : 'link', { name, exact: true })
    const size = await target.boundingBox()
    expect(size?.width).toBeGreaterThanOrEqual(44)
    expect(size?.height).toBeGreaterThanOrEqual(44)
  }
  const steps = page.getByRole('navigation', { name: '回放步骤' })
  for (const name of ['用例与预期', '草稿与确认', '提交与故障', '原请求查证', 'SQL 与判定']) {
    const tab = steps.getByRole('button', { name })
    await tab.focus()
    await page.keyboard.press('Enter')
    await expect(tab).toHaveAttribute('aria-current', 'step')
    await expect(page.getByRole('heading', { name, exact: true })).toBeFocused()
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(320)
  }
  await steps.getByRole('button', { name: '提交与故障' }).click()
  const normal = page.locator('[data-side="normal"]')
  await normal.getByText('提交预约 · 原始回执').focus()
  await page.keyboard.press('Enter')
  await expect(normal.getByText(/"booking_confirmed"/).first()).toBeVisible()
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(320)
  expect(requests).toEqual([])
})

test('opening the replay from the workspace stops the pending home refresh', async ({ page }) => {
  let releaseOverview!: () => void
  const holding = new Promise<void>(resolve => { releaseOverview = resolve })
  const requests: string[] = []
  const until = Math.floor(Date.now() / 1000) + 3600
  await page.route('**/api/v1/**', async route => {
    const path = new URL(route.request().url()).pathname
    requests.push(path)
    if (path === '/api/v1/auth/session') return route.fulfill({ json: { data: {
      user_id: 90, username: 'offline-reviewer', role: 'operator', csrf_token: 'offline-csrf',
      idle_expires_at: until, absolute_expires_at: until, idle_seconds: 3600,
    } } })
    if (path === '/api/v1/workbench/overview') await holding
    return route.fulfill({ json: { data: { items: [] } } })
  })
  const overview = page.waitForRequest('**/api/v1/workbench/overview')
  await page.goto('/workspace')
  await overview
  try {
    await page.getByRole('link', { name: '运行离线演示' }).click()
    await expect(page.getByRole('heading', { name: '追查丢失的预约回执' })).toBeVisible()
  } finally {
    releaseOverview()
  }
  await page.waitForLoadState('networkidle')
  expect(requests).not.toContain('/api/v1/workbench/runs')
})
