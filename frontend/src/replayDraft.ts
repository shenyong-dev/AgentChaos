import { session } from './api/session'

export interface ReplayDraft {
  runId: string
  executionId: string
  caseKey: string
  adapterType: string
  versionId?: number
  registeredId?: string
  turns: string[]
  source: 'observed' | 'frozen'
  createdAt: string
}

const PREFIX = 'agentchaos.replay.'

export function saveReplayDraft(draft: Omit<ReplayDraft, 'createdAt'>): string {
  const owner = session.identity.value?.user_id
  if (!owner) throw new Error('请登录后打开交互调试。')
  const id = crypto.randomUUID()
  const value: ReplayDraft = { ...draft, createdAt: new Date().toISOString() }
  try {
    sessionStorage.setItem(PREFIX + id, JSON.stringify({ owner, value }))
  } catch {
    throw new Error('当前浏览器无法保存回放脚本，请留在原执行证据页。')
  }
  return id
}

export function loadReplayDraft(id: unknown): ReplayDraft | null {
  if (typeof id !== 'string' || !/^[a-zA-Z0-9_-]{4,36}$/.test(id)) return null
  try {
    const raw = sessionStorage.getItem(PREFIX + id)
    if (!raw) return null
    const stored = JSON.parse(raw) as { owner?: number; value?: Partial<ReplayDraft> }
    const parsed = stored?.value
    const owner = session.identity.value?.user_id
    if (!owner || stored?.owner !== owner || !parsed || !Array.isArray(parsed.turns) || !parsed.turns.length) return null
    return {
      runId: String(parsed.runId ?? ''),
      executionId: String(parsed.executionId ?? ''),
      caseKey: String(parsed.caseKey ?? ''),
      adapterType: String(parsed.adapterType ?? 'langgraph_booking'),
      versionId: typeof parsed.versionId === 'number' ? parsed.versionId : undefined,
      registeredId: typeof parsed.registeredId === 'string' ? parsed.registeredId : undefined,
      turns: parsed.turns.map(t => String(t ?? '')).filter(Boolean),
      source: parsed.source === 'observed' ? 'observed' : 'frozen',
      createdAt: String(parsed.createdAt ?? ''),
    }
  } catch {
    return null
  }
}

export function clearReplayDraft(id: unknown): void {
  if (typeof id !== 'string') return
  try {
    sessionStorage.removeItem(PREFIX + id)
  } catch {
    // Ignore storage errors.
  }
}

export function interactiveReplayLocation(draft: Omit<ReplayDraft, 'createdAt'>, id: string) {
  const adapter = draft.adapterType || 'langgraph_booking'
  if (adapter === 'reference_refund') {
    return { path: '/interactive/refund', query: { replay: id } }
  }
  if (adapter.startsWith('hosted_dialogue:')) {
    const query: Record<string, string> = { replay: id }
    if (draft.versionId) query.version = String(draft.versionId)
    return { path: '/interactive/hosted', query }
  }
  if (adapter.startsWith('external_http:')) {
    const query: Record<string, string> = { replay: id }
    const regId = draft.registeredId || adapter.replace(/^external_http:/, '')
    if (regId) query.service = regId
    return { path: '/interactive/external', query }
  }
  return { path: '/interactive', query: { replay: id } }
}
