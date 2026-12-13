import { shallowRef } from 'vue'
import { onSessionReset, session } from './api/session'
import { catalog, type PageID, type Selection } from './guidance'

export type CopilotScope = {
  page: PageID
  object_kind: Selection['kind'] | null
  object_id: string | null
  comparison_run_id: string | null
}

export type DiscussionLink = {
  id: string
  contextHash: string
  routeKey: string
  scope: CopilotScope
  active: boolean
  createdAt: number
  updatedAt: number
  receipts: string[]
  pendingId?: string
  durable?: boolean
}

const storageKey = 'agentchaos.copilot-links.v1'
const maxAge = 8 * 60 * 60 * 1000
const maxDiscussions = 24
const maxReceipts = 64
const uuid = /^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/i
const kinds = new Set(['case', 'run', 'execution', 'version', 'generation', 'calibration', 'interaction'])

export const discussions = shallowRef<DiscussionLink[]>([])
export const discussionTitles = shallowRef(new Map<string, string>())
let loadedOwner: number | undefined

export function sameCopilotScope(left: CopilotScope, right: CopilotScope) {
  return left.page === right.page && left.object_kind === right.object_kind &&
    left.object_id === right.object_id && left.comparison_run_id === right.comparison_run_id
}

export function copilotRouteKey(pattern: string, parameters: unknown[]) {
  const segment = parameters.find(value => typeof value === 'string' && (uuid.test(value) || /^[1-9][0-9]{0,19}$/.test(value)))
  return typeof segment === 'string' ? `${pattern}/${segment.toLowerCase()}` : pattern
}

function validLink(value: unknown): value is DiscussionLink {
  if (!value || typeof value !== 'object') return false
  const link = value as Partial<DiscussionLink>, scope = link.scope
  return typeof link.id === 'string' && uuid.test(link.id) &&
    typeof link.contextHash === 'string' && /^[0-9a-f]{64}$/.test(link.contextHash) &&
    typeof link.routeKey === 'string' && /^\/[\w\/:?-]{1,140}$/.test(link.routeKey) &&
    typeof link.active === 'boolean' && Number.isFinite(link.createdAt) && Number.isFinite(link.updatedAt) &&
    !!scope && Object.hasOwn(catalog.pages, scope.page) &&
    (scope.object_kind === null ? scope.object_id === null : kinds.has(scope.object_kind) &&
      typeof scope.object_id === 'string' && /^[\w-]{1,80}$/.test(scope.object_id)) &&
    (scope.comparison_run_id === null || typeof scope.comparison_run_id === 'string' && uuid.test(scope.comparison_run_id)) &&
    Array.isArray(link.receipts) && link.receipts.length <= maxReceipts &&
    link.receipts.every(id => typeof id === 'string' && uuid.test(id)) &&
    (link.pendingId === undefined || typeof link.pendingId === 'string' && uuid.test(link.pendingId)) &&
    (link.durable === undefined || typeof link.durable === 'boolean')
}

export function loadDiscussions() {
  const owner = session.identity.value?.user_id
  if (owner === undefined) return
  const cutoff = Date.now() - maxAge
  if (loadedOwner === owner) {
    const fresh = discussions.value.filter(link => link.durable || link.createdAt > cutoff)
    if (fresh.length !== discussions.value.length) writeDiscussions(fresh)
    return
  }
  loadedOwner = owner
  discussions.value = []
  try {
    const stored = sessionStorage.getItem(storageKey)
    if (!stored) return
    const value = JSON.parse(stored)
    if (value?.owner === owner && Array.isArray(value.links)) {
      discussions.value = value.links.filter(validLink).filter((link: DiscussionLink) => link.durable || link.createdAt > cutoff).slice(0, maxDiscussions)
    } else sessionStorage.removeItem(storageKey)
  } catch { /* Browser storage may be unavailable. The current tab can still keep links in memory. */ }
}

function writeDiscussions(links: DiscussionLink[]) {
  const owner = session.identity.value?.user_id
  if (owner === undefined) return
  discussions.value = links
  const ids = new Set(links.map(link => link.id))
  discussionTitles.value = new Map([...discussionTitles.value].filter(([id]) => ids.has(id)))
  try { sessionStorage.setItem(storageKey, JSON.stringify({ owner, links })) }
  catch { /* Keep the in-memory links when the browser declines the write. */ }
}

export function rememberReceipt(scope: CopilotScope, routeKey: string, id: string, contextHash: string, receipt: string, finished: boolean, durable?: boolean) {
  loadDiscussions()
  const old = discussions.value.find(link => link.id === id)
  const now = Date.now()
  const receipts = old?.receipts ?? []
  const link: DiscussionLink = {
    id, contextHash, routeKey: old?.routeKey ?? routeKey, scope: old?.scope ?? scope,
    active: true, createdAt: old?.createdAt ?? now, updatedAt: now,
    receipts: finished ? [...new Set([...receipts, receipt])].slice(-maxReceipts) : receipts,
    pendingId: finished ? undefined : receipt,
    durable: durable || old?.durable,
  }
  const rest = discussions.value.filter(item => item.id !== id).map(item =>
    item.active ? { ...item, active: false } : item)
  // Preserve unresolved dispatch identifiers before retaining older completed conversations.
  const kept = [link, ...rest.filter(item => item.pendingId), ...rest.filter(item => !item.pendingId)].slice(0, maxDiscussions)
  writeDiscussions(kept.sort((a, b) => b.updatedAt - a.updatedAt))
}

export function archiveDiscussion(id: string) {
  writeDiscussions(discussions.value.map(link => link.id === id ? { ...link, active: false } : link))
}

export function activateDiscussion(id?: string) {
  writeDiscussions(discussions.value.map(link => ({ ...link, active: link.id === id })))
}

export function clearPendingReceipt(id: string, receipt: string) {
  writeDiscussions(discussions.value.map(link =>
    link.id === id && link.pendingId === receipt ? { ...link, pendingId: undefined } : link))
}

export function nameDiscussion(id: string, question: string) {
  if (!discussionTitles.value.has(id)) discussionTitles.value = new Map(discussionTitles.value).set(id, question.slice(0, 80))
}

export function mergeRemoteDiscussions(
  items: {
    session_id: string
    title?: string
    context: CopilotScope
    context_hash: string
    receipt_ids?: string[]
    pending_id?: string | null
    created_at: string
    updated_at: string
  }[],
) {
  loadDiscussions()
  const existing = new Map(discussions.value.map(link => [link.id, link]))
  const titles = new Map(discussionTitles.value)
  for (const item of items) {
    if (!item?.context || !Object.hasOwn(catalog.pages, item.context.page) ||
        ['judging', 'semantic'].includes(item.context.page) || !Array.isArray(item.receipt_ids) ||
        !item.receipt_ids.every(id => typeof id === 'string' && uuid.test(id))) continue
    const previous = existing.get(item.session_id)
    const old = previous && previous.contextHash === item.context_hash &&
      sameCopilotScope(previous.scope, item.context) ? previous : undefined
    const createdAt = Date.parse(item.created_at)
    const updatedAt = Date.parse(item.updated_at)
    const receipts = [...new Set([...item.receipt_ids, ...(old?.receipts ?? [])])]
    const localPending = old?.pendingId && !receipts.includes(old.pendingId) ? old.pendingId : undefined
    const link: DiscussionLink = {
      id: item.session_id,
      contextHash: item.context_hash,
      routeKey: old?.routeKey ?? `/${item.context.page}`,
      scope: old?.scope ?? item.context,
      active: old?.active ?? false,
      createdAt,
      updatedAt: Math.max(updatedAt, old?.updatedAt ?? 0),
      receipts: receipts.slice(-maxReceipts),
      pendingId: item.pending_id ?? localPending,
      durable: true,
    }
    if (validLink(link)) {
      existing.set(item.session_id, link)
      if (typeof item.title === 'string' && item.title) titles.set(item.session_id, item.title.slice(0, 80))
    }
  }
  const merged = [...existing.values()].sort((a, b) => b.updatedAt - a.updatedAt)
  const priority = merged.filter(link => link.active || link.pendingId)
  const completed = merged.filter(link => !link.active && !link.pendingId)
  discussionTitles.value = titles
  writeDiscussions([...priority, ...completed].slice(0, maxDiscussions)
    .sort((a, b) => b.updatedAt - a.updatedAt))
}

onSessionReset(() => {
  loadedOwner = undefined
  discussions.value = []
  discussionTitles.value = new Map()
  try { sessionStorage.removeItem(storageKey) }
  catch { /* The in-memory index is already cleared. */ }
})
