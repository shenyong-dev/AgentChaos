import { diagnosticNodes, eventNames, nodeKindLabels } from './diagnostics'
import type { TraceFact } from './types/evidence'
import { faultStageLabel } from './productCopy'

export interface EvidenceStep {
  id: string
  title: string
  label: string
  tone?: 'success' | 'warning' | 'danger'
  input?: string
  answer?: string | null
  answerLabel?: string
  note?: string
  meta?: string
  eventId?: string
  compactTitle?: string
}

export function needsReview(step: EvidenceStep) {
  return step.tone === 'danger' || step.tone === 'warning'
}

export function focusedStep<T extends EvidenceStep>(steps: T[], id?: string) {
  return steps.find(s => s.id === id) ?? steps.find(needsReview) ?? steps.at(-1)
}

export function receiptEvent(facts: TraceFact[], executionId: string, attempt: number, request: string) {
  if (!request) return
  const matches = facts.map(f => f.event).filter(e => e.execution_id === executionId && e.attempt === attempt &&
    (e.payload.request_id === request || e.payload.call_id === request))
  return (matches.find(e => e.type.endsWith('.fault.injected')) ??
    matches.find(e => e.type.endsWith('.error')) ?? matches.at(-1))?.event_id
}

const faultNames: Record<string, string> = {
  F01: '调用前超时', F02: '提交前回滚', F03: '查询结果损坏', F04: '提交后回执丢失',
}

export function primaryEvent(facts: TraceFact[]) {
  return facts.find(f => f.event.type === 'fault.injected') ??
    facts.find(f => f.event.type === 'budget.exceeded' || f.event.type.endsWith('.error')) ??
    facts.find(f => f.event.type === 'input.received' || f.event.type.startsWith('confirmation.')) ??
    facts.find(f => /^(model|tool|retrieval)\.completed$/.test(f.event.type))
}

export function traceSteps(facts: TraceFact[], executionId: string): EvidenceStep[] {
  const steps: EvidenceStep[] = []
  for (const node of diagnosticNodes(facts, executionId)) {
    const focus = primaryEvent(node.events)?.event
    if (!focus) continue
    const input = node.events.find(f => f.event.type === 'input.received')?.event.payload.text
    const label = focus.type === 'budget.exceeded' ? '预算超限' : eventNames[focus.type] ?? focus.type
    const title = focus.type === 'budget.exceeded' ? '预算检查'
      : focus.type === 'input.received' ? '测试输入'
      : focus.type === 'execution.error' ? '执行终止'
      : focus.type.startsWith('confirmation.') ? '用户确认' : node.name
    const { fault_type, stage } = focus.payload
    const note = focus.type === 'fault.injected' && typeof fault_type === 'string'
      ? [faultNames[fault_type] ?? fault_type, typeof stage === 'string' ? faultStageLabel(stage) : null].filter(Boolean).join(' · ')
      : focus.type === 'budget.exceeded' ? '本次执行触发了预算限制，可定位事件核对限额。'
      : node.summary === label ? undefined : node.summary
    steps.push({
      id: node.id, title, label,
      tone: node.fault ? 'warning' : node.error ? 'danger' : undefined,
      note, input: typeof input === 'string' ? input : undefined,
      meta: [nodeKindLabels[node.kind], node.attempt ? '尝试 ' + node.attempt : null,
        '事件序号 ' + focus.run_seq, node.elapsed !== null ? node.elapsed + ' ms' : null].filter(Boolean).join(' · '),
      eventId: focus.event_id,
    })
  }
  return steps
}
