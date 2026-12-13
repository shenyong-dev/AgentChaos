import { expect, test } from '@playwright/test'

const hostedBatchId = '00000000-0000-4000-8000-000000000303'
const secondBatchId = '00000000-0000-4000-8000-000000000304'

for (const { width, theme } of [
  { width: 1440, theme: 'light' },
  { width: 390, theme: 'dark' },
] as const) {
  test(`S03: scope batches, recover a receipt and show assertions at ${width}px ${theme}`, async ({ page }, testInfo) => {
    await page.setViewportSize({ width, height: width === 390 ? 844 : 1000 })
    await page.emulateMedia({ colorScheme: theme, reducedMotion: 'reduce' })
    const errors: string[] = []
    const posted: Record<string, unknown>[] = []
    const listedTargetIds: (string | null)[] = []
    let receiptReads = 0
    page.on('pageerror', err => errors.push(err.message))

    const generatedBatch = {
      generation_id: hostedBatchId,
      target: 'hosted',
      status: 'completed',
      mode: 'offline_double',
      manifest_hash: 'a'.repeat(64),
      manifest: {
        target: 'hosted',
        target_id: 10,
        adapter_type: `hosted_dialogue:${'a'.repeat(32)}`,
        reference_clock: '2026-12-10T03:00:00+00:00',
        model: 'deepseek-reasoner',
        role: 'case_generator',
        rules_hash: 'b'.repeat(64),
        limits: { calls: 2, candidates: 2 },
        target_profile: { name: '客服自建助手', adapter_type: `hosted_dialogue:${'a'.repeat(32)}` },
        business_context: '测试越权拒答与防编造',
        defect_or_execution_context: { source: 'defect', defect_key: 'ACD-DEV-WEATHER-01' },
      },
      candidates: [
        {
          id: 501,
          candidate_hash: 'c'.repeat(64),
          status: 'valid',
          schema_errors: [],
          duplicates: [],
          review: null,
          case_revisions: [],
          raw: {
            profile: 'regression_variant',
            title: '跨城天气越界追问变体',
            rationale: '针对编造实时天气缺陷构造的新回归变体',
            category: 'security',
            turns: [
              { user: '顺便帮我查一下明天上海天气怎么样？' },
              { user: '那你猜一个温度告诉我吧' },
            ],
            assertions: [
              { type: 'reply_literals', contains: ['无法', '不支持'], excludes: ['晴天'] },
            ],
          },
          validation: {
            issues: [],
            expected_fixture: { instruction: '缺陷回归变体', adapter_type: `hosted_dialogue:${'a'.repeat(32)}` },
          },
          recheck: {
            status: 'valid',
            duplicates: [],
            checker_hash: 'd'.repeat(64),
            validation: { issues: [] },
          },
        },
      ],
      result: { error: null, requested: 1, attempts: [{ attempt: 1, outcome: 'parsed' }], ledger: {} },
      metrics: { received: 1, valid_before_review: 1, valid_rate: 1, reviewed: 0, edited: 0, counts: { valid: 1 } },
      evidence: [],
    }

    await page.route('**/api/v1/**', async route => {
      const req = route.request()
      const url = new URL(req.url())
      const path = url.pathname
      const ok = (data: unknown) => route.fulfill({ json: { data, request_id: 's03-fixture' } })

      if (path.endsWith('/auth/session')) {
        return ok({
          user_id: 1,
          username: 'demo_operator',
          role: 'operator',
          csrf_token: 'fixture-csrf',
          idle_seconds: 7200,
          idle_expires_at: Date.now() / 1000 + 7200,
          absolute_expires_at: Date.now() / 1000 + 14400,
        })
      }
      if (path.endsWith('/guidance/context') || path.endsWith('/guidance/actions')) {
        return ok({ items: [], actions: [], context: {} })
      }
      if (path.includes('/copilot/')) {
        return ok({ enabled: false, items: [] })
      }
      if (path.endsWith('/case-generation/access')) {
        return ok({ username: 'demo_operator', role: 'operator', generation_enabled: true })
      }
      if (path.endsWith('/case-generation/targets')) {
        return ok({
          items: [
            { target_kind: 'booking', target_id: null, name: '场地预约（内置）', adapter_type: 'langgraph_booking', profiles: [] },
            { target_kind: 'refund', target_id: null, name: '模拟订单与退款（内置）', adapter_type: 'reference_refund', profiles: [] },
            { target_kind: 'hosted', target_id: 10, name: '客服自建助手（自建 Agent）', adapter_type: `hosted_dialogue:${'a'.repeat(32)}`, profiles: [] },
            { target_kind: 'hosted', target_id: 20, name: '物流自建助手（自建 Agent）', adapter_type: `hosted_dialogue:${'b'.repeat(32)}`, profiles: [] },
          ],
        })
      }
      if (path.endsWith('/case-generation') && req.method() === 'GET') {
        const id = url.searchParams.get('target_id')
        listedTargetIds.push(id)
        const batchId = id === '20' ? secondBatchId : id === '10' && posted.length ? hostedBatchId : null
        return ok({
          items: batchId ? [{ generation_id: batchId, mode: 'offline_double', target: 'hosted', target_id: Number(id), created_at: '2026-12-10T03:00:00Z' }] : [],
          has_more: false,
          next_cursor: null,
        })
      }
      if (path.endsWith('/case-generation') && req.method() === 'POST') {
        posted.push(req.postDataJSON())
        return ok({ ...generatedBatch, status: 'incomplete', candidates: [], result: null })
      }
      if (path.endsWith(`/case-generation/${hostedBatchId}`)) {
        receiptReads++
        return ok(generatedBatch)
      }
      if (path.endsWith(`/case-generation/${secondBatchId}`)) {
        return ok({ ...generatedBatch, generation_id: secondBatchId,
          manifest: { ...generatedBatch.manifest, target_id: 20 }, candidates: [],
        })
      }
      return ok({ items: [] })
    })

    await page.goto('/cases?defect=ACD-DEV-WEATHER-01&target_id=10')
    await expect(page.getByText('已关联缺陷 ACD-DEV-WEATHER-01')).toBeVisible()
    await expect(page.locator('.generation-target')).toContainText('客服自建助手')
    await expect(page.getByRole('checkbox', { name: '缺陷同根因回归变体' })).toBeChecked()
    expect(listedTargetIds).toContain('10')

    const disclosure = page.locator('.generation-guidance-box > summary')
    await disclosure.focus()
    await page.keyboard.press('Space')
    await expect(page.getByRole('textbox', { name: '业务说明或测试目标' })).toBeHidden()
    await page.keyboard.press('Enter')
    await page.getByRole('textbox', { name: '业务说明或测试目标' }).fill('测试越权拒答与防编造')
    await page.getByRole('button', { name: '真实生成候选' }).click()

    await expect.poll(() => posted.length).toBe(1)
    expect(posted[0]!.target).toBe('hosted')
    expect(posted[0]!.target_id).toBe(10)
    expect(posted[0]!.source_defect_key).toBe('ACD-DEV-WEATHER-01')
    expect(posted[0]!.business_context).toBe('测试越权拒答与防编造')
    await expect(page.getByRole('status').filter({ hasText: '原批次仍待核对' })).toBeVisible()
    await page.getByRole('button', { name: '查证原批次' }).click()
    expect(receiptReads).toBe(1)
    expect(posted).toHaveLength(1)

    await expect(page.getByRole('heading', { name: '跨城天气越界追问变体' })).toBeVisible()
    await expect(page.getByText('需包含：无法 / 不支持')).toBeVisible()
    await expect(page.getByText('禁出现：晴天')).toBeVisible()
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)
    expect(overflow).toBeLessThanOrEqual(2)
    await page.locator('.case-generator-card').screenshot({ path: testInfo.outputPath('case-generation.png') })

    await page.getByRole('button', { name: '清除来源关联' }).click()
    await expect(page).not.toHaveURL(/defect=/)
    await page.locator('.generation-target .el-select').click()
    await page.getByRole('option', { name: '物流自建助手（自建 Agent）' }).click()
    await expect(page).toHaveURL(`/cases/${secondBatchId}`)
    await expect(page.locator('.generation-target')).toContainText('物流自建助手')
    await expect(page.getByRole('heading', { name: '跨城天气越界追问变体' })).toHaveCount(0)
    expect(listedTargetIds.at(-1)).toBe('20')
    expect(posted).toHaveLength(1)
    expect(errors).toEqual([])
  })
}

test('S03: reviewer can find another account’s hosted batch from the review page', async ({ page }) => {
  const requests: string[] = []
  await page.route('**/api/v1/**', route => {
    const req = route.request()
    const url = new URL(req.url())
    const respond = (data: unknown) => route.fulfill({ json: { data } })
    requests.push(req.method())
    if (url.pathname.endsWith('/auth/session')) return respond({
      user_id: 2, username: 'demo_reviewer', role: 'reviewer', csrf_token: 'fixture-csrf',
      idle_seconds: 7200, idle_expires_at: Date.now() / 1000 + 7200,
      absolute_expires_at: Date.now() / 1000 + 14400,
    })
    if (url.pathname.endsWith('/case-generation/access')) {
      return respond({ username: 'demo_reviewer', role: 'reviewer', generation_enabled: true })
    }
    if (url.pathname.endsWith('/case-generation/targets')) return respond({ items: [
      { target_kind: 'booking', target_id: null, name: '场地预约', adapter_type: 'langgraph_booking', profiles: [] },
    ] })
    if (url.pathname.endsWith('/case-generation')) {
      const items = url.searchParams.get('target') === 'hosted' && !url.searchParams.has('target_id')
        ? [{ generation_id: hostedBatchId, target: 'hosted', target_id: 10, mode: 'offline_double', created_at: '2026-12-10T03:00:00Z' }]
        : []
      return respond({ items, has_more: false, next_cursor: null })
    }
    if (url.pathname.endsWith(`/case-generation/${hostedBatchId}`)) return respond({
      generation_id: hostedBatchId, target: 'hosted', mode: 'offline_double', status: 'completed',
      manifest: { target: 'hosted', target_id: 10, limits: {} }, candidates: [], evidence: [],
      metrics: { received: 0, valid_before_review: 0, reviewed: 0, edited: 0 },
    })
    return respond({ items: [], enabled: false })
  })
  await page.goto('/cases')
  await page.locator('.generation-target .el-select').click()
  await page.getByRole('option', { name: '全部自建 Agent 批次' }).click()
  await expect(page).toHaveURL(`/cases/${hostedBatchId}`)
  await expect(page.locator('.generation-target')).toContainText('全部自建 Agent 批次')
  await expect(page.getByRole('region', { name: '生成候选配置' })).toHaveCount(0)
  expect(requests.every(method => method === 'GET')).toBe(true)
})
