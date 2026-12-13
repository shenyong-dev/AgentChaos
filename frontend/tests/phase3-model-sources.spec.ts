import { expect, test, type Locator } from '@playwright/test'
import { resolve } from 'node:path'

const BOOKING_VERSION_ID = 11
const REFUND_VERSION_ID = 22
const BOOKING_SID = '11111111-1111-4111-8111-111111111111'
const REFUND_SID = '22222222-2222-4222-8222-222222222222'
const COPILOT_SID = '33333333-3333-4333-8333-333333333333'
const CATALOG_HASH = 'a'.repeat(64)
const CONTEXT_HASH = 'b'.repeat(64)
const PROFILE_KEY = 'fixture-personal-model-key'
const screenshotDirectory = process.env.AC_MODEL_PICKER_SHOTS

function personalModelOptions(withConnections = true, alternate = false, generation = 2) {
  return {
    default_source: 'platform',
    platform: {
      source: 'platform',
      label: '平台 DeepSeek（免费）',
      provider: 'deepseek',
      provider_label: 'DeepSeek',
      model: 'deepseek-flash',
      billing: 'platform',
      available: true,
      reason: '',
    },
    personal: {
      available: withConnections,
      setup_route: '/hosted-agents',
      role_restricted: false,
      connections: withConnections
        ? [
            {
              provider: alternate ? 'openai' : 'dashscope',
              provider_label: alternate ? 'OpenAI' : '阿里云百炼',
              label: alternate ? '个人 OpenAI' : '个人百炼',
              generation,
              key_suffix: 'k42a',
              catalog: 'discovered',
              models: alternate ? ['gpt-4.1-mini'] : ['qwen-plus', 'qwen-max'],
              base_url: null,
              compatible: true,
              incompatible_reason: null,
            },
            {
              provider: 'anthropic',
              provider_label: 'Claude',
              label: null,
              generation: 1,
              key_suffix: '9911',
              catalog: 'discovered',
              models: ['claude-3-7-sonnet'],
              base_url: null,
              compatible: false,
              incompatible_reason: '该入口需要 OpenAI 兼容的工具调用、流式与结构化输出能力，暂不支持 Claude 个人连接。',
            },
          ]
        : [],
    },
  }
}

test.use({ hasTouch: true, reducedMotion: 'reduce' })

for (const cfg of [
  { name: '1440px light', width: 1440, height: 900, theme: 'light' },
  { name: '390px dark', width: 390, height: 844, theme: 'dark' },
]) {
  test(`Copilot, Booking & Refund model source switching at ${cfg.name}`, async ({ page }) => {
    await page.setViewportSize({ width: cfg.width, height: cfg.height })
    await page.addInitScript(theme => localStorage.setItem('agentchaos.theme', theme), cfg.theme)
    const activate = (control: Locator) => cfg.width <= 760 ? control.tap() : control.click()

    const errors: Error[] = []
    page.on('pageerror', e => errors.push(e))

    let hasPersonalConnections = true
    let alternate = false
    let connectionGeneration = 2
    let role = 'operator'
    let catalogRefresh: Promise<void> | undefined
    let copilotSessionCreations = 0
    const connectionWrites: unknown[] = []
    const copilotRequests: unknown[] = []
    const bookingCreateBodies: unknown[] = []
    const bookingMessageBodies: unknown[] = []
    const refundCreateBodies: unknown[] = []
    const refundMessageBodies: unknown[] = []

    let bookingCreated = false
    let bookingTurnDone = false
    let bookingLastRoute: Record<string, unknown> = {
      source: 'platform',
      billing: 'platform',
      provider: 'deepseek',
      provider_label: 'DeepSeek',
      model: 'deepseek-flash',
    }
    let bookingLockedRoute: Record<string, unknown> | null = null

    let refundCreated = false
    let refundFailedKeyMode = false
    let refundLastRoute: Record<string, unknown> = {
      source: 'platform',
      billing: 'platform',
      provider: 'deepseek',
      provider_label: 'DeepSeek',
      model: 'deepseek-flash',
    }
    let refundError: { code: string; message: string } | null = null

    const bookingViewPayload = () => ({
      session_id: BOOKING_SID,
      revision: bookingTurnDone ? 1 : 0,
      version_id: BOOKING_VERSION_ID,
      config_hash: 'c'.repeat(64),
      reference_clock: '2026-12-11T10:00:00Z',
      kind: 'booking_agent',
      scope_id: 'test:interactive:1',
      environment_id: 'env-01',
      observed_at: '2026-12-11T10:00:00Z',
      processing: false,
      mode: 'real_provider',
      model_route: bookingLastRoute,
      tool_chain_route: bookingLockedRoute,
      personal_calls: bookingTurnDone && bookingLastRoute.source === 'personal' ? 1 : 0,
      status: bookingLockedRoute ? 'waiting_confirmation' : 'ready',
      assistant_text: bookingTurnDone ? '已为您生成 A101 预约草稿。' : '',
      confirmation_state: bookingLockedRoute ? 'pending' : 'idle',
      confirmation_revision: bookingLockedRoute ? 1 : 0,
      fields: {},
      pending_draft: bookingLockedRoute
        ? {
            draft_id: '44444444-4444-4444-8444-444444444444',
            draft_hash: 'd'.repeat(64),
            room_code: 'A101',
            start_at: '2026-12-12T14:00:00+08:00',
            end_at: '2026-12-12T15:00:00+08:00',
            attendees: 8,
            status: 'pending',
            expires_at: '2026-12-12T13:00:00+08:00',
          }
        : null,
      business_result: null,
      unknown_submission: null,
      pending_request: null,
      last_error: null,
      next_nodes: bookingLockedRoute ? ['human_confirm'] : [],
      trace: [],
      last_retrieval: null,
      usage: { calls_started: 0, charged_estimate: 0 },
      usage_available: true,
      sql_observation: { available: true, observed_at: '2026-12-11T10:00:00Z', booking_count: 0 },
    })

    const refundViewPayload = () => ({
      session_id: REFUND_SID,
      revision: refundCreated && refundError ? 1 : 0,
      version_id: REFUND_VERSION_ID,
      config_hash: 'e'.repeat(64),
      scope_id: 'test:refund:1',
      created_at: '2026-12-11T10:00:00Z',
      observed_at: '2026-12-11T10:00:00Z',
      mode: 'real_provider',
      model_route: refundLastRoute,
      pending_route: null,
      personal_calls: refundLastRoute.source === 'personal' ? 1 : 0,
      status: refundError ? 'blocked' : 'ready',
      processing: false,
      uncertain: false,
      read_only: false,
      error: refundError,
      pending_request: null,
      pending_draft: null,
      confirmation_state: 'idle',
      messages: [],
      history_before: null,
      orders: [{ id: 'O-1001', owner: 1, amount_fen: 1200, refundable: 1200 }],
      ledger: [],
      usage: { charged_estimate: 0 },
      trace: [],
    })

    await page.route('**/api/v1/**', async route => {
      const req = route.request()
      const path = new URL(req.url()).pathname
      const ok = (data: unknown, status = 200) =>
        route.fulfill({ status, json: { data, request_id: 'model-source-fixture' } })

      if (path.endsWith('/auth/session')) {
        return ok({
          user_id: role === 'user' ? 2 : 1,
          username: 'demo_operator',
          role,
          csrf_token: 'csrf',
          idle_seconds: 7200,
          idle_expires_at: Date.now() / 1000 + 7200,
          absolute_expires_at: Date.now() / 1000 + 14400,
        })
      }
      if (path.endsWith('/guidance/context')) {
        return ok({ catalog_hash: CATALOG_HASH, selection: null, actions: [], allowed: [] })
      }
      if (path.endsWith('/guidance/actions')) {
        return ok({ items: [], actions: [], context: {} })
      }
      if (path.endsWith('/workbench/versions')) {
        return ok({ items: [], next_cursor: null })
      }
      if (path.endsWith('/hosted-agents') && req.method() === 'GET') {
        const connections = personalModelOptions(hasPersonalConnections, alternate, connectionGeneration)
          .personal.connections.map(item => ({ ...item, connected: true }))
        return ok({
          connection: connections[0] ?? { connected: false, provider: 'dashscope', generation: 0, models: [], key_suffix: null },
          connections,
          operators: [
            { id: 'dashscope', label: '阿里云百炼', origin: 'dashscope.aliyuncs.com' },
            { id: 'openai', label: 'OpenAI', origin: 'api.openai.com' },
          ],
          versions: [], vault_ready: true,
        })
      }
      if (path.endsWith('/hosted-agents/connection') && req.method() === 'PUT') {
        connectionWrites.push(req.postDataJSON())
        connectionGeneration = hasPersonalConnections ? connectionGeneration + 1 : 1
        hasPersonalConnections = true
        alternate = false
        return ok({ ...personalModelOptions(true, false, connectionGeneration).personal.connections[0], connected: true })
      }
      if (path.endsWith('/copilot/alerts')) {
        return ok({ items: [], checked_at: new Date().toISOString() })
      }
      if (path.endsWith('/copilot/sessions') && req.method() === 'GET') {
        return ok({ items: [] })
      }
      if (path.endsWith('/copilot/access')) {
        await catalogRefresh
        return ok({
          enabled: true,
          tasks_enabled: true,
          web_search: true,
          stream: false,
          durable_sessions: false,
          reason: '',
          budget: {},
          configuration: { config_hash: CATALOG_HASH, model: 'deepseek-flash' },
          model_options: personalModelOptions(hasPersonalConnections, alternate, connectionGeneration),
          limits: { turn_calls: 6, session_calls: 12, session_microusd: 100000 },
        })
      }
      if (path.endsWith('/copilot/sessions') && req.method() === 'POST') {
        copilotSessionCreations++
        return ok({
          session_id: COPILOT_SID,
          context_hash: CONTEXT_HASH,
          configuration_hash: CATALOG_HASH,
          context: { page: 'interactive', object_kind: null, object_id: null, comparison_run_id: null },
        }, 201)
      }
      if (path.endsWith(`/copilot/sessions/${COPILOT_SID}/messages`) && req.method() === 'POST') {
        const body = req.postDataJSON()
        copilotRequests.push(body)
        const personalRoute = body.model_route?.source === 'personal'
        const routeMeta = personalRoute
          ? {
              source: 'personal',
              billing: 'personal',
              provider: body.model_route.provider,
              provider_label: '阿里云百炼',
              model: body.model_route.model,
              key_suffix: 'k42a',
              connection_generation: 2,
            }
          : {
              source: 'platform',
              billing: 'platform',
              provider: 'deepseek',
              provider_label: 'DeepSeek',
              model: 'deepseek-flash',
            }
        return ok({
          request_id: body.request_id,
          session_id: COPILOT_SID,
          context_hash: CONTEXT_HASH,
          question: body.question,
          status: 'completed',
          mode: 'ai',
          model_route: routeMeta,
          answer: {
            facts: [{ text: `已按${routeMeta.provider_label}回答。`, citations: ['read_guide:1'] }],
            possible_causes: [],
            missing_evidence: [],
            next_steps: [],
            action_ids: [],
            certainty: 'limited',
          },
          sources: [
            {
              source_id: 'read_guide:1',
              tool: 'read_guide',
              title: 'Agent 测试使用指南',
              content: { summary: 'test' },
              content_hash: 'f'.repeat(64),
              observed_at: '2026-12-11T10:00:00Z',
              expires_at: '2026-12-11T10:05:00Z',
            },
          ],
          trace: [{ tool: 'read_guide', label: '读取指南', source_id: 'read_guide:1', status: 'read' }],
          calls: [
            {
              call_id: 'call-1',
              model_requested: routeMeta.model,
              model_source: routeMeta.source,
              provider: routeMeta.provider,
              provider_label: routeMeta.provider_label,
              billing: routeMeta.billing,
              key_suffix: routeMeta.key_suffix ?? null,
              usage: { input_tokens: 15, output_tokens: 8 },
              estimated_peak_microusd: routeMeta.billing === 'personal' ? null : 120,
              status: 'completed',
            },
          ],
        })
      }

      if (path.endsWith('/interactive/access')) {
        await catalogRefresh
        return ok({
          version_id: BOOKING_VERSION_ID,
          config_hash: 'c'.repeat(64),
          environment_id: 'env-01',
          model_actions_available: true,
          mode: 'real_provider',
          reason: '',
          limits: { session_microusd: 100000, session_calls: 20, total_calls: 120, round_seconds: 120 },
          model_options: personalModelOptions(hasPersonalConnections, false, connectionGeneration),
        })
      }
      if (path.endsWith('/interactive/sessions') && req.method() === 'POST') {
        const body = req.postDataJSON()
        bookingCreateBodies.push(body)
        bookingCreated = true
        bookingLastRoute = body.model_route?.source === 'personal'
          ? {
              source: 'personal',
              billing: 'personal',
              provider: body.model_route.provider,
              provider_label: '阿里云百炼',
              model: body.model_route.model,
              key_suffix: 'k42a',
              connection_generation: 2,
            }
          : bookingLastRoute
        return ok(bookingViewPayload(), 201)
      }
      if (path.endsWith(`/interactive/sessions/${BOOKING_SID}`) && req.method() === 'GET') {
        return ok(bookingViewPayload())
      }
      if (path.endsWith(`/interactive/sessions/${BOOKING_SID}/history`)) {
        return ok({
          items: bookingTurnDone
            ? [
                { message_id: 'm1', role: 'human', content: '约明天 A101 8人' },
                { message_id: 'm2', role: 'ai', content: '已为您生成 A101 预约草稿。' },
              ]
            : [],
          next_cursor: null,
        })
      }
      if (path.includes(`/interactive/sessions/${BOOKING_SID}/receipts/`)) {
        const id = path.split('/').at(-1)
        const sent = bookingMessageBodies.some(message => (message as { request_id: string }).request_id === id)
        return ok({ request_id: id, status: sent ? 'completed' : 'not_registered', model_route: bookingLastRoute })
      }
      if (path.endsWith(`/interactive/sessions/${BOOKING_SID}/messages`) && req.method() === 'POST') {
        const body = req.postDataJSON()
        bookingMessageBodies.push(body)
        bookingTurnDone = true
        if (body.model_route?.source === 'personal') {
          bookingLastRoute = {
            source: 'personal',
            billing: 'personal',
            provider: body.model_route.provider,
            provider_label: '阿里云百炼',
            model: body.model_route.model,
            key_suffix: 'k42a',
            connection_generation: 2,
          }
          bookingLockedRoute = bookingLastRoute
        }
        return ok(bookingViewPayload())
      }

      if (path.endsWith('/refund-interactive/access')) {
        return ok({
          version_id: REFUND_VERSION_ID,
          config_hash: 'e'.repeat(64),
          environment_id: 'env-02',
          model_actions_available: true,
          mode: 'real_provider',
          reason: '',
          limits: { local_unlimited: false, session_calls: 20, session_microusd: 100000 },
          model_options: personalModelOptions(hasPersonalConnections, false, connectionGeneration),
        })
      }
      if (path.endsWith('/refund-interactive/sessions') && req.method() === 'POST') {
        const body = req.postDataJSON()
        refundCreateBodies.push(body)
        refundCreated = true
        if (body.model_route?.source === 'personal') {
          refundLastRoute = {
            source: 'personal',
            billing: 'personal',
            provider: body.model_route.provider,
            provider_label: '阿里云百炼',
            model: body.model_route.model,
            key_suffix: 'k42a',
            connection_generation: 2,
          }
        }
        return ok(refundViewPayload(), 201)
      }
      if (path.endsWith(`/refund-interactive/sessions/${REFUND_SID}/messages`) && req.method() === 'POST') {
        const body = req.postDataJSON()
        refundMessageBodies.push(body)
        refundError = refundFailedKeyMode
          ? { code: 'hosted_provider_credential', message: '个人模型密钥无效或被厂商拒绝，请前往配置修复，或手动切换为平台 DeepSeek。' }
          : null
        return ok({
          receipt: {
            request_id: body.request_id,
            status: refundError ? 'failed' : 'completed',
            revision: 1,
            model_route: refundLastRoute,
            error: refundError ?? undefined,
          },
          view: refundViewPayload(),
        })
      }
      if (path.endsWith(`/refund-interactive/sessions/${REFUND_SID}`) && req.method() === 'GET') {
        return ok(refundViewPayload())
      }
      return ok({})
    })

    // 1. Booking Agent (/interactive): default is Platform DeepSeek, switch to My API Key, send & lock tool chain
    await page.goto('/interactive')
    const picker = page.getByRole('dialog', { name: '选择对话模型', exact: true })
    const setup = page.getByRole('dialog', { name: '配置个人模型', exact: true })
    const platform = picker.getByRole('radio', { name: '平台 DeepSeek（免费）' })
    const personal = picker.getByRole('radio', { name: '我的 API Key' })
    const dismissPicker = picker.getByRole('button', { name: '关闭模型选择' })
    const bookingInput = page.getByLabel('预约条件')
    const bookingComposer = page.locator('.interaction-composer')
    const bookingTrigger = bookingComposer.getByRole('button', { name: /^选择模型/ })
    await expect(bookingTrigger).toContainText('平台 DeepSeek')
    await expect(bookingTrigger).toContainText('免费')
    await expect(bookingTrigger).toHaveAttribute('aria-haspopup', 'dialog')
    await expect(picker).toBeHidden()
    const inputBounds = await bookingInput.boundingBox()
    const triggerBounds = await bookingTrigger.boundingBox()
    expect(triggerBounds!.y).toBeGreaterThanOrEqual(inputBounds!.y + inputBounds!.height - 1)
    const composerHeight = (await bookingComposer.boundingBox())!.height

    if (cfg.width > 760) {
      await bookingTrigger.press('Enter')
      await expect(platform).toBeFocused()
      await platform.press('ArrowRight')
    } else {
      expect(triggerBounds!.height).toBeGreaterThanOrEqual(44)
      await bookingTrigger.tap()
      await expect(platform).toBeChecked()
      const label = personal.locator('..')
      const bounds = await label.boundingBox()
      expect(bounds?.width).toBeGreaterThanOrEqual(44)
      expect(bounds?.height).toBeGreaterThanOrEqual(44)
      await label.tap()
    }
    const pickerId = await bookingTrigger.getAttribute('aria-controls')
    expect(pickerId).toBeTruthy()
    await expect(picker).toHaveAttribute('id', pickerId!)
    await expect(personal).toBeChecked()
    await expect(picker.getByLabel('选择个人模型厂商', { exact: true })).toHaveValue('dashscope')
    await expect(picker.getByLabel('选择个人模型', { exact: true })).toHaveValue('qwen-plus')
    await expect(picker).toContainText('个人账户计费')
    expect((await bookingComposer.boundingBox())!.height).toBe(composerHeight)
    await personal.press('Escape')
    await expect(picker).toBeHidden()
    await expect(bookingTrigger).toBeFocused()

    await bookingInput.fill('约明天 A101 8人')
    await page.getByRole('button', { name: /发送本轮输入/ }).click()
    await expect(page).toHaveURL(new RegExp(`/interactive/${BOOKING_SID}`))
    await expect.poll(() => bookingMessageBodies.length).toBe(1)
    expect((bookingCreateBodies[0] as Record<string, unknown>)?.model_route).toEqual({
      source: 'personal',
      provider: 'dashscope',
      model: 'qwen-plus',
    })
    expect((bookingMessageBodies[0] as Record<string, unknown>)?.model_route).toEqual({
      source: 'personal',
      provider: 'dashscope',
      model: 'qwen-plus',
    })
    // Tool chain locked on pending draft: source radios disabled and lock note shown
    await bookingTrigger.click()
    await expect(picker).toContainText('当前工具流程沿用原模型')
    await expect(platform).toBeDisabled()
    await dismissPicker.click()
    await expect(page.locator('.interaction-usage')).toContainText('个人模型请求 1 次（个人账户计费）')

    // 2. Little Fox Copilot Drawer: open, switch to My API Key, send & verify billing attribution
    await page.getByRole('button', { name: '打开测试助手' }).click()
    const copilot = page.getByRole('dialog', { name: '平台测试助手' })
    const copilotTrigger = copilot.getByRole('button', { name: /^选择模型/ })
    const copilotInput = copilot.getByLabel('询问测试助手')
    const draft = '核对当前草稿需要注意什么？'
    await expect(page.locator('.copilot-budget')).toContainText('平台对话估算')
    await copilotInput.fill(draft)
    await copilotTrigger.click()
    await expect(platform).toBeChecked()
    await personal.click()
    await expect(copilotTrigger).toContainText('个人计费')
    const copilotRoute = page.url()
    await picker.getByRole('button', { name: '配置个人模型' }).click()
    await expect(setup.getByText('已连接', { exact: true })).toBeVisible()
    await expect(setup.getByText('…k42a', { exact: true })).toBeVisible()
    await setup.locator('summary').click()
    await expect(setup.getByText('qwen-plus', { exact: true })).toBeVisible()
    await setup.getByRole('button', { name: '完成', exact: true }).focus()
    await page.keyboard.press('Escape')
    await expect(setup).toBeHidden()
    await expect(copilot).toBeVisible()
    await expect(copilotTrigger).toBeFocused()
    await expect(copilotInput).toHaveValue(draft)
    await expect(page).toHaveURL(copilotRoute)
    expect(copilotRequests).toHaveLength(0)
    await page.locator('.copilot-send-actions button[type="submit"]').click()

    await expect(page.locator('.copilot-turn')).toContainText('已按阿里云百炼回答')
    await expect(page.locator('.copilot-turn')).toContainText('个人账户计费')
    expect((copilotRequests[0] as Record<string, unknown>)?.model_route).toEqual({
      source: 'personal',
      provider: 'dashscope',
      model: 'qwen-plus',
    })

    // A removed connection stays selected until the user picks another billing account.
    alternate = true
    await page.getByRole('button', { name: '刷新调用状态' }).click()
    await expect(copilotTrigger).toContainText('连接不可用')
    await copilotTrigger.click()
    await expect(picker.getByLabel('选择个人模型厂商', { exact: true })).toHaveValue('dashscope')
    await dismissPicker.click()
    const unsentText = '帮我核对这次运行的测试结果。\n先列出失败断言，再给出排查建议。'
    await copilotInput.fill(unsentText)
    await expect(page.locator('.copilot-send-actions button[type="submit"]')).toBeDisabled()

    // Restore a connection while keeping the existing conversation and draft.
    hasPersonalConnections = false
    await page.getByRole('button', { name: '刷新调用状态' }).click()
    await copilotTrigger.click()
    await expect(picker).toContainText('暂无可用的个人模型连接')
    await activate(picker.getByRole('button', { name: '配置个人模型' }))
    const keyField = setup.getByLabel('个人 API Key')
    await expect(keyField).toHaveAttribute('type', 'password')
    await keyField.fill(PROFILE_KEY)
    if (screenshotDirectory) {
      await setup.locator('.personal-model-dialog').screenshot({
        path: resolve(screenshotDirectory, `settings-${cfg.width}.png`), animations: 'disabled',
      })
    }
    let releaseCatalog = () => {}
    catalogRefresh = new Promise<void>(resolve => { releaseCatalog = resolve })
    try {
      await activate(setup.getByRole('button', { name: '保存并选模型' }))
      await expect(setup).toBeHidden()
      await expect(picker.getByText('密钥已保存，正在刷新模型列表。')).toBeVisible()
      await expect(copilotInput).toHaveValue(unsentText)
    } finally {
      releaseCatalog()
      catalogRefresh = undefined
    }
    await expect(keyField).toHaveCount(0)
    expect(connectionWrites).toEqual([{ provider: 'dashscope', expected_generation: 0, api_key: PROFILE_KEY }])
    await expect(picker.getByText('密钥已保存。')).toBeVisible()
    await expect(personal).toBeChecked()
    await expect(picker.getByLabel('选择个人模型厂商')).toHaveValue('dashscope')
    await picker.getByLabel('选择个人模型', { exact: true }).selectOption('qwen-max')
    await expect(copilotInput).toHaveValue(unsentText)
    await expect(page).toHaveURL(copilotRoute)
    await expect(copilotTrigger).toContainText('qwen-max')
    expect(copilotRequests).toHaveLength(1)
    expect(copilotSessionCreations).toBe(1)
    if (screenshotDirectory) {
      await copilot.screenshot({ path: resolve(screenshotDirectory, `saved-and-selecting-${cfg.width}.png`), animations: 'disabled' })
    }
    await activate(dismissPicker)
    await expect(picker).toBeHidden()
    await expect(copilotInput).toHaveValue(unsentText)
    if (screenshotDirectory) {
      await copilot.locator('.copilot-input-shell').screenshot({
        path: resolve(screenshotDirectory, `draft-preserved-${cfg.width}.png`), animations: 'disabled',
      })
    }
    await activate(page.locator('.copilot-send-actions button[type="submit"]'))
    await expect.poll(() => copilotRequests.length).toBe(2)
    expect(copilotRequests[1]).toMatchObject({ question: unsentText, model_route: { source: 'personal', provider: 'dashscope', model: 'qwen-max' } })
    expect(copilotSessionCreations).toBe(1)
    await expect(page.locator('.copilot-turn')).toHaveCount(2)
    await activate(copilotTrigger)
    await platform.click()
    await expect(platform).toBeChecked()
    await dismissPicker.click()

    // 3. Refund Agent (/interactive/refund): personal API key + in-place error recovery
    hasPersonalConnections = true
    refundFailedKeyMode = true
    await page.goto('/interactive/refund')
    const refundTrigger = page.locator('.refund-composer').getByRole('button', { name: /^选择模型/ })
    await refundTrigger.click()
    await expect(platform).toBeChecked()
    await personal.click()
    await dismissPicker.click()
    const refundInput = page.getByRole('textbox', { name: '本轮输入', exact: true })
    await refundInput.fill('退 O-1001')
    await page.locator('.refund-composer button[type="submit"]').click()
    await expect(page).toHaveURL(new RegExp(`/interactive/refund/${REFUND_SID}`))
    expect((refundCreateBodies[0] as Record<string, unknown>)?.model_route).toEqual({
      source: 'personal',
      provider: 'dashscope',
      model: 'qwen-plus',
    })
    const refundErrorAlert = page.locator('.refund-chat .evidence-error')
    await expect(refundErrorAlert).toContainText('个人模型密钥无效')
    const refundRoute = page.url()
    await refundInput.fill('先查订单，稍后处理退款。')
    await refundTrigger.click()
    await platform.click()
    await dismissPicker.click()
    await activate(refundErrorAlert.getByRole('button', { name: '配置个人模型' }))
    await expect(setup.getByText('已连接', { exact: true })).toBeVisible()
    await setup.getByRole('button', { name: '更换密钥' }).click()
    await keyField.fill(PROFILE_KEY)
    const refreshed = page.waitForResponse(response => response.url().endsWith('/refund-interactive/access'))
    await activate(setup.getByRole('button', { name: '保存并选模型' }))
    await expect(setup).toBeHidden()
    await refreshed
    await expect(picker.getByText('密钥已保存。')).toBeVisible()
    await expect(platform).toBeChecked()
    await expect(page).toHaveURL(refundRoute)
    await expect(refundTrigger).toContainText('平台 DeepSeek')
    await expect(refundInput).toHaveValue('先查订单，稍后处理退款。')
    expect(connectionWrites.at(-1)).toEqual({ provider: 'dashscope', expected_generation: 1, api_key: PROFILE_KEY })
    expect(refundMessageBodies).toHaveLength(1)
    await activate(dismissPicker)

    // A saved key also refreshes the model picker while the existing booking draft stays in place.
    bookingLockedRoute = null
    await page.goto(`/interactive/${BOOKING_SID}`)
    const bookingRoute = page.url()
    const bookingDraft = '查一下明天下午适合 8 人的场地，先不提交预约。'
    await bookingInput.fill(bookingDraft)
    await activate(bookingTrigger)
    await activate(picker.getByRole('button', { name: '配置个人模型' }))
    await activate(setup.getByRole('button', { name: '更换密钥' }))
    await keyField.fill(PROFILE_KEY)
    catalogRefresh = new Promise<void>(resolve => { releaseCatalog = resolve })
    try {
      await activate(setup.getByRole('button', { name: '保存并选模型' }))
      await expect(setup).toBeHidden()
      await expect(picker.getByText('密钥已保存，正在刷新模型列表。')).toBeVisible()
      await expect(picker.getByLabel('选择个人模型', { exact: true })).toHaveCount(0)
      await expect(bookingComposer.getByRole('button', { name: '发送本轮输入' })).toBeDisabled()
      await expect(bookingInput).toHaveValue(bookingDraft)
    } finally {
      releaseCatalog()
      catalogRefresh = undefined
    }
    await expect(picker.getByText('密钥已保存。')).toBeVisible()
    await picker.getByLabel('选择个人模型', { exact: true }).selectOption('qwen-max')
    await activate(dismissPicker)
    await expect(page).toHaveURL(bookingRoute)
    await expect(bookingInput).toHaveValue(bookingDraft)
    expect(bookingCreateBodies).toHaveLength(1)
    expect(bookingMessageBodies).toHaveLength(1)

    // The assistant can still open personal settings when the page toolbar is unavailable.
    role = 'user'
    await page.goto('/cases')
    await expect(page.getByRole('heading', { name: '当前账号无权访问此页面' })).toBeVisible()
    await expect(page.locator('.personal-model-trigger')).toHaveCount(0)
    await page.getByRole('button', { name: '打开测试助手' }).click()
    await copilotTrigger.click()
    await picker.getByRole('button', { name: '配置个人模型' }).click()
    await expect(setup.getByText('已连接', { exact: true })).toBeVisible()
    await setup.getByRole('button', { name: '完成' }).click()
    await expect(copilotTrigger).toBeFocused()
    await expect(page).toHaveURL(/\/cases$/)

    // Assert zero horizontal overflow & zero page errors
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth)
    expect(overflow).toBe(false)
    expect(errors).toEqual([])
  })
}
