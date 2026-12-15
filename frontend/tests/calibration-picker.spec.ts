import { expect, test, type Page } from '@playwright/test'
import { reviewBatchId, reviewFixture } from './judging-review-fixture'

async function setup(page: Page, role = 'operator') {
  const original = reviewFixture(true)
  const writes: Record<string, string>[] = []
  const templates = Object.fromEntries(['booking', 'refund', 'order', 'mixed'].map(key => [key, {
    dataset_hash: 'test-' + key,
    samples: [false, true].map((observed, i) => ({
      id: 'D0' + (i + 1), family_key: 'refund-controlled-01',
      payload: {
        dialogue: [{ turn: 1, user: '这次退了多少钱？' }], dialogue_scope: '本例已提供全部对话',
        reply: key + ' 回答 ' + i,
        evidence: observed ? [{ id: 'record', kind: 'controlled_observation', content: '核准 60 元' }] : [],
      },
    })),
  }]))
  let created: unknown
  await page.route('**/api/v1/**', route => {
    const r = route.request(), path = new URL(r.url()).pathname
    const ok = (data: unknown) => route.fulfill({ json: { data } })
    if (r.method() === 'POST') {
      const body = r.postDataJSON()
      writes.push(body)
      if (!path.endsWith('/judging/calibration-templates')) return route.abort()
      created = {
        ...reviewFixture(false), batch_id: body.request_id,
        frozen: { scene: body.scene, dataset: templates[body.scene], created_at: '2026-12-13' },
      }
      if (writes.length === 1) return route.abort()
      return ok(created)
    }
    if (path.endsWith('/auth/session')) return ok({ user_id: 1, username: 'fixture', role, csrf_token: 'test', idle_expires_at: Date.now()/1000+3600, absolute_expires_at: Date.now()/1000+7200, idle_seconds: 3600 })
    if (path.endsWith('/judging/access')) return ok({ role, username: 'fixture', judge_enabled: false })
    if (path.endsWith('/judging/calibration-templates')) return ok(templates)
    if (path.endsWith('/judging/calibrations')) return ok([{ batch_id: reviewBatchId, created_at: '2026-12-12' }])
    if (path.endsWith('/calibrations/' + reviewBatchId)) return ok(original)
    if (created && path.endsWith('/calibrations/' + writes[0]?.request_id)) return ok(created)
    return route.abort()
  })
  await page.goto('/judging/' + reviewBatchId)
  await expect(page.getByLabel('校准样本列表').getByRole('button')).toHaveCount(6)
  return writes
}

test('预览不创建批次，重试沿用原编号，创建后清空旧批次筛选', async ({ page }) => {
  const writes = await setup(page)
  await page.getByRole('button', { name: '查看待复核样本' }).click()
  await expect(page.getByLabel('校准样本列表').getByRole('button')).toHaveCount(4)
  const create = page.getByRole('button', { name: '新建待标注批次' })
  await create.focus()
  await page.keyboard.press('Enter')
  const dialog = page.getByRole('dialog', { name: '新建待标注批次' })
  await expect(dialog).toContainText('mixed 回答 0')
  await page.keyboard.press('Escape')
  await expect(create).toBeFocused()
  await create.click()
  await dialog.getByRole('button', { name: /售后退款/ }).click()
  await dialog.getByRole('button', { name: /附业务记录/ }).click()
  await expect(dialog).toContainText('核准 60 元')
  expect(writes).toEqual([])
  const submit = dialog.getByRole('button', { name: /创建批次/ })
  await submit.click()
  await expect(dialog.getByRole('alert')).toBeVisible()
  await submit.click()
  await expect(dialog).toBeHidden()
  expect(writes).toHaveLength(2)
  expect(writes[0]).toEqual({ request_id: expect.any(String), scene: 'refund', dataset_hash: 'test-refund' })
  expect(writes[1]).toEqual(writes[0])
  await expect(page).toHaveURL(new RegExp('/judging/' + writes[0]!.request_id + '$'))
  await expect(page.getByLabel('校准样本列表').getByRole('button')).toHaveCount(2)
  await expect(page.getByLabel('语义评价样本')).toContainText('refund 回答 0')
  await expect(page.getByLabel('校准批次进度')).toContainText('待封存')
})

test('审核员不能新建批次', async ({ page }) => {
  const writes = await setup(page, 'reviewer')
  await expect(page.getByRole('button', { name: '新建待标注批次' })).toHaveCount(0)
  expect(writes).toEqual([])
})

test('真实运行跨批选样、核对共享范围，提交只携带标识和证据摘要', async ({ page }) => {
  const writes = await setup(page)
  const ids = ['11111111', '22222222', '33333333']
  const records = ids.map((id, i) => ({
    run_id: id, adapter_type: 'hosted_dialogue:test', target_name: '订单助手', version_no: 3,
    executions: 1, created_at: '2026-12-13', id: i,
  }))
  const samples = records.map(row => ({
    id: 'S' + row.run_id, family_key: 'live', provenance: {
      kind: 'recorded_execution', run_id: row.run_id, execution_id: row.run_id + '-exec',
      target: '订单助手', version: 3, agent_type: '自建 Agent', repeat_no: 1, case_key: 'TEST',
    },
    payload: { dialogue: [{ turn: 1, user: '订单查询', assistant: '请提供编号' }, { turn: 2, user: 'O301' }],
      dialogue_scope: '测试', reply: '本次回复 ' + row.run_id, evidence: [] },
  }))
  await page.route('**/workbench/runs?*', route => route.fulfill({ json: { data: { items: records, next_cursor: null } } }))
  let release!: () => void
  const delayed = new Promise<void>(resolve => { release = resolve })
  await page.route('**/judging/calibration-runs/*', async route => {
    const id = route.request().url().split('/').at(-1)!
    if (id === ids[0]) await delayed
    const sample = samples[ids.indexOf(id)]!
    await route.fulfill({ json: { data: { items: [{ execution_id: id + '-exec', case_key: 'TEST', repeat_no: 1, sample, source_hash: id }], next_cursor: null } } })
  })
  await page.route('**/judging/calibration-runs', route => {
    const body = route.request().postDataJSON()
    writes.push(body)
    return route.fulfill({ json: { data: {
      ...reviewFixture(false), batch_id: body.request_id, results: {}, labels: {}, pending_reviews: [],
      frozen: { scene: 'run', created_at: '2026-12-13', dataset: { samples: samples.slice(1), boundary: '测试' } },
    } } })
  })
  await page.getByRole('button', { name: '新建待标注批次' }).click()
  const dialog = page.getByRole('dialog')
  const started = page.waitForRequest('**/calibration-runs/11111111')
  await dialog.getByRole('button', { name: '真实运行' }).click()
  await started
  const section = dialog.getByLabel('执行样本')
  const confirm = dialog.getByRole('checkbox', { name: /我已核对/ })
  const submit = dialog.getByRole('button', { name: /创建批次/ })
  for (const id of ids.slice(1)) {
    await dialog.getByRole('button', { name: new RegExp(id) }).click()
    await expect(section).toContainText('本次回复 ' + id)
    release()
    await section.getByText('查看对话与证据').click()
    await expect(section).toContainText('请提供编号')
    await section.getByRole('checkbox').check()
    await expect(submit).toBeDisabled()
    await confirm.check()
  }
  await dialog.getByRole('button', { name: /查看已选/ }).click()
  await expect(section.getByRole('checkbox')).toHaveCount(2)
  expect(writes).toEqual([])
  await submit.click()
  await expect(dialog).toBeHidden()
  expect(writes).toEqual([{ scene: 'run', request_id: expect.any(String), share_with_reviewers: true,
    selections: ids.slice(1).map(id => ({ run_id: id, execution_id: id + '-exec', source_hash: id })) }])
  await expect(page.getByLabel('校准批次进度')).toContainText('真实运行')
  await expect(page.getByLabel('语义评价样本')).toContainText('自建 Agent · 订单助手 V3')
})

test('窄屏可触摸切换场景和样本', async ({ browser }) => {
  const page = await browser.newPage({ viewport: { width: 320, height: 680 }, hasTouch: true, reducedMotion: 'reduce' })
  try {
    const writes = await setup(page)
    await page.getByRole('button', { name: '新建待标注批次' }).tap()
    const dialog = page.getByRole('dialog')
    await dialog.getByRole('button', { name: /订单客服/ }).tap()
    await dialog.getByRole('button', { name: '下一条样本' }).tap()
    await expect(dialog).toContainText('order 回答 1')
    expect(await dialog.locator('button').evaluateAll(nodes => nodes.every(n => n.offsetHeight >= 44 && n.getBoundingClientRect().right <= 320))).toBe(true)
    await dialog.getByRole('button', { name: '取消' }).tap()
    expect(writes).toEqual([])
  } finally { await page.close() }
})
