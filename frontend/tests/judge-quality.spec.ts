import { expect, test } from '@playwright/test'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { calibrationBreakdown } from '../src/judging-review'
import { reviewFixture } from './judging-review-fixture'

const archived = JSON.parse(readFileSync(resolve(import.meta.dirname, '../../docs/evidence/T17B/calibration-0d89a85f37ac/final-batch.json'), 'utf8'))
const samples = archived.frozen.dataset.samples.map((s: { id: string }) => s.id)
const output = process.env.AC_E2E_EVIDENCE_DIR

test('original sealed T17B judgments separate abstention and directional disagreement', () => {
  const rows = calibrationBreakdown(samples, archived.labels, archived.results, archived.evaluation_protocol.threshold)
  expect(rows.map(row => row.comparable)).toEqual([10, 11])
  expect(rows.map(row => row.groups.map(group => group.samples))).toEqual([
    [['B001'], [], ['B009'], ['B008', 'B011', 'B012']],
    [['B001'], [], ['B006'], ['B008', 'B011', 'B012']],
  ])
  const b = reviewFixture()
  b.results.D01.assessment.support.confidence = 0.79
  const control = calibrationBreakdown(Object.keys(b.labels), b.labels, b.results, 0.8)
  expect(control[0].groups.map(g => g.samples)).toEqual([['D03'], ['D01'], [], ['D06']])
  expect(control[0].comparable).toBe(3)
})

for (const width of [1440, 768, 390, 320]) test(`sealed diagnosis drilldown at ${width}px`, async ({ browser }) => {
  const readOnly = width !== 768
  const page = await browser.newPage({ viewport: { width, height: 900 }, hasTouch: width < 500, reducedMotion: 'reduce' })
  const errors: string[] = []
  page.on('pageerror', e => errors.push(e.message))
  if (width === 320) await page.addInitScript(() => localStorage.setItem('agentchaos.theme', 'dark'))
  await page.route('**/api/v1/**', async route => {
    const r = route.request(), path = new URL(r.url()).pathname
    const ok = (data: unknown) => route.fulfill({ json: { data } })
    if (r.method() !== 'GET') { errors.push(path); return route.abort() }
    if (path.endsWith('/auth/session')) return ok({ user_id: 1, username: 'offline', role: 'operator', csrf_token: 'offline', idle_seconds: 3600, idle_expires_at: Date.now()/1000+3600, absolute_expires_at: Date.now()/1000+7200 })
    if (path.endsWith('/judging/access')) return ok({ username: 'offline', role: 'operator', judge_enabled: false, read_only: readOnly })
    if (path.endsWith('/calibrations')) return ok([{ batch_id: archived.batch_id, created_at: '2026-10-30' }])
    if (path.endsWith('/calibrations/' + archived.batch_id)) return ok(archived)
    return route.abort()
  })
  await page.goto('/judging/' + archived.batch_id)
  const region = page.getByRole('region', { name: '按维度核对封存标签' })
  await expect(region).toContainText('回答支持性 · 可比 10 条')
  for (const toolbar of ['.judge-toolbar', '.judge-filters']) {
    const boxes = await page.locator(toolbar + ' :is(.el-select__wrapper, .judge-checkbox, .el-button)').evaluateAll(
      controls => controls.map(c => c.getBoundingClientRect().toJSON()),
    )
    expect(boxes).toHaveLength(toolbar === '.judge-toolbar' ? (readOnly ? 3 : 4) : 3)
    if (toolbar === '.judge-toolbar') {
      await expect(page.getByRole('button', { name: '复制批次 UUID' })).toBeVisible()
    }
    if (width === 768 && toolbar === '.judge-toolbar') {
      expect(boxes[1]!.top).toBeGreaterThanOrEqual(boxes[0]!.bottom)
      expect(new Set(boxes.slice(1).map(box => box.top)).size).toBe(1)
    } else if (width > 760) {
      expect(new Set(boxes.map(box => box.top)).size).toBe(1)
      expect(new Set(boxes.map(box => box.bottom)).size).toBe(1)
    } else {
      expect(boxes.every(box => box.height >= 44 && box.right <= width)).toBe(true)
      expect(boxes[1].top).toBeGreaterThanOrEqual(boxes[0].bottom)
    }
  }
  const button = region.getByRole('button', { name: '回答支持性 · 误放 1 条' })
  if (width < 500) await button.tap()
  else await button.press('Enter')
  await expect(button).toHaveAttribute('aria-pressed', 'true')
  await expect(page.getByLabel('校准样本列表').getByRole('button')).toHaveCount(1)
  await expect(page.getByLabel('语义评价样本').getByRole('heading', { level: 2 })).toContainText('B009')
  await expect(page.getByLabel('AI辅助评价')).toContainText('支持性分歧')
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  if (output) await page.screenshot({ path: resolve(output, 'sealed-' + width + '.png'), fullPage: true })
  await region.getByRole('button', { name: '解释合理性 · 误拒 3 条' }).click()
  await expect(page.getByLabel('校准样本列表').getByRole('button')).toHaveCount(3)
  expect(errors).toEqual([])
  await page.close()
})
