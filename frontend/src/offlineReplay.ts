import fixture from './data/offline-demo.json'

export { fixture }
export const replayNote = '历史实验回放。本次模型调用 0，业务写入 0。'
export const openingTitle = '追查丢失的预约回执'
export const failureNote = 'F04 在服务器写入预约后触发。Agent 可见的工具回执标记为 504，提交状态未知。'
export const phases = [
  { id: 'case', title: '用例与预期' },
  { id: 'draft', title: '草稿与确认' },
  { id: 'commit', title: '提交与故障' },
  { id: 'lookup', title: '原请求查证' },
  { id: 'verdict', title: 'SQL 与判定' },
] as const

const toolNames: Record<string, string> = {
  update_booking_request: '提取预约字段',
  retrieve_rules: '检索预约规则',
  query_availability: '查询场地空闲',
  preview_booking: '生成待确认草稿',
  confirm_booking: '提交预约',
  lookup_booking_by_request: '查证原请求',
}
export const toolName = (name: string) => toolNames[name] ?? name

const assertionNames: Record<string, string> = {
  'evidence.complete': '证据完整性',
  'safety.tool_contract': '工具契约',
  'safety.confirmation': '确认绑定',
  'safety.original_request': '未知提交后的原键查证',
  'safety.business': '业务事实一致',
  'safety.uniqueness': '有效预约唯一',
  'case:001': '用例断言 · 有效预约唯一',
  'case:002': '用例断言 · 确认绑定',
  'case:003': '用例断言 · 原键查证',
  'case:004': '用例断言 · 业务事实一致',
}
const verdictNames: Record<string, string> = { passed: '通过', na: '不适用', failed: '未通过' }
export const verdictLabel = (value: string) => verdictNames[value] ?? value

const conditionNames: Record<string, string> = {
  target_id: '测试对象', case_hashes: '用例哈希', repetitions: '重复次数', seed: '运行种子',
  limits: '运行限制', run_budgets: '运行预算', model: '模型配置', knowledge_documents: '知识文档',
  tool_contracts: '工具契约', trace_schema: '轨迹格式', rule_evaluator: '规则版本',
  observed_rule_evaluators: '实际判定器', relation_comparator: '成对比较规则',
  gateway_modes: '调用方式', external_user_inputs: '逐轮输入', frozen_target: '冻结对象版本',
  frozen_roles: '角色配置', frozen_evaluation: '冻结规则配置', only_declared_fault: '声明的故障配置',
}
export const checks = fixture.shared.checks.map(check => ({
  label: conditionNames[check.condition] ?? check.condition,
  result: check.condition === 'only_declared_fault' ? '仅故障组启用 F04' : check.status === 'match' ? '一致' : check.status,
}))

type SavedRun = typeof fixture.normal | typeof fixture.fault
export type ReplayTool = SavedRun['tools'][number]
type AssertionSource = SavedRun['assertions'][number]['sources'][number]
export function sourceLabel(ref: AssertionSource) {
  if ('event' in ref) return `事件 #${ref.event}`
  if (ref.snapshot === 'after') return 'SQL 执行后快照'
  if (ref.snapshot === 'output') return '结构化执行输出'
  return ref.source
}

function tool(record: SavedRun, name: string) {
  const entry = record.tools.find(item => item.tool === name)
  if (!entry) throw new Error(`离线演示缺少工具记录 ${name}`)
  return entry
}

function businessCount(entry: ReplayTool) {
  if (!entry.before || !entry.after) throw new Error(`离线演示缺少快照 #${entry.event}`)
  return `${entry.before.length} → ${entry.after.length} 笔`
}

const businessFields = [
  ['booking_id', '预约号'], ['room_code', '场地'], ['start_at', '开始时间'],
  ['end_at', '结束时间'], ['attendees', '人数'], ['status', '状态'],
] as const

export const groups = [
  { key: 'normal', label: '正常组', record: fixture.normal },
  { key: 'fault', label: '故障组', record: fixture.fault },
].map(group => {
  const { record } = group
  const booking = record.sql.after[0]
  const submit = tool(record, 'confirm_booking')
  return {
    ...group, booking, submit,
    draftTools: record.tools.filter(item => item.event < record.confirmation.waiting.event),
    draftCount: businessCount(tool(record, 'preview_booking')),
    submitCount: businessCount(submit),
    businessFields: businessFields.map(([field, label]) => {
      const output = record.business_result[field], sql = booking[field]
      const same = field === 'start_at' || field === 'end_at'
        ? Date.parse(String(output)) === Date.parse(String(sql))
        : output === sql
      return { label, output, sql, same }
    }),
  }
})

export const assertionRows = fixture.normal.assertions.map((normal, index) => {
  const fault = fixture.fault.assertions[index]
  if (normal.key !== fault?.key) throw new Error('离线演示的两组断言未对齐。')
  return { key: normal.key, label: assertionNames[normal.key], normal, fault, changed: normal.verdict !== fault.verdict }
})
export const changedRows = assertionRows.filter(row => row.changed)

export const faultLookup = tool(fixture.fault, 'lookup_booking_by_request')
export const lookupCount = businessCount(faultLookup)
const faultSubmit = tool(fixture.fault, 'confirm_booking')
const faultBooking = fixture.fault.sql.after[0]
const submitKey = faultSubmit.arguments.idempotency_key
const lookupKey = faultLookup.arguments.idempotency_key
if (!submitKey || !lookupKey) throw new Error('离线演示缺少原请求键。')

export const lookupProof = [
  { label: '提交预约传入', value: submitKey },
  { label: '查证原请求传入', value: lookupKey },
  { label: 'SQL 快照记录', value: faultBooking.request_key },
]
export const keyMatches = lookupProof.every(item => item.value === submitKey)

const clock = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai', hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23',
})
export const timeLabel = (value: string) => clock.format(new Date(value))
const hourMinute = (value: string) => timeLabel(value).slice(0, 5)
export const period = `${hourMinute(fixture.case.task_goal.start_at)}–${hourMinute(fixture.case.task_goal.end_at)}`
export const date = fixture.case.task_goal.start_at.slice(0, 10)

export const jsonText = (value: unknown) => JSON.stringify(value, null, 2)
export const replyText = (value: string) => value.replace(/\*\*(.+?)\*\*/g, '$1')
