import { expect, test } from '@playwright/test'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'

const dataset = JSON.parse(readFileSync(resolve(import.meta.dirname, '../../docs/fixtures/T12/samples.json'), 'utf8'))
const execution = '01234567-1234-4321-a123-0123456789ab'

for (const width of [1440, 390]) test('research calibration round trip, guarded actions and draft at ' + width, async ({ browser }) => {
  const page = await browser.newPage({ viewport: { width, height: 900 }, hasTouch: width < 500, reducedMotion: 'reduce' })
  const errors: string[] = []
  const pictures = process.env.AC_E2E_EVIDENCE_DIR
  page.on('pageerror', error => errors.push(error.message))
  let adapter: string | undefined = 'langgraph_booking'
  let id = '', stage = 'label'
  const batch = () => ({
    batch_id: id, frozen: { scene: 'scientific', mode: 'real_provider', dataset, created_at: '2026-12-13', manifest: { threshold: 0.8 } },
    labels: {}, label_hashes: {}, results: {}, reviews: {}, statistics: { dimensions: {}, needs_review: [] }, pending_reviews: [], seal: null,
    scientific: { stage, ready: stage === 'ready', reason: '核对阶段 ' + stage },
  })
  await page.route('**/api/v1/**', async route => {
    const r = route.request(), path = new URL(r.url()).pathname
    const ok = (data: unknown) => route.fulfill({ json: { data } })
    if (r.method() === 'POST' && path.endsWith('/calibration-templates')) {
      const body = r.postDataJSON()
      expect(body).toMatchObject({ scene: 'scientific', dataset_hash: dataset.dataset_hash })
      id = body.request_id
      return ok(batch())
    }
    if (r.method() !== 'GET') { errors.push(path); return route.abort() }
    if (path.endsWith('/auth/session')) return ok({ user_id: 1, username: 'admin', role: 'admin', csrf_token: 'offline', idle_seconds: 3600, idle_expires_at: Date.now()/1000+3600, absolute_expires_at: Date.now()/1000+7200 })
    if (path.endsWith('/judging/access')) return ok({ username: 'admin', role: 'admin', judge_enabled: true, read_only: false })
    if (path.endsWith('/executions/' + execution)) return ok({ items: [], human_reviews: [], adapter_type: adapter })
    if (path.endsWith('/calibrations')) return ok(id ? [{ batch_id: id, scene: 'scientific', created_at: '2026-12-13' }] : [])
    if (path.endsWith('/calibrations/' + id)) return ok(batch())
    if (path.endsWith('/calibration-templates')) return ok({ scientific: { ...dataset, preflight_notice: '请确认模型额度' } })
    return route.abort()
  })
  const start = page.getByRole('link', { name: '新建科研批次', exact: true })
  const request = page.getByRole('button', { name: '请求AI辅助评价' })
  await page.goto('/semantic/' + execution)
  await expect(request).toBeDisabled()
  if (width < 500) await start.tap()
  else await start.click()
  const create = page.getByRole('button', { name: '创建批次 · 30 条' })
  await expect(create).toBeEnabled()
  if (pictures) await page.screenshot({ path: resolve(pictures, 'science-' + width + '.png') })
  const preview = page.locator('.picker .sample')
  await preview.evaluate(el => { el.scrollTop = el.scrollHeight })
  await page.getByRole('button', { name: '下一条样本' }).click()
  await expect(preview).toContainText('J002')
  expect(await preview.evaluate(el => el.scrollTop)).toBe(0)
  await create.click()
  await expect(page.getByText('来源、规则记录与哈希')).toHaveCount(0)
  const heading = page.locator('.judge-label-form h3')
  await heading.press('1')
  await heading.press('q')
  const note = page.getByLabel('依据说明', { exact: true })
  await note.fill('核对预约回执')
  await heading.press(']')
  await expect(note).toHaveValue('')
  await heading.press('[')
  await expect(note).toHaveValue('核对预约回执')
  await expect(page.locator('.judge-label-form [aria-pressed=true]')).toHaveCount(2)
  await expect(page.getByText(/有 1 条未保存/)).toBeVisible()
  await page.getByRole('button', { name: '丢弃草稿' }).click()
  await expect(note).toHaveValue('')
  expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBe(0)
  stage = 'ready'
  await page.getByRole('button', { name: '刷新记录' }).click()
  await page.getByRole('link', { name: '返回原执行发起科研校准' }).click()
  await expect(page).toHaveURL(new RegExp('/semantic/' + execution + '.*calibration=' + id))
  await expect(request).toBeEnabled()
  for (stage of ['practice', 'offline', 'outdated', 'review', 'unusable']) {
    await page.reload()
    await expect(page.locator('.semantic-guide-card')).toContainText('核对阶段 ' + stage)
    await expect(request).toBeDisabled()
  }
  for (adapter of ['hosted_agent', 'reference_refund', 'external_http', undefined]) {
    await page.reload()
    await expect(page.getByText(/当前对象可使用日常评判|暂未确认对象类型/)).toBeVisible()
    await expect(request).toHaveCount(0)
  }
  expect(errors).toEqual([])
  await page.close()
})
