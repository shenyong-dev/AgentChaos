import { test, expect, type Page } from '@playwright/test'
import { resolve } from 'node:path'

const run = '11111111-1111-4111-8111-111111111111'
const first = '22222222-2222-4222-8222-222222222222'
const second = '33333333-3333-4333-8333-333333333333'

function context(id: string, adapter: string, enabled: boolean) {
  const external = adapter.startsWith('external_http:')
  const hosted = adapter.startsWith('hosted_dialogue:')
  const missingHostedReceipt = hosted && id === second
  return {
    evidence_hash: (id === first ? 'a' : 'b').repeat(64), enabled, reason: enabled ? '' : '测试助手调用未启用，可以查看已采集的证据。',
    evidence: {
      run_id: run, execution_id: id, case_key: id === first ? 'QA01' : 'QA02', case_revision: 1, attempt: 1,
      status: 'failed', task_outcome: 'unknown', complete: hosted && !missingHostedReceipt,
      gaps: hosted ? (missingHostedReceipt ? ['hosted_receipt_missing'] : []) : ['business_after_snapshot_missing'],
      business: external ? { kind:'external', received:0, unknown:1, diagnostic:id === first ? {error_kind:'http_status',http_status:400} : {error_kind:'timeout'} }
        : hosted ? { kind:'hosted', status:'not_applicable', turns:missingHostedReceipt ? null : 2, received:missingHostedReceipt ? null : 1, unknown:missingHostedReceipt ? null : 1 }
        : { kind:adapter === 'reference_refund' ? 'refund' : 'booking', before:0, after:null },
      expectations: [{ metric:hosted ? 'reply_literals' : 'booking_count', values:{equals:1} }], expectations_total: 1,
      rules: { verdict:'failed', total:1, version:'rule-control', items:[{id:9,metric:hosted ? 'reply_literals' : 'booking_count',verdict:'failed',expected:{equals:1},actual:{}}] },
      event_count: 1, events: [],
    },
  }
}
function receipt(id: string) {
  return {
    status:'completed', mode:'offline_control',
    answer:{ facts:[{text:`证据样例 ${id === first ? 'QA01' : 'QA02'}`, citations:['execution_analysis:fixture']}],
      possible_causes:[], missing_evidence:['业务写入结果未知'], next_steps:[], action_ids:[], certainty:'insufficient' },
  }
}
async function fixture(page: Page, options: {adapter?:string; enabled?:boolean; role?:string; lose?:boolean; hold?:Promise<void>} = {}) {
  const adapter = options.adapter ?? 'external_http:analysis-fixture'
  const writes: {id:string; body:unknown}[] = [], unexpected: string[] = [], errors: string[] = []
  const receipts = new Map<string, ReturnType<typeof receipt>>()
  const caseSnapshot = {run_id:run, status:'completed', cursor:`v1:${run}:0:0`, tail_cursor:`v1:${run}:0:0`, event_count:0,
    pending_model_observations:0, manifest_hash:'0'.repeat(64), manifest:{adapter_type:adapter, target_version_id:1}, budget:{}, summary:{},
    executions:[first,second].map((id,index)=>({execution_id:id,case_key:index ? 'QA02' : 'QA01',status:'failed',attempt:1,after:null,usage:{},error:null})),
  }
  page.on('pageerror', error => errors.push(error.message))
  await page.route('**/api/v1/**', async route => {
    const request = route.request(), path = new URL(request.url()).pathname, send = (data: unknown) => route.fulfill({json:{data}})
    if (path.endsWith('/analysis')) {
      const id = path.split('/').at(-2)!
      if (request.method() === 'POST') {
        writes.push({ id, body:request.postDataJSON() })
        if (options.hold) await options.hold
        receipts.set(id, receipt(id))
        if (options.lose) return route.abort('failed')
      }
      return send({...context(id, adapter, options.enabled ?? true), turn:receipts.get(id) ?? null}).catch(() => {})
    }
    if (request.method() !== 'GET') { unexpected.push(path); return route.abort() }
    if (path.endsWith('/auth/session')) return send({user_id:1, username:'ui-control', role:options.role ?? 'operator', csrf_token:'control', idle_seconds:3600,
      idle_expires_at:Date.now()/1000+3600, absolute_expires_at:Date.now()/1000+7200})
    if (path.endsWith('/snapshot')) return send(caseSnapshot)
    if (path.endsWith('/stream')) return route.fulfill({contentType:'text/event-stream',body:'event: stream.end\ndata: {}\n\n'})
    if (path.endsWith('/events')) return send({items:[], next_cursor:caseSnapshot.cursor, has_more:false, high_watermark:0, run_status:'completed', pending_model_observations:0})
    if (path.endsWith(`/executions/${first}/assertions`)) return send({execution_id:first, items:[], summary:null, versions:[], has_more:false,next_cursor:null})
    if (path.endsWith('/judging/access')) return send({role:'operator',judge_enabled:true})
    if (path.startsWith('/api/v1/judging/executions/')) return send({adapter_type:'langgraph_booking',items:[],human_reviews:[]})
    return route.fulfill({status:404,json:{error:{message:'未配置此本地替身'}}})
  })
  return {writes, unexpected, errors}
}
const analysis = (page: Page) => page.getByRole('region', {name:'AI运行分析', exact:true})

test('hosted analysis shows dialogue receipts and keeps a missing receipt uncounted', async ({page}) => {
  const state = await fixture(page, {adapter:`hosted_dialogue:${'0'.repeat(32)}`,enabled:false})
  await page.goto(`/runs/${run}?view=analysis&execution=${first}`)
  const panel = analysis(page)
  await expect(panel).toContainText('个人模型回执')
  await expect(panel).toContainText('2 轮 · 收到 1 轮 · 待查 1 轮')
  await expect(panel).not.toContainText('有效预约')
  const output = process.env.AC_E2E_EVIDENCE_DIR
  if (output) await page.screenshot({path:resolve(output,'hosted-ai-analysis-desktop.png'),animations:'disabled'})
  const link = panel.getByRole('button',{name:'查看个人模型回执',exact:true})
  await link.focus()
  await link.press('Enter')
  await expect(page).toHaveURL(/view=diagnosis/)

  await page.setViewportSize({width:390,height:850})
  await page.emulateMedia({reducedMotion:'reduce'})
  await page.goto(`/runs/${run}?view=analysis&execution=${second}`)
  const missingReceipt = panel.getByText('回执未采集或不完整',{exact:true})
  await expect(missingReceipt).toBeVisible()
  await expect(panel).toContainText('证据不足')
  await expect(panel).not.toContainText('有效预约')
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
  if (output) {
    await missingReceipt.scrollIntoViewIfNeeded()
    await page.screenshot({path:resolve(output,'hosted-ai-analysis-mobile.png'),animations:'disabled'})
  }
  expect(state.writes).toHaveLength(0); expect(state.unexpected).toEqual([]); expect(state.errors).toEqual([])
})

test('overview starts only the selected execution once and reopens its saved analysis', async ({page}) => {
  const state = await fixture(page)
  await page.goto(`/runs/${run}`)
  expect(state.writes).toHaveLength(0)
  await page.getByRole('button', {name:'解读这次执行', exact:true}).click()
  const panel = analysis(page)
  await expect(panel).toContainText('证据样例 QA01')
  await expect(panel).toContainText('冻结预期')
  await expect(panel).toContainText('保存的 HTTP 请求失败')
  await expect(panel).toContainText('HTTP 400')
  expect(state.writes).toEqual([{id:first,body:{evidence_hash:'a'.repeat(64)}}])
  await expect(panel.getByText('冻结用例预期',{exact:true})).not.toBeVisible()
  await panel.getByRole('button',{name:'核对本次证据'}).click()
  await expect(panel.locator('summary')).toBeFocused()
  await expect(panel.getByText('冻结用例预期',{exact:true})).toBeVisible()
  const output = process.env.AC_E2E_EVIDENCE_DIR
  if (output) {
    await page.evaluate(() => window.scrollTo(0, 0))
    await page.screenshot({path:resolve(output,'execution-analysis-desktop.png'),animations:'disabled'})
  }
  await page.reload()
  await expect(panel).toContainText('证据样例 QA01')
  await expect(panel.getByRole('textbox',{name:'已审核校准批次'})).toHaveCount(0)
  await panel.locator('summary').press('Enter')
  await panel.getByRole('button',{name:'有效预约数量',exact:true}).click()
  await expect(page).toHaveURL(/view=assertions.*assertion=9/)
  expect(state.writes).toHaveLength(1); expect(state.unexpected).toEqual([]); expect(state.errors).toEqual([])
})

test('lost transport checks the original result with GET and keeps raw business state unknown', async ({page}) => {
  const state = await fixture(page, {lose:true})
  await page.goto(`/runs/${run}?view=analysis&execution=${second}`)
  const panel = analysis(page)
  await expect(panel).toContainText('原请求等待响应超时')
  await expect(panel).not.toContainText('请求失败')
  expect(state.writes).toHaveLength(0)
  await panel.getByRole('button',{name:'解读这次执行',exact:true}).click()
  await expect(panel.getByRole('alert')).toContainText('可先查原分析回执')
  await panel.getByRole('button',{name:'查原分析回执',exact:true}).click()
  await expect(panel).toContainText('证据样例 QA02')
  await expect(panel).toContainText('业务写入结果未知')
  expect(state.writes).toHaveLength(1); expect(state.unexpected).toEqual([]); expect(state.errors).toEqual([])
})

test('switching execution discards a delayed answer and never starts the new one automatically', async ({page}) => {
  let release!: () => void
  const hold = new Promise<void>(done => { release = done })
  const state = await fixture(page, {hold})
  try {
    await page.goto(`/runs/${run}?view=analysis&execution=${first}`)
    await analysis(page).getByRole('button',{name:'解读这次执行',exact:true}).click()
    await expect.poll(() => state.writes.length).toBe(1)
    await page.getByRole('combobox',{name:'选择要解读的执行'}).click()
    await page.getByRole('option',{name:/QA02/}).click()
    await expect(analysis(page)).toContainText('QA02')
    release()
    await expect(analysis(page).getByRole('button',{name:'解读这次执行',exact:true})).toBeEnabled()
    await expect(analysis(page)).not.toContainText('证据样例 QA01')
    expect(state.writes.map(write => write.id)).toEqual([first]); expect(state.errors).toEqual([])
  } finally { release() }
})

test('disabled AI and legacy links keep deterministic evidence and independent calibration reachable', async ({page}) => {
  const state = await fixture(page, {adapter:'langgraph_booking',enabled:false})
  await page.addInitScript(() => { if (location.protocol === 'http:') localStorage.setItem('agentchaos.theme','dark') })
  await page.setViewportSize({width:320,height:850})
  await page.emulateMedia({reducedMotion:'reduce'})
  await page.goto(`/runs/${run}?view=semantic&execution=${first}`)
  const panel = analysis(page)
  await expect(panel).toContainText('执行后快照未采集或不完整')
  await expect(panel).toContainText('测试助手调用未启用')
  await expect(panel.getByRole('button',{name:'解读这次执行'})).toHaveCount(0)
  await expect(page.locator('html')).toHaveClass(/dark/)
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  const output = process.env.AC_E2E_EVIDENCE_DIR
  if (output) await panel.screenshot({path:resolve(output,'execution-analysis-phone.png'),animations:'disabled'})
  await panel.getByRole('link',{name:'正式语义评价记录'}).press('Enter')
  await expect(page.getByRole('textbox',{name:'已审核校准批次'})).toBeVisible()
  await expect(page.getByRole('button',{name:'请求AI辅助评价'})).toBeDisabled()
  expect(state.writes).toEqual([]); expect(state.unexpected).toEqual([]); expect(state.errors).toEqual([])
})

test('basic accounts keep the existing result view when following an analysis link', async ({page}) => {
  const state = await fixture(page, {role:'user'})
  await page.goto(`/runs/${run}?view=analysis&execution=${first}`)
  await expect(page.getByRole('tab',{name:'结果概览',exact:true})).toHaveAttribute('aria-selected','true')
  await expect(analysis(page)).toHaveCount(0)
  await expect(page.getByRole('button',{name:'解读这次执行',exact:true})).toHaveCount(0)
  expect(state.writes).toEqual([]); expect(state.unexpected).toEqual([]); expect(state.errors).toEqual([])
})
