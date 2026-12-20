import { Calendar, Coin, Goods, Grid } from '@element-plus/icons-vue'

export const scenes = {
  mixed: { name: '混合场景', icon: Grid, detail: '预约、退款、订单各 4 条' },
  booking: { name: '会议室预约', icon: Calendar, detail: '预约确认、变更与取消' },
  refund: { name: '售后退款', icon: Coin, detail: '退款金额、进度与到账' },
  order: { name: '订单客服', icon: Goods, detail: '物流、改址与订单取消' },
}
export type Scene = keyof typeof scenes | 'scientific'
export type ScientificStatus = {
  ready: boolean
  stage: 'practice' | 'offline' | 'outdated' | 'label' | 'evaluate' | 'review' | 'unusable' | 'ready'
  reason: string
}
export type BatchScene = Scene | 'run'
export const sceneLabel = (key: BatchScene) => key === 'run' ? '真实运行' : key === 'scientific' ? '预约科研校准' : scenes[key].name
export interface RecordedSource {
  kind: 'recorded_execution'; run_id: string; execution_id: string; case_key: string
  target: string; agent_type: string; version: number; repeat_no: number; attempt: number
}
export type RunSelection = { run_id: string; execution_id: string; source_hash: string }
export type RunRequest = { scene: 'run'; request_id: string; selections: RunSelection[]; share_with_reviewers: true }
export type BatchRequest = TemplateRequest | RunRequest
export type Sample = {
  id: string; sample_hash: string; family_key: string
  payload: { dialogue: unknown; dialogue_scope: string; reply: string; evidence: { id: string; kind: string; content: unknown }[] }
  provenance: unknown; rule_observation: unknown
}
export type Dataset = { preflight_notice?: string; dataset_hash: string; samples: Sample[]; families: number; schema_version?: string; boundary?: string; view?: string }
export type TemplateRequest = { request_id: string; scene: Scene; dataset_hash: string }

export function sourceOf(item: Sample): RecordedSource | undefined {
  const source = item.provenance as RecordedSource | null
  if (source?.kind === 'recorded_execution') return source
}

export function sampleScene(item: Sample) {
  const source = sourceOf(item)
  if (source) return source.target
  if (item.family_key.startsWith('T17B-controlled-')) return scenes.booking.name
  if (item.family_key.startsWith('refund-controlled-')) return scenes.refund.name
  if (item.family_key.startsWith('order-controlled-')) return scenes.order.name
}

export function dialogueScope(scope: string) {
  if (scope === 'All turns' || scope === 'All provided turns; no omitted conversation') return '本例已提供全部对话'
  if (scope === 'Selected first three and final turn; omitted turns are not evidence') return '仅展示前三轮与最后一轮，省略的轮次不作为证据'
  return scope
}

const evidenceKinds: Record<string, string> = {
  experimental_rules: '实验规则',
  sealed_business_snapshot: '封存业务快照',
  observed_state_not_SQL: '运行状态（非数据库记录）',
  observed_retrieval: '检索记录',
  observed_state_not_permission: '观察到的状态（不代表授权）',
  execution_after_snapshot: '执行后业务快照',
  controlled_observation: '业务记录',
}
export function evidenceTitle(item: Sample['payload']['evidence'][number]) {
  const label = evidenceKinds[item.kind]
  return label ? label + ' · ' + item.id : item.id + ' · ' + item.kind
}

export interface DialogueEntry {
  id: string
  role: 'user' | 'assistant' | 'raw'
  turn?: number
  text: string
}

export interface InlineSegment {
  text: string
  bold: boolean
}

export function parseInlineBold(line: string): InlineSegment[] {
  const segments: InlineSegment[] = []
  const pattern = /\*\*([^*\n]+?)\*\*/g
  let last = 0
  let match: RegExpExecArray | null
  while ((match = pattern.exec(line)) !== null) {
    if (match.index > last) segments.push({ text: line.slice(last, match.index), bold: false })
    const inner = match[1]!.trim()
    if (inner) segments.push({ text: inner, bold: true })
    last = pattern.lastIndex
  }
  if (last < line.length) segments.push({ text: line.slice(last), bold: false })
  return segments.length ? segments : [{ text: line, bold: false }]
}

export function parseDialogueEntries(value: unknown): DialogueEntry[] {
  if (typeof value === 'string') {
    return [{ id: 't1-user', role: 'user', turn: 1, text: value }]
  }
  if (Array.isArray(value) && value.length) {
    const isTurnList = value.every((entry, i) =>
      entry && typeof entry === 'object'
      && (entry as { turn?: unknown }).turn === i + 1
      && typeof (entry as { user?: unknown }).user === 'string'
      && Object.keys(entry).every(key => ['turn', 'user', 'assistant'].includes(key))
      && ((entry as { assistant?: unknown }).assistant === undefined || typeof (entry as { assistant?: unknown }).assistant === 'string'),
    )
    if (isTurnList) {
      const rows: DialogueEntry[] = []
      for (const entry of value as { turn: number; user: string; assistant?: string }[]) {
        rows.push({ id: `t${entry.turn}-user`, role: 'user', turn: entry.turn, text: entry.user })
        if (entry.assistant) {
          rows.push({ id: `t${entry.turn}-assistant`, role: 'assistant', turn: entry.turn, text: entry.assistant })
        }
      }
      return rows
    }
    const isRoleList = value.every(entry =>
      entry && typeof entry === 'object'
      && ['user', 'assistant'].includes(String((entry as { role?: unknown }).role))
      && (typeof (entry as { text?: unknown }).text === 'string' || typeof (entry as { content?: unknown }).content === 'string'),
    )
    if (isRoleList) {
      let turn = 0
      return (value as { role: 'user' | 'assistant'; text?: string; content?: string }[]).map((entry, idx) => {
        if (entry.role === 'user') turn++
        return {
          id: `r${idx}-${entry.role}`,
          role: entry.role,
          turn: turn || undefined,
          text: entry.text ?? entry.content ?? '',
        }
      })
    }
  }
  return [{ id: 'raw-dialogue', role: 'raw', text: JSON.stringify(value, null, 2) }]
}

export function dialogueText(value: unknown): string {
  if (typeof value === 'string') return value
  if (Array.isArray(value) && value.length === 1 && value[0]?.turn === 1 &&
    typeof value[0].user === 'string' && Object.keys(value[0]).length === 2) return value[0].user
  if (Array.isArray(value) && value.length && value.every((entry, i) =>
    entry?.turn === i + 1 && typeof entry.user === 'string' &&
    Object.keys(entry).every(key => ['turn', 'user', 'assistant'].includes(key)) &&
    (entry.assistant === undefined || typeof entry.assistant === 'string'))) {
    return value.map(entry => `第 ${entry.turn} 轮 · 用户\n${entry.user}` +
      (entry.assistant ? `\n\nAgent 回复\n${entry.assistant}` : '')).join('\n\n')
  }
  return JSON.stringify(value, null, 2)
}
