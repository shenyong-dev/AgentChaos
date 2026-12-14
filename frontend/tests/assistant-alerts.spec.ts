import { expect, test } from '@playwright/test'

test.use({ hasTouch: true, reducedMotion: 'reduce' })

test('助手提醒在平板旋转和全屏时保持操作对齐，支持收起、填入草稿和逐条忽略', async ({ page }) => {
  const alerts = [
    { id: '1', kind: 'run_failures', severity: 'danger', title: '最近运行 11111111 有 1/2 条未通过',
      detail: '可以让小狐狸聚合失败断言与轨迹定位根因，或前往证据页复查。', suggested_question: '分析这次运行', route: '/runs/11111111-1111-4111-8111-111111111111' },
    { id: '2', kind: 'waiting_input', severity: 'warning', title: '运行 22222222 有 1 条执行等待人工确认',
      detail: 'Agent 已暂停等待输入或确认，未处理前该执行将保持等待态。', suggested_question: '在哪里确认', route: '/runs/22222222-2222-4222-8222-222222222222' },
  ]
  const writes: string[] = []
  await page.route('**/api/v1/**', route => {
    const req = route.request()
    const path = new URL(req.url()).pathname
    const ok = (data: unknown) => route.fulfill({ json: { data, request_id: 'alerts' } })
    if (req.method() === 'POST' && path.includes('/copilot/')) writes.push(path)
    if (path.endsWith('/auth/session')) return ok({
      user_id: 1, username: 'demo_operator', role: 'operator', csrf_token: 'csrf', idle_seconds: 7200,
      idle_expires_at: Date.now() / 1000 + 7200, absolute_expires_at: Date.now() / 1000 + 14400,
    })
    if (path.endsWith('/copilot/alerts')) return ok({ items: alerts })
    if (path.endsWith('/copilot/access')) return ok({
      enabled: true, tasks_enabled: true, configuration: { config_hash: 'a'.repeat(64), model: 'deepseek-chat' },
      limits: { turn_calls: 6, session_calls: 12, session_microusd: 100000 }, budget: {},
    })
    return ok({ items: [], actions: [], allowed: [], selection: null })
  })
  await page.goto('/workspace')
  await page.getByRole('button', { name: '打开测试助手', exact: true }).tap()
  const panel = page.getByRole('dialog', { name: '平台测试助手' })
  const group = panel.getByRole('region', { name: '主动异常提醒' })
  const toggle = group.locator('summary')
  const rows = group.getByRole('article')
  await expect(rows).toHaveCount(2)
  await toggle.tap()
  await expect(rows.first()).toBeHidden()
  await toggle.press('Enter')
  await expect(rows.first()).toBeVisible()
  for (const [width, height] of [[1536, 864], [900, 1280], [768, 1024], [390, 844], [320, 700], [1280, 800]]) {
    await page.setViewportSize({ width, height })
    await expect.poll(() => group.evaluate(el => Array.from(el.querySelectorAll('article')).every(row => {
      const controls = Array.from(row.querySelectorAll('button,a'))
      const rects = controls.map(control => control.getBoundingClientRect())
      return row.scrollWidth <= row.clientWidth && controls.length === 3 &&
        rects.every((box, i) => box.width >= 44 && box.height >= 44 && box.top === rects[0].top &&
          box.bottom === rects[0].bottom && (!i || box.left >= rects[i - 1].right + 6)) &&
        getComputedStyle(controls[1]).alignItems === 'center'
    })), { message: '操作对齐 ' + width }).toBe(true)
  }
  await panel.getByRole('button', { name: '全屏测试助手' }).tap()
  await expect.poll(() => rows.first().evaluate(row => {
    const copy = row.querySelector('strong')!.getBoundingClientRect()
    const action = row.querySelector('button')!.getBoundingClientRect()
    return copy.right <= action.left && row.scrollWidth <= row.clientWidth
  })).toBe(true)
  const analyze = rows.first().getByRole('button', { name: '让小狐狸分析' })
  await analyze.hover()
  await page.mouse.down()
  await expect(analyze).toHaveCSS('transition-duration', '0s')
  await expect(analyze).toHaveCSS('transform', 'none')
  await page.mouse.up()
  await expect(rows.first().getByRole('link')).toHaveAttribute('href', alerts[0].route)
  await rows.last().getByRole('button', { name: '让小狐狸分析' }).tap()
  await expect(panel.locator('#copilot-question')).toHaveValue(alerts[1].suggested_question)
  await panel.getByRole('button', { name: '退出助手全屏' }).tap()
  await rows.last().getByRole('button', { name: '忽略' }).press('Enter')
  await expect(toggle).toBeFocused()
  await expect(rows).toHaveCount(1)
  await expect(rows.first()).toContainText(alerts[0].title)
  await rows.first().getByRole('button', { name: '忽略' }).tap()
  await expect(group).toBeHidden()
  await expect(panel.getByRole('region', { name: '助手对话记录' })).toBeFocused()
  expect(writes).toEqual([])
})
