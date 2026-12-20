import { expect, test, type Page } from '@playwright/test'
import { mkdirSync } from 'node:fs'
import { resolve } from 'node:path'
import { selectControl } from './select-control'

test('member connects a native HTTP Agent, adds a retrieval check and selects a fault', async ({ page }) => {
  const endpoint = 'https://agent.example.org/chat'
  const kind = 'external_http:user-' + 'a'.repeat(32)
  const token = 'synthetic-acceptance-token'
  const paths: string[] = []
  let connected = false, row: any
  await page.setViewportSize({ width: 390, height: 820 })
  await page.route('**/api/v1/**', async route => {
    const req = route.request(), path = new URL(req.url()).pathname
    const reply = (data: unknown) => route.fulfill({ json: { data, request_id: 'self-service-ui' } })
    if (path.endsWith('/auth/session')) return reply({ user_id: 1, username: 'me', role: 'user', csrf_token: 'self-service-fixture', idle_expires_at: Date.now()/1000+3600, absolute_expires_at: Date.now()/1000+7200, idle_seconds: 3600 })
    if (req.method() === 'POST') paths.push(path)
    if (path.endsWith('/external-agents')) return reply({ role: 'user', calls_enabled: true, self_service_enabled: true, connection_profiles: [],
      items: connected ? [{ registered_id: kind.slice('external_http:'.length), name: '我的 Agent', revision: 'v1', enabled: true, billing: 'free', author_relation: 'external_developer', personal: true, protocol: 'http-json' }] : [] })
    if (path.endsWith('/self-service/challenge')) {
      expect(req.postDataJSON()).toEqual({ endpoint, protocol: 'http-json' })
      return reply({ name: '_agentchaos.agent.example.org', value: 'agentchaos-synthetic-dns' })
    }
    if (path.endsWith('/self-service/connect')) {
      expect(req.postDataJSON()).toMatchObject({
        endpoint, protocol: 'http-json', name: '我的 Agent', revision: 'v1',
        access_token: token, cost_upper_microusd: 0,
        http: { message_field: 'message', answer_path: 'data.answer', retrieval_path: 'metadata.documents' },
      })
      connected = true
      return reply({ registered_id: kind.slice('external_http:'.length), version_id: 123 })
    }
    if (path.endsWith('/external-agents/cases')) {
      if (req.method() === 'GET') return reply({ items: row ? [row] : [] })
      const body = req.postDataJSON()
      expect(body.target_kind).toBe(kind)
      expect(body.case.turns).toEqual([{ user: '请问怎么使用？' }])
      expect(body.case.schema_version).toBe('external-reliability-1')
      expect(body.case.assertions).toContainEqual({
        type: 'external_retrieval_top_k', k: 3, document_ids: ['returns-policy-v1'], turn: null,
      })
      row = { id: 901, case_key: body.case.case_key, review_status: 'draft', runnable: true, content_hash: 'a'.repeat(64),
        content: { turns: body.case.turns, expected: { assertions: body.case.assertions }, fixture: { adapter_type: kind } } }
      return reply({ id: row.id, review_status: row.review_status, runnable: row.runnable, content_hash: row.content_hash })
    }
    const v = { id: 123, version_no: 1, target: '我的 Agent', target_id: 5, adapter_type: kind, compatible: true, capabilities: { http_faults: true } }
    if (path.endsWith('/workbench/versions')) return reply({ items: [v], has_more: false })
    if (path.endsWith('/workbench/overview')) return reply({ versions: { items: [v], has_more: false } })
    if (path.endsWith('/workbench/cases')) return reply({ items: [{ ...row, adapter_type: kind, default_knowledge_compatible: true }], has_more: false })
    if (path.endsWith('/fault-profiles')) return reply({ items: [], has_more: false })
    if (path.endsWith('/copilot/access')) return reply({ enabled: false })
    return route.fulfill({ status: 503, json: { error: { code: 'fixture', message: 'Test route not covered' } } })
  })
  await page.goto('/external-agents?configure=1')
  const modal = page.getByRole('dialog', { name: '接入 Agent' })
  await expect(modal.getByRole('radio', { name: '通用 HTTP（JSON）', exact: true })).toBeChecked()
  await modal.getByLabel('Agent 服务地址').fill(endpoint)
  await modal.getByRole('button', { name: '获取域名验证记录' }).click()
  await expect(modal.getByLabel('记录名称')).toHaveValue('_agentchaos.agent.example.org')
  await modal.getByLabel('服务名称').fill('我的 Agent')
  await modal.getByLabel('服务版本').fill('v1')
  await modal.getByLabel('服务访问令牌').fill(token)
  await expect(modal.getByLabel('服务访问令牌')).toHaveAttribute('type', 'password')
  await modal.getByLabel('回复路径').fill('data.answer')
  await modal.getByText('检索、业务查证与附加字段', { exact: true }).click()
  await modal.getByLabel('检索来源列表路径').fill('metadata.documents')
  await modal.getByRole('button', { name: '验证域名并登记' }).click()
  await expect(modal).toBeHidden()
  await expect(page.getByText('已登记对象版本 123')).toBeVisible()
  await page.getByRole('button', { name: '创建测试用例' }).click()
  await page.getByLabel('第 1 轮消息').fill('请问怎么使用？')
  await page.getByLabel('应包含').fill('收到')
  await page.getByRole('checkbox', { name: '检索命中' }).check()
  await page.getByLabel('预期文档 ID').fill('returns-policy-v1')
  await page.getByRole('button', { name: '保存测试用例', exact: true }).click()
  await expect(page.getByText('用例已保存，可以运行')).toBeVisible()
  await expect(page.getByText('可运行', { exact: true })).toBeVisible()
  await page.getByRole('button', { name: '使用此用例新建运行' }).click()
  const wizard = page.getByRole('dialog', { name: '新建运行' })
  await expect(wizard.getByText(row.case_key, { exact: true })).toBeVisible()
  await expect(wizard.getByText(/等待审核|该用例修订当前不可运行/)).toHaveCount(0)
  await expect(wizard.getByRole('combobox', { name: '故障配置' })).toBeVisible()
  await selectControl(page, wizard.getByRole('combobox', { name: '故障配置' }), { label: '回执超时 · 故障组' })
  await expect(wizard.getByText('回执超时 · 故障组', { exact: true })).toBeVisible()
  expect(paths).toEqual(['/api/v1/external-agents/self-service/challenge', '/api/v1/external-agents/self-service/connect', '/api/v1/external-agents/cases'])
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
})

const schemaHash = 'd'.repeat(64)
const syntheticKey = 'synthetic-dify-inputs-key'
const pictures = process.env.AC_E2E_EVIDENCE_DIR ?? resolve(import.meta.dirname, '../../.local/dify-input-ui')

async function openDify(page: Page, discovery: unknown, authFailure = false) {
  const previews: unknown[] = [], registrations: unknown[] = [], unexpected: string[] = [], errors: string[] = []
  let connected = false
  const service = { registered_id: 'user-' + 'a'.repeat(32), name: '我的 Dify', revision: 'v1', enabled: true,
    billing: 'external_account', author_relation: 'external_developer', personal: true, protocol: 'dify' }
  page.on('pageerror', error => errors.push(error.message))
  await page.route('**/*', route => {
    const url = new URL(route.request().url())
    if (url.hostname === '127.0.0.1') return route.continue()
    unexpected.push(url.origin)
    return route.abort()
  })
  await page.route('**/api/v1/**', async route => {
    const req = route.request(), path = new URL(req.url()).pathname
    const reply = (data: unknown) => route.fulfill({ json: { data, request_id: 'dify-inputs-ui' } })
    const failed = () => route.fulfill({ status: 503, json: { error: { code: 'external_result_unknown', message: '外部服务拒绝鉴权。' } } })
    if (path.endsWith('/auth/session')) return reply({ user_id: 1, username: 'fixture-user', role: 'user', csrf_token: 'dify-fixture', idle_expires_at: Date.now()/1000+3600, absolute_expires_at: Date.now()/1000+7200, idle_seconds: 3600 })
    if (path.endsWith('/external-agents')) return reply({ role: 'user', calls_enabled: true, self_service_enabled: true, items: connected ? [service] : [] })
    if (path.endsWith('/external-agents/cases')) return reply({ items: [] })
    if (path.endsWith('/workbench/versions')) return reply({ items: [], has_more: false, next_cursor: null })
    if (path.endsWith('/copilot/access')) return reply({ enabled: false })
    if (path.endsWith('/self-service/challenge')) {
      expect(req.postDataJSON()).toEqual({ endpoint: 'https://api.dify.ai/v1', protocol: 'dify' })
      return reply({ managed: true })
    }
    if (path.endsWith('/self-service/dify-inputs')) {
      expect(req.method()).toBe('POST')
      expect(req.postDataJSON()).toMatchObject({ endpoint: 'https://api.dify.ai/v1', protocol: 'dify', name: '我的 Dify' })
      previews.push(req.postDataJSON())
      return authFailure ? failed() : reply(discovery)
    }
    if (path.endsWith('/self-service/connect')) {
      registrations.push(req.postDataJSON())
      if (authFailure) return failed()
      connected = true
      return reply({ registered_id: service.registered_id, version_id: 42 })
    }
    unexpected.push(path)
    return route.abort()
  })
  await page.goto('/external-agents?configure=1')
  const modal = page.getByRole('dialog', { name: '接入 Agent', exact: true })
  await modal.getByRole('radio', { name: 'Dify', exact: true }).check()
  await modal.getByRole('button', { name: '继续配置', exact: true }).click()
  await modal.getByLabel('服务名称', { exact: true }).fill('我的 Dify')
  const key = modal.getByLabel('Dify API 密钥', { exact: true })
  await key.fill(syntheticKey)
  await modal.getByLabel('单次费用上限（美元）', { exact: true }).fill('0.01')
  return { modal, key, previews, registrations, unexpected, errors }
}

test.describe('Dify required inputs on a phone', () => {
  test.use({ viewport: { width: 320, height: 850 }, hasTouch: true })

  test('discovers required fields, clears stale values and submits typed inputs', async ({ page }) => {
    await page.emulateMedia({ reducedMotion: 'reduce' })
    const state = await openDify(page, { status: 'available', schema_hash: schemaHash, fields: [
      { variable: 'topic', label: '主题', type: 'text-input', max_length: 12 },
      { variable: 'notes', label: '说明', type: 'paragraph' },
      { variable: 'count', label: '数量', type: 'number' },
      { variable: 'team', label: '分组', type: 'select', options: ['a', 'b'] },
      { variable: 'confirmed', label: '是否确认', type: 'checkbox' },
    ] })
    const { modal, key, previews, registrations } = state
    const discover = modal.getByRole('button', { name: '识别必填字段', exact: true })
    const register = modal.getByRole('button', { name: '验证并接入', exact: true })
    expect(previews).toEqual([])
    await expect(register).toBeDisabled()
    await discover.press('Enter')
    const topic = modal.getByLabel('主题 topic', { exact: true })
    await expect(topic).toBeFocused()
    await expect(topic).toHaveAttribute('maxlength', '12')
    await topic.fill('旧应用草稿')
    await key.fill('synthetic-dify-different-app')
    await expect(topic).toHaveCount(0)
    await expect(register).toBeDisabled()
    await discover.tap()
    await expect(topic).toHaveValue('')
    expect(previews).toHaveLength(2)
    expect(registrations).toEqual([])
    await topic.fill('订单咨询')
    await modal.getByLabel('说明 notes', { exact: true }).fill('仅供测试\n第二行说明')
    await modal.getByLabel('数量 count', { exact: true }).fill('0')
    await modal.getByRole('combobox', { name: '分组 team', exact: true }).selectOption('b')
    await modal.getByRole('combobox', { name: '是否确认 confirmed', exact: true }).selectOption({ label: '否' })
    expect(await topic.evaluate(element => element.getBoundingClientRect().height)).toBeGreaterThanOrEqual(44)
    expect(await topic.evaluate(element => getComputedStyle(element).fontSize)).toBe('16px')
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
    mkdirSync(pictures, { recursive: true })
    await modal.getByRole('group', { name: 'Dify 应用输入' }).screenshot({ path: resolve(pictures, 'dify-guided-inputs-mobile.png'), animations: 'disabled' })
    await modal.getByRole('button', { name: '手动填写 inputs', exact: true }).tap()
    const manual = modal.getByLabel('手动配置 inputs（JSON）', { exact: true })
    expect(JSON.parse(await manual.inputValue()).inputs).toMatchObject({ confirmed: false, count: 0 })
    await manual.fill(JSON.stringify({ inputs: { ...JSON.parse(await manual.inputValue()).inputs, locale: 'zh' } }))
    await modal.getByRole('button', { name: '使用字段表单', exact: true }).tap()
    await expect(register).toBeEnabled()
    await register.click()
    await expect(modal).toBeHidden()
    expect(registrations).toHaveLength(1)
    expect(registrations[0]).toMatchObject({ expected_inputs_hash: schemaHash, http: { body_fields: { inputs: {
      topic: '订单咨询', notes: '仅供测试\n第二行说明', count: 0, team: 'b', confirmed: false, locale: 'zh',
    } } } })
    expect(state.unexpected).toEqual([])
    expect(state.errors).toEqual([])
  })
})

test('an unsupported Dify field exposes manual JSON with input checks', async ({ page }) => {
  const state = await openDify(page, { status: 'unavailable', reason: 'unsupported_field', schema_hash: schemaHash })
  const { modal } = state
  await modal.getByRole('button', { name: '识别必填字段', exact: true }).click()
  await expect(modal.getByText('应用含自动表单暂不支持的必填字段，请手动填写 inputs。', { exact: true })).toBeVisible()
  const edit = modal.getByLabel('手动配置 inputs（JSON）', { exact: true })
  await expect(edit).toBeFocused()
  const register = modal.getByRole('button', { name: '验证并接入', exact: true })
  await edit.fill('{"inputs":[]}')
  await register.click()
  await expect(modal.getByRole('alert')).toContainText('Dify inputs 需填写 JSON 对象')
  await edit.fill('{"inputs":{"count":1e999}}')
  await register.click()
  await expect(modal.getByRole('alert')).toContainText('有限、可准确表示的 JSON 数字')
  expect(state.registrations).toEqual([])
  await edit.fill('{"inputs":{"file":{"upload_file_id":"synthetic-file-id"}}}')
  mkdirSync(pictures, { recursive: true })
  await modal.screenshot({ path: resolve(pictures, 'dify-manual-inputs-desktop.png'), animations: 'disabled' })
  await register.click()
  await expect(modal).toBeHidden()
  expect(state.registrations).toHaveLength(1)
  expect(state.registrations[0]).toMatchObject({ http: { body_fields: { inputs: { file: { upload_file_id: 'synthetic-file-id' } } } } })
  expect(state.unexpected).toEqual([])
  expect(state.errors).toEqual([])
})

test('Dify credential failures keep manual input available without registering', async ({ page }) => {
  const state = await openDify(page, undefined, true)
  const { modal } = state
  await modal.getByRole('button', { name: '识别必填字段', exact: true }).click()
  await expect(modal.getByText(/字段识别未完成/)).toBeVisible()
  const edit = modal.getByLabel('手动配置 inputs（JSON）', { exact: true })
  await edit.fill('{"inputs":{"topic":"保留手工草稿"}}')
  await modal.getByRole('button', { name: '验证并接入', exact: true }).click()
  await expect(modal.getByRole('alert').filter({ hasText: '外部服务拒绝鉴权' })).toHaveCount(2)
  await expect(edit).toHaveValue('{"inputs":{"topic":"保留手工草稿"}}')
  expect(state.registrations).toHaveLength(1)
  expect(state.unexpected).toEqual([])
  expect(state.errors).toEqual([])
})

test('a reliable empty Dify form can be saved without manual inputs', async ({ page }) => {
  const state = await openDify(page, { status: 'available', fields: [], schema_hash: schemaHash })
  await state.modal.getByRole('button', { name: '识别必填字段', exact: true }).click()
  await expect(state.modal.getByText('应用配置未声明必填字段。', { exact: true })).toBeVisible()
  await state.modal.getByRole('button', { name: '验证并接入', exact: true }).click()
  await expect(state.modal).toBeHidden()
  expect(state.registrations[0]).toMatchObject({ expected_inputs_hash: schemaHash, http: { body_fields: {} } })
  expect(state.unexpected).toEqual([])
  expect(state.errors).toEqual([])
})
