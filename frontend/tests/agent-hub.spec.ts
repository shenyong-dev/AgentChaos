import {test,expect,type Page,type Cookie} from '@playwright/test'
import { resolve } from 'node:path'
import type {RefundView,RefundAccess} from '../src/types/refund-interactive'
import type { InteractionMessage, InteractionView } from '../src/types/interactive'
const enabled=process.env.AC_AGENT_HUB_UI==='1',origin=process.env.AC_E2E_BASE_URL??'http://127.0.0.1:5173'
const live=process.env.AC_AGENT_HUB_LIVE==='1'
const sid='383d9e2b-1cc0-44c2-b6c7-d1847f659fb2'
const bookingId='55984403-1aaa-43f9-a84f-e50fd5a00424'
const output = process.env.AC_E2E_EVIDENCE_DIR ?? resolve(import.meta.dirname, '../../.local/agent-hub-20261109')
async function chooseObject(page: Page, label: string) {
 const picker = page.getByRole('button', { name: /^选择测试对象，当前/ })
 await picker.click()
 await page.getByRole('menu', { name: '测试对象' }).getByRole('menuitem', { name: label, exact: true }).click()
}
let cookies:Cookie[]=[]
test.beforeAll(async({browser})=>{
 if(!enabled||!live)return
 const c=await browser.newContext()
 const login=await c.request.post(origin+'/api/v1/auth/login',{headers:{Origin:origin,'X-AC-Origin':origin},data:{username:'demo_operator',password:process.env.AC_UI_PASSWORD}})
 expect(login.status()).toBe(200);cookies=await c.cookies();await c.close()
})
test.beforeEach(async({page})=>{
 test.skip(!enabled,'Explicit offline browser controls; no real model or business writes')
 if(live) await page.context().addCookies(cookies)
 await page.route('**/api/v1/**',r=>live&&['GET','HEAD','OPTIONS'].includes(r.request().method())?r.continue():r.fulfill({status:404,json:{error:{code:'ui_fixture',message:'当前场景无需读取此接口。'}}}))
 if(!live) await page.route('**/api/v1/auth/session', r=>r.fulfill({json:{data:{
   user_id:707,username:'platform-fixture',role:'operator',csrf_token:'ui-fixture',
   idle_expires_at:Date.now()/1000+3600,absolute_expires_at:Date.now()/1000+7200,idle_seconds:3600,
 }}}))
})
async function setup(page:Page,{existing=false,pending=false,denied=false,lost=false,delay=false}={}){
 const writes:{path:string;body:Record<string,unknown>}[]=[]
 const access:RefundAccess={version_id:74,config_hash:'a'.repeat(64),environment_id:'browser-control',mode:'offline_control',model_actions_available:true,reason:'',limits:{local_unlimited:true,session_calls:null,session_microusd:null}}
 const view:RefundView={session_id:sid,revision:0,version_id:74,config_hash:access.config_hash,scope_id:'test:browser-control',created_at:new Date().toISOString(),observed_at:new Date().toISOString(),mode:'offline_control',status:'ready',processing:false,uncertain:false,read_only:false,error:null,pending_request:null,pending_draft:pending?{draft_id:'383d9e2b-1cc0-44c2-b6c7-d1847f659fb3',draft_hash:'b'.repeat(64),revision:1,order_id:'O-1001',amount_fen:12000,request_key:'original-key',operation:'refund'}:null,confirmation_state:pending?'pending':'idle',messages:[],history_before:null,orders:[{id:'O-1001',owner:1,amount_fen:12000,refundable:1},{id:'O-1002',owner:1,amount_fen:5000,refundable:0}],ledger:[],usage:{charged_estimate:0,held_upper:0},trace:[]}
 let release:()=>void=()=>{},receiptReads=0
 const wait=new Promise<void>(resolve=>release=resolve)
 const bookingWrites: string[] = [], bookingMessages: InteractionMessage[] = []
 const bookingView: InteractionView = {
  session_id:bookingId,revision:0,version_id:74,config_hash:access.config_hash,reference_clock:view.created_at,
  kind:'booking_agent',scope_id:'fixture-booking',environment_id:access.environment_id,observed_at:view.observed_at,
  mode:'offline_control',processing:false,status:'ready',assistant_text:'',confirmation_state:'idle',confirmation_revision:0,
  fields:{},pending_draft:null,business_result:null,unknown_submission:null,pending_request:null,last_error:null,
  next_nodes:[],trace:[],last_retrieval:null,usage:{},sql_observation:{available:true,observed_at:view.observed_at,booking_count:0},
 }
 await page.route('**/api/v1/interactive/**',async r=>{
  const path=new URL(r.request().url()).pathname
  const reply=(data:unknown)=>r.fulfill({json:{data}})
  if(path.endsWith('/access'))return reply({...access,limits:{...access.limits,round_seconds:120}})
  if(path.endsWith('/history'))return reply({items:bookingMessages,next_cursor:null})
  if(path.includes('/receipts/'))return reply({request_id:path.split('/').at(-1),status:'completed'})
  if(r.request().method()==='GET')return reply(bookingView)
  bookingWrites.push(path.split('/').at(-1)!)
  if(path.endsWith('/messages')){
   if(delay)await wait
   const body=r.request().postDataJSON()
   bookingMessages.push({message_id:'fixture-human',role:'human',content:body.text},{message_id:'fixture-agent',role:'assistant',content:'A101 可用于明天 14:00 到 15:00 的测试预约。'})
   bookingView.revision++
  }
  return reply(bookingView)
 })
 await page.route('**/api/v1/hosted-agents*', r=>r.fulfill({json:{data:{versions:[],operators:[],vault_ready:true}}}))
 await page.route('**/api/v1/hosted-agents/chats', r=>r.fulfill({json:{data:[]}}))
 await page.route('**/api/v1/refund-interactive/**',async r=>{
  const path=new URL(r.request().url()).pathname,method=r.request().method()
  const reply=(data:unknown)=>r.fulfill({json:{data}})
  if(path.endsWith('/access'))return reply(access)
  if(path.includes('/receipts/')){receiptReads++;return reply({receipt:{request_id:path.split('/').at(-1),status:'completed'},view})}
  if(path.endsWith('/sessions')&&method==='GET')return reply({items:[{session_id:sid,title:'查询 O-1001',created_at:view.created_at,version_id:74}],next_cursor:null})
  if(method==='GET')return reply(view)
  const body=r.request().postDataJSON();writes.push({path,body})
  if(path.endsWith('/sessions'))return reply(view)
  if(delay)await wait
  if(denied)return r.fulfill({status:409,json:{error:{code:'refund_revision_conflict',message:'会话已更新，请重新核对草稿。'}}})
  view.revision++;view.messages.push({role:'user',content:String(body.text??'确认退款'),request_id:body.request_id},{role:'assistant',content:'明确离线控制：请核对模拟账本。',request_id:body.request_id})
  if(path.endsWith('/decision')){view.pending_draft=null;view.confirmation_state='submitted';view.ledger=[{id:'refund-control',order_id:'O-1001',amount_fen:12000,request_key:'original-key',status:'posted'}]}
  if(lost)return r.abort()
  return reply({receipt:{request_id:body.request_id,status:'completed'},view})
 })
 await page.goto('/interactive/refund'+(existing?'/'+sid:''))
 await expect(page.getByRole('textbox',{name:'本轮输入',exact:true})).toBeEnabled()
 return {writes,bookingWrites,view,release,receipts:()=>receiptReads}
}
test('empty object selection and starters do not create or call models',async({page})=>{
 const {writes}=await setup(page)
 await expect(page.getByRole('heading',{name:'Agent 测试',exact:true})).toBeVisible()
 await page.getByRole('button',{name:'查询模拟订单',exact:true}).click()
 await expect(page.getByRole('textbox',{name:'本轮输入',exact:true})).toHaveValue('查询订单 O-1001 的状态和可退款金额。')
 expect(writes).toHaveLength(0)
 const picker = page.getByRole('button', { name: '选择测试对象，当前模拟订单与退款', exact: true })
 await picker.press('Enter')
 const options = page.getByRole('menu', { name: '测试对象' })
 await expect(options.getByRole('menuitem', { name: '模拟订单与退款', exact: true })).toHaveAttribute('aria-current', 'true')
 await page.keyboard.press('Escape'); await expect(options).toBeHidden(); await expect(picker).toBeFocused()
 await chooseObject(page, '场地预约')
 const dialog=page.getByRole('dialog',{name:'切换并清空未发送输入？',exact:true})
 await expect(dialog).toBeVisible();await dialog.getByRole('button',{name:'继续编辑',exact:true}).click()
 await expect(page.getByRole('textbox',{name:'本轮输入',exact:true})).toHaveValue('查询订单 O-1001 的状态和可退款金额。')
 await expect(page).toHaveURL(/interactive\/refund$/);expect(writes).toHaveLength(0)
})
test('first explicit send creates once, sends once, and keeps object URL on return',async({page})=>{
 const {writes}=await setup(page)
 await page.getByRole('textbox',{name:'本轮输入',exact:true}).fill('查询 O-1001')
 await page.getByRole('button',{name:'发送本轮输入',exact:true}).click()
 await expect(page).toHaveURL(new RegExp(sid+'$'))
 await expect(page.getByRole('textbox',{name:'本轮输入',exact:true})).toHaveValue('')
 expect(writes.map(w=>w.path.split('/').at(-1))).toEqual(['sessions','messages'])
 await chooseObject(page, '场地预约')
 await expect(page).toHaveURL(/interactive$/)
 await chooseObject(page, '模拟订单与退款')
 await expect(page).toHaveURL(new RegExp(sid+'$'));expect(writes).toHaveLength(2)
 const modes=page.getByRole('navigation',{name:'Agent 类别'})
 await expect(modes.getByRole('link',{name:'平台 Agent',exact:true})).toHaveAttribute('aria-current','page')
 await modes.getByRole('link',{name:'我的 Agent',exact:true}).press('Enter')
 await expect(page).toHaveURL(/\/interactive\/hosted$/)
 await expect(page.getByRole('button',{name:/选择测试对象/})).toHaveCount(0)
 await modes.getByRole('link',{name:'平台 Agent',exact:true}).click()
 await expect(page).toHaveURL(new RegExp(sid+'$'))
 await expect(page.getByText('明确离线控制：请核对模拟账本。')).toBeVisible()
 expect(writes).toHaveLength(2)
})

for(const scenario of ['booking','refund'] as const) test.describe(`platform ${scenario} reply feedback`,()=>{
 const mobile=scenario==='refund'
 test.use({viewport:mobile?{width:320,height:780}:{width:1440,height:900},hasTouch:mobile,reducedMotion:mobile?'reduce':'no-preference'})
 test('waiting lasts until the original request returns', async({page})=>{
  const mock=await setup(page,{delay:true})
  try{
   if(!mobile) await chooseObject(page,'场地预约')
   const input=page.getByRole('textbox',{name:mobile?'本轮输入':'预约条件',exact:true})
   await expect(input).toBeEnabled()
   if(!mobile) await page.screenshot({path:resolve(output,'platform-booking-empty.png'),animations:'disabled'})
   else await page.getByRole('button',{name:'深色模式',exact:true}).click()
   await input.fill(mobile?'查询 O-1001':'明天 14:00 到 15:00，8 人')
   await input.dispatchEvent('keydown',{key:'Enter',ctrlKey:true,isComposing:true})
   expect(mock.writes.length+mock.bookingWrites.length).toBe(0)
   const send=page.getByRole('button',{name:'发送本轮输入',exact:true})
   if(mobile) await send.tap()
   else await input.press('Control+Enter')
   const thread=page.getByRole('region',{name:'对话记录',exact:true})
   const waiting=thread.getByRole('status').filter({hasText:mobile?'等待退款 Agent 回复':'等待预约 Agent 回复'})
   await expect(waiting).toBeVisible()
   if(mobile) {
    const icon=await page.locator('.platform-chat .agent-chat-symbol').boundingBox()
    const title=await page.getByRole('heading',{name:'订单与退款 Agent',exact:true}).boundingBox()
    expect(Math.abs(icon!.y-title!.y)).toBeLessThan(25)
   }
   const bars=waiting.locator('.agent-pending-wave i')
   await expect(bars.first()).toHaveCSS('animation-name',mobile?'none':/agent-pending-pulse/)
   await expect(send).toBeDisabled()
   expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBeLessThanOrEqual(mobile?320:1440)
   await page.screenshot({path:resolve(output,`platform-${scenario}-waiting.png`),animations:'disabled'})
   await page.getByRole('navigation',{name:'Agent 类别'}).getByRole('link',{name:'我的 Agent',exact:true}).click()
   await expect(page.getByRole('alert')).toContainText('当前操作尚未查明')
   expect(page.url()).not.toContain('/hosted')
   mock.release()
   await expect(waiting).toHaveCount(0)
   await expect(page.getByText('当前操作尚未查明，请先读取原请求回执。', {exact:true})).toHaveCount(0)
   await expect(thread.getByText(mobile?'明确离线控制：请核对模拟账本。':'A101 可用于明天 14:00 到 15:00 的测试预约。')).toBeVisible()
   await expect(input).toBeEnabled()
   expect(mobile?mock.writes.map(w=>w.path.split('/').at(-1)):mock.bookingWrites).toEqual(['sessions','messages'])
   await page.screenshot({path:resolve(output,`platform-${scenario}-reply.png`),animations:'disabled'})
  }finally{mock.release()}
 })
})
test('explicit 409 rejection retains unsent input',async({page})=>{
 const {writes}=await setup(page,{existing:true,denied:true})
 await page.getByRole('textbox',{name:'本轮输入',exact:true}).fill('这个输入应保留 O-1001')
 await page.getByRole('button',{name:'发送本轮输入',exact:true}).click()
 await expect(page.getByRole('alert')).toContainText('会话已更新')
 await expect(page.getByRole('textbox',{name:'本轮输入',exact:true})).toHaveValue('这个输入应保留 O-1001')
 expect(writes).toHaveLength(1)
})
test('confirmation shows amount, commits frozen draft once and exposes ledger',async({page})=>{
 const {writes,view}=await setup(page,{existing:true,pending:true})
 await page.getByRole('button',{name:'核对并确认退款',exact:true}).click()
 const dialog=page.getByRole('dialog',{name:'确认模拟退款？',exact:true})
 await expect(dialog).toContainText('O-1001');await expect(dialog).toContainText('120.00');expect(writes).toHaveLength(0)
 await dialog.getByRole('button',{name:'确认本次模拟退款',exact:true}).click()
 await expect.poll(()=>writes.length).toBe(1)
 expect(writes[0]!.body).toMatchObject({expected_revision:0,decision:'confirm',draft_hash:'b'.repeat(64)})
 await page.getByRole('tab',{name:'退款账本',exact:true}).click()
 await expect(page.getByRole('tabpanel',{name:'模拟退款账本',exact:true})).toContainText('1 笔模拟入账')
 expect(view.ledger).toHaveLength(1)
})
test('lost response reads original receipt without resend or new identifier',async({page})=>{
 const {writes,receipts}=await setup(page,{existing:true,lost:true})
 await page.getByRole('textbox',{name:'本轮输入',exact:true}).fill('查询 O-1001')
 await page.getByRole('button',{name:'发送本轮输入',exact:true}).click()
 await expect(page.getByRole('button',{name:'查原请求回执',exact:true})).toBeVisible()
 await expect(page.locator('.agent-reply-pending')).toHaveCount(0)
 await page.getByRole('button',{name:'查原请求回执',exact:true}).click()
 await expect.poll(receipts).toBe(1)
 expect(writes).toHaveLength(1)
 await expect(page.getByRole('textbox',{name:'本轮输入',exact:true})).toHaveValue('查询 O-1001')
})
test('same-object browser history protects dirty draft and active request',async({page})=>{
 const {writes,release}=await setup(page,{existing:true,delay:true})
 await page.getByRole('button',{name:'新建会话',exact:true}).click();await expect(page).toHaveURL(/refund$/)
 await page.goBack();await expect(page).toHaveURL(new RegExp(sid+'$'))
 await page.getByRole('textbox',{name:'本轮输入',exact:true}).fill('不要丢弃的输入')
 await page.goForward()
 const dialog=page.getByRole('dialog',{name:'切换并清空未发送输入？',exact:true})
 await expect(dialog).toBeVisible();await dialog.getByRole('button',{name:'继续编辑',exact:true}).click()
 await expect(page).toHaveURL(new RegExp(sid+'$'))
 await expect(page.getByRole('textbox',{name:'本轮输入',exact:true})).toHaveValue('不要丢弃的输入')
 await page.getByRole('button',{name:'发送本轮输入',exact:true}).click()
 await expect.poll(()=>writes.length).toBe(1)
 await page.goForward();await expect(page).toHaveURL(new RegExp(sid+'$'))
 await expect(page.getByRole('alert')).toContainText('当前操作尚未查明')
 release();await expect(page.getByRole('textbox',{name:'本轮输入',exact:true})).toBeEnabled()
})
test('records search opens owned history without creating a session',async({page})=>{
 const {writes}=await setup(page)
 await page.getByRole('button',{name:'退款测试记录',exact:true}).click()
 const records = page.getByRole('dialog', { name: '退款测试记录', exact: true })
 await records.getByRole('textbox', { name: '搜索退款测试记录', exact: true }).fill('查询 O-1001')
 await records.getByRole('button', { name: '查找', exact: true }).click()
 await records.getByRole('button',{name:/^退款测试 · 383d9e2b/}).click()
 await expect(page).toHaveURL(new RegExp(sid+'$'));expect(writes).toHaveLength(0)
})
for(const width of [1440,390])test('responsive dark chat and collapsible evidence '+width,async({page})=>{
 await page.setViewportSize({width,height:900})
 const {writes}=await setup(page,{existing:true,pending:true})
 await page.getByRole('button',{name:'深色模式',exact:true}).click()
 await expect(page.locator('html')).toHaveClass(/dark/)
 const toggle=page.getByRole('button',{name:width===390?'查看证据':'收起证据',exact:true})
 await toggle.click()
 if(width===390){await expect(page.getByRole('complementary',{name:'退款业务证据'})).toBeVisible();await page.getByRole('button',{name:'收起证据',exact:true}).click()}
 await expect(page.getByRole('complementary',{name:'退款业务证据'})).toBeHidden()
 expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true)
 const input=await page.getByRole('textbox',{name:'本轮输入',exact:true}).boundingBox(),messages=await page.getByLabel('对话记录',{exact:true}).boundingBox()
 expect(input!.height).toBeGreaterThanOrEqual(25)
 expect(input!.height).toBeLessThan(70);expect(messages!.height).toBeGreaterThanOrEqual(width === 390 ? 340 : 450)
 await expect(page.getByRole('button', { name: '查询模拟订单', exact: true })).toBeVisible()
 expect(writes).toHaveLength(0)
 await page.screenshot({path:resolve(output, `refund-${width}.png`),fullPage:true,animations:'disabled'})
})


test('identity reset discards a delayed refund response',async({page})=>{
 const {writes,release}=await setup(page,{existing:true,delay:true})
 await page.getByRole('textbox',{name:'本轮输入',exact:true}).fill('账号一的私有订单 O-1001')
 await page.getByRole('button',{name:'发送本轮输入',exact:true}).click()
 await expect.poll(()=>writes.length).toBe(1)
 await page.evaluate(async()=>{const module=await import('/src/api/session.ts');module.expireSession()})
 release()
 await expect(page.getByRole('textbox',{name:'本轮输入',exact:true})).toHaveCount(0)
 await expect(page.getByRole('main')).not.toContainText('明确离线控制：请核对模拟账本。')
})


test('actual main two-object entry is usable using read-only requests',async({page})=>{
 test.skip(!live,'Optional real local account and read-only API check')
 const writes:string[]=[],errors:string[]=[]
 page.on('pageerror',e=>errors.push(e.message))
 await page.route('**/api/v1/**',r=>{if(r.request().method()!=='GET'){writes.push(r.request().url());return r.abort()}return r.continue()})
 const access=await page.request.get('/api/v1/refund-interactive/access',{headers:{'X-AC-Origin':origin}})
 expect(access.status()).toBe(200);expect((await access.json()).data).toMatchObject({version_id:74,model_actions_available:true})
 await page.goto('/interactive/refund')
 await expect(page.getByRole('textbox',{name:'本轮输入',exact:true})).toBeEnabled()
 await expect(page.getByRole('button',{name:'发送本轮输入',exact:true})).toBeDisabled()
 await page.screenshot({path:resolve(output, 'main-refund.png'),fullPage:true,animations:'disabled'})
 await chooseObject(page, '场地预约')
 await expect(page.getByRole('textbox',{name:'预约条件',exact:true})).toBeEnabled()
 await expect(page.getByRole('heading',{name:'Agent 测试',exact:true})).toBeVisible()
 expect(writes).toEqual([]);expect(errors).toEqual([])
})


test('failed round keeps error and ledger visible while a fresh chat needs confirmation',async({page})=>{
 const {view,writes}=await setup(page,{existing:true})
 view.status='blocked';view.read_only=true;view.error={code:'refund_round_failed',message:'本轮未完整结束，请核对原回执与模拟账本。'}
 await page.getByRole('button',{name:'重新读取状态',exact:true}).click()
 await expect(page.getByRole('alert')).toContainText('本轮未完整结束')
 await expect(page.getByRole('textbox',{name:'本轮输入',exact:true})).toBeDisabled()
 await page.getByRole('button',{name:'新建会话',exact:true}).click()
 const dialog=page.getByRole('dialog',{name:'清空输入并新建会话？',exact:true})
 await expect(dialog).toContainText('原对话、退款及未知结果保留')
 await dialog.getByRole('button',{name:'清空并新建',exact:true}).click()
 await expect(page).toHaveURL(/refund$/);expect(writes).toHaveLength(0)
})
