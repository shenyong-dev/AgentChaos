import { computed, onScopeDispose, shallowRef, watch } from 'vue'
import { useRoute } from 'vue-router'
import { session, onSessionReset, sessionFetch } from './api/session'
import type { CopilotScope } from './copilotHistory'
import type { ModelRouteSummary, ModelSourceOptions } from './modelSource'

const comparison = shallowRef<{ owner: symbol; path: string; epoch: number; right?: string }>()
onSessionReset(() => { comparison.value = undefined })
export function useCopilotComparison(read: () => string | undefined) {
  const route = useRoute(), owner = Symbol('comparison')
  watch([read, () => route.fullPath, session.epoch], () => { comparison.value = { owner, path: route.fullPath, epoch: session.epoch.value, right: read() } }, { immediate: true })
  onScopeDispose(() => { if (comparison.value?.owner === owner) comparison.value = undefined })
}
export function useCurrentComparison() {
  const route = useRoute()
  return computed(() => comparison.value?.path === route.fullPath && comparison.value.epoch === session.epoch.value ? comparison.value.right : undefined)
}
export type CopilotActivity = 'idle' | 'typing' | 'sending' | 'thinking' | 'checking' | 'answered' | 'failed' | 'uncertain'
export interface CopilotAccess { enabled: boolean; tasks_enabled?: boolean; web_search?: boolean; stream?: boolean; durable_sessions?: boolean; reason: string; budget: Record<string, number>; configuration: { config_hash: string; model: string }; model_options?: ModelSourceOptions; limits: { turn_calls: number; session_calls: number | null; total_calls?: number | null; session_microusd?: number | null } }
export interface CopilotSession { session_id: string; context_hash: string; context?: CopilotScope; selected?: { title: string; id: string }; configuration_hash: string; history_only?: boolean; durable?: boolean; title?: string; receipt_ids?: string[]; pending_id?: string | null }
export interface DurableDiscussionSummary { session_id: string; title: string; context: CopilotScope; context_hash: string; configuration_hash: string; turns: number; receipt_ids: string[]; pending_id?: string | null; created_at: string; updated_at: string }
export interface Source { source_id: string; title: string; tool: string; content: unknown; content_hash: string; observed_at: string; expires_at: string; action_id?: string | null; locator?: { kind: string; id: string; run_id?: string; right_id?: string; event_ids?: string[]; first_error_event_id?: string | null } }
export interface CopilotAlert {
  id: string
  severity: 'warning' | 'danger' | 'info'
  kind: 'waiting_input' | 'run_failures' | string
  title: string
  detail: string
  route: string
  suggested_question: string
}
export interface Statement { text: string; citations: string[] }
export interface CopilotTask {
  kind: 'run' | 'suggest' | 'save_case' | 'cancel' | 'dismiss'
  state: string
  summary: string
  active: boolean
  run_id?: string
  case_id?: number
  items?: { id: string; key: string; status: string }[]
  candidates?: { id: number; key: string; title: string }[]
}
export interface CopilotTurn { context?: CopilotScope; task?: CopilotTask; answer_scope?: 'general' | 'web'; retryable_question?: boolean; model_route?: ModelRouteSummary }
export interface CopilotTurn { request_id: string; session_id: string; context_hash: string; question: string; status: 'processing' | 'completed' | 'failed' | 'unavailable' | 'restricted'; mode: 'ai' | 'deterministic' | 'offline_control'; error?: string; answer?: { facts: Statement[]; possible_causes: Statement[]; missing_evidence: (string | Statement)[]; next_steps: Statement[]; action_ids: string[]; certainty: string } | null; sources: Source[]; trace: { tool: string; label: string; source_id: string; status: string }[]; calls: { call_id: string; model_requested: string; model_source?: 'platform' | 'personal'; provider?: string; provider_label?: string; billing?: 'platform' | 'personal'; key_suffix?: string | null; usage?: { input_tokens: number; output_tokens: number }; estimated_peak_microusd?: number | null; status: string }[]; semantic_boundary?: string; guidance?: { scenario: string; title: string; ambiguous: boolean; followups: string[] } | null; embedding?: { status: string; request_id: string; usage?: { total_tokens: number } } | null; knowledge_context_truncated?: boolean }
export class CopilotRequestError extends Error {
  constructor(message: string, readonly status: number, readonly code?: string) { super(message) }
}
export type CopilotStreamEvent =
  | { type: 'stage'; stage: string; label: string }
  | { type: 'tool'; tool: string; label: string; status: 'running' | 'done' }
  | { type: 'progress'; stage: string; label: string; chars?: number }
  | { type: 'done'; data: CopilotTurn }
  | { type: 'error'; code?: string; message: string; status?: number }
export async function copilotRequest<T>(path: string, body?: unknown, signal?: AbortSignal): Promise<T> {
  const response = await sessionFetch('/api/v1/copilot/' + path, { method: body === undefined ? 'GET' : 'POST', body: body === undefined ? undefined : JSON.stringify(body), headers: body === undefined ? undefined : { 'Content-Type': 'application/json' }, signal, cache: 'no-store' })
  const value = await response.json()
  if (!response.ok) throw new CopilotRequestError(value.error?.message ?? '助手暂不可用，请保留原请求。', response.status, value.error?.code)
  return value.data as T
}
export async function copilotStreamTurn(
  sessionId: string,
  body: unknown,
  onEvent?: (event: CopilotStreamEvent) => void,
  signal?: AbortSignal,
): Promise<CopilotTurn> {
  const response = await sessionFetch(`/api/v1/copilot/sessions/${sessionId}/messages/stream`, {
    method: 'POST',
    body: JSON.stringify(body),
    headers: { 'Content-Type': 'application/json', Accept: 'text/event-stream' },
    signal,
    cache: 'no-store',
  })
  const contentType = response.headers.get('content-type')?.split(';')[0].trim()
  const unavailable = '助手暂不可用，请保留原请求。'
  if (!response.ok) {
    const value = contentType === 'application/json' ? await response.json() : undefined
    const code = value?.error?.code
    if ((response.status === 404 || response.status === 405) && code === `http_${response.status}`) {
      return copilotRequest<CopilotTurn>(`sessions/${sessionId}/messages`, body, signal)
    }
    throw new CopilotRequestError(value?.error?.message ?? unavailable, response.status, code)
  }
  if (contentType !== 'text/event-stream' || !response.body) {
    throw new CopilotRequestError('回答流格式不正确，请查询原问题回执。', 503, 'copilot_stream_invalid')
  }
  const reader = response.body.getReader()
  const decoder = new TextDecoder()
  const frameLimit = 512 * 1024
  let buffer = ''
  const invalidFrame = () => new CopilotRequestError(
    '回答流格式不正确，请查询原问题回执。', 503, 'copilot_stream_invalid',
  )
  const handleFrame = (frame: string): CopilotTurn | undefined => {
    let eventName = 'message'
    const dataLines: string[] = []
    for (const rawLine of frame.split(/\r?\n/)) {
      if (!rawLine || rawLine.startsWith(':')) continue
      if (rawLine.startsWith('event:')) eventName = rawLine.slice(6).trim()
      else if (rawLine.startsWith('data:')) dataLines.push(rawLine.slice(5).replace(/^ /, ''))
    }
    if (!dataLines.length || !['stage', 'tool', 'progress', 'done', 'error'].includes(eventName)) return
    let payload
    try { payload = JSON.parse(dataLines.join('\n')) } catch { throw invalidFrame() }
    if (!payload || typeof payload !== 'object') throw invalidFrame()
    if (eventName === 'done') {
      const turn = payload.data
      if (!turn || typeof turn.request_id !== 'string' || typeof turn.session_id !== 'string' ||
          !Array.isArray(turn.sources) || !Array.isArray(turn.trace) || !Array.isArray(turn.calls)) throw invalidFrame()
      onEvent?.({ type: 'done', data: turn })
      return turn
    }
    if (eventName === 'error') {
      const err = new CopilotRequestError(payload.message ?? unavailable, payload.status ?? 503, payload.code)
      onEvent?.({ type: 'error', code: err.code, message: err.message, status: err.status })
      throw err
    }
    if (typeof payload.label !== 'string') return
    if (eventName === 'tool' && typeof payload.tool === 'string' && ['running', 'done'].includes(payload.status)) {
      onEvent?.({ type: 'tool', tool: payload.tool, label: payload.label, status: payload.status })
    } else if ((eventName === 'stage' || eventName === 'progress') && typeof payload.stage === 'string') {
      onEvent?.({ type: eventName, stage: payload.stage, label: payload.label })
    }
  }
  try {
    while (true) {
      const { value, done } = await reader.read()
      if (done) throw new CopilotRequestError('回答流提前中断，请查询原问题回执。', 503, 'copilot_stream_incomplete')
      buffer += decoder.decode(value, { stream: true })
      let separator: RegExpMatchArray | null
      while ((separator = buffer.match(/\r?\n\r?\n/))) {
        const end = separator.index!
        if (end > frameLimit) throw invalidFrame()
        const turn = handleFrame(buffer.slice(0, end))
        if (turn) return turn
        buffer = buffer.slice(end + separator[0].length)
      }
      if (buffer.length > frameLimit) throw invalidFrame()
    }
  } finally {
    void reader.cancel().catch(() => {})
    reader.releaseLock()
  }
}
