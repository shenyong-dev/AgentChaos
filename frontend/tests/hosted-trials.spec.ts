import { expect, test, type Page } from '@playwright/test'
import { resolve } from 'node:path'
import type { HostedCase, HostedChat, HostedTurn, HostedVersion, ModelConnection } from '../src/api/hostedAgents'
import type { CopilotSession, CopilotTurn } from '../src/copilot'
import type { RunSnapshot } from '../src/types/evidence'

const stamp = new Date().toISOString()
const version: HostedVersion = {
  id: 71, target_id: 61, version_no: 1, name: '订单问答', adapter_type: 'hosted_dialogue:' + 'a'.repeat(32),
  model: 'deepseek-test', provider: 'deepseek', config_hash: 'a'.repeat(64), temperature: 0.2, max_output_tokens: 512, runnable: true,
}
const operators = [
  { id: 'deepseek', label: 'DeepSeek', origin: 'api.deepseek.com' },
  { id: 'dashscope', label: '阿里云百炼', origin: 'dashscope.aliyuncs.com' },
]
const testCase: HostedCase = { id: 81, version_id: 71, title: '缺少订单号先澄清', case_key: 'HA-CONTROL', content_hash: 'b'.repeat(64), turns: 1 }
const output = process.env.AC_E2E_EVIDENCE_DIR ?? resolve(import.meta.dirname, '../../.local/fox-local-fix-20261129/browser')

async function setup(page: Page, flags: { newAccount?: boolean; manualCatalog?: boolean; unknownAt?: number; lostChat?: boolean; lostTask?: boolean; lostResult?: boolean } = {}) {
  const writes: string[] = []
  let connection: ModelConnection = {
    provider: 'deepseek', connected: !flags.newAccount, generation: flags.newAccount ? 0 : 1,
    key_suffix: flags.newAccount ? null : 'test', models: flags.newAccount ? [] : ['deepseek-test'],
  }
  let versions: HostedVersion[] = flags.newAccount ? [] : [version]
  const chats = new Map<string, HostedChat>()
  let cases: HostedCase[] = flags.newAccount ? [] : [testCase]
  const sessions = new Map<string, CopilotSession>()
  const receipts = new Map<string, CopilotTurn>()
  const versionRows = () => ({
    items: versions.map(v => ({ ...v, target: v.name, compatible: true, availability: 'current_source', capabilities: {} })),
    has_more: false, next_cursor: null, current_config_hash: version.config_hash,
  })
  const caseRows = () => ({
    items: cases.map(c => ({ ...c, revision: 1, adapter_type: version.adapter_type, review_status: 'draft', runnable: true,
      category: 'normal', guidance: { title: c.title }, default_knowledge_compatible: true, knowledge_profile: 'not_applicable' })),
    has_more: false, next_cursor: null,
  })
  await page.route('**/api/v1/**', async route => {
    const path = new URL(route.request().url()).pathname
    const method = route.request().method()
    const reply = (data: unknown) => route.fulfill({ json: { data, request_id: 'browser-control' } })
    const failure = (status: number, code: string, message: string) => route.fulfill({ status, json: { error: { code, message } } })
    if (path === '/api/v1/auth/session') return reply({
      user_id: 321, username: 'browser-control', role: 'operator', csrf_token: 'synthetic-csrf',
      idle_expires_at: Date.now() / 1000 + 1500, absolute_expires_at: Date.now() / 1000 + 1500, idle_seconds: 1500,
    })
    if (path === '/api/v1/hosted-agents') return reply({ connection, operators, vault_ready: true, versions })
    if (path.endsWith('/hosted-agents/connection') && method === 'PUT') {
      writes.push('connection')
      const body = route.request().postDataJSON()
      expect(body.api_key).toBe('synthetic-key-used-by-browser-only')
      expect(operators.map(item => item.id)).toContain(body.provider)
      connection = {
        ...connection, connected: true, provider: body.provider, generation: 1,
        key_suffix: 'only', models: flags.manualCatalog ? [] : ['deepseek-test'],
        catalog: flags.manualCatalog ? 'manual' : 'discovered',
      }
      return reply(connection)
    }
    if (path.endsWith('/hosted-agents/versions') && method === 'POST') {
      writes.push('publish')
      const body = route.request().postDataJSON()
      expect(body).toMatchObject({ name: version.name, model: version.model, system_prompt: '缺少订单号时，请先澄清。' })
      versions = [version]
      return reply(version)
    }
    if (path.endsWith('/hosted-agents/chats')) return reply([...chats.values()].map(c => ({
      id: c.id, version_id: c.version_id, title: c.turns[0]?.user, created_at: stamp, status: c.turns.at(-1)?.status,
    })))
    if (path.includes('/hosted-agents/chats/')) {
      const chat = chats.get(path.split('/').at(-1)!)
      return chat ? reply(chat) : failure(404, 'hosted_chat_not_found', '找不到原会话。')
    }
    if (path.endsWith('/hosted-agents/turns')) {
      writes.push('turn')
      const body = route.request().postDataJSON()
      const chat = chats.get(body.session_id) ?? { id: body.session_id, version_id: body.version_id, turns: [], created_at: stamp }
      expect(body.expected_turns).toBe(chat.turns.length)
      const unknown = flags.unknownAt === chat.turns.length + 1
      chat.turns.push({
        request_id: body.request_id, user: body.text, created_at: stamp,
        status: unknown ? 'unknown' : 'received',
        code: unknown ? 'hosted_receipt_unknown' : undefined,
        reply: unknown ? undefined : chat.turns.length ? '可以先提供下单日期和商品名。\n\n核对订单后，我再继续回答订单状态。' : '请提供订单号。',
        usage: unknown ? null : { input_tokens: 80, output_tokens: 8 }, accounted_tokens: 88,
      })
      chats.set(chat.id, chat)
      return unknown || flags.lostChat ? route.abort() : reply(chat)
    }
    if (path.endsWith('/hosted-agents/cases') && method === 'POST') {
      writes.push('case')
      expect(route.request().postDataJSON()).toMatchObject({
        title: testCase.title, turns: ['查一下订单'],
        assertions: [{ type: 'reply_literals', contains: ['订单号'] }],
        source_turn: 1, version_id: 71,
      })
      const body = route.request().postDataJSON()
      expect(chats.get(body.source_session_id)?.turns[body.source_turn - 1]?.status).toBe('received')
      cases = [testCase]
      return reply(testCase)
    }
    if (path === '/api/v1/workbench/versions') return reply(versionRows())
    if (path === '/api/v1/workbench/cases') return reply(caseRows())
    if (path === '/api/v1/fault-profiles') return reply({ items: [] })
    if (path === '/api/v1/workbench/overview') return reply({
      identity: { username: 'browser-control', role: 'operator' }, counts: { runs: 0, run_statuses: {}, development_cases: cases.length, targets: versions.length },
      executor: { paid_calls_enabled: false, worker_liveness: 'not_probed', concurrency: 1, observed_gateway_modes: [] },
      versions: versionRows(),
    })
    if (path === '/api/v1/workbench/runs') return reply({ items: [], has_more: false, next_cursor: null })
    if (path.endsWith('/copilot/access')) {
      return reply({
        enabled: false, tasks_enabled: true, reason: 'AI 暂不可用', budget: {},
        limits: { turn_calls: 3, session_calls: 12, session_microusd: 100000 },
      })
    }
    if (path.endsWith('/copilot/sessions') && method === 'POST') {
      const { page, object_kind, object_id, comparison_run_id } = route.request().postDataJSON()
      const row = {
        session_id: crypto.randomUUID(), context_hash:'c'.repeat(64), configuration_hash:'a'.repeat(64),
        context: { page, object_kind, object_id, comparison_run_id },
      }
      sessions.set(row.session_id, row)
      return reply(row)
    }
    if (path.includes('/copilot/sessions/')) {
      const [id, messages, requestId] = path.split('/copilot/sessions/')[1].split('/')
      const row = sessions.get(id)
      if (!row) return failure(404, 'copilot_session_missing', '找不到原对话。')
      if (!messages) return reply(row)
      if (requestId) {
        const value = receipts.get(requestId)
        if (!value) return failure(404, 'copilot_turn_missing', '找不到原回执。')
        if (flags.lostResult) { flags.lostResult = false; return failure(503, 'copilot_unavailable', '进度暂不可用。') }
        if (value.task?.active) {
          value.task = { ...value.task, active: false, state:'completed', summary:'运行已结束，可打开证据查看各条断言。',
            items:[{id:'execution-control',key:testCase.case_key,status:'passed'}] }
        }
        return reply(value)
      }
      const body = route.request().postDataJSON()
      const turn: CopilotTurn = {
        request_id:body.request_id, session_id:id, context_hash:row.context_hash, question:body.question,
        status:'completed', mode:'deterministic', sources:[], trace:[], calls:[],
      }
      if (body.question.includes('保存为用例')) {
        expect(chats.has(body.hosted_session_id)).toBe(true)
        expect(body.question).toContain('「订单号」')
        writes.push('copilot-save')
        cases = [testCase]
        turn.task = { kind:'save_case', state:'saved', active:false, summary:'已保存个人用例 HA-CONTROL。', case_id:81 }
      } else if (body.question.includes('推荐')) {
        turn.task = { kind:'suggest', state:'suggested', active:false, summary:'找到一条可用的开发用例。',
          candidates:[{id:testCase.id,key:testCase.case_key,title:testCase.title}] }
      } else {
        expect(body.question).toBe('帮我运行 HA-CONTROL')
        writes.push('copilot-run')
        turn.task = { kind:'run', state:'queued', active:true, summary:'运行已创建，正在等待执行器。', run_id:crypto.randomUUID() }
      }
      receipts.set(body.request_id, turn)
      return flags.lostTask ? route.abort() : reply(turn)
    }
    return failure(503, 'browser_control', '离线浏览器替身。')
  })
  return writes
}

async function openFox(page: Page) {
  await page.getByRole('button', { name: '打开测试助手', exact: true }).click()
  return page.getByRole('dialog', { name: '平台测试助手' })
}

async function sendTask(panel: Awaited<ReturnType<typeof openFox>>, question: string) {
  await panel.getByRole('textbox', { name: '询问测试助手' }).fill(question)
  await panel.getByRole('button', { name: '发送给小狐狸' }).click()
}

const workbenchRun = 'b0020000-0000-4000-8000-000000000001'
const completeExecution = 'b0020000-0000-4000-8000-000000000002'
const unknownExecution = 'b0020000-0000-4000-8000-000000000003'
const emptyExecution = 'b0020000-0000-4000-8000-000000000004'
const stoppedExecution = 'b0020000-0000-4000-8000-000000000005'
const savedReply = ['已读取测试数据。', '请核对编号。', '请核对返回内容。', '返回结束。'].join('\n\n')

async function hostedEvidence(page: Page) {
  const writes = await setup(page)
  const received: HostedTurn[] = Array.from({ length: 7 }, (_, i) => ({
    request_id: `model-request-${i + 1}`, status: 'received', finish: 'stop', reply: `测试回答 ${i + 1}`,
    user: `测试输入 ${i + 1}`, usage: { input_tokens: 18, output_tokens: 6 }, accounted_tokens: 24, created_at: stamp,
  }))
  const unknown: HostedTurn = { ...received[1]!, request_id: 'original-unresolved-model', status: 'unknown', finish: undefined,
    code: 'hosted_receipt_unknown', reply: undefined, usage: null }
  const cursor = `v1:${workbenchRun}:0:0`
  const snapshot: RunSnapshot = {
    run_id: workbenchRun, status: 'completed', cursor, tail_cursor: cursor, event_count: 0, pending_model_observations: 0,
    manifest_hash: 'a'.repeat(64), budget: {}, summary: {}, manifest: { adapter_type: version.adapter_type, target_version_id: version.id },
    executions: [
      { execution_id: unknownExecution, case_key: 'HA-未知回执', status: 'inconclusive', attempt: 1, repeat_no: 1, usage: {}, after: null, error: null,
        output: { hosted_receipt: { turns: [received[0], unknown], code: unknown.code } } },
      { execution_id: completeExecution, case_key: 'HA-规则未通过', status: 'failed', attempt: 1, repeat_no: 2, usage: {}, after: null, error: null,
        output: { assistant_text: savedReply, hosted_receipt: { turns: received } },
        timing: { evaluation: { verdict: 'failed', counts: { failed: 1 }, task_outcome: 'unknown' } } },
      { execution_id: emptyExecution, case_key: 'HA-发送前失败', status: 'error', attempt: 1, repeat_no: 3, usage: {}, after: null,
        error: { code: 'hosted_key_missing' }, output: null },
      { execution_id: stoppedExecution, case_key: 'HA-用量保护', status: 'error', attempt: 1, repeat_no: 4, usage: {}, after: null,
        error: { code: 'hosted_token_limit' }, output: null },
    ],
  }
  const lookups: string[] = []
  let release = () => {}
  const held = new Promise<void>(resolve => { release = resolve })
  await page.route(`**/api/v1/runs/${workbenchRun}/**`, route => {
    const path = new URL(route.request().url()).pathname
    if (path.endsWith('/stream')) return route.fulfill({ contentType: 'text/event-stream', body: 'event: stream.end\ndata: {}\n\n' })
    return route.fulfill({ json: { data: path.endsWith('/snapshot') ? snapshot : { items: [], next_cursor: cursor, has_more: false } } })
  })
  await page.route(`**/api/v1/hosted-agents/runs/${workbenchRun}/executions/*/receipt`, async route => {
    expect(route.request().method()).toBe('GET')
    const execution = new URL(route.request().url()).pathname.split('/').at(-2)!
    lookups.push(execution)
    if (execution === unknownExecution && lookups.length === 1) await held
    const turns = execution === unknownExecution
      ? [received[0], { ...received[1]!, request_id: unknown.request_id, reply: '已查到的第二轮原回复' }]
      : execution === stoppedExecution ? received.slice(0, 1) : null
    return route.fulfill({ json: { data: turns ? {
      id: 'original-hosted-session', version_id: version.id, created_at: stamp,
      turns,
    } : null } })
  })
  return { lookups, release, writes }
}

test('node selection follows a hosted execution across views and never replays a request', async ({ page }) => {
  const { lookups, writes } = await hostedEvidence(page)
  await page.goto(`/runs/${workbenchRun}?execution=${unknownExecution}`)
  const playback = page.getByRole('region', { name: '执行回放' })
  const proof = page.getByRole('region', { name: '节点证据', exact: true })
  await expect(proof).toContainText('第 2 轮模型请求 · 回执未知')
  await playback.getByRole('button', { name: '上一个节点' }).press('Enter')
  await expect(proof).toContainText('测试回答 1')
  await page.getByRole('button', { name: '前往链路诊断' }).click()
  await expect(proof).toContainText('测试回答 1')
  await page.getByRole('button', { name: /只看需核对/ }).click()
  await expect(proof).toContainText('回执未知')
  await expect(page.locator('.journey-rail li')).toHaveCount(1)
  await page.getByRole('button', { name: '下一条执行' }).click()
  await expect(page.locator('.journey-rail li')).toHaveCount(7)
  await expect(proof).toContainText('测试回答 7')
  await expect(page.getByLabel('查看执行', { exact: true })).toHaveValue(completeExecution)
  expect(lookups).toEqual([])
  expect(writes).toEqual([])
})

test('hosted workbench shows the saved verdict separately from the model request timeline', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 920 })
  const { lookups, writes } = await hostedEvidence(page)
  await page.goto(`/runs/${workbenchRun}?execution=${completeExecution}`)
  const overview = page.getByRole('region', { name: '执行结果', exact: true })
  await expect(overview.getByText('运行失败', { exact: true })).toBeVisible()
  await expect(overview.getByText('规则未通过', { exact: true })).toBeVisible()
  await expect(overview.getByText('7 / 7 轮', { exact: true })).toBeVisible()
  const fullReply = overview.locator('.agent-run-reply .agent-run-reply-text')
  await expect(fullReply).toBeHidden()
  await overview.locator('summary').filter({ hasText: '查看完整回答' }).press('Enter')
  await expect(fullReply).toBeVisible()
  expect(await fullReply.textContent()).toBe(savedReply)
  await expect(page.getByRole('list', { name: '模型请求阶段' })).toHaveCount(0)
  await overview.getByRole('button', { name: '前往链路诊断' }).click()
  await expect(page.getByRole('tabpanel', { name: '链路诊断' })).toBeFocused()
  await expect(page.getByLabel('查看执行', { exact: true })).toHaveValue(completeExecution)
  await expect(page).toHaveURL(url => url.searchParams.get('view') === 'diagnosis' && url.searchParams.get('execution') === completeExecution)
  await expect(overview).toHaveCount(0)
  const rounds = page.getByRole('list', { name: '模型请求阶段' }).getByRole('listitem')
  await expect(rounds).toHaveCount(7)
  await expect(rounds.first().getByText('model-request-1', { exact: true })).toBeHidden()
  await rounds.first().locator('summary').press('Enter')
  await expect(rounds.first().getByText('model-request-1', { exact: true })).toBeVisible()
  await expect(rounds.first().getByText('输入 18 · 输出 6 Token')).toBeVisible()
  await page.getByRole('button', { name: '查看调用轨迹', exact: true }).click()
  await expect(page).toHaveURL(url => url.searchParams.get('view') === 'trace' && url.searchParams.get('execution') === completeExecution)
  expect(lookups).toEqual([])
  expect(writes).toEqual([])
})

test.describe('hosted workbench at 320px', () => {
  test.use({ viewport: { width: 320, height: 740 }, hasTouch: true, reducedMotion: 'reduce', colorScheme: 'dark' })

  test('unknown and absent receipts keep their own execution during explicit readback', async ({ page }) => {
    const { lookups, release, writes } = await hostedEvidence(page)
    await page.goto(`/runs/${workbenchRun}?view=diagnosis&execution=${unknownExecution}`)
    const verify = page.getByRole('button', { name: '查证原模型回执' })
    const heading = page.getByRole('heading', { name: '模型请求链路' })
    const picker = page.getByLabel('查看执行', { exact: true })
    const rounds = page.getByRole('list', { name: '模型请求阶段' }).getByRole('listitem')
    await expect(heading).toBeVisible()
    await expect(rounds.last().getByText('回执未知', { exact: true })).toBeVisible()
    await expect(rounds.last().getByText('original-unresolved-model', { exact: true })).toBeVisible()
    expect(await rounds.last().locator('.agent-run-stage-chevron').evaluate(node => parseFloat(getComputedStyle(node).transitionDuration))).toBeLessThan(0.001)
    expect(lookups).toEqual([])
    const stale = page.waitForResponse(response => response.url().includes(`/${unknownExecution}/receipt`))
    await verify.tap()
    await expect.poll(() => lookups).toEqual([unknownExecution])
    await picker.selectOption(emptyExecution)
    await expect(page.getByText('当前快照没有已保存的模型回执。', { exact: true })).toBeVisible()
    release()
    await stale
    await verify.tap()
    await expect(page.getByText('未查到此执行的原模型回执。', { exact: true })).toBeVisible()
    await expect(rounds).toHaveCount(0)
    await picker.selectOption(unknownExecution)
    await verify.tap()
    await expect(page.getByText(/已读取原会话的最新记录/)).toBeVisible()
    await expect(rounds.last().getByText('已收到回复', { exact: true })).toBeVisible()
    await expect(page.getByText(/原请求可能已产生用量/)).toHaveCount(0)
    await page.getByRole('tab', { name: '结果概览', exact: true }).tap()
    await expect(page.getByText('1 / 2 轮', { exact: true })).toBeVisible()
    await expect(page.getByText('尚无保存判定', { exact: true })).toBeVisible()
    await expect(page.getByText('已查到的第二轮原回复')).toHaveCount(0)
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
    await page.getByRole('tab', { name: '链路诊断', exact: true }).tap()
    await picker.selectOption(stoppedExecution)
    const stopped = page.getByText('已达到用量保护上限。', { exact: true })
    await expect(stopped).toBeVisible()
    await verify.tap()
    await expect(rounds.first().getByText('已收到回复', { exact: true })).toBeVisible()
    await expect(stopped).toBeVisible()
    expect(lookups).toEqual([unknownExecution, emptyExecution, unknownExecution, stoppedExecution])
    expect(writes).toEqual([])
  })
})

test('publish a personal version, chat, save and execute directly in Fox chat', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 1000 })
  const writes = await setup(page, { newAccount: true })
  await page.goto('/hosted-agents')
  await expect(page.getByRole('combobox', { name: '提供商' })).toBeVisible()
  await expect(page.locator('.hosted-provider .el-select').first()).toContainText('DeepSeek')
  await expect(page.getByLabel('API 密钥')).toBeEnabled()
  await page.getByLabel('API 密钥').fill('synthetic-key-used-by-browser-only')
  await page.getByRole('button', { name: '保存连接', exact: true }).click()
  await expect(page.getByText(/已保存，读取到/)).toBeVisible()
  await expect(page.getByLabel('API 密钥')).toHaveValue('')
  await page.getByLabel('Agent 名称').fill(version.name)
  await page.getByLabel('系统提示词').fill('缺少订单号时，请先澄清。')
  await page.getByRole('button', { name: '发布版本' }).click()
  const open = page.getByRole('link', { name: '对话测试' })
  await expect(open).toBeVisible()
  await page.screenshot({ path: resolve(output, 'hosted-agents-desktop.png') })
  expect(writes).toEqual(['connection', 'publish'])
  await open.click()
  await page.getByRole('textbox', { name: '测试输入' }).fill('查一下订单')
  await page.getByRole('button', { name: '发送测试输入' }).click()
  await expect(page.getByText('请提供订单号。')).toBeVisible()
  await page.reload()
  await expect(page.getByText('请提供订单号。')).toBeVisible()
  const panel = await openFox(page)
  await sendTask(panel, '把这段对话保存为用例，期望包含「订单号」')
  await expect(panel.getByRole('link', { name: '查看已保存的用例' })).toBeVisible()
  await sendTask(panel, '帮我运行 HA-CONTROL')
  await expect(panel.getByRole('link', { name: '查看运行证据' })).toBeVisible()
  await expect(panel.getByText(/HA-CONTROL · 通过/)).toBeVisible({ timeout: 12000 })
  await expect(page.getByRole('button', { name: /试验卡|批准并运行/ })).toHaveCount(0)
  await page.screenshot({ path: resolve(output, 'fox-run-desktop.png') })
  expect(writes).toEqual(['connection', 'publish', 'turn', 'copilot-save', 'copilot-run'])
})

test('personal connection can select a catalog operator', async ({ page }) => {
  const writes = await setup(page, { newAccount: true, manualCatalog: true })
  await page.goto('/hosted-agents')
  await expect(page.getByLabel('API 密钥')).toBeEnabled()
  await page.locator('.hosted-provider .el-select').first().click()
  await page.getByRole('option', { name: '阿里云百炼' }).click()
  await expect(page.locator('.hosted-provider .el-select').first()).toContainText('阿里云百炼')
  await page.getByText('自定义设置').click()
  await expect(page.getByLabel('API 地址')).toHaveValue('https://dashscope.aliyuncs.com/compatible-mode/v1')
  await page.getByLabel('API 密钥').fill('synthetic-key-used-by-browser-only')
  await page.getByRole('button', { name: '保存连接', exact: true }).click()
  await expect(page.getByText('模型目录不可读取，请填写你在供应商控制台看到的模型 ID。')).toBeVisible()
  await page.getByRole('textbox', { name: '模型 ID', exact:true }).fill('qwen-plus')
  await page.getByRole('button', { name: '添加模型' }).click()
  await expect(page.getByRole('button', { name: 'qwen-plus' })).toBeVisible()
  expect(writes).toEqual(['connection'])
})

test('one save action preserves the selected completed round and original receipt', async ({ page }) => {
  const writes = await setup(page, { unknownAt: 3 })
  await page.setViewportSize({ width: 1440, height: 900 })
  await page.goto('/interactive/hosted?version=71')
  const input = page.getByRole('textbox', { name: '测试输入', exact: true })
  const save = page.getByRole('button', { name: '存为用例', exact: true })
  await expect(input).toBeEnabled()
  await expect(save).toHaveCount(0)
  await page.screenshot({ path: resolve(output, 'hosted-chat-empty-desktop.png'), animations: 'disabled' })
  await input.fill('查一下订单')
  await input.dispatchEvent('keydown', { key: 'Enter', ctrlKey: true, isComposing: true })
  expect(writes).toEqual([])
  await input.press('Control+Enter')
  await expect(page.getByText('请提供订单号。')).toBeVisible()
  await input.fill('没有订单号，还可以怎么查？')
  await page.getByRole('button', { name: '发送测试输入', exact: true }).click()
  const thread = page.getByRole('region', { name: '对话回执' })
  await expect(thread.getByRole('article')).toHaveCount(2)
  await expect(thread.getByRole('button', { name: '存为用例', exact: true })).toHaveCount(0)
  await expect(save).toHaveCount(1)
  await page.screenshot({ path: resolve(output, 'hosted-chat-desktop.png'), animations: 'disabled' })
  const receipt = thread.getByRole('article').last().locator('summary')
  await expect(thread.getByText('原请求标识').last()).toBeHidden()
  await receipt.press('Enter')
  await expect(thread.getByText('原请求标识').last()).toBeVisible()
  await expect(thread.getByText('输入 80 · 输出 8 Token').last()).toBeVisible()
  await receipt.press('Enter')

  await input.fill('还有什么可以用来核对？')
  await input.press('Control+Enter')
  await expect(page.getByRole('alert')).toContainText('发送回执暂未确认')
  await page.getByRole('button', { name: '查证原回执' }).click()
  await expect(thread.getByText('回执未知', { exact: true }).first()).toBeVisible()
  await page.setViewportSize({ width: 320, height: 760 })
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await page.getByRole('button', { name: '深色模式' }).click()
  await expect(page.locator('html')).toHaveClass(/dark/)
  await expect(input).toHaveCSS('font-size', '16px')
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(320)
  const saveBox = (await save.boundingBox())!
  expect(saveBox.height).toBeGreaterThanOrEqual(44)
  expect(saveBox.y).toBeGreaterThan((await page.getByRole('button', { name: '新会话', exact: true }).boundingBox())!.y)
  await thread.evaluate(el => { el.scrollTop = el.scrollHeight })
  await page.screenshot({ path: resolve(output, 'hosted-chat-320-dark.png'), fullPage: true, animations: 'disabled' })
  await save.click()
  const dialog = page.getByRole('dialog', { name: '将对话存为个人用例' })
  const scope = dialog.getByRole('combobox', { name: '保存范围' })
  await expect(scope).toHaveValue('2')
  expect((await scope.boundingBox())!.height).toBeGreaterThanOrEqual(44)
  await expect(scope.locator('option')).toHaveCount(2)
  await dialog.getByLabel('第 2 轮用户输入').fill('改写后的第二轮输入')
  await scope.selectOption('1')
  await expect(dialog.getByLabel('第 2 轮用户输入')).toHaveCount(0)
  await scope.selectOption('2')
  await expect(dialog.getByLabel('第 2 轮用户输入')).toHaveValue('改写后的第二轮输入')
  await scope.selectOption('1')
  await expect(dialog.getByLabel('第 1 轮用户输入')).toHaveValue('查一下订单')
  await dialog.getByLabel('用例名称').fill(testCase.title)
  await dialog.getByLabel('回复应包含').fill('订单号')
  await dialog.getByRole('button', { name: '保存个人用例' }).click()
  await expect(dialog).toBeHidden()
  await expect(page.getByRole('link', { name: '查看开发用例库' })).toBeVisible()
  await expect(save).toBeFocused()
  await page.getByRole('button', { name: '新会话', exact: true }).click()
  await expect(save).toHaveCount(0)
  await page.getByRole('button', { name: '会话记录', exact: true }).click()
  await page.getByRole('region', { name: '已保存的会话' }).getByRole('link', { name: /查一下订单/ }).click()
  await expect(thread.getByRole('article')).toHaveCount(3)
  expect(writes).toEqual(['turn', 'turn', 'turn', 'case'])
})

test.describe('mobile touch with reduced motion', () => {
  test.use({ viewport: { width: 390, height: 830 }, hasTouch: true, reducedMotion: 'reduce' })
  test('unknown chat receipt can be read without resending', async ({ page }) => {
    const writes = await setup(page, { unknownAt: 1 })
    await page.goto('/interactive/hosted?version=71')
    await page.getByLabel('测试输入').fill('原输入')
    await page.getByRole('button', { name: '发送测试输入' }).tap()
    await expect(page.getByRole('alert')).toContainText('发送回执暂未确认')
    const verify = page.getByRole('button', { name: '查证原回执' })
    await verify.press('Enter')
    await expect(page.getByRole('region', { name: '对话回执' }).getByText('回执未知', { exact: true }).first()).toBeVisible()
    await expect(page.getByRole('button', { name: '发送测试输入' })).toBeDisabled()
    expect(writes).toEqual(['turn'])
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
    await page.screenshot({ path: resolve(output, 'hosted-unknown-mobile.png') })
  })
})

test('refresh recovers the original chat task without submitting again', async ({ page }) => {
  const writes = await setup(page, { lostTask: true })
  await page.goto('/workbench')
  let panel = await openFox(page)
  await sendTask(panel, '帮我运行 HA-CONTROL')
  await expect(panel.getByRole('button', { name: '查询原问题回执' })).toBeVisible()
  await page.reload()
  panel = await openFox(page)
  await panel.getByRole('button', { name: '查询原问题回执' }).click()
  await expect(panel.getByRole('link', { name: '查看运行证据' })).toBeVisible()
  expect(writes).toEqual(['copilot-run'])
})

test('received reply after a lost HTTP response clears the original composer', async ({ page }) => {
  const writes = await setup(page, { lostChat: true })
  await page.goto('/interactive/hosted?version=71')
  const input = page.getByLabel('测试输入')
  await input.fill('原输入')
  await page.getByRole('button', { name: '发送测试输入' }).click()
  await page.getByRole('button', { name: '查证原回执' }).press('Enter')
  await expect(page.getByText('请提供订单号。')).toBeVisible()
  await expect(page.getByRole('button', { name: '刷新', exact: true })).toBeFocused()
  await expect(input).toHaveValue('')
  await expect(page.getByRole('button', { name: '发送测试输入' })).toBeDisabled()
  expect(writes).toEqual(['turn'])
})

test('created run keeps its original receipt when progress is briefly unavailable', async ({ page }) => {
  const writes = await setup(page, { lostResult: true })
  await page.goto('/workbench')
  const panel = await openFox(page)
  await sendTask(panel, '帮我运行 HA-CONTROL')
  await expect(panel.getByText('运行已创建，正在等待执行器。')).toBeVisible()
  const link = panel.getByRole('link', { name: '查看运行证据' })
  const href = await link.getAttribute('href')
  await expect(panel.getByText('运行已结束，可打开证据查看各条断言。')).toBeVisible({ timeout: 14000 })
  await expect(link).toHaveAttribute('href', href!)
  expect(writes).toEqual(['copilot-run'])
})

test('asking for recommendations leaves execution untouched', async ({ page }) => {
  const writes = await setup(page)
  await page.setViewportSize({ width:390,height:830 })
  await page.emulateMedia({ reducedMotion:'reduce' })
  await page.goto('/workbench')
  const panel = await openFox(page)
  await panel.getByRole('textbox', { name:'询问测试助手' }).fill('帮我推荐用例')
  await expect(panel.getByRole('button', { name:'发送给小狐狸' })).toBeEnabled()
  await panel.getByRole('textbox', { name:'询问测试助手' }).press('Control+Enter')
  await expect(panel.getByRole('link', { name: /HA-CONTROL/ })).toBeVisible()
  await expect(panel.getByRole('link', { name: '查看运行证据' })).toHaveCount(0)
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
  expect(writes).toEqual([])
})
