import { expect, test } from '@playwright/test'

test('复核保存后打开失效缺陷，只显示当前操作的错误', async ({ page }) => {
  const item = { defect_key: 'ACD-own', category: 'ai_signal', severity: 'medium', status: 'open',
    target_id: 1, evidence_refs: [], revision_hash: 'a'.repeat(64), reviews: [], occurrences: [] }
  let saves = 0
  let reportReads = 0
  await page.route('**/api/v1/**', route => {
    const path = new URL(route.request().url()).pathname
    const ok = (data: unknown) => route.fulfill({ json: { data } })
    if (path.endsWith('/auth/session')) return ok({
      user_id: 1, username: 'fixture', role: 'operator', csrf_token: 'test',
      idle_seconds: 7200, idle_expires_at: Date.now() / 1000 + 7200, absolute_expires_at: Date.now() / 1000 + 14400,
    })
    if (path.endsWith('/defects')) return ok({ items: [item, { ...item, defect_key: 'ACD-stale' }] })
    if (path.includes('/reports/runs/')) {
      reportReads++
      return route.fulfill({ status: 404, json: { error: { message: '当前身份下找不到运行。' } } })
    }
    if (path.endsWith('/defects/ACD-own')) return ok(item)
    if (path.endsWith('/defects/ACD-own/reviews') && route.request().method() === 'POST') {
      saves++
      item.status = 'confirmed'
      return ok({ after: item })
    }
    if (path.endsWith('/defects/ACD-stale')) return route.fulfill({
      status: 404, json: { error: { code: 'defect_not_found', message: '找不到缺陷。' } },
    })
    return ok({ items: [], actions: [], enabled: false, has_more: false })
  })
  await page.goto('/reports?tab=defects&run=91a1b2c3-4444-4555-8666-777788889999')
  await page.getByText('ACD-own', { exact: true }).click()
  const dialog = page.getByRole('dialog', { name: '复核缺陷与原始证据' })
  await dialog.getByLabel('缺陷复核依据').fill('隔离回归测试')
  await dialog.getByText('我已人工查看', { exact: false }).click()
  await dialog.getByRole('button', { name: '核对复核内容' }).click()
  await dialog.getByRole('button', { name: '确认保存复核' }).click()
  await expect(page.getByText(/人工复核已另存/)).toBeVisible()
  await page.getByText('ACD-stale', { exact: true }).click()
  await expect(page.getByRole('alert').filter({ hasText: '找不到缺陷' })).toBeVisible()
  await expect(page.getByText(/人工复核已另存/)).toHaveCount(0)
  expect(saves).toBe(1)
  expect(reportReads).toBe(0)
  await page.getByRole('tab', { name: '运行报告' }).click()
  await expect(page.getByRole('alert').filter({ hasText: '当前身份下找不到运行' })).toBeVisible()
  expect(reportReads).toBe(1)
})
