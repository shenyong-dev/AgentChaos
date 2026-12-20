import { onBeforeUnmount, shallowReactive } from 'vue'
import type { LocationQuery, NavigationHookAfter } from 'vue-router'
import { onSessionReset, session } from './api/session'
import { accessible, navigationPath } from './navigation'

// Only retain reading positions. Never replay create, copy, guide, or replay parameters.
interface View {
  list?: { term: string; filter: string; version?: string; order: string; cursor: number; history: number[]; expanded: number[] }
  comparison?: { peer: string; mode: 'version' | 'fault'; opened: boolean }
  service?: string
  version?: number
  adminTab?: 'accounts' | 'login-events' | 'sessions' | 'runs'
}
interface Visit extends View {
  id: number
  path: string
  query: LocationQuery
  position: { left: number; top: number }
}
let visitId = 0
const visits = shallowReactive(new Map<string, Visit>())
onSessionReset(() => visits.clear())

// Read the outgoing page before Vue replaces it, only after leave guards succeeded.
let capture: ((path: string) => View) | undefined
export function useSectionView(read: (path: string) => View) {
  capture = read
  onBeforeUnmount(() => { if (capture === read) capture = undefined })
}

export const rememberSection: NavigationHookAfter = (to, from, failure) => {
  const user = session.identity.value
  const section = navigationPath(from.path)
  if (failure || !user || !from.matched.length || from.name === 'offline-demo' ||
      section === navigationPath(to.path) || !accessible(from.path, user.role)) return

  const keys = from.path === '/reports' ? ['tab', 'run', 'mode', 'peer', 'trend', 'faultKind', 'metric']
    : from.path === '/reports/research' ? ['section', 'study', 'case']
    : section === '/workbench' ? ['view', 'execution', 'event', 'assertion', 'evaluator']
    : section === '/interactive' ? ['version', 'service']
    : section === '/cases' ? ['target_id', 'target'] : []
  const query: LocationQuery = {}
  for (const key of keys) {
    const value = from.query[key]
    if (typeof value === 'string') query[key] = value
  }
  if (from.path === '/reports' && from.query.defect && !query.tab) query.tab = 'defects'
  const view = capture?.(from.path)
  if (query.tab === 'compare' && view?.comparison) {
    query.mode = view.comparison.mode
    if (view.comparison.peer) query.peer = view.comparison.peer
  }
  if (section === '/interactive') {
    if (view?.service) query.service = view.service
    if (view?.version) query.version = String(view.version)
  }
  visits.set(section, {
    ...view, id: ++visitId, path: from.path, query, position: { left: window.scrollX, top: window.scrollY },
  })
}

// Only generic menu entries opt in. Explicit links and browser history retain their own targets.
export function sectionLink(path: string, current: string) {
  const visit = visits.get(path)
  const user = session.identity.value
  if (!visit || !user || navigationPath(current) === path || !accessible(visit.path, user.role)) return path
  return { path: visit.path, query: visit.query, state: { resumeSection: visit.id } }
}
export function resumedView(path: string) {
  const visit = visits.get(navigationPath(path))
  return visit?.path === path && window.history.state?.resumeSection === visit.id ? visit : undefined
}
