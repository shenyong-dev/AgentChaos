<script setup lang="ts">
import { computed, onMounted, onBeforeUnmount, ref } from 'vue'
import { storeToRefs } from 'pinia'
import { ElAlert, ElButton, ElSkeleton, ElTag } from 'element-plus'
import { ArrowDown, Refresh } from '@element-plus/icons-vue'
import { Braces, Database, MemoryStick } from '@lucide/vue'
import { moduleIcons } from '../icons'
import 'element-plus/es/components/alert/style/css'
import 'element-plus/es/components/button/style/css'
import 'element-plus/es/components/skeleton/style/css'
import 'element-plus/es/components/tag/style/css'
import InfoHint from '../components/InfoHint.vue'
import EnvironmentReadiness from '../components/EnvironmentReadiness.vue'
import WorkerOperations from '../components/WorkerOperations.vue'
import { useEnvironmentStore } from '../stores/environment'
import type { ComponentCheck } from '../types/api'

const teamCloud = import.meta.env.VITE_DEPLOYMENT_MODE === 'team'
const store = useEnvironmentStore()
const { health, requestId, loading, error, readiness, readinessError } = storeToRefs(store)
const now = ref(Date.now())
let clock: ReturnType<typeof setInterval> | undefined
const connectionsStale = computed(() => {
  const checked = Date.parse(health.value?.checked_at ?? '')
  return Boolean(error.value) || !Number.isFinite(checked) || now.value >= checked + 60000
})
const services = computed(() => (['api', 'mysql', 'redis'] as const).map(name => ({
  name, label: { api: 'API', mysql: 'MySQL', redis: 'Redis' }[name],
  icon: { api: Braces, mysql: Database, redis: MemoryStick }[name],
  check: health.value?.checks.find(check => check.name === name),
})))
const connected = computed(() => services.value.filter(item => item.check?.status === 'ok').length)
const connectionSummary = computed(() => {
  if (loading.value) return '检测中'
  if (!health.value || error.value) return '连接未确认'
  if (connectionsStale.value) return '检测已过期'
  return `${connected.value} / ${services.value.length} 已连接`
})
function status(check?: ComponentCheck) {
  if (loading.value) return '检测中'
  if (!check) return '未确认'
  if (connectionsStale.value) return '已过期'
  return { ok: '已连接', error: '需处理', not_configured: '待配置', not_probed: '未探测' }[check.status]
}
function tagType(check?: ComponentCheck) {
  if (loading.value || connectionsStale.value || !check) return 'info'
  return check.status === 'ok' ? 'success' : check.status === 'error' ? 'danger' : 'info'
}
const checkedAt = computed(() => {
  if (!health.value || !Number.isFinite(Date.parse(health.value.checked_at))) return '尚未检测'
  const time = new Date(health.value.checked_at).toLocaleTimeString('zh-CN', { timeZone: 'Asia/Shanghai', hour12: false })
  return `${connectionsStale.value ? '历史结果' : '检测于'} ${time}`
})
onMounted(() => { clock = setInterval(() => { now.value = Date.now() }, 1000); void store.refresh() })
onBeforeUnmount(() => { if (clock) clearInterval(clock) })
</script>

<template>
  <div class="page-heading environment-heading ac-material-card">
    <div class="environment-title"><span class="environment-heading-icon"><component :is="moduleIcons.environment" aria-hidden="true" /></span><div><h1>工程环境</h1><p>核对基础服务与测试执行条件</p></div></div>
    <ElButton type="primary" :icon="Refresh" :loading="loading" @click="store.refresh">重新检测</ElButton>
  </div>
  <ElAlert v-if="error" class="error-banner" :title="error" type="error" :closable="false" show-icon />
  <div class="environment-dashboard">
  <section class="environment-connections ac-material-card" aria-label="基础服务状态" :aria-busy="loading">
    <header>
      <div><div class="heading-with-info"><h2>服务状态</h2><InfoHint label="连接检查范围" text="基础连接检测不调用模型。结果60秒内有效；实际操作仍核对权限、版本、确认与预算。" /></div><p>{{ checkedAt }}<template v-if="health"> · 北京时间</template></p></div>
      <span class="connection-summary" :data-ready="!loading && !connectionsStale && connected === services.length" role="status">{{ connectionSummary }}</span>
    </header>
    <ElSkeleton v-if="loading && !health" :rows="1" />
    <dl v-else class="connection-strip">
      <div v-for="item in services" :key="item.name" :data-service="item.name">
        <dt><span class="connection-service-icon"><component :is="item.icon" aria-hidden="true" /></span>{{ item.label }}</dt>
        <dd><ElTag :type="tagType(item.check)" effect="light" size="small">{{ status(item.check) }}</ElTag></dd>
      </div>
    </dl>
    <details v-if="health" class="connection-details">
      <summary>连接详情 <ArrowDown aria-hidden="true" /></summary>
      <div v-for="item in services" :key="item.name" class="connection-detail">
        <strong>{{ item.label }}</strong><div><p>{{ item.check?.message ?? '尚未取得此项检测结果。' }}</p><small v-if="item.check">{{ item.check.version ? `v${item.check.version}` : '版本未确认' }}<template v-if="item.check.latency_ms !== null"> · {{ item.check.latency_ms }} ms</template><template v-if="item.name==='redis'"> · JSON {{ item.check.capabilities.json ? '✓' : '未验证' }} · Search {{ item.check.capabilities.search ? '✓' : '未验证' }}</template></small></div>
      </div>
      <small v-if="connectionsStale || loading" role="status">以上为历史观察，不能证明当前连接状态。</small><small v-if="requestId">请求 {{ requestId }}</small>
      <a v-if="!teamCloud" class="ac-action" href="/docs" target="_blank" rel="noopener">查看 API 契约</a>
    </details>
  </section>
  <WorkerOperations :report="readiness" :stale="Boolean(readinessError) || loading || !readiness || !Number.isFinite(Date.parse(readiness.expires_at)) || now >= Date.parse(readiness.expires_at)" />
  </div>
  <EnvironmentReadiness :report="readiness" :error="readinessError" :loading="loading" />
</template>

<style scoped>
.environment-heading { flex-wrap: wrap; gap: 12px; padding: clamp(15px, 2.3vw, 26px); border: 1px solid var(--ac-glass-line); border-radius: 18px; }
.environment-title { display: flex; align-items: center; gap: 12px; }
.environment-title h1, .environment-connections h2 { margin: 0; }
.environment-title p, .environment-connections header p { margin: 5px 0 0; color: var(--ac-muted); font-size: 12px; }
.environment-heading-icon, .connection-service-icon { display: grid; place-items: center; flex: none; border: 1px solid var(--ac-glass-line); background: var(--ac-glass-control); color: var(--ac-link); }
.environment-heading-icon { width: 48px; height: 48px; border-radius: 14px; }
.environment-heading-icon svg { width: 23px; height: 23px; }
.environment-dashboard { display: grid; gap: 15px; align-items: start; }
.environment-connections { min-width: 0; padding: 17px 19px; border: 1px solid var(--ac-glass-line); border-radius: 16px; background: var(--ac-surface); }
.environment-connections > header { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 8px 12px; margin-bottom: 12px; }
.environment-connections h2 { font-size: 16px; font-weight: 650; }
.connection-summary { padding: 4px 8px; border-radius: 7px; background: var(--ac-surface-soft); color: var(--ac-muted); font-size: 12px; }
.connection-summary[data-ready=true] { background: color-mix(in srgb, var(--ac-success) 9%, var(--ac-surface)); color: var(--ac-success); }
.connection-strip { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 8px; margin: 0; }
.connection-strip > div { display: grid; justify-items: start; gap: 7px; padding: 9px; border: 1px solid var(--ac-border); border-radius: 10px; background: var(--ac-surface); }
.connection-strip dt { display: flex; align-items: center; gap: 6px; color: var(--ac-ink); font-size: 13px; font-weight: 640; }
.connection-strip dd { margin: 0; }
.connection-service-icon { width: 26px; height: 26px; border-radius: 7px; }
.connection-service-icon svg, .connection-details summary svg { width: 14px; height: 14px; }
.connection-details { margin-top: 10px; border-top: 1px solid var(--ac-border); padding-top: 3px; }
.connection-details summary { display: flex; align-items: center; gap: 6px; width: fit-content; min-height: 30px; color: var(--ac-text); font-size: 13px; cursor: pointer; list-style: none; }
.connection-details summary::-webkit-details-marker { display: none; }
.connection-details summary:focus-visible { outline: 2px solid var(--ac-link); outline-offset: 3px; }
.connection-details summary svg { transition: transform 150ms var(--ac-ease); }
.connection-details[open] summary svg { transform: rotate(180deg); }
.connection-detail { display: grid; grid-template-columns: 62px minmax(0, 1fr); gap: 10px; padding: 10px 0; border-bottom: 1px solid var(--ac-border); font-size: 13px; }
.connection-detail p { margin: 0; line-height: 1.65; overflow-wrap: anywhere; }
.connection-details small { display: block; color: var(--ac-muted); font-size: 12px; line-height: 1.65; margin-top: 5px; overflow-wrap: anywhere; }
.connection-details a { margin-top: 8px; }
.environment-dashboard :deep(.worker-operations) { margin: 0; min-width: 0; scroll-margin-top: 76px; }
@media (min-width: 1240px) { .environment-dashboard { grid-template-columns: minmax(0, 1.08fr) minmax(0, 1fr); align-items: stretch; } }
@media (max-width: 760px) {
  .environment-heading .el-button, .connection-details summary { min-height: 44px; }
  .environment-connections { padding: 14px; }
}
@media (max-width: 420px) { .connection-strip dt { align-items: start; flex-direction: column; } }
@media (prefers-reduced-motion: reduce) { .connection-details summary svg { transition: none; } }
</style>
