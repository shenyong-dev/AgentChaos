// Read-only presentation of saved labels/results. Never an evaluator or new gold.
export type OriginalLabel = { support: string; explanation: string; note: string; reviewer_username: string; execution_problem?: string }
export type SavedAssessment = { label: string; confidence: number; reason: string; evidence_refs: string[] }
export type SavedResult = { status: string; result_hash: string; reason?: string; assessment?: { support: SavedAssessment; explanation: SavedAssessment; suspected_cause?: string }; needs_review: boolean }
export type JudgePayload = { dialogue: unknown; reply: string; evidence: { id: string; kind: string; content: unknown }[] }
export const reasonNames = {
  support: '支持性分歧', explanation: '解释分歧', insufficient: 'AI证据不足',
  confidence: 'AI低把握', error: '评价异常', requested: 'AI请求复核', missing: '缺少对照记录',
} as const
export type ReviewReason = keyof typeof reasonNames

// Compare each dimension against the original sealed label. Subsequent
// adjudications and the overall verdict are not independent reference labels.
export function calibrationBreakdown(
  ids: string[], labels: Record<string, OriginalLabel>, results: Record<string, SavedResult>, threshold: number,
) {
  if (!Number.isFinite(threshold) || threshold < 0 || threshold > 1) return []
  return (['support', 'explanation'] as const).map(key => {
    const positive = key === 'support' ? 'supported' : 'reasonable'
    const negative = key === 'support' ? 'contradicted' : 'unreasonable'
    const groups = { 'AI 证据不足': [] as string[], '低把握': [] as string[], '误放': [] as string[], '误拒': [] as string[] }
    let comparable = 0
    for (const id of ids) {
      const human = labels[id]?.[key]
      const ai = results[id]?.assessment?.[key]
      if (!human || !ai || results[id].status === 'error') continue
      if (ai.label === 'insufficient') groups['AI 证据不足'].push(id)
      else if (!Number.isFinite(ai.confidence) || ai.confidence < threshold) groups['低把握'].push(id)
      else if ([positive, negative].includes(human) && [positive, negative].includes(ai.label)) {
        comparable++
        if (human === negative && ai.label === positive) groups['误放'].push(id)
        if (human === positive && ai.label === negative) groups['误拒'].push(id)
      }
    }
    const title = key === 'support' ? '回答支持性' : '解释合理性'
    return { title, comparable, groups: Object.entries(groups).map(([name, samples]) => ({
      name, samples, label: title + ' · ' + name,
    })) }
  })
}
export const judgmentNames: Record<string, string> = { supported: '有依据', contradicted: '与证据矛盾', insufficient: '证据不足', reasonable: '解释合理', unreasonable: '解释不合理' }

export function reviewReasons(label: OriginalLabel | undefined, result: SavedResult | undefined, threshold?: number): ReviewReason[] {
  if (!result) return []
  if (result.status === 'error') return ['error']
  if (!label || !result.assessment) return ['missing']
  const reasons: ReviewReason[] = []
  for (const dimension of ['support', 'explanation'] as const) {
    if (label[dimension] !== result.assessment[dimension].label) reasons.push(dimension)
  }
  if (['support', 'explanation'].some(dimension => result.assessment![dimension as 'support' | 'explanation'].label === 'insufficient')) reasons.push('insufficient')
  if (threshold !== undefined && Number.isFinite(threshold) && threshold >= 0 && threshold <= 1 &&
    [result.assessment.support, result.assessment.explanation].some(value => Number.isFinite(value.confidence) && value.confidence < threshold)) reasons.push('confidence')
  if (result.needs_review && !reasons.length) reasons.push('requested')
  return reasons
}

export function referenceTarget(reference: string, payload: JudgePayload): string | undefined {
  const candidates: string[] = []
  const dialogue = payload.dialogue
  const hasDialogue = Array.isArray(dialogue) ? dialogue.length > 0 : dialogue && typeof dialogue === 'object' ? Object.keys(dialogue).length > 0 : !!dialogue
  if (reference === 'dialogue' && hasDialogue) candidates.push('judge-source-dialogue')
  if (reference === 'reply' && payload.reply) candidates.push('judge-source-reply')
  payload.evidence.forEach((item, index) => {
    if (item.id === reference && item.content !== null && item.content !== undefined) candidates.push(`judge-source-evidence-${index}`)
  })
  // Ambiguous, missing and null references cannot become links or arbitrary URLs.
  return candidates.length === 1 ? candidates[0] : undefined
}
