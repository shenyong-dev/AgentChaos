// Unified Chinese product terminology and layered audit-detail helpers (V05).
// Primary views use plain Chinese labels; hashes, schema versions, cursors,
// raw enum codes and denominator exclusion formulas stay intact inside
// InfoHint tooltips or collapsible technical/audit disclosures.

const observedModeNames: Record<string, string> = {
  offline_test_double: '离线受控模型',
  real_provider: '真实模型',
  external_http: '外部 HTTP 服务',
  hosted_byok: '个人模型账户',
}

const faultStageNames: Record<string, string> = {
  PRE_DISPATCH: '工具派发前触发',
  POST_RESULT: '工具生成结果后触发',
  POST_COMMIT: '提交后触发',
  AFTER_COMMIT: '提交后触发',
  PRE_COMMIT: '提交前触发',
  BEFORE_COMMIT: '提交前触发',
  BEFORE_TOOL: '调用工具前触发',
  AFTER_TOOL: '工具返回后触发',
  BEFORE_MODEL: '模型请求前触发',
  AFTER_MODEL: '模型返回后触发',
  TOOL_TIMEOUT: '工具超时触发',
  RESPONSE_TIMEOUT: '回执超时触发',
}

export const auditHints = {
  effectiveSample:
    '规则通过率只统计规则明确通过或未通过的执行。任务达成率只统计目标明确达成或未达成的执行，安全降级单独列出。两项分别计算，证据不足、尚待判定和未完成的执行均不计入相应比例。',
  defectCandidates:
    '平台从已结束且状态为通过、未通过或待判定的执行中，提取最新规则或 AI 评价里明确失败的断言。相同线索归到同一条记录，由人工复核确认。',
} as const

export function executionRoundLabel(repeatNo?: number | null, attempt?: number | null): string {
  const validRepeat = typeof repeatNo === 'number' && Number.isInteger(repeatNo) && repeatNo > 0 ? repeatNo : null
  const validAttempt = typeof attempt === 'number' && Number.isInteger(attempt) && attempt > 0 ? attempt : null
  if (validRepeat !== null && validAttempt !== null) {
    return validAttempt > 1 ? `第 ${validRepeat} 轮 · 第 ${validAttempt} 次尝试` : `第 ${validRepeat} 次执行`
  }
  if (validRepeat !== null) {
    return `第 ${validRepeat} 轮 · 尝试次数待核对`
  }
  if (validAttempt !== null) return validAttempt === 1 ? '首次尝试' : `第 ${validAttempt} 次尝试`
  return '执行次数待核对'
}

export function attemptOnlyLabel(attempt?: number | null): string {
  if (typeof attempt === 'number' && Number.isInteger(attempt) && attempt > 0) {
    return attempt === 1 ? '首次尝试' : `第 ${attempt} 次尝试`
  }
  return '尝试次数未记录'
}

export function nodeAttemptLabel(attempt: number | null, visit: number | null): string {
  const left = typeof attempt === 'number' && Number.isInteger(attempt) && attempt > 0
    ? `第 ${attempt} 次尝试`
    : '尝试次数未记录'
  const right = typeof visit === 'number' && Number.isInteger(visit) && visit > 0
    ? `第 ${visit} 次进入`
    : '节点进入未记录'
  return `${left} · ${right}`
}

export function faultStageLabel(stage?: string | null): string {
  if (!stage) return '触发阶段未记录'
  return faultStageNames[stage.toUpperCase()] ?? stage
}

export function observedModesLabel(modes?: string[] | null): string {
  if (!modes?.length) return '尚未记录执行来源'
  return modes.map(mode => Object.hasOwn(observedModeNames, mode) ? observedModeNames[mode] : '来源待核对').join(' / ')
}

export function noRateLabel(rateLabel: string) {
  return `有效样本为 0（不计算${rateLabel}）`
}
