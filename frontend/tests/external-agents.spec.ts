import { test, expect, type Page } from '@playwright/test'
import { resolve } from 'node:path'
import { mkdirSync } from 'node:fs'
import { selectControl } from './select-control'

const enabled = process.env.AC_EXTERNAL_UI === '1'
const output = process.env.AC_E2E_EVIDENCE_DIR ?? resolve(import.meta.dirname, '../../.local/p06-http-integration-20261116-r1/ui')
const hash = 'a'.repeat(64)
const caseRow = { id: 901, case_key: 'EXT-UI-CONTROL', review_status: 'draft', content_hash: hash, content: { turns: [{ user: '机械界面输入，不是真人试用' }], expected: { assertions: [{ type: 'reply_literals', contains: ['收到'], excludes: [] }] }, fixture: { adapter_type: 'external_http:example' } } }
const example = { registered_id: 'example', name: '本地协议示例（免费回声）', revision: 'echo-v1', enabled: true, billing: 'free', author_relation: 'project_example' }

async function setup(page: Page, role = 'operator') {
  const writes: string[] = [], errors: string[] = []
  let rows = [structuredClone(caseRow)]
  page.on('pageerror', e => errors.push(e.message))
  await page.route('**/api/v1/**', async route => {
    const request = route.request(), url = new URL(request.url()), path = url.pathname
    const reply = (data: unknown) => route.fulfill({ json: { data, request_id: 'explicit-mechanical-ui' } })
    if (path.endsWith('/auth/session')) return reply({ user_id: role === 'operator' ? 1 : 2, username: 'mechanical-ui', role, csrf_token: 'synthetic-csrf', idle_expires_at: Date.now()/1000+3600, absolute_expires_at: Date.now()/1000+7200, idle_seconds: 3600 })
    if (path === '/api/v1/external-agents') return reply({ role, calls_enabled: true, items: [example] })
    if (path === '/api/v1/workbench/versions') return reply({ items: [], has_more: false, next_cursor: null })
    if (path === '/api/v1/external-agents/check') return reply({ registered_id: 'example', config_hash: hash, connected: true, card: { name: example.name, billing: 'free' } })
    if (path === '/api/v1/external-agents/cases' && request.method() === 'GET') return reply({ role, items: rows })
    if (path === '/api/v1/external-agents/register' && request.method() === 'POST') {
      writes.push(path); expect(request.postDataJSON()).toEqual({ registered_id: 'example', expected_config_hash: hash, confirmed: true })
      return reply({ version_id: 999, target_id: 99, created: true })
    }
    if (path.endsWith('/cases/901/review') && request.method() === 'POST') {
      writes.push(path); const body = request.postDataJSON(); expect(body.expected_content_hash).toBe(hash)
      rows = [{ ...rows[0]!, review_status: body.decision }]; return reply({ id: 901, review_status: body.decision })
    }
    if (path === '/api/v1/copilot/access') return reply({ enabled: false, reason: 'mechanical-ui-only', budget: {} })
    if (request.method() !== 'GET') writes.push(`UNEXPECTED ${path}`)
    return route.fulfill({ status: 503, json: { error: { code: 'explicit_ui_fixture', message: '本地机械界面替身' } } })
  })
  return { writes, errors }
}

test.beforeEach(() => test.skip(!enabled, 'Explicit protocol UI controls only'))

test('the empty external sandbox opens Agent management on the external connection tab', async ({ page }) => {
  const state = await setup(page)
  await page.route('**/api/v1/external-agents', route => route.fulfill({
    json: { data: { role: 'operator', calls_enabled: true, self_service_enabled: true, items: [] } },
  }))
  await page.goto('/interactive/external')
  await page.getByRole('link', { name: '前往 Agent 管理接入 →', exact: true }).click()
  await expect(page).toHaveURL(/\/external-agents$/)
  const pages = page.getByRole('navigation', { name: 'Agent 管理页面', exact: true })
  await expect(pages.getByRole('link', { name: '外部接入', exact: true })).toHaveAttribute('aria-current', 'page')
  await expect(page.getByRole('button', { name: '配置 Dify', exact: true })).toBeEnabled()
  await expect(page.getByRole('button', { name: '配置 通用 HTTP', exact: true })).toBeEnabled()
  expect(state.writes).toEqual([])
  expect(state.errors).toEqual([])
})

test('the sidebar opens the connection methods and each method opens its own form', async ({ page }) => {
  const state = await setup(page)
  await page.route('**/api/v1/external-agents', route => route.fulfill({
    json: { data: { role: 'operator', calls_enabled: true, self_service_enabled: true, items: [] } },
  }))
  await page.goto('/targets')
  const navigation = page.getByRole('navigation', { name: '主导航', exact: true })
  await navigation.getByRole('link', { name: 'Agent 管理', exact: true }).click()
  await expect(navigation.getByRole('link', { name: 'Agent 管理', exact: true })).toHaveAttribute('aria-current', 'page')
  const dify = page.getByRole('button', { name: '配置 Dify', exact: true })
  await dify.focus()
  await page.keyboard.press('Enter')
  const dialog = page.getByRole('dialog', { name: '接入 Agent', exact: true })
  await expect(dialog.getByRole('radio', { name: 'Dify', exact: true })).toBeChecked()
  await expect(dialog.getByLabel('Agent 服务地址', { exact: true })).toHaveValue('https://api.dify.ai/v1')
  await page.keyboard.press('Escape')
  await expect(dialog).toHaveCount(0)
  await expect(dify).toBeFocused()

  await page.getByRole('button', { name: '配置 通用 HTTP', exact: true }).click()
  await expect(dialog.getByRole('radio', { name: '通用 HTTP（JSON）', exact: true })).toBeChecked()
  await expect(dialog.getByLabel('Agent 服务地址', { exact: true })).toHaveValue('')
  expect(state.writes).toEqual([])
  expect(state.errors).toEqual([])
})

test('Agent management switches pages, keeps the sidebar selection and finds both in quick navigation', async ({ page }) => {
  const state = await setup(page)
  await page.route('**/api/v1/hosted-agents', route => route.fulfill({
    json: { data: {
      connection: { connected: false, provider: 'deepseek', generation: 0, key_suffix: null, models: [] },
      operators: [], versions: [], vault_ready: true,
    } },
  }))
  await page.goto('/agents')
  const navigation = page.getByRole('navigation', { name: '主导航', exact: true })
  const entry = navigation.getByRole('link', { name: 'Agent 管理', exact: true })
  const pages = page.getByRole('navigation', { name: 'Agent 管理页面', exact: true })
  const external = pages.getByRole('link', { name: '外部接入', exact: true })
  const hosted = pages.getByRole('link', { name: '自建 Agent', exact: true })

  await expect(page).toHaveURL(/\/external-agents$/)
  await expect(external).toHaveAttribute('aria-current', 'page')
  const icons = await navigation.locator('svg').evaluateAll(elements => elements.map(icon => icon.getAttribute('class')?.match(/lucide-[a-z\d-]+/)?.[0]))
  expect(icons).toHaveLength(await navigation.getByRole('link').count())
  expect(icons.every(Boolean)).toBe(true)
  expect(new Set(icons).size).toBe(icons.length)
  const managementIcons = await page.locator('.agent-management > .quality-heading svg').evaluateAll(elements =>
    elements.map(icon => icon.getAttribute('class')?.match(/lucide-[a-z\d-]+/)?.[0]))
  expect(managementIcons).toHaveLength(3)
  expect(managementIcons.every(Boolean)).toBe(true)
  expect(new Set(managementIcons).size).toBe(managementIcons.length)
  await external.focus()
  await page.keyboard.press('Tab')
  await expect(hosted).toBeFocused()
  await page.keyboard.press('Enter')
  await expect(page).toHaveURL(/\/hosted-agents$/)
  await expect(entry).toHaveAttribute('aria-current', 'page')
  await expect(hosted).toHaveAttribute('aria-current', 'page')
  await expect(page.getByRole('heading', { name: '模型连接', exact: true })).toBeVisible()
  await expect(page.getByRole('heading', { name: '选择接入方式', exact: true })).toHaveCount(0)
  await page.goBack()
  await expect(external).toHaveAttribute('aria-current', 'page')

  await page.getByRole('button', { name: '快速跳转页面', exact: true }).click()
  const quick = page.getByRole('dialog', { name: '快速跳转', exact: true })
  await quick.getByRole('textbox', { name: '搜索页面', exact: true }).fill('Agent 管理')
  await expect(quick.getByRole('button', { name: /^外部接入/ })).toBeVisible()
  await quick.getByRole('button', { name: /^自建 Agent/ }).click()
  await expect(page).toHaveURL(/\/hosted-agents$/)
  expect(state.writes).toEqual([])
  expect(state.errors).toEqual([])
})

test('disabled self service keeps both methods visible with the reason', async ({ page }) => {
  const state = await setup(page)
  await page.route('**/api/v1/external-agents', route => route.fulfill({
    json: { data: { role: 'operator', calls_enabled: false, self_service_enabled: false, items: [] } },
  }))
  await page.goto('/external-agents?configure=1')
  await expect(page.getByText('外部接入未开启', { exact: true })).toBeVisible()
  await expect(page.getByRole('button', { name: '配置 Dify', exact: true })).toBeDisabled()
  await expect(page.getByRole('button', { name: '配置 通用 HTTP', exact: true })).toBeDisabled()
  await expect(page.getByRole('dialog')).toHaveCount(0)
  expect(state.writes).toEqual([])
  expect(state.errors).toEqual([])
})

for (const width of [1440, 390, 320]) test(`registration remains explicit and readable ${width}`, async ({ page }) => {
  mkdirSync(output, { recursive: true })
  await page.setViewportSize({ width, height: 950 })
  if (width === 390) await page.addInitScript(() => localStorage.setItem('agentchaos.theme', 'dark'))
  if (width === 320) await page.emulateMedia({ reducedMotion: 'reduce' })
  const state = await setup(page)
  await page.goto('/external-agents')
  await expect(page.getByRole('heading', { name: 'Agent 管理', exact: true, level: 1 })).toBeVisible()
  const [services, cases] = await Promise.all([
    page.getByRole('heading', { name: '外部服务', exact: true }).boundingBox(),
    page.getByRole('heading', { name: '对话用例', exact: true }).boundingBox(),
  ])
  expect(services && cases).toBeTruthy()
  if (width === 1440) expect(cases!.x).toBeGreaterThan(services!.x + services!.width)
  else expect(cases!.y).toBeGreaterThan(services!.y + services!.height)
  await page.getByRole('button', { name: '检查连接', exact: true }).click()
  await expect(page.getByRole('button', { name: '登记对象版本', exact: true })).toBeDisabled()
  expect(state.writes).toEqual([])
  await page.getByText('确认登记此版本；登记不启动测试', { exact: true }).click()
  await page.getByRole('button', { name: '登记对象版本', exact: true }).click()
  await expect(page.getByText('已登记对象版本 999', { exact: true })).toBeVisible()
  await page.locator('.external-cases nav button').first().click()
  await expect(page.getByRole('button', { name: '批准此修订', exact: true })).toHaveCount(0)
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  await page.screenshot({ path: resolve(output, `external-registration-${width}.png`), fullPage: true })
  expect(state.writes).toEqual(['/api/v1/external-agents/register']); expect(state.errors).toEqual([])
})

test('reviewer reads inputs and explicitly approves original hash', async ({ page }) => {
  const state = await setup(page, 'reviewer')
  await page.goto('/external-agents')
  await expect(page.getByRole('navigation', { name: 'Agent 管理页面' }).getByRole('link', { name: '自建 Agent' })).toHaveCount(0)
  await page.locator('.external-cases nav button').first().click()
  const approve = page.getByRole('button', { name: '批准此修订', exact: true })
  await expect(approve).toBeDisabled()
  await expect(page.getByText('机械界面输入，不是真人试用', { exact: true })).toBeVisible()
  await page.getByText('已核对输入与预期', { exact: true }).click()
  await approve.click()
  await expect(page.getByText('已批准，开发用例库可选用此修订', { exact: true })).toBeVisible()
  expect(state.writes).toEqual(['/api/v1/external-agents/cases/901/review'])
  expect(state.errors).toEqual([])
})

test('lost draft receipt is found by original content without a second write', async ({ page }) => {
  const state = await setup(page)
  let posts = 0, saved: unknown
  await page.route('**/api/v1/external-agents/cases', async route => {
    if (route.request().method() === 'GET') return route.fulfill({ json: { data: { items: saved ? [saved] : [] } } })
    posts++
    const body = route.request().postDataJSON()
    const draft = body.case
    expect(body.target_kind).toBe('external_http:example')
    expect(draft.review_status).toBe('draft')
    expect(draft.turns).toEqual([{ user: '第一轮' }, { user: '第二轮' }])
    saved = { ...caseRow, case_key: draft.case_key, content: {
      ...draft, fixture: { adapter_type: body.target_kind, reference_clock: draft.reference_clock },
      expected: { assertions: draft.assertions },
    } }
    return route.abort('failed')
  })
  await page.goto('/external-agents')
  await page.getByRole('button', { name: '检查连接', exact: true }).click()
  await page.getByText('确认登记此版本；登记不启动测试', { exact: true }).click()
  await page.getByRole('button', { name: '登记对象版本', exact: true }).click()
  await page.getByRole('button', { name: '创建测试用例', exact: true }).click()
  const dialog = page.getByRole('dialog', { name: '创建测试用例', exact: true })
  const caseKey = dialog.getByLabel('用例编号', { exact: true })
  await caseKey.click()
  await expect(caseKey).toHaveCSS('outline-offset', '-2px')
  await dialog.getByLabel('第 1 轮消息', { exact: true }).fill('第一轮')
  await expect(dialog.getByLabel('第 1 轮消息', { exact: true })).toHaveCSS('outline-offset', '-2px')
  await dialog.getByRole('button', { name: '添加一轮', exact: true }).click()
  await dialog.getByLabel('第 2 轮消息', { exact: true }).fill('第二轮')
  await dialog.getByLabel('应包含', { exact: true }).fill('收到')
  await dialog.getByRole('button', { name: '保存待审核用例', exact: true }).click()
  await expect(dialog.getByRole('alert')).toContainText('暂未收到保存结果')
  await dialog.getByRole('button', { name: '稍后查证', exact: true }).click()
  await page.getByRole('button', { name: '查证原草稿', exact: true }).click()
  await expect(dialog.getByLabel('第 2 轮消息', { exact: true })).toHaveValue('第二轮')
  await dialog.getByRole('button', { name: '查证或重试原草稿', exact: true }).click()
  await expect(page.getByRole('status').filter({ hasText: '已查到原草稿' })).toBeVisible()
  expect(posts).toBe(1)
  expect(state.writes).toEqual(['/api/v1/external-agents/register'])
  expect(state.errors).toEqual([])
})

test('wizard offers an external target and the fox links an observed worker blocker to the environment', async ({ page }) => {
  const state = await setup(page)
  let previews = 0
  const version = { id: 999, version_no: 1, target_id: 99, target: example.name, adapter_type: 'external_http:example', compatible: true, availability: 'current_source', model: 'external', config_hash: hash, prompt_hash: hash, graph_revision: 'external-dialogue-v1', adapter_revision: 'agentchaos-http-1' }
  await page.route('**/api/v1/workbench/**', route => {
    const path = new URL(route.request().url()).pathname
    const reply = (data: unknown) => route.fulfill({ json: { data } })
    if (path.endsWith('/runs')) return reply({ items: [], has_more: false, next_cursor: null })
    if (path.endsWith('/overview')) return reply({ identity: { username: 'mechanical-ui', role: 'operator' }, counts: { runs: 0, run_statuses: {}, development_cases: 1, targets: 1 }, executor: { paid_calls_enabled: false, worker_liveness: 'not_probed', concurrency: 1, observed_gateway_modes: [] }, versions: { items: [version], has_more: false, next_cursor: null, current_config_hash: hash } })
    if (path.endsWith('/cases')) return reply({ items: [{ id: 901, case_key: 'EXT-UI-CONTROL', revision: 1, category: 'normal', split: 'dev', review_status: 'approved', family_key: 'mechanical', content_hash: hash, turns: 1, adapter_type: 'external_http:example', knowledge_profile: 'not_applicable', default_knowledge_compatible: true }], has_more: false, next_cursor: null })
    if (path.endsWith('/run-plans') && route.request().method() === 'POST') {
      previews++
      const { configuration } = route.request().postDataJSON()
      const expiry = new Date(Date.now() + 60_000).toISOString()
      return reply({ plan_id: null, request_id: configuration.request_id, expires_at: expiry, queue_deadline: expiry, ready: false,
        blockers: ['worker'], checks: [{ id: 'worker', label: 'Worker', message: '暂未收到匹配的回执。', next_step: '核对运行环境。' }],
        configuration, effective_limits: configuration.limits, workflow: { dispatch: 'ready', differences: [] }, mode_label: '界面替身', boundary: '明确离线预检回执' })
    }
    return route.fulfill({ status: 503, json: { error: { message: 'Explicit UI control' } } })
  })
  await page.route('**/api/v1/fault-profiles?*', route => route.fulfill({ json: { data: { items: [], has_more: false, next_cursor: null } } }))
  await page.goto('/workbench')
  await page.getByRole('button', { name: '新建运行', exact: true }).first().click()
  const dialog = page.getByRole('dialog', { name: '新建运行', exact: true })
  await selectControl(page, dialog.getByRole('combobox', { name: '测试对象领域', exact: true }), { label: example.name })
  await dialog.getByRole('checkbox', { name: '运行用例 EXT-UI-CONTROL', exact: true }).check()
  await dialog.getByRole('button', { name: '下一步：运行条件', exact: true }).click()
  await expect(dialog.getByText('远端声明预算（人民币）', { exact: true })).toBeVisible()
  await expect(dialog.getByText('每执行消息发送上限', { exact: true })).toBeVisible()
  await dialog.getByRole('button', { name: '检查环境与配置', exact: true }).click()
  await expect(dialog.getByText('先核对 Worker 状态', { exact: true })).toBeVisible()
  await expect(dialog.getByRole('link', { name: '查看工程环境与启动指引', exact: true })).toHaveAttribute('href', '/environment#worker-operations')
  expect(previews).toBe(1)
  expect(state.writes).toEqual([]); expect(state.errors).toEqual([])
})

test('the fox reacts to an observed run completion and links to its recorded verdicts', async ({ page }) => {
  const { writes, errors } = await setup(page)
  const run = '00000000-0000-4000-8000-000000000044', cursor = `v1:${run}:0:0`
  let status = 'running', finish!: () => void
  const completed = new Promise<void>(resolve => { finish = resolve })
  await page.route(`**/api/v1/runs/${run}/**`, async route => {
    const path = new URL(route.request().url()).pathname
    if (path.endsWith('/stream')) {
      await completed
      return route.fulfill({ contentType: 'text/event-stream', body: 'event: stream.end\ndata: {}\n\n' })
    }
    const data = path.endsWith('/snapshot') ? { run_id: run, status, cursor, tail_cursor: cursor, event_count: 0,
      pending_model_observations: 0, manifest: { adapter_type: 'external_http:example' }, budget: {}, summary: {}, executions: [] }
      : { items: [], next_cursor: cursor, has_more: false }
    return route.fulfill({ json: { data } })
  })
  await page.goto(`/runs/${run}`)
  await expect(page.getByRole('button', { name: '打开测试助手', exact: true }).locator('[data-pose=ready]')).toBeVisible()
  status = 'completed'; finish()
  const hint = page.getByRole('region', { name: '小狐狸提示' })
  await expect(hint).toContainText('这次运行已结束')
  await hint.getByRole('button', { name: '查看判定', exact: true }).click()
  await expect(page).toHaveURL(url => url.searchParams.get('view') === 'assertions')
  await expect(hint).toBeHidden()
  expect(writes).toEqual([]); expect(errors).toEqual([])
})

test('connection dialog contains mouse and keyboard focus within the field borders', async ({ page }) => {
  const state = await setup(page)
  await page.setViewportSize({ width: 320, height: 900 })
  await page.route('**/api/v1/external-agents', route => route.fulfill({
    json: { data: { role: 'operator', calls_enabled: true, items: [], connection_profiles: [{
      id: 'example', label: '本地测试服务', endpoint: 'https://support.example.org/agentchaos/long-endpoint-path',
      default_timeout_seconds: 10, billing: 'free',
    }] } },
  }))
  await page.goto('/external-agents?configure=1')
  const dialog = page.getByRole('dialog', { name: '接入 Agent', exact: true })
  const destination = dialog.getByRole('combobox', { name: '服务地址', exact: true })
  const name = dialog.getByLabel('服务名称', { exact: true })
  const revision = dialog.getByLabel('服务版本', { exact: true })
  await destination.focus()
  await expect(destination).toHaveCSS('outline-offset', '-2px')
  await page.keyboard.press('Tab')
  await expect(name).toBeFocused()
  await expect(name).toHaveCSS('outline-width', '2px')
  await expect(name).toHaveCSS('outline-offset', '-2px')
  await revision.click()
  await expect(revision).toBeFocused()
  await expect(revision).toHaveCSS('outline-offset', '-2px')
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  expect(state.writes).toEqual([])
  expect(state.errors).toEqual([])
})

test('external overview orders messages and labels a reconciled receipt without changing execution status', async ({ page }) => {
  const { errors } = await setup(page)
  await page.setViewportSize({ width: 390, height: 844 })
  const run = '00000000-0000-4000-8000-000000000031'
  const first = '00000000-0000-4000-8000-000000000032'
  const second = '00000000-0000-4000-8000-000000000033'
  const cursor = `v1:${run}:0:0`
  const intent = (id: string, revision: number, text: string, answer?: string, late = false) => ({
    state: answer === undefined ? 'unknown' : 'received', late,
    request: { request_id: id, operation: 'execute', data: { text, expected_revision: revision } },
    response: answer === undefined ? null : { assistant_text: answer, state: 'completed' },
  })
  let lookedUp = 0
  let snapshots = 0, releaseOldSnapshot = () => {}
  const oldSnapshot = new Promise<void>(resolve => { releaseOldSnapshot = resolve })
  await page.route('**/api/v1/runs/**', async route => {
    const path = new URL(route.request().url()).pathname
    const reply = (data: unknown) => route.fulfill({ json: { data } })
    if (path.endsWith('/snapshot')) {
      const read = ++snapshots
      const reconciled = Boolean(lookedUp)
      if (read === 2) await oldSnapshot
      return reply({
        run_id: run, status: reconciled ? 'completed' : 'running', cursor, tail_cursor: cursor, event_count: 0,
        pending_model_observations: 0, budget: {}, summary: {}, manifest: { adapter_type: 'external_http:example' },
        executions: [{
          execution_id: first, repeat_no: 1, attempt: 1, case_key: 'EXT-UI-CONTROL', status: 'error',
          output: {},
          timing: { external_intents: {
            b: intent('b', 1, '第二轮输入', reconciled ? '补录的第二轮回复' : undefined, reconciled),
            a: intent('a', 0, '第一轮输入', '第一轮回复'),
            prep: { state: 'received', request: { request_id: 'prep', operation: 'prepare', data: {} } },
          }, external_cancellations: { c: { state: 'received', response: { status: 'already_terminal' } } } },
        }, {
          execution_id: second, repeat_no: 2, attempt: 1, case_key: 'EXT-UI-CONTROL', status: reconciled ? 'passed' : 'running',
          output: reconciled ? { assistant_text: '历史保存回答' } : {}, timing: {},
        }],
      })
    }
    if (path.endsWith('/events')) return reply({ items: [], next_cursor: cursor, has_more: false })
    if (path.endsWith('/stream')) return route.fulfill({ contentType: 'text/event-stream', body: 'event: stream.end\ndata: {}\n\n' })
    if (path.endsWith(`/${first}/external-receipt`) && route.request().method() === 'POST') {
      lookedUp++
      return reply({ items: [{ request_id: 'b', status: 'received', response: { assistant_text: '补录的第二轮回复', state: 'completed' } }], inputs_resent: 0, execution_status_unchanged: true })
    }
    throw new Error(`Unexpected route ${path}`)
  })
  await page.goto(`/runs/${run}`)
  const turns = page.getByRole('list', { name: '多轮对话' }).getByRole('listitem')
  const dialogue = page.locator('summary').filter({ hasText: '查看多轮对话' })
  const overview = page.getByRole('region', { name: '执行结果', exact: true })
  await expect(overview.getByText('1 / 2 轮', { exact: true })).toBeVisible()
  await expect(overview.getByText('1 轮待查明')).toBeVisible()
  await expect(turns).toHaveCount(0)
  await dialogue.press('Enter')
  await expect(turns).toHaveCount(2)
  await expect(turns.nth(0)).toContainText('第一轮输入')
  await expect(turns.nth(0)).toContainText('第一轮回复')
  await expect(turns.nth(1)).toContainText('回执待查明')
  await expect(turns.nth(1)).toContainText('第二轮输入')
  const audit = page.getByRole('list', { name: '外部请求阶段' }).getByRole('listitem')
  await expect(audit).toHaveCount(0)
  expect(lookedUp).toBe(0)
  await expect.poll(() => snapshots).toBe(2)
  await page.getByRole('button', { name: '前往链路诊断', exact: true }).click()
  await expect(page.getByRole('tab', { name: '链路诊断' })).toHaveAttribute('aria-selected', 'true')
  await expect(turns).toHaveCount(0)
  await expect(audit).toHaveCount(4)
  await expect(audit.nth(0)).toContainText('准备会话')
  await expect(audit.nth(2).locator('summary')).toContainText('第 2 轮消息')
  await expect(audit.nth(2).locator('summary')).toContainText('回执待查明')
  const inspector = page.getByRole('region', { name: '节点证据', exact: true })
  await expect(inspector).toContainText('第二轮输入')
  await page.getByRole('button', { name: '上一个节点' }).click()
  await expect(inspector).toContainText('第一轮回复')
  await expect(inspector).not.toContainText('第二轮输入')
  await page.getByRole('button', { name: '下一个节点' }).click()
  await expect(inspector).toContainText('第二轮输入')
  if (process.env.AC_E2E_EVIDENCE_DIR) {
    await page.setViewportSize({ width: 390, height: 1510 })
    await page.locator('.agent-run-view').evaluate(el => el.scrollIntoView({ block: 'center', behavior: 'instant' }))
    await page.locator('.agent-run-view').screenshot({ path: resolve(output, 'external-diagnosis.png'), animations: 'disabled' })
    await page.setViewportSize({ width: 390, height: 844 })
  }
  await expect(audit.last().locator('summary')).toContainText('远端任务此前已结束')
  await audit.nth(2).locator('summary').click()
  await expect(audit.nth(2).getByText('b', { exact: true })).toBeVisible()
  await audit.nth(2).locator('summary').click()
  expect(lookedUp).toBe(0)
  await page.getByRole('button', { name: '查证原回执', exact: true }).click()
  await expect(page.getByRole('status').filter({ hasText: '已查到 1 条原回执' })).toBeVisible()
  await expect.poll(() => snapshots).toBe(3)
  const selection = page.getByRole('combobox', { name: '选择外部执行' })
  await expect(selection.locator('option').nth(1)).toHaveText(/第 2 次执行 · 通过/)
  releaseOldSnapshot()
  await expect(page.getByText('事件已同步', { exact: true })).toBeVisible()
  await expect(audit.nth(2).locator('summary')).toContainText('补录回执')
  await page.getByRole('tab', { name: '结果概览' }).click()
  await expect(audit).toHaveCount(0)
  await expect(overview.getByText('2 / 2 轮', { exact: true })).toBeVisible()
  await expect(overview.getByText('1 轮为补录回执')).toBeVisible()
  await expect(overview.getByRole('heading', { name: '最近一轮回答（补录）' })).toBeVisible()
  await dialogue.click()
  await expect(turns.nth(1)).toContainText('补录回执')
  await expect(turns.nth(1)).toContainText('补录的第二轮回复')
  await expect(selection.locator('option:checked')).toHaveText(/第 1 次执行 · 执行错误/)
  await selection.selectOption(second)
  await expect(page.getByText('历史保存回答', { exact: true })).toBeVisible()
  await expect(turns).toHaveCount(0)
  await expect(page.getByText('已查到 1 条原回执。', { exact: true })).toHaveCount(0)
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  expect(lookedUp).toBe(1); expect(errors).toEqual([])
})

test('Dify cost limits explain the disabled actions and allow probing after correction', async ({ page }, testInfo) => {
  const { writes, errors } = await setup(page)
  const id = 'user-dify-ui-fixture'
  const probes: number[] = []
  await page.route('**/api/v1/external-agents', route => route.fulfill({ json: { data: {
    role: 'operator', calls_enabled: true, self_service_enabled: true,
    items: [{ registered_id: id, name: 'li', revision: 'li-v1', protocol: 'dify', billing: 'external_account', enabled: true, personal: true }],
  } } }))
  await page.route('**/api/v1/workbench/versions?**', route => route.fulfill({ json: { data: {
    items: [{ adapter_type: `external_http:${id}`, compatible: true }], has_more: false, next_cursor: null,
  } } }))
  await page.route('**/api/v1/external-agents/trace-setup?**', route => route.fulfill({ json: { data: {
    path: '/api/v1/external-trace/sample', token: 'synthetic-trace-receiver',
  } } }))
  await page.route('**/api/v1/external-agents/self-service/challenge', route => route.fulfill({ json: { data: { managed: true } } }))
  await page.route('**/api/v1/external-agents/self-service/test-turn', route => {
    probes.push(route.request().postDataJSON().connect.cost_upper_microusd)
    return route.fulfill({ json: { data: { status: 'received', assistant_text: '连接成功', latency_ms: 320 } } })
  })

  await page.setViewportSize({ width: 1440, height: 900 })
  await page.goto('/external-agents')
  const trace = page.getByRole('button', { name: '轨迹设置', exact: true })
  await expect(trace).toBeVisible()
  await expect(trace).toHaveCSS('box-shadow', 'none')
  await page.screenshot({ path: testInfo.outputPath('external-services-desktop.png'), animations: 'disabled' })
  await page.setViewportSize({ width: 390, height: 844 })
  await trace.press('Enter')
  const traceDialog = page.getByRole('dialog', { name: '配置 OpenTelemetry', exact: true })
  await expect(traceDialog).toBeVisible()
  const checkboxHeight = await traceDialog.getByText('显示令牌', { exact: true }).locator('..').evaluate(el => el.clientHeight)
  expect(checkboxHeight).toBeGreaterThanOrEqual(44)
  await page.keyboard.press('Escape')
  await expect(traceDialog).toBeHidden()
  await expect(trace).toBeFocused()

  await page.getByRole('button', { name: '配置 Dify', exact: true }).click()
  const dialog = page.getByRole('dialog', { name: '接入 Agent', exact: true })
  await dialog.getByRole('button', { name: '继续配置', exact: true }).click()
  await dialog.getByLabel('服务名称', { exact: true }).fill('li')
  await dialog.getByLabel('Dify API 密钥', { exact: true }).fill('synthetic-dify-fixture-key')
  const cost = dialog.getByLabel('单次费用上限（美元）', { exact: true })
  const hint = dialog.locator('#external-cost-hint')
  const submit = dialog.getByRole('button', { name: '验证并接入', exact: true })
  const ping = dialog.getByRole('button', { name: '发送探活消息', exact: true })
  await expect(hint).toHaveText('允许填写 0.000001 至 0.1 美元。')
  await dialog.getByRole('button', { name: '手动填写 inputs', exact: true }).press('Enter')
  const inputs = dialog.getByLabel('手动配置 inputs（JSON）', { exact: true })
  await expect(inputs).toBeFocused()
  await inputs.fill('{"inputs":{}}')
  await dialog.locator('summary', { hasText: '保存前即时探活试聊' }).press('Enter')
  await cost.fill('1')
  await expect(cost).toHaveAttribute('aria-invalid', 'true')
  await expect(cost).toHaveAccessibleDescription('金额超出范围，请输入 0.000001 至 0.1 美元。')
  await expect(ping).toBeDisabled()
  await expect(submit).toBeDisabled()
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  await dialog.screenshot({ path: testInfo.outputPath('dify-cost-feedback-phone.png'), animations: 'disabled' })

  await cost.fill('0')
  await expect(cost).toHaveAttribute('aria-invalid', 'true')
  await cost.fill('0.0000016')
  await expect(cost).toHaveAccessibleDescription('金额最多保留 6 位小数，允许填写 0.000001 至 0.1 美元。')
  await expect(ping).toBeDisabled()
  await expect(submit).toBeDisabled()
  await cost.fill('0.000001')
  await expect(submit).toBeEnabled()
  await cost.fill('0.1')
  await expect(submit).toBeEnabled()
  await cost.fill('0.002')
  await expect(cost).not.toHaveAttribute('aria-invalid', 'true')
  await expect(ping).toBeEnabled()
  await ping.click()
  await expect(dialog.getByText('探活成功', { exact: true })).toBeVisible()
  expect(probes).toEqual([2000])
  expect(writes).toEqual([])
  expect(errors).toEqual([])
})

test('recognizes Dify share URLs before DNS and switches only on user action', async ({ page }) => {
  const { writes, errors } = await setup(page, 'user')
  const challenges: unknown[] = []
  await page.setViewportSize({ width: 320, height: 844 })
  await page.route('**/api/v1/external-agents', route => route.fulfill({
    json: { data: { role: 'user', calls_enabled: true, self_service_enabled: true, items: [] } },
  }))
  await page.route('**/api/v1/external-agents/self-service/challenge', route => {
    const body = route.request().postDataJSON()
    challenges.push(body)
    const data = body.endpoint === 'https://api.dify.ai/v1'
      ? { managed: true }
      : { name: '_agentchaos.dify.example.org', value: 'synthetic-dns-challenge' }
    return route.fulfill({ json: { data } })
  })
  await page.goto('/external-agents?configure=1')
  const dialog = page.getByRole('dialog', { name: '接入 Agent', exact: true })
  const address = dialog.getByLabel('Agent 服务地址', { exact: true })
  const suggest = dialog.getByRole('button', { name: '切换到 Dify', exact: true })
  await address.fill('https://udify.app.example.org/agent/sample')
  await expect(suggest).toHaveCount(0)
  await address.fill('https://api.dify.ai/v1/chat-messages')
  await expect(suggest).toBeVisible()
  await expect(dialog.getByRole('radio', { name: '通用 HTTP（JSON）', exact: true })).toBeChecked()
  await address.fill('https://udify.app/agent/sample，')
  await expect(dialog.getByText('这是 Dify 分享页。请使用 Dify API 地址接入。')).toBeVisible()
  await expect(dialog.getByRole('button', { name: '获取域名验证记录', exact: true })).toBeDisabled()
  await address.press('Enter')
  expect(challenges).toEqual([])
  mkdirSync(output, { recursive: true })
  await dialog.screenshot({ path: resolve(output, 'dify-share-suggestion.png') })
  await suggest.click()
  await expect(dialog.getByRole('radio', { name: 'Dify', exact: true })).toBeChecked()
  await expect(address).toHaveValue('https://api.dify.ai/v1')
  await expect(address).toBeFocused()
  expect(challenges).toEqual([])
  await address.fill('https://api.dify.ai/v1/./chat-messages?')
  await dialog.getByRole('button', { name: '继续配置', exact: true }).click()
  await expect(address).toHaveValue('https://api.dify.ai/v1')
  await expect(dialog.getByLabel('Dify API 密钥', { exact: true })).toBeVisible()
  await expect(dialog.getByRole('region', { name: '域名验证' })).toHaveCount(0)
  expect(challenges).toEqual([{ endpoint: 'https://api.dify.ai/v1', protocol: 'dify' }])
  await address.fill('https://dify.example.org/v1')
  await dialog.getByRole('button', { name: '获取域名验证记录', exact: true }).click()
  const secret = dialog.getByLabel('Dify API 密钥', { exact: true })
  await secret.fill('synthetic-private-host-token')
  await address.fill('https://udify.app/chat/sample')
  await dialog.getByRole('button', { name: '使用 Dify API 地址', exact: true }).click()
  await dialog.getByRole('button', { name: '继续配置', exact: true }).click()
  await expect(secret).toHaveValue('')
  await expect(dialog.getByRole('button', { name: '验证并接入', exact: true })).toBeDisabled()
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  expect(writes).toEqual([])
  expect(errors).toEqual([])
})

test('diagnosis shows the HTTP response under its original request', async ({ page }) => {
  const { writes, errors } = await setup(page)
  const lookups: string[] = []
  await page.setViewportSize({ width: 390, height: 844 })
  const run = '00000000-0000-4000-8000-000000000034'
  const execution = '00000000-0000-4000-8000-000000000035'
  const original = '00000000-0000-4000-8000-000000000036'
  const prior = '00000000-0000-4000-8000-000000000037'
  const cursor = 'v1:' + run + ':0:0'
  await page.route('**/api/v1/runs/**', route => {
    const path = new URL(route.request().url()).pathname
    const reply = (data: unknown) => route.fulfill({ json: { data } })
    if (path.endsWith('/external-receipt')) {
      expect(route.request().method()).toBe('POST')
      expect(route.request().postDataJSON()).toEqual({})
      lookups.push(path)
      return reply({ items: [{ request_id: original, status: 'fact_observed' }], inputs_resent: 0 })
    }
    if (path.endsWith('/snapshot')) return reply({
      run_id: run, status: 'completed', cursor, tail_cursor: cursor, event_count: 0,
      pending_model_observations: 0, budget: {}, summary: {},
      manifest: { adapter_type: 'external_http:example', external_fault: null },
      executions: [{
        execution_id: execution, case_key: 'EXT-HTTP-400', status: 'inconclusive',
        output: { external_evidence: { transport: { status: 'unknown', reason: '等待 HTTP 回执。' } } },
        timing: { external_intents: {
          [prior]: { state: 'received', request: { operation: 'execute', request_id: prior,
            data: { text: '第一轮', expected_revision: 0 } }, response: { state: 'completed', assistant_text: '已回复' },
            transport_error: { status: 'unknown', request_id: original, http_status: 503, reason: '诊断不属于这一轮' } },
          [original]: { state: 'unknown', request: { operation: 'execute', request_id: original,
            data: { text: '第二轮', expected_revision: 1 } },
            transport_error: { status: 'unknown', request_id: original, http_status: 400,
              content_type: 'application/json', reason: '外部服务拒绝了请求。请核对必填字段和服务支持的响应模式。' } },
        } },
      }],
    })
    if (path.endsWith('/events')) return reply({ items: [], next_cursor: cursor, has_more: false })
    if (path.endsWith('/stream')) return route.fulfill({ contentType: 'text/event-stream', body: 'event: stream.end\ndata: {}\n\n' })
    writes.push(path)
    return route.fulfill({ status: 503, json: { error: { message: 'Test route not covered' } } })
  })
  await page.goto('/runs/' + run)
  const turns = page.getByRole('list', { name: '多轮对话' }).getByRole('listitem')
  const overview = page.getByRole('region', { name: '执行结果', exact: true })
  await expect(overview.getByText('1 轮有明确异常')).toBeVisible()
  await expect(overview.getByText('HTTP 400', { exact: true })).toBeHidden()
  await page.locator('summary').filter({ hasText: '查看多轮对话' }).click()
  await expect(turns.first()).not.toContainText('HTTP')
  await expect(turns.last()).toContainText('HTTP 响应失败')
  await expect(turns.last()).toContainText('HTTP 400')
  await expect(turns.last()).toContainText('回执待查明')
  await page.getByRole('button', { name: '前往链路诊断' }).click()
  await expect(page.getByRole('tabpanel', { name: '链路诊断' })).toBeFocused()
  const rows = page.getByRole('list', { name: '外部请求阶段' }).getByRole('listitem')
  await expect(rows).toHaveCount(2)
  await expect(rows.first().locator('summary')).not.toContainText('HTTP 400')
  await expect(rows.last().locator('summary')).toContainText('HTTP 400')
  await rows.last().locator('summary').press('Enter')
  await expect(rows.last().getByText(original, { exact: true })).toBeVisible()
  await expect(rows.last().getByText('application/json', { exact: true })).toBeVisible()
  await expect(rows.last().getByText('外部服务拒绝了请求。请核对必填字段和服务支持的响应模式。', { exact: true })).toBeVisible()
  await page.getByRole('button', { name: '查证原请求', exact: true }).click()
  await expect(page.getByText('已查到 1 条原请求的业务状态。', { exact: true })).toBeVisible()
  await expect(rows.last().locator('summary')).toContainText('回执待查明')
  await expect(page.getByLabel('选择外部执行', { exact: true })).toContainText('证据不足')
  expect(lookups).toEqual([`/api/v1/runs/${run}/executions/${execution}/external-receipt`])
  mkdirSync(output, { recursive: true })
  await rows.last().screenshot({ path: resolve(output, 'external-http-400.png') })
  expect(writes).toEqual([])
  expect(errors).toEqual([])
})

test('legacy unknown, partial timeout and a reported remote failure stay distinct', async ({ page }) => {
  const { writes, errors } = await setup(page)
  const run = '00000000-0000-4000-8000-000000000051'
  const cursor = `v1:${run}:0:0`
  const executions = ['legacy', 'timeout', 'remote-failed'].map((key, index) => {
    const execution = `00000000-0000-4000-8000-00000000006${index}`
    const id = `00000000-0000-4000-8000-00000000007${index}`
    const remote = key === 'remote-failed'
    return { execution_id: execution, case_key: key, status: remote ? 'failed' : 'inconclusive',
      timing: { external_intents: { [id]: {
        state: remote ? 'received' : 'unknown',
        request: { operation: 'execute', request_id: id, data: { text: '原测试消息', expected_revision: 0 } },
        response: remote ? { state: 'failed' } : null,
        transport_error: key === 'timeout' ? { status: 'unknown', request_id: id, error_kind: 'timeout', http_status: 200,
          reason: '等待外部服务响应超时。请按原请求查证。' } : undefined,
      } } } }
  })
  await page.route(`**/api/v1/runs/${run}/**`, route => {
    const path = new URL(route.request().url()).pathname
    if (path.endsWith('/stream')) return route.fulfill({ contentType: 'text/event-stream', body: 'event: stream.end\ndata: {}\n\n' })
    const data = path.endsWith('/snapshot') ? { run_id: run, status: 'completed', cursor, tail_cursor: cursor,
      event_count: 0, pending_model_observations: 0, budget: {}, summary: {}, manifest: { adapter_type: 'external_http:example', external_fault: null }, executions }
      : { items: [], next_cursor: cursor, has_more: false }
    return route.fulfill({ json: { data } })
  })
  await page.goto(`/runs/${run}`)
  const turn = page.getByRole('list', { name: '多轮对话' }).getByRole('listitem')
  const dialogue = page.locator('summary').filter({ hasText: '查看多轮对话' })
  await dialogue.click()
  await expect(turn).toContainText('回执待查明')
  await expect(turn).not.toContainText('HTTP')
  const hint = page.getByRole('region', { name: '小狐狸提示' })
  await expect(hint).toContainText('这条执行的外部回执还有待核对')
  await hint.getByRole('button', { name: '查看原请求', exact: true }).click()
  await expect(page).toHaveURL(url => url.searchParams.get('view') === 'diagnosis' && url.searchParams.get('execution') === executions[0]!.execution_id)
  await page.getByRole('tab', { name: '结果概览', exact: true }).click()
  await expect(hint).toBeHidden()
  const picker = page.getByLabel('选择外部执行', { exact: true })
  await picker.selectOption(executions[1]!.execution_id)
  await dialogue.click()
  await expect(turn).toContainText('等待响应超时')
  await expect(turn).toContainText('HTTP 200')
  await expect(turn).toContainText('回执待查明')
  await picker.selectOption(executions[2]!.execution_id)
  await dialogue.click()
  await expect(turn).toContainText('远端失败')
  await expect(hint).toBeHidden()
  await expect(turn).not.toContainText('回执待查明')
  await expect(page.getByRole('button', { name: '前往链路诊断' })).toHaveCount(0)
  await expect(page).toHaveURL(url => url.searchParams.get('execution') === executions[2]!.execution_id)
  await page.reload()
  await dialogue.click()
  await expect(turn).toContainText('远端失败')
  expect(writes).toEqual([])
  expect(errors).toEqual([])
})
