import type { Ratio, ReportStatistics, RunComparison } from './types/reports'

export interface SampleBreakdown {
  passed: number
  failed: number
  uncertain: number
  excluded: number
  effective: number
  total: number
  ratePct: number | null
}

function breakdown(
  outcomes: Record<string, number>,
  ratio: Ratio,
  planned: number,
  [passedKey, failedKey, excludedKey]: [string, string, string],
): SampleBreakdown | null {
  if (!outcomes || typeof outcomes !== 'object' || Array.isArray(outcomes) || !ratio) return null
  let passed = 0, failed = 0, uncertain = 0, excluded = 0
  for (const [key, count] of Object.entries(outcomes)) {
    if (!Number.isSafeInteger(count) || count < 0) return null
    if (key === passedKey) passed = count
    else if (key === failedKey) failed = count
    else if (key === excludedKey || key.startsWith('excluded_')) excluded += count
    else uncertain += count
  }
  const effective = passed + failed
  const total = effective + uncertain + excluded
  const rate = effective > 0 ? passed / effective : null
  if (!Number.isSafeInteger(total) || total !== planned ||
      ratio.numerator !== passed || ratio.denominator !== effective || ratio.rate !== rate) return null
  return { passed, failed, uncertain, excluded, effective, total, ratePct: rate === null ? null : rate * 100 }
}

export function ruleBreakdown(stats: ReportStatistics | undefined): SampleBreakdown | null {
  return stats ? breakdown(stats.rule_outcomes, stats.reliability, stats.planned_executions, ['passed', 'failed', 'na']) : null
}

export function taskBreakdown(stats: ReportStatistics | undefined): SampleBreakdown | null {
  return stats ? breakdown(stats.task_outcomes, stats.task_fulfilment, stats.planned_executions, ['fulfilled', 'not_fulfilled', 'safely_degraded']) : null
}

export function formatDeltaPct(delta: number | null): { text: string; tone: 'positive' | 'negative' | 'neutral' } | null {
  if (delta === null || !Number.isFinite(delta)) return null
  if (delta === 0) return { text: '0.0 个百分点（持平）', tone: 'neutral' }
  const magnitude = (Math.abs(delta) * 100).toFixed(1)
  const positive = delta > 0
  const text = magnitude === '0.0'
    ? `${positive ? '上升' : '下降'}不足 0.1 个百分点`
    : `${positive ? '+' : '-'}${magnitude} 个百分点`
  return { text, tone: positive ? 'positive' : 'negative' }
}

export function comparisonBreakdowns(comparison: RunComparison) {
  const left = ruleBreakdown(comparison.left_statistics)
  const right = ruleBreakdown(comparison.right_statistics)
  const conditionsMatch = comparison.conditions_match === true && comparison.checks.length > 0 &&
    comparison.checks.every(check => check.status === 'match')
  const base = { left, right, conditionsMatch, delta: null }
  if (!conditionsMatch) return { ...base, note: '存在不一致或缺失记录，暂不计算通过率差值。' }
  if (!left || !right) return { ...base, note: '样本统计待核对，暂不计算通过率差值。' }
  if (!left.effective || !right.effective) return { ...base, note: '至少一侧有效样本为 0，暂不计算通过率差值。' }
  const difference = right.passed / right.effective - left.passed / left.effective
  if (comparison.reliability_rate_delta !== difference) {
    return { ...base, note: '通过率差值待核对。' }
  }
  return { ...base, delta: formatDeltaPct(difference), note: '两侧分别按各自的有效样本计算，纳入的执行可能不同。' }
}

// The ordinary side-by-side rates can use different subsets. Only a pair
// with two eligible rule verdicts can demonstrate a change for that case.
export function versionChanges(comparison: RunComparison) {
  const { left, right, delta } = comparisonBreakdowns(comparison)
  const [base, peer] = comparison.versions ?? []
  if (!base || !peer || !delta || !left || !right || !Number.isSafeInteger(base.target_id) ||
      base.target_id !== peer.target_id || ![base, peer].every(v =>
        Number.isSafeInteger(v.version_id) && Number.isSafeInteger(v.version_no)) ||
      base.version_id === peer.version_id || base.version_no === peer.version_no) return null
  const pairs = comparison.paired_executions
  if (pairs.length !== left.total || pairs.length !== right.total) return null
  for (const side of ['left', 'right'] as const) {
    const ids = pairs.map(p => p[`${side}_execution`])
    if (ids.some(id => !id) || new Set(ids).size !== pairs.length) return null
    const stats = side === 'left' ? left : right
    for (const verdict of ['passed', 'failed'] as const) {
      const count = pairs.filter(p => p[`${side}_eligible`] === true && p[`${side}_rule`] === verdict).length
      if (count !== stats[verdict]) return null
    }
  }
  const valid = pairs.filter(p => p.left_eligible && p.right_eligible &&
    [p.left_rule, p.right_rule].every(v => v === 'passed' || v === 'failed'))
  if (!valid.length) return null
  const worse = valid.filter(p => p.left_rule === 'passed' && p.right_rule === 'failed')
  const better = valid.filter(p => p.left_rule === 'failed' && p.right_rule === 'passed')
  return {
    base: base.version_no, peer: peer.version_no, worse, better,
    same: valid.length - worse.length - better.length, count: valid.length,
    change: formatDeltaPct((better.length - worse.length) / valid.length)!,
  }
}
