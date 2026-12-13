import { computed, ref, shallowRef, watch, type Ref } from 'vue'
import type { ModelConnection } from './api/hostedAgents'
import { session } from './api/session'

export type ModelSourceKind = 'platform' | 'personal'

export interface ModelRouteRequest {
  source: ModelSourceKind
  provider?: string
  model?: string
}

export interface ModelRouteSummary {
  source: ModelSourceKind
  billing: ModelSourceKind
  provider: string
  provider_label: string
  model: string
  connection_label?: string | null
  connection_generation?: number | null
  key_suffix?: string | null
}

export interface PersonalConnectionOption {
  provider: string
  provider_label: string
  label?: string | null
  generation: number
  key_suffix?: string | null
  catalog: 'discovered' | 'manual'
  models: string[]
  base_url?: string | null
  compatible: boolean
  incompatible_reason?: string | null
}

export interface ModelSourceOptions {
  default_source: 'platform'
  platform: {
    source: 'platform'
    label: string
    provider: string
    provider_label: string
    model: string
    billing: 'platform'
    available: boolean
    reason: string
  }
  personal: {
    available: boolean
    setup_route: string | null
    role_restricted?: boolean
    connections: PersonalConnectionOption[]
  }
}

export const modelSourceVersion = ref(0)
export type SavedModelConnection = Pick<ModelConnection, 'provider' | 'generation'>
export type PersonalModelSetupRequest = {
  provider?: string
  onSaved?: (connection: SavedModelConnection) => void
}
export const personalModelSetupRequest = shallowRef<PersonalModelSetupRequest>()
const savedModelGenerations = shallowRef(new Map<string, number>())
watch(session.epoch, () => { savedModelGenerations.value = new Map() }, { flush: 'sync' })

export function notifyModelSourceChanged(saved?: SavedModelConnection) {
  if (saved) savedModelGenerations.value = new Map(savedModelGenerations.value).set(saved.provider, saved.generation)
  modelSourceVersion.value++
}

export function isCurrentPersonalConnection(connection: SavedModelConnection) {
  const generation = savedModelGenerations.value.get(connection.provider)
  return generation === undefined || connection.generation >= generation
}

export function requestPersonalModelSetup(provider?: string, onSaved?: PersonalModelSetupRequest['onSaved']) {
  personalModelSetupRequest.value = { provider, onSaved }
}

export function formatRouteBadge(route?: ModelRouteSummary | null): string {
  if (!route || route.source === 'platform') {
    const model = route?.model || 'deepseek-flash'
    return `平台 DeepSeek（免费） · ${model}`
  }
  const suffix = route.key_suffix ? ` …${route.key_suffix}` : ''
  return `我的 API Key · ${route.provider_label}${suffix} / ${route.model}`
}

export function formatBillingTag(route?: ModelRouteSummary | null): string {
  if (!route || route.billing === 'platform') return '平台承担费用'
  return '个人账户计费'
}

type StoredPreference = {
  source: ModelSourceKind
  provider?: string
  model?: string
}

export function useModelSourceSelection(
  scope: 'copilot' | 'booking' | 'refund',
  options: Ref<ModelSourceOptions | undefined>,
  sessionRoute?: Ref<ModelRouteSummary | null | undefined>,
) {
  const source = ref<ModelSourceKind>('platform')
  const provider = ref('')
  const model = ref('')

  const storageKey = computed(() => {
    const uid = session.identity.value?.user_id
    return uid ? `agentchaos.modelSource.${scope}.u${uid}` : null
  })

  const compatibleConnections = computed(() =>
    (options.value?.personal.connections ?? []).filter(item => item.compatible),
  )

  const incompatibleConnections = computed(() =>
    (options.value?.personal.connections ?? []).filter(item => !item.compatible),
  )

  const selectedConnection = computed(() =>
    compatibleConnections.value.find(item => item.provider === provider.value),
  )

  function loadStored() {
    source.value = 'platform'
    provider.value = ''
    model.value = ''
    const key = storageKey.value
    if (!key) return
    try {
      const parsed = JSON.parse(localStorage.getItem(key) ?? 'null') as StoredPreference | null
      if (!parsed || typeof parsed !== 'object') return
      if (parsed.source === 'personal') {
        source.value = 'personal'
        provider.value = typeof parsed.provider === 'string' ? parsed.provider : ''
        model.value = typeof parsed.model === 'string' ? parsed.model : ''
      }
    } catch {
      /* ignore restricted storage */
    }
  }

  function saveStored() {
    const key = storageKey.value
    if (!key) return
    try {
      const value: StoredPreference = source.value === 'personal'
        ? { source: 'personal', provider: provider.value, model: model.value }
        : { source: 'platform' }
      localStorage.setItem(key, JSON.stringify(value))
    } catch {
      /* ignore restricted storage */
    }
  }

  function ensurePersonalDefaults() {
    if (source.value !== 'personal') return
    const conn = provider.value ? selectedConnection.value : compatibleConnections.value[0]
    if (!conn || !isCurrentPersonalConnection(conn)) return
    provider.value = conn.provider
    if (!model.value.trim()) model.value = conn.models[0] ?? ''
  }

  watch(storageKey, () => {
    loadStored()
    ensurePersonalDefaults()
  }, { immediate: true })

  watch(compatibleConnections, () => {
    ensurePersonalDefaults()
  })

  watch(
    () => sessionRoute?.value,
    (saved, previous) => {
      if (saved) {
        if (saved.source === 'personal') {
          source.value = 'personal'
          provider.value = saved.provider
          model.value = saved.model
        } else {
          source.value = 'platform'
        }
      } else if (previous) {
        loadStored()
        ensurePersonalDefaults()
      }
    },
  )

  function setSource(next: ModelSourceKind) {
    source.value = next
    if (next === 'personal') ensurePersonalDefaults()
    saveStored()
  }

  function setProvider(nextProvider: string) {
    provider.value = nextProvider
    const conn = compatibleConnections.value.find(item => item.provider === nextProvider)
    model.value = conn && isCurrentPersonalConnection(conn) ? (conn.models[0] ?? '') : ''
    saveStored()
  }

  function setModel(nextModel: string) {
    model.value = nextModel.trim()
    saveStored()
  }

  const routeRequest = computed<ModelRouteRequest>(() => {
    if (source.value === 'personal') {
      return {
        source: 'personal',
        provider: provider.value,
        model: model.value.trim(),
      }
    }
    return { source: 'platform' }
  })

  const personalReady = computed(() => {
    const conn = selectedConnection.value
    return Boolean(conn && isCurrentPersonalConnection(conn) && model.value.trim() && (
      conn.catalog === 'manual' || conn.models.includes(model.value)
    ))
  })

  const platformReady = computed(() => Boolean(options.value?.platform.available))

  const routeReady = computed(() =>
    source.value === 'personal' ? personalReady.value : platformReady.value,
  )

  return {
    source,
    provider,
    model,
    compatibleConnections,
    incompatibleConnections,
    selectedConnection,
    routeRequest,
    personalReady,
    platformReady,
    routeReady,
    setSource,
    setProvider,
    setModel,
  }
}
