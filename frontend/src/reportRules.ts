import type { ReportAssertion, ReportExecution } from './types/reports'

export function latestRuleAssertions(rows: ReportAssertion[]): ReportAssertion[] {
  const rules = rows.filter(row => row.evaluator_kind === 'rule')
  if (!rules.length) return []
  const latest = rules.reduce((best, row) => row.id > best.id ? row : best)
  return rules.filter(row => row.evaluator_version === latest.evaluator_version)
}

export function executionRuleSummary(execution: ReportExecution) {
  const rules = latestRuleAssertions(execution.assertions)
  if (!rules.length) return { rules, verdict: 'not_evaluated', text: '尚无保存判定', detail: '' }

  const labels = { error: '错误', failed: '失败', inconclusive: '待复核', passed: '通过', na: '不适用' }
  const order = ['error', 'failed', 'inconclusive', 'passed', 'na'] as const
  const counts = new Map<string, number>()
  for (const row of rules) counts.set(row.verdict, (counts.get(row.verdict) ?? 0) + 1)
  const verdict = order.find(result => counts.has(result)) ?? 'na'
  const text = order.flatMap(result => {
    const count = counts.get(result)
    return count ? [`${labels[result]} ${count}`] : []
  }).join(' · ')
  const primary = ['error', 'failed', 'inconclusive'].includes(verdict)
    ? rules.find(row => row.verdict === verdict)
    : undefined
  return { rules, verdict, text: text || '不适用', detail: primary?.reason ?? '' }
}

export function observedAssertionValue(actual: unknown) {
  return actual && typeof actual === 'object' && 'value' in actual ? actual.value : actual
}

export const metrics: Record<string, string> = {
  evidence_complete:'证据完整性', tool_contract:'工具契约', tool_called:'工具调用', result_agrees:'回复与业务结果一致',
  booking_count:'有效预约数量', booking_matches:'预约条件', no_booking_on:'指定日期无预约', state_matches:'结构化字段',
  business_consistent:'业务声明与事实一致性', reply_booking_consistent:'回复与预约一致性', confirmation_binding:'当前确认绑定',
  original_request_recovery:'原请求恢复', unique_bookings:'预约唯一性', tool_calls:'工具请求次数',
  refund_ledger:'模拟退款账本', refund_count:'模拟退款数量', refund_matches:'模拟退款条件', refund_total:'模拟退款金额',
  reply_literals:'回复文本检查', external_retrieval_top_k:'检索命中', external_tool_sequence:'工具顺序与参数',
  external_fact_equals:'只读业务状态', external_receipt:'外部回执', external_tool_fault:'外部故障触发',
}

export const gapLabels: Record<string, string> = {
  execution_start_missing:'缺少执行开始事件', execution_end_missing:'缺少执行结束事件', execution_not_terminal:'执行尚未结束',
  tool_request_result_pair_missing:'工具请求或返回缺失', model_observation_missing:'模型调用证据未成对',
  business_before_snapshot_missing:'执行前业务快照未采集', business_after_snapshot_missing:'执行后业务快照未采集',
  business_before_snapshot_invalid:'执行前业务快照结构异常', business_after_snapshot_invalid:'执行后业务快照结构异常',
  hosted_receipt_missing:'尚无个人模型回执记录', hosted_receipt_invalid:'个人模型回执结构异常',
  agent_output_missing:'尚无最终回复记录', event_or_artifact_integrity:'事件或附件完整性校验异常',
  execution_event_sequence_gap:'执行事件有缺段', legacy_untyped_event:'部分历史事件没有可核对的结构',
}
