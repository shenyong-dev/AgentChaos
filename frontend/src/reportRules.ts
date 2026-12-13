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
