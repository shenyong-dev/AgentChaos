import { expect, test } from '@playwright/test'

for (const cfg of [
  { name: '1440px light', width: 1440, height: 900, theme: 'light' },
  { name: '390px dark', width: 390, height: 844, theme: 'dark' },
]) {
  test(`U04-B: multi-provider custom endpoint, knowledge/mock tools, archive, and A/B chat at ${cfg.name}`, async ({ page }) => {
    await page.setViewportSize({ width: cfg.width, height: cfg.height })
    await page.addInitScript(theme => localStorage.setItem('agentchaos.theme', theme), cfg.theme)

    const connections = [
      {
        provider: 'deepseek',
        connected: true,
        generation: 1,
        key_suffix: 'ds01',
        models: ['deepseek-chat'],
        catalog: 'discovered',
        base_url: null,
        label: null,
      },
      {
        provider: 'custom',
        connected: true,
        generation: 1,
        key_suffix: 'lama',
        models: ['qwen2.5:7b'],
        catalog: 'discovered',
        base_url: 'http://127.0.0.1:11434/v1',
        label: '本地 Ollama',
      },
    ]
    let versions = [
      {
        id: 101,
        target_id: 501,
        version_no: 1,
        name: '售后助手 A',
        adapter_type: 'hosted_dialogue:' + 'a'.repeat(32),
        config_hash: 'a'.repeat(64),
        model: 'deepseek-chat',
        provider: 'deepseek',
        temperature: 0.2,
        max_output_tokens: 512,
        prompt_preview: '你是售后助手，请引用退款规则回答。',
        knowledge_count: 1,
        tools_count: 1,
        runnable: true,
      },
      {
        id: 102,
        target_id: 502,
        version_no: 1,
        name: '本地助手 B',
        adapter_type: 'hosted_dialogue:' + 'b'.repeat(32),
        config_hash: 'b'.repeat(64),
        model: 'qwen2.5:7b',
        provider: 'custom',
        base_url: 'http://127.0.0.1:11434/v1',
        temperature: 0.2,
        max_output_tokens: 512,
        prompt_preview: '你是本地推理助手，简洁直答。',
        knowledge_count: 0,
        tools_count: 0,
        runnable: true,
      },
    ]
    const operators = [
      { id: 'deepseek', label: 'DeepSeek', origin: 'api.deepseek.com', endpoint: 'https://api.deepseek.com', custom_endpoint: false },
      { id: 'custom', label: '自定义 OpenAI 兼容', origin: '自定义地址', endpoint: '', custom_endpoint: true },
    ]
    let publishedBody: Record<string, unknown> | null = null
    let archivedTargetId: number | null = null
    const turnCalls: { version_id: number; expected_turns: number; session_id: string; request_id: string }[] = []
    const history = new Map<string, { id: string; version_id: number; created_at: string; turns: Record<string, unknown>[] }>()
    const originalReads: string[] = []
    const testDisconnect = cfg.width < 500

    await page.route('**/api/v1/**', async route => {
      const req = route.request()
      const url = new URL(req.url())
      const path = url.pathname
      const ok = (data: unknown) => route.fulfill({ json: { data, request_id: 'u04b-fixture' } })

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
      if (path.endsWith('/hosted-agents') && req.method() === 'GET') {
        return ok({
          connection: connections[0],
          connections,
          operators,
          vault_ready: true,
          dev_direct_enabled: true,
          versions,
        })
      }
      if (path.endsWith('/hosted-agents/versions') && req.method() === 'POST') {
        publishedBody = req.postDataJSON()
        const created = {
          id: 103,
          target_id: 503,
          version_no: 1,
          name: publishedBody!.name as string,
          adapter_type: 'hosted_dialogue:' + 'c'.repeat(32),
          config_hash: 'c'.repeat(64),
          model: publishedBody!.model as string,
          provider: (publishedBody!.provider as string) || 'deepseek',
          temperature: 0.2,
          max_output_tokens: 512,
          prompt_preview: (publishedBody!.system_prompt as string).slice(0, 120),
          knowledge_count: ((publishedBody!.knowledge_snippets as unknown[]) || []).length,
          tools_count: ((publishedBody!.mock_tools as unknown[]) || []).length,
          runnable: true,
        }
        versions = [created, ...versions]
        return ok(created)
      }
      if (path.includes('/hosted-agents/targets/') && req.method() === 'DELETE') {
        archivedTargetId = Number(path.split('/').at(-1))
        versions = versions.filter(v => v.target_id !== archivedTargetId)
        return ok({ target_id: archivedTargetId, archived: true })
      }
      if (path.endsWith('/hosted-agents/chats')) {
        return ok([])
      }
      if (path.includes('/hosted-agents/chats/')) {
        const id = path.split('/').at(-1)!
        originalReads.push(id)
        return ok(history.get(id))
      }
      if (path.endsWith('/hosted-agents/turns') && req.method() === 'POST') {
        const body = req.postDataJSON()
        turnCalls.push(body)
        const isA = body.version_id === 101
        const record = {
          id: body.session_id, version_id: body.version_id, created_at: new Date().toISOString(),
          turns: [...(history.get(body.session_id)?.turns ?? []),
            {
              request_id: body.request_id,
              user: body.text,
              reply: body.expected_turns === 0
                ? (isA ? '版本 A：已核对 kb-refund 与 lookup_order，支持退款。' : '版本 B：可直接为您办理退款。')
                : (isA ? 'A 已续接原会话' : 'B 已续接原会话'),
              status: 'received',
              finish: 'stop',
              created_at: new Date().toISOString(),
              accounted_tokens: 55,
              usage: { input_tokens: 35, output_tokens: 20 },
              ...(isA && body.expected_turns === 0
                ? {
                    retrieved_ids: ['kb-refund'],
                    tool_calls: [{ id: 'c1', name: 'lookup_order', arguments: {}, mock_response: { status: 'paid' } }],
                  }
                : {}),
            },
          ],
        }
        history.set(body.session_id, record)
        if (testDisconnect && isA && body.expected_turns === 0) return route.abort('connectionreset')
        return ok(record)
      }
      return ok({ items: [], has_more: false, next_cursor: null })
    })

    // 1. Hosted Agents management: multi-provider pills, custom endpoint fields, knowledge & mock tools, archive
    await page.goto('/hosted-agents')
    await expect(page.getByRole('button', { name: /本地 Ollama/ })).toBeVisible()
    await page.getByRole('button', { name: /本地 Ollama/ }).click()
    await expect(page.getByLabel('自定义 Base URL')).toHaveValue('http://127.0.0.1:11434/v1')

    await page.locator('#hosted-name').fill('知识工具助手')
    await page.getByPlaceholder('描述 Agent 的角色、任务以及回答要求…').fill('结合知识与工具准确回答。')
    await page.locator('summary', { hasText: '轻量知识片段' }).click()
    await page.getByRole('button', { name: '添加知识片段' }).click()
    await page.getByPlaceholder('例如 退款规则').fill('退款规则')
    await page.getByPlaceholder('输入政策或参考事实，每条最多 2000 字').fill('七天无理由退款')
    await page.locator('summary', { hasText: 'Mock 工具定义' }).click()
    await page.getByRole('button', { name: '添加 Mock 工具' }).click()
    await page.getByPlaceholder('查询订单状态').fill('查询订单状态')
    await page.getByRole('button', { name: '发布版本' }).click()

    await expect.poll(() => publishedBody !== null).toBe(true)
    expect((publishedBody!.knowledge_snippets as unknown[]).length).toBe(1)
    expect((publishedBody!.mock_tools as unknown[]).length).toBe(1)
    await expect(page.getByText('知识工具助手').first()).toBeVisible()

    // Archive newly published target
    await page.getByRole('button', { name: '归档' }).first().click()
    const dialog = page.getByRole('dialog', { name: '归档此自建 Agent？' })
    await dialog.getByRole('button', { name: '确认归档' }).click()
    await expect.poll(() => archivedTargetId).toBe(503)

    // 2. Hosted Chat A/B side-by-side comparison
    await page.goto('/interactive/hosted')
    await page.getByRole('button', { name: 'A/B 对比' }).click()
    await expect(page.getByText('Prompt A/B 并排试聊')).toBeVisible()
    await page.locator('#hosted-chat-input').fill('订单 O-1001 可以退款吗？')
    await page.getByRole('button', { name: '发送 A/B 对比' }).click()
    if (testDisconnect) {
      await expect(page.getByText('版本 B：可直接为您办理退款。')).toBeVisible()
      await expect(page.getByRole('button', { name: '发送 A/B 对比' })).toBeDisabled()
      await expect(page.getByRole('button', { name: '查证原回执' })).toBeEnabled()
      // Only the original IDs should survive a reload. The page reads both saved sessions.
      const browserState = await page.evaluate(() => sessionStorage.getItem('agentchaos.hosted.comparison.1'))
      expect(browserState).not.toContain('订单 O-1001')
      const original = [...turnCalls]
      expect(original).toHaveLength(2)
      expect(browserState).toContain(original[0].request_id)
      expect(browserState).toContain(original[1].request_id)
      await page.reload()
      await expect(page.getByText('版本 A：已核对 kb-refund 与 lookup_order，支持退款。')).toBeVisible()
      expect(originalReads.sort()).toEqual(original.map(call => call.session_id).sort())
      expect(turnCalls).toHaveLength(2)
      await page.locator('#hosted-chat-input').fill('确认这一轮')
      await page.getByRole('button', { name: '发送 A/B 对比' }).click()
      await expect(page.getByText('A 已续接原会话')).toBeVisible()
      await expect(page.getByText('B 已续接原会话')).toBeVisible()
      expect(turnCalls.slice(2).every(call => call.expected_turns === 1 &&
        original.some(prior => prior.session_id === call.session_id && prior.version_id === call.version_id))).toBe(true)
    }
    await expect(page.getByText('版本 A：已核对 kb-refund 与 lookup_order，支持退款。')).toBeVisible()
    await expect(page.getByText('版本 B：可直接为您办理退款。')).toBeVisible()
    await expect(page.getByText('命中知识：kb-refund')).toBeVisible()
    await expect(page.getByText('Mock 工具：lookup_order')).toBeVisible()
    expect(turnCalls.slice(0, 2).map(call => call.version_id).sort()).toEqual([101, 102])

    // Zero horizontal overflow
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1)).toBe(true)
  })
}
