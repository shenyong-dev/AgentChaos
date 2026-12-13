import { expect, test, type Page } from '@playwright/test'
import { selectControl } from './select-control'

const root = '/api/v1'
const key = 'mock-claude-personal-key-for-browser'
const model = 'claude-sonnet-test'
const version = {
  id: 41, target_id: 31, version_no: 1, name: '个人模型测试', adapter_type: 'hosted_dialogue:test',
  config_hash: 'b'.repeat(64), provider: 'anthropic', model, temperature: null, max_output_tokens: 512, runnable: true,
}

async function fixture(page: Page) {
  let loggedIn = false, connected = false, prepared = false
  const writes: { path: string; body: unknown }[] = []
  const id = {
    user_id: 19, username: 'review-member', role: 'user', csrf_token: 'personal-setup-csrf',
    idle_expires_at: Math.floor(Date.now() / 1000) + 3600,
    absolute_expires_at: Math.floor(Date.now() / 1000) + 3600, idle_seconds: 3600,
  }
  const connection = () => ({
    connected, provider: connected ? 'anthropic' : 'deepseek', generation: connected ? 1 : 0,
    key_suffix: connected ? 'wser' : null, models: connected ? [model] : [],
  })
  await page.route('**/api/v1/**', async route => {
    const request = route.request()
    const path = new URL(request.url()).pathname
    const send = (data: unknown) => route.fulfill({ json: { data } })
    if (path === root + '/auth/session') {
      return loggedIn ? send(id) : route.fulfill({ status: 401, json: { error: { message: '未登录' } } })
    }
    if (path === root + '/auth/login') { loggedIn = true; return send(id) }
    if (path === root + '/auth/logout') { loggedIn = false; return send({}) }
    if (path === root + '/hosted-agents') {
      return send({ connection: connection(), versions: prepared ? [version] : [], vault_ready: true, operators: [
        { id: 'deepseek', label: 'DeepSeek', origin: 'api.deepseek.com' },
        { id: 'anthropic', label: 'Claude', origin: 'api.anthropic.com' },
      ] })
    }
    if (path === root + '/workbench/overview') {
      return send({ counts: { runs: 0, run_statuses: {} }, versions: { items: [] } })
    }
    if (path === root + '/workbench/runs') return send({ items: [] })
    if (path === root + '/hosted-agents/chats') return send([])
    if (request.method() !== 'GET') writes.push({ path, body: request.postDataJSON() })
    if (path === root + '/hosted-agents/connection') {
      expect(request.method()).toBe('PUT')
      expect(request.headers()['x-csrf-token']).toBe(id.csrf_token)
      expect(request.postDataJSON()).toEqual({ provider: 'anthropic', api_key: key, expected_generation: 0 })
      connected = true
      return send(connection())
    }
    if (path === root + '/hosted-agents/quick-test') {
      expect(request.postDataJSON()).toEqual({ model, expected_generation: 1, provider: 'anthropic' })
      prepared = true
      return send(version)
    }
    if (path === root + '/hosted-agents/turns') {
      const body = request.postDataJSON()
      expect(body.version_id).toBe(version.id)
      expect(JSON.stringify(body)).not.toContain(key)
      return send({ id: body.session_id, version_id: version.id, created_at: new Date().toISOString(), turns: [{
        request_id: body.request_id, user: body.text, reply: '已收到测试输入。',
        status: 'received', finish: 'stop', created_at: new Date().toISOString(),
        accounted_tokens: 12, usage: { input_tokens: 8, output_tokens: 4 },
      }] })
    }
    return send({})
  })
  return writes
}

async function login(page: Page) {
  await page.goto('/')
  await page.getByRole('textbox', { name: '平台账号' }).fill('review-member')
  await page.getByLabel('平台密码', { exact: true }).fill('browser-test-password')
  await page.getByRole('button', { name: '登录平台' }).click()
}

test('first sign-in connects a personal key and enters Agent testing without an approval request', async ({ page }) => {
  const writes = await fixture(page)
  await login(page)
  const dialog = page.getByRole('dialog', { name: '配置个人模型' })
  await expect(dialog).toBeVisible()
  await selectControl(page, dialog.getByRole('combobox', { name: '模型厂商' }), { label: 'Claude' })
  const field = dialog.getByLabel('个人 API Key')
  await expect(field).toHaveAttribute('type', 'password')
  await field.fill(key)
  await dialog.getByRole('button', { name: '保存密钥' }).click()
  await expect(dialog.getByText('已连接 Claude。', { exact: false })).toBeVisible()
  expect(await page.evaluate(() => JSON.stringify([localStorage, sessionStorage]))).not.toContain(key)
  await expect(field).toHaveCount(0)
  expect(writes.map(item => item.path)).toEqual([root + '/hosted-agents/connection'])

  await dialog.getByRole('button', { name: '进入测试' }).click()
  await expect(page).toHaveURL(/\/interactive\/hosted\?version=41$/)
  const input = page.getByPlaceholder('描述测试输入或继续追问…')
  await expect(input).toBeEnabled()
  await input.fill('测试订单说明')
  await page.getByRole('button', { name: '发送测试输入' }).click()
  await expect(page.getByText('已收到测试输入。')).toBeVisible()
  expect(writes.map(item => item.path)).toEqual([
    root + '/hosted-agents/connection', root + '/hosted-agents/quick-test', root + '/hosted-agents/turns',
  ])
})

test('mobile users can dismiss setup, reopen it from the toolbar, and enter the offline demo', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  const writes = await fixture(page)
  await login(page)
  const dialog = page.getByRole('dialog', { name: '配置个人模型' })
  await expect(dialog).toBeVisible()
  expect((await dialog.locator('.personal-model-dialog').boundingBox())!.width).toBeLessThan(390)
  await page.keyboard.press('Escape')
  await expect(dialog).toBeHidden()
  await page.getByRole('button', { name: '配置个人模型' }).click()
  await expect(dialog).toBeVisible()
  await dialog.getByRole('button', { name: '稍后' }).click()
  await expect(dialog).toBeHidden()
  await page.getByRole('link', { name: '运行离线演示' }).click()
  await expect(page.getByRole('heading', { name: '追查丢失的预约回执' })).toBeVisible()
  expect(writes).toEqual([])
})
