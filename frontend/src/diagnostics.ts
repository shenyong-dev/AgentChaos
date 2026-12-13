import type { TraceFact } from './types/evidence'
import { faultStageLabel } from './productCopy'
import { externalFaultNames, type ExternalFault } from './types/workbench'

export const eventNames: Record<string, string> = {
  'node.started': '进入节点', 'node.completed': '节点结束', 'node.error': '节点错误',
  'model.started': '模型请求', 'model.completed': '模型返回', 'model.error': '模型错误',
  'tool.requested': '工具请求', 'tool.completed': '工具返回', 'tool.error': '工具错误',
  'fault.scheduled': '故障已登记', 'fault.injected': '故障已注入', 'fault.not_applied': '故障未触发',
  'external.fault.injected': '外部故障已模拟',
  'hosted.fault.injected': '自建故障已模拟', 'hosted.fault.not_applied': '自建故障未触发',
  'retrieval.completed': '检索返回', 'retrieval.error': '检索错误', 'state.changed': '状态变化',
  'confirmation.requested': '等待确认', 'confirmation.resumed': '确认恢复', 'context.compacted': '上下文整理',
  'checkpoint.restored': '检查点恢复', 'input.received': '收到输入', 'execution.started': '执行开始',
  'execution.completed': '执行结束', 'execution.error': '执行错误', 'execution.cancelled': '执行取消',
  'execution.waiting_input': '等待输入', 'assertion.completed': '规则判定', 'evaluation.completed': '评价结束',
}

export type NodeKind = 'model' | 'tool' | 'fault' | 'retrieval' | 'confirmation' | 'system'

export const nodeKindLabels: Record<NodeKind, string> = {
  model: '模型',
  tool: '工具',
  fault: '故障',
  retrieval: '检索',
  confirmation: '确认',
  system: '执行',
}

export type DiagnosticNode = {
  id: string
  name: string
  kind: NodeKind
  summary: string
  attempt: number | null
  visit: number | null
  events: TraceFact[]
  fault: boolean
  error: boolean
  completed: boolean
  waiting: boolean
  elapsed: number | null
  offsetPct: number | null
  widthPct: number | null
}

const nodeNames: Record<string, string> = {
  intake: '输入与条件整理',
  model: '模型决策',
  tools: '工具调用',
  wait_for_confirmation: '等待预约确认',
  resolve_confirmation: '处理确认结果',
}

function timestampMicros(value: string): number | null {
  const match = /^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d{1,6}))?(Z|[+-]\d{2}:\d{2})$/.exec(value)
  if (!match) return null
  const seconds = Date.parse(`${match[1]}${match[3]}`)
  const micros = seconds * 1000 + Number((match[2] ?? '').padEnd(6, '0'))
  return Number.isSafeInteger(micros) ? micros : null
}

function record(value: unknown): Record<string, unknown> {
  return value && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, unknown> : {}
}

function compactText(value: string, maxLength: number): string {
  const text = value.replace(/\s+/g, ' ').trim()
  return text.length > maxLength ? `${text.slice(0, maxLength)}…` : text
}

function compactArgs(args: Record<string, unknown>): string {
  const keys = ['room_code', 'attendees', 'date', 'start_at', 'amount_fen']
  const parts: string[] = []
  for (const key of keys) {
    const value = args[key]
    if (typeof value === 'string' && value.trim()) parts.push(`${key}=${compactText(value, 24)}`)
    if (typeof value === 'number' && Number.isFinite(value)) parts.push(`${key}=${value}`)
    if (parts.length >= 3) break
  }
  return parts.join(', ')
}

function summarizeNode(events: TraceFact[]): { kind: NodeKind; summary: string } {
  let kind: NodeKind = 'system'
  const notes: string[] = []

  for (const fact of events) {
    const e = fact.event
    const p = record(e.payload)
    if (['external.fault.injected', 'hosted.fault.injected', 'hosted.fault.not_applied'].includes(e.type)) {
      kind = 'fault'
      const label = externalFaultNames[p.fault_type as ExternalFault] ?? '外部故障'
      const status = e.type === 'hosted.fault.not_applied' ? ' · 未触发' : ''
      notes.push(typeof p.turn === 'number' ? `${label} · 第 ${p.turn} 轮${status}` : label)
    } else if (e.type === 'fault.injected') {
      kind = 'fault'
      const ft = typeof p.fault_type === 'string' ? compactText(p.fault_type, 12) : '故障'
      const stage = typeof p.stage === 'string' ? compactText(p.stage, 24) : ''
      notes.push(stage ? `${ft} · ${faultStageLabel(stage)}` : `${ft} 已注入`)
    } else if (e.type === 'tool.requested') {
      if (kind !== 'fault') kind = 'tool'
      const tool = typeof p.tool === 'string' ? compactText(p.tool, 40) : '工具请求'
      const preview = compactArgs(record(p.arguments ?? p.input))
      notes.push(preview ? `${tool}(${preview})` : tool)
    } else if (e.type === 'retrieval.completed') {
      if (kind === 'system') kind = 'retrieval'
      notes.push('检索返回')
    } else if (e.type === 'model.completed' || e.type === 'model.started') {
      if (kind === 'system') kind = 'model'
      if (e.type === 'model.completed') {
        const usage = record(p.usage)
        const total = typeof usage.total_tokens === 'number' ? usage.total_tokens
          : typeof usage.input_tokens === 'number' && typeof usage.output_tokens === 'number'
            ? usage.input_tokens + usage.output_tokens : null
        if (total !== null) notes.push(`模型返回 · ${total} tokens`)
      }
    } else if (e.type === 'confirmation.requested' || e.type === 'confirmation.resumed') {
      if (kind === 'system') kind = 'confirmation'
      notes.push(eventNames[e.type] ?? e.type)
    }
  }

  const deduped = [...new Set(notes)].slice(0, 3)
  const fallback = events.map(f => eventNames[f.event.type] ?? f.event.type).slice(0, 3).join(' · ')
  return { kind, summary: deduped.join(' · ') || fallback }
}

export function diagnosticNodes(facts: TraceFact[], execution: string): DiagnosticNode[] {
  const groups = new Map<string, DiagnosticNode>()
  const times = new Map<string, number>()
  let firstTime: number | null = null, lastTime: number | null = null
  let ordered = true
  for (const fact of facts) {
    const e = fact.event
    if (!execution || e.execution_id !== execution) continue
    // Only persisted node identity joins records; adjacency is not a causal edge.
    const id = e.node && e.node_visit != null && e.attempt != null
      ? JSON.stringify([e.execution_id, e.attempt, e.node, e.node_visit])
      : e.event_id
    let node = groups.get(id)
    if (!node) {
      node = {
        id,
        name: e.node ? (nodeNames[e.node] ?? e.node) : (eventNames[e.type] ?? e.type),
        kind: 'system',
        summary: '',
        attempt: e.attempt,
        visit: e.node_visit,
        events: [],
        fault: false,
        error: false,
        completed: false,
        waiting: false,
        elapsed: null,
        offsetPct: null,
        widthPct: null,
      }
      groups.set(id, node)
    }
    node.events.push(fact)
    node.fault ||= e.type === 'fault.injected'
    node.error ||= e.type.endsWith('.error') || e.type === 'budget.exceeded'
    node.completed ||= e.type === 'node.completed'
    node.waiting ||= ['execution.waiting_input', 'confirmation.requested'].includes(e.type)
    const time = timestampMicros(e.timestamp)
    if (time === null || (lastTime !== null && time < lastTime)) {
      ordered = false
    } else {
      firstTime ??= time
      lastTime = time
      times.set(e.event_id, time)
    }
  }

  const list = [...groups.values()]
  for (const node of list) {
    const info = summarizeNode(node.events)
    node.kind = info.kind
    node.summary = info.summary
    const starts = node.events.filter(f => f.event.type === 'node.started')
    const ends = node.events.filter(f => ['node.completed', 'node.error'].includes(f.event.type))
    const start = starts.length === 1 ? starts[0] : undefined
    const end = ends.length === 1 ? ends[0] : undefined
    node.elapsed = nonnegative(end?.event.payload.elapsed_ms) ?? null
    if (!ordered || firstTime === null || lastTime === null || lastTime <= firstTime) continue
    const point = times.get((start ?? node.events[0]!).event.event_id)
    if (point === undefined) continue
    const span = lastTime - firstTime
    node.offsetPct = (point - firstTime) / span * 100
    if (!start || !end || end.event.run_seq <= start.event.run_seq ||
        (end.event.parent_event_id && end.event.parent_event_id !== start.event.event_id)) continue
    const finish = times.get(end.event.event_id)
    if (finish !== undefined) node.widthPct = (finish - point) / span * 100
  }
  return list
}

export function matchesFaultRequest(request: TraceFact, fault: TraceFact): boolean {
  const target = request.event, source = fault.event
  return source.type === 'fault.injected' && target.type === 'tool.requested' &&
    target.event_id === source.parent_event_id && target.run_id === source.run_id &&
    !!source.execution_id && target.execution_id === source.execution_id &&
    target.attempt === source.attempt && target.run_seq < source.run_seq &&
    (!source.tool_call_id || target.tool_call_id === source.tool_call_id)
}

export function bookingObservation(value: unknown): number | null {
  const required = ['booking_id', 'request_key', 'room_id', 'start_at', 'end_at', 'attendees', 'status']
  if (!Array.isArray(value) || value.some(row => !row || typeof row !== 'object' || !required.every(k => k in row) || !['confirmed', 'cancelled'].includes(row.status))) return null
  return value.filter(row => row.status === 'confirmed').length
}

export function nonnegative(value: unknown): number | undefined {
  return typeof value === 'number' && Number.isFinite(value) && value >= 0 ? value : undefined
}
