import { expect, test, type Page } from '@playwright/test'
import { selectControl } from './select-control'

const id = (n: number) => '30303030-aaaa-4aaa-8aaa-' + String(n).padStart(12, '0')
const version = (n: number) => ({
  id: n, version_no: n, target_id: 9, target: '订单客服', name: '订单客服', adapter_type: 'hosted_dialogue:' + 'a'.repeat(32),
  compatible: n !== 2, provider: 'dashscope', model: 'manual-order', system_prompt: '先查订单', temperature: 0.2,
  max_output_tokens: 512, runnable: true, config_hash: 'a'.repeat(64), capabilities: {},
})
const list = (items: unknown[]) => ({ items, next_cursor: null, has_more: false })
const first = { items: Array.from({ length: 50 }, (_, i) => version(51 - i)), has_more: true, next_cursor: 2 }

async function setup(page: Page) {
  const connections = ['deepseek', 'dashscope'].map((provider, i) => ({
    provider, connected: true, generation: 1, models: i ? ['qwen-plus'] : [], key_suffix: 'demo',
  }))
  const posts: Record<string, unknown>[] = []
  let release!: () => void
  const gate = new Promise<void>(resolve => { release = resolve })
  await page.route('**/api/v1/**', async r => {
    const url = new URL(r.request().url()), path = url.pathname.slice(7)
    const send = (data: unknown) => r.fulfill({ json: { data, request_id: 'controlled' } })
    if (path === '/auth/session') return send({ user_id: 325, username: 'controlled', role: 'operator', csrf_token: 'test',
      idle_expires_at: Date.now() / 1000 + 1500, absolute_expires_at: Date.now() / 1000 + 1500, idle_seconds: 1500 })
    if (path === '/hosted-agents') return send({ vault_ready: true, connection: connections[0], connections, versions: [version(3), version(1)] })
    if (path === '/hosted-agents/versions/3') return send(version(3))
    if (path === '/hosted-agents/versions') { posts.push(r.request().postDataJSON()); return send(version(4)) }
    if (path === '/judging/access') return send({ role: 'operator', judge_enabled: false })
    if (path === '/judging/executions/' + id(1)) return r.fulfill({ status: 404, json: { error: { message: '找不到执行' } } })
    if (path.startsWith('/judging/executions/')) return send({ items: [], human_reviews: [] })
    if (path.endsWith('/snapshot')) {
      const run = path.split('/')[2]
      if (run === id(3)) await gate
      return send({ run_id: run, executions: run === id(2) ? [] : [4, 5].map(n => ({ execution_id: id(n), case_key: 'C' + n, status: 'passed', repeat_no: 1 })) })
    }
    if (path === '/workbench/runs' && page.url().includes('/semantic')) return send(list(['正常运行', '空运行', '慢运行'].map((target_name, i) =>
      ({ run_id: id(i + 1), target_name, status: 'completed', case_keys: ['C1'], executions: 2, version_no: 1 }))))
    if (path === '/workbench/versions') return send(url.searchParams.get('cursor') === '2' ? list([version(1)]) : first)
    if (path === '/workbench/overview') return send({ versions: first, executor: { paid_calls_enabled: false, observed_gateway_modes: [] } })
    if (path === '/workbench/cases') return send(list([{ id: 7, case_key: 'TEST-C1', revision: 1, adapter_type: version(1).adapter_type,
      review_status: 'draft', runnable: true, default_knowledge_compatible: true, guidance: { title: '查订单' }, turns: 1, category: 'normal' }]))
    if (path === '/copilot/access') return send({ enabled: false, tasks_enabled: false, budget: {} })
    return send(list([]))
  })
  return { posts, release }
}

test('编辑旧版保留手填模型与新建草稿，发布只清理当前草稿', async ({ page }) => {
  const { posts } = await setup(page)
  await page.goto('/hosted-agents')
  const name = page.locator('#hosted-name')
  await name.fill('新建草稿')
  await page.reload()
  await expect(name).toHaveValue('新建草稿')
  await expect(page.getByText(/已自动恢复/)).toBeVisible()
  await page.getByText('修改发新版', { exact: true }).click()
  await page.getByText('发布 V4', { exact: true }).click()
  await expect.poll(() => posts.length).toBe(1)
  expect(posts[0]).toMatchObject({ target_id: 9, provider: 'dashscope', model: 'manual-order' })
  await page.getByRole('button', { name: /恢复.*新建草稿/ }).click()
  await expect(name).toHaveValue('新建草稿')
})

test('更换为无目录连接时不沿用旧模型，键盘焦点可见', async ({ page }) => {
  await setup(page)
  await page.goto('/hosted-agents?edit=3')
  await expect(page.locator('#hosted-name')).toHaveValue('订单客服')
  await selectControl(page, page.getByRole('combobox', { name: '绑定连接' }), { label: 'DeepSeek' })
  await expect(page.getByText('发布 V4', { exact: true })).toBeDisabled()
  await page.locator('[type=password]').focus()
  await page.keyboard.press('Shift+Tab')
  await expect(page.locator('#hosted-provider')).toBeFocused()
  await expect(page.locator('.hosted-provider-select .el-select__wrapper')).not.toHaveCSS('box-shadow', 'none')
})

test('粘贴运行、切换执行和空运行后不串证据', async ({ page }) => {
  await setup(page)
  await page.goto('/semantic/' + id(1))
  await expect(page).toHaveURL(/000004$/)
  await selectControl(page, page.getByRole('combobox', { name: '选择执行' }), { label: 'C5' })
  await expect(page).toHaveURL(/000005$/)
  await expect(page.getByText(/已自动载入第 1 条/)).toHaveCount(0)
  await selectControl(page, page.getByRole('combobox', { name: '按运行选择' }), { label: '空运行' })
  await expect(page.locator('.semantic-picker-note')).toContainText('尚无执行')
  await expect(page.locator('.semantic-panel, .semantic-current')).toHaveCount(0)
  await expect(page.getByText('查看原运行证据')).toHaveCount(0)
  await page.reload()
  await expect(page.locator('.semantic-panel')).toHaveCount(0)
})

test('慢运行返回时不覆盖后输入的执行', async ({ page }) => {
  const { release } = await setup(page)
  await page.goto('/semantic')
  const late = page.waitForResponse(r => r.url().endsWith('/snapshot'))
  const started = page.waitForRequest(r => r.url().endsWith('/snapshot'))
  await selectControl(page, page.getByRole('combobox', { name: '按运行选择' }), { label: '慢运行' })
  await started
  await page.locator('.semantic-login input').fill(id(5))
  await page.locator('.semantic-login input').press('Enter')
  await expect(page).toHaveURL(/000005$/)
  release()
  await (await late).finished()
  await expect(page.getByText('刷新AI记录')).toBeVisible()
  await expect(page).toHaveURL(/000005$/)
  await expect(page.getByText('查看原运行证据')).toHaveCount(0)
})

for (const path of ['/library', '/workbench']) test(path + ' 可选后续页版本，历史版本不自动替换', async ({ page }) => {
  await setup(page)
  await page.setViewportSize({ width: 390, height: 844 })
  await page.goto(path)
  const select = page.getByRole('combobox', { name: '版本筛选' })
  await expect(page.locator('.version-filter-select')).toBeVisible()
  await select.focus()
  await select.press('ArrowDown')
  const older = page.locator('.el-select-dropdown__item[data-value="1"]').first()
  await expect(older).toBeVisible()
  await older.click()
  if (path === '/library') {
    await page.locator('.library-results input[type=checkbox]').first().check()
    await page.getByRole('button', { name: /使用已选/ }).click()
    await expect(page.locator('.el-dialog:visible .el-select').filter({ has: page.locator('[aria-label="对象版本"]') })).toContainText(/V1\D/)
  } else {
    await selectControl(page, select, '2')
    await page.getByRole('button', { name: '新建运行', exact: true }).click()
    await expect(page.getByText(/筛选版本.*不可执行/).first()).toBeVisible()
    await expect(page.locator('.el-dialog:visible')).toHaveCount(0)
  }
})

test('版本列表第二页失败时提示重试，重试后可选完整版本', async ({ page }) => {
  await setup(page)
  await page.route('**/workbench/versions?limit=50&cursor=2', r =>
    r.fulfill({ status: 503, json: { error: { message: '暂时不可用' } } }), { times: 1 })
  await page.goto('/workbench')
  await expect(page.getByText(/未能读取完整版本列表/)).toBeVisible()
  await page.getByRole('button', { name: '重新读取版本' }).click()
  await selectControl(page, page.getByRole('combobox', { name: '版本筛选' }), '1')
  await expect(page.locator('#version-filter-feedback')).toContainText('新建运行将使用')
})

test('切换到读取失败的运行后清除旧证据，再选正常运行可以恢复', async ({ page }) => {
  await setup(page)
  await page.route('**/runs/' + id(2) + '/snapshot', r =>
    r.fulfill({ status: 404, json: { error: { message: '找不到运行' } } }))
  await page.goto('/semantic/' + id(1))
  await expect(page.getByText('查看原运行证据')).toBeVisible()
  const picker = page.getByRole('combobox', { name: '按运行选择' })
  await selectControl(page, picker, { label: '空运行' })
  await expect(page.getByText(/找不到运行/)).toBeVisible()
  await expect(page.getByText('查看原运行证据')).toHaveCount(0)
  await expect(page).toHaveURL(/\/semantic$/)
  await selectControl(page, picker, { label: '正常运行' })
  await expect(page.getByText('查看原运行证据')).toBeVisible()
  await expect(page.getByText(/找不到运行/)).toHaveCount(0)
})

test('只调整生成参数也能恢复草稿，密钥不进入暂存', async ({ page }) => {
  await setup(page)
  await page.goto('/hosted-agents')
  await page.locator('[type=password]').fill('synthetic-secret')
  await page.getByText('生成参数', { exact: true }).click()
  const tokens = page.locator('#hosted-editor-card input[type=number]').last()
  await tokens.fill('789')
  expect(await page.evaluate(() => JSON.stringify(sessionStorage))).not.toContain('synthetic-secret')
  await page.reload()
  await expect(tokens).toBeVisible()
  await expect(tokens).toHaveValue('789')
  await expect(page.locator('[type=password]')).toHaveValue('')
})

test('草稿原版本不可用时只允许明确转为新建', async ({ page }) => {
  const { posts } = await setup(page)
  await page.goto('/hosted-agents?edit=3')
  await expect(page.locator('#hosted-name')).toHaveValue('订单客服')
  await expect(page).toHaveURL(/\/hosted-agents$/)
  const conn = { provider: 'dashscope', connected: true, generation: 1, models: ['qwen-plus'] }
  await page.route('**/api/v1/hosted-agents', r => r.fulfill({ json: {
    data: { vault_ready: true, connection: conn, connections: [conn], versions: [] },
  } }))
  await page.reload()
  await expect(page.getByRole('button', { name: '原版本不可用' })).toBeDisabled()
  await page.getByRole('button', { name: '转为新建 Agent' }).click()
  await expect(page.locator('#hosted-name')).toHaveValue('订单客服 副本')
  await page.getByRole('button', { name: '发布版本', exact: true }).click()
  await expect.poll(() => posts.length).toBe(1)
  expect(posts[0]?.target_id).toBeNull()
  expect(posts[0]?.model).toBe('manual-order')
})
