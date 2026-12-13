import { expect, test } from '@playwright/test'

const extRegId = 'user-' + 'f'.repeat(32)

for (const cfg of [
  { name: '1440px light', width: 1440, height: 900, theme: 'light' },
  { name: '390px dark', width: 390, height: 844, theme: 'dark' },
]) {
  test(`U04-A: self-service toggle/archive, Dify Workflow + custom auth, and multi-assertion editor at ${cfg.name}`, async ({ page }) => {
    await page.setViewportSize({ width: cfg.width, height: cfg.height })
    await page.addInitScript(theme => localStorage.setItem('agentchaos.theme', theme), cfg.theme)

    let items = [
      {
        registered_id: extRegId,
        name: '本地开发助手',
        revision: 'v1',
        enabled: true,
        billing: 'free',
        author_relation: 'external_developer',
        personal: true,
        protocol: 'http-json',
        timeout_seconds: 15,
        auth_type: 'x-api-key',
        network_zone: 'approved_private',
        registered: true,
        readback: true,
      },
    ]
    let patchCalls = 0
    let deleteCalls = 0
    let workflowConnections = 0
    let savedCaseDraft: Record<string, unknown> | null = null

    await page.route('**/api/v1/**', async route => {
      const req = route.request()
      const url = new URL(req.url())
      const path = url.pathname
      const ok = (data: unknown) => route.fulfill({ json: { data, request_id: 'u04a-fixture' } })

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
      if (path.endsWith('/workbench/versions')) {
        return ok({
          items: [{ id: 20, version_no: 1, target_id: 10, target: '本地开发助手', adapter_type: 'external_http:' + extRegId, compatible: true }],
          has_more: false,
          next_cursor: null,
        })
      }
      if (path.endsWith('/external-agents') && req.method() === 'GET') {
        return ok({
          role: 'operator',
          calls_enabled: true,
          self_service_enabled: true,
          dev_direct_enabled: true,
          connection_profiles: [],
          items,
        })
      }
      if (path.endsWith('/external-agents/cases') && req.method() === 'GET') {
        return ok({ items: [] })
      }
      if (path.endsWith('/external-agents/cases') && req.method() === 'POST') {
        savedCaseDraft = req.postDataJSON()
        return ok({
          id: 901,
          case_key: (savedCaseDraft as { case: { case_key: string } }).case.case_key,
          review_status: 'draft',
          content_hash: 'a'.repeat(64),
          runnable: true,
          content: (savedCaseDraft as { case: Record<string, unknown> }).case,
        })
      }
      if (path.endsWith(`/external-agents/self-service/${extRegId}`) && req.method() === 'PATCH') {
        patchCalls++
        const body = req.postDataJSON()
        items = items.map(it => ({ ...it, enabled: body.enabled ?? it.enabled }))
        return ok({ registered_id: extRegId, name: '本地开发助手', enabled: items[0]!.enabled, timeout_seconds: 15 })
      }
      if (path.endsWith(`/external-agents/self-service/${extRegId}`) && req.method() === 'DELETE') {
        deleteCalls++
        items = []
        return ok({ registered_id: extRegId, archived: true })
      }
      if (path.endsWith('/external-agents/self-service/challenge')) {
        expect(req.postDataJSON()).toMatchObject({ protocol: 'dify-workflow' })
        return ok({ managed: true })
      }
      if (path.endsWith('/external-agents/self-service/dify-inputs')) {
        return ok({ status: 'available', schema_hash: 'e'.repeat(64), fields: [
          { variable: 'question', label: '测试问题', type: 'paragraph' },
          { variable: 'department', label: '部门', type: 'select', options: ['服务台'] },
        ] })
      }
      if (path.endsWith('/external-agents/self-service/connect')) {
        expect(req.postDataJSON()).toMatchObject({
          protocol: 'dify-workflow',
          http: { message_field: 'question', body_fields: { inputs: { department: '服务台' } } },
        })
        workflowConnections++
        return ok({ registered_id: extRegId, version_id: 20 })
      }
      return ok({ items: [], has_more: false, next_cursor: null })
    })

    await page.goto('/agents')
    await expect(page.getByText('本地开发助手').first()).toBeVisible()

    // 1. Multi-assertion editor supports adding multiple tool groups and multiple fact checks
    await page.getByRole('button', { name: '创建测试用例' }).click()
    const editor = page.getByRole('dialog', { name: '创建测试用例' })
    await editor.locator('textarea[id^="external-message-"]').fill('请查询订单 O-1001 并核对状态')
    await editor.getByLabel('工具调用顺序与参数').check()
    await editor.getByRole('button', { name: '添加一组工具断言' }).click()
    const toolInputs = editor.locator('input[placeholder="例如 lookup_order"]')
    await expect(toolInputs).toHaveCount(2)
    await toolInputs.nth(0).fill('lookup_order')
    await toolInputs.nth(1).fill('check_policy')
    await editor.getByLabel('只读业务查证').check()
    await editor.getByRole('button', { name: '添加一条业务字段断言' }).click()
    const pathInputs = editor.locator('input[placeholder="例如 write_count"]')
    const valInputs = editor.locator('input[placeholder="例如 1 或 confirmed"]')
    await expect(pathInputs).toHaveCount(2)
    await pathInputs.nth(0).fill('order.status')
    await valInputs.nth(0).fill('paid')
    await pathInputs.nth(1).fill('write_count')
    await valInputs.nth(1).fill('0')
    await editor.getByRole('button', { name: '保存测试用例' }).click()
    await expect(editor).toBeHidden()
    expect(savedCaseDraft).not.toBeNull()
    const assertions = (savedCaseDraft as { case: { assertions: { type: string }[] } }).case.assertions
    expect(assertions.filter(a => a.type === 'external_tool_sequence')).toHaveLength(2)
    expect(assertions.filter(a => a.type === 'external_fact_equals')).toHaveLength(2)

    // 2. Toggle disable/enable + archive delete on personal external service
    await page.getByRole('button', { name: '停用', exact: true }).click()
    await expect.poll(() => patchCalls).toBe(1)
    await expect(page.getByRole('button', { name: '启用', exact: true })).toBeVisible()

    await page.getByRole('button', { name: '归档删除', exact: true }).click()
    const confirmDialog = page.getByRole('dialog', { name: '归档并删除此自助外部 Agent？' })
    await confirmDialog.getByRole('button', { name: '确认归档删除' }).click()
    await expect.poll(() => deleteCalls).toBe(1)
    await expect(page.getByText('尚未接入外部服务')).toBeVisible()

    // 3. Complete a Workflow connection with a named message field and a fixed input.
    await page.getByRole('button', { name: '配置 通用 HTTP' }).click()
    const connDialog = page.getByRole('dialog', { name: '接入 Agent' })
    await connDialog.getByRole('radio', { name: 'Dify Workflow', exact: true }).check()
    await connDialog.getByRole('button', { name: '继续配置' }).click()
    await connDialog.getByLabel('服务名称').fill('接待流程')
    await connDialog.getByLabel('Dify API 密钥').fill('fixture-access-token')
    await connDialog.getByLabel('服务费用').selectOption({ label: '免费' })
    if (cfg.width > 500) {
      await connDialog.getByRole('button', { name: '识别必填字段' }).click()
      await expect(connDialog.getByLabel('Workflow 消息变量')).toHaveValue('question')
      await connDialog.getByLabel('部门').selectOption('服务台')
    } else {
      await connDialog.getByRole('button', { name: '手动填写 inputs' }).click()
      await connDialog.getByLabel('Workflow 消息变量').fill('question')
      await connDialog.getByLabel('手动配置 inputs（JSON）').fill('{"inputs":{"department":"服务台"}}')
    }
    const connect = connDialog.getByRole('button', { name: '验证并接入' })
    await expect(connect).toBeEnabled()
    expect(await connDialog.evaluate(dialog => dialog.scrollWidth <= dialog.clientWidth + 1)).toBe(true)
    await connect.click()
    await expect.poll(() => workflowConnections).toBe(1)
    await expect(connDialog).toBeHidden()

    // Zero horizontal overflow
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1)).toBe(true)
  })
}
