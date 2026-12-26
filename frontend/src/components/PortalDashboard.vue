<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'

import type {
  AdminAttention,
  AdminPlatformApi,
  AdminWorkspaceSummary,
  OpsHealthSummary,
} from '@/api/admin'
import {
  safeErrorMessage,
  type CurrentUser,
  type PlatformApi,
} from '@/api/platform'
import { formatApiDateTime } from '@/dateTime'
import { certificateStatus } from '@/httpsCertificate'
import { navigate, routePath, type Route } from '@/router'

import OperatorWorkSummary from './OperatorWorkSummary.vue'
import PageRefresh from './PageRefresh.vue'
import WorkspaceOccupancyTrend from './WorkspaceOccupancyTrend.vue'
import VmCapacityDashboard from './VmCapacityDashboard.vue'

const props = defineProps<{
  api: PlatformApi &
    Pick<
      AdminPlatformApi,
      | 'getAdminWorkspaceSummary'
      | 'getOpsHealth'
      | 'getAdminAttention'
      | 'getAdminWorkspaceOccupancyTrend'
      | 'listAdminWorkspaceLeases'
    >
  user: CurrentUser
}>()

const isAdmin = computed(() => props.user.role === 'ADMIN')
const canView = computed(
  () => props.user.status === 'ACTIVE' && !props.user.access_pending,
)
const hospitalTotal = ref<number | null>(null)
const workspace = ref<AdminWorkspaceSummary | null>(null)
const health = ref<OpsHealthSummary | null>(null)
const attention = ref<AdminAttention | null>(null)
const certificate = ref<ReturnType<typeof certificateStatus> | null>(null)
const httpsRoute = { name: 'admin-settings', showHttps: true } as const
const loading = ref(false)
const problem = ref('')
const refreshId = ref(0)
let currentRequest: AbortController | undefined

const syncStates: Record<OpsHealthSummary['sync']['state'], string> = {
  RUNNING: '同步中',
  SUCCEEDED: '同步成功',
  PARTIAL: '部分成功',
  SOURCE_UNAVAILABLE: '同步来源不可用',
  FAILED: '同步失败',
  UNKNOWN: '等待同步记录',
}
const pveStates: Record<OpsHealthSummary['pve']['state'], string> = {
  RUNNING: '运行中',
  WAITING: '等待下一轮',
  DEGRADED: '部分异常',
  PROTECTED: '保护中',
  STOPPED: '已停止',
  DRAINING: '正在排空',
  DRAIN_BLOCKED: '排空受阻',
  UNAVAILABLE: '状态待确认',
}
const capacityStates: Record<
  OpsHealthSummary['transfer']['capacity_status'],
  string
> = {
  OK: '容量正常',
  BLOCKED: '容量保护',
  UNKNOWN: '容量待确认',
  DISABLED: '未启用',
}

type Metric = {
  title: string
  value: number | string
  action: string
  route: Route
}
const metrics = computed<Metric[]>(() => {
  const cards: Metric[] = []
  if (workspace.value) {
    cards.push(
      {
        title: '当前租约',
        value: workspace.value.active_lease_count,
        action: '工作空间看板',
        route: { name: 'admin-dashboard' },
      },
      {
        title: '可用工作空间',
        value: workspace.value.available_count,
        action: '工作空间看板',
        route: { name: 'admin-dashboard' },
      },
    )
  }
  if (health.value) {
    cards.push({
      title: '释放处理中',
      value: health.value.releases.total,
      action: '系统健康总览',
      route: { name: 'admin-ops-health', showLeaseReleases: true },
    })
  }
  return cards
})

const issues = computed(() => {
  const counts = attention.value
  const capacity = health.value?.transfer.capacity_status
  const items: { label: string; count: number | undefined; route: Route }[] = [
    { label: '释放超时', count: counts?.release_timeouts, route: { name: 'admin-ops-health', showLeaseReleases: true } },
    { label: '资产不可用', count: counts?.unavailable, route: { name: 'admin-resources', initialAssetSection: 'unavailable' } },
    { label: '连接任务异常', count: counts?.operations, route: { name: 'admin-resources', initialAssetSection: 'operations' } },
    { label: '自动启停异常', count: counts?.power, route: { name: 'admin-resources', initialAssetSection: 'power' } },
    { label: '资产网络异常', count: counts?.network, route: { name: 'admin-resources', initialAssetSection: 'network' } },
    { label: '中转容量保护', count: capacity === 'BLOCKED' ? 1 : capacity === 'OK' || capacity === 'DISABLED' ? 0 : undefined,
      route: { name: 'admin-dashboard', showTransferSettings: true } },
  ]
  return items.filter(item => item.count !== 0)
})

const services = computed<(Metric & { tone: string })[]>(() => {
  const info = health.value
  if (!info) return []
  const sync = info.sync.state
  const pve = info.pve.state
  const capacity = info.transfer.capacity_status
  return [
    {
      title: '飞书同步',
      value: syncStates[sync] ?? '状态待确认',
      tone: sync === 'SUCCEEDED' ? '' : sync === 'RUNNING' ? 'status-disabled' : 'status-configuring',
      action: '同步详情',
      route: { name: 'sync', initialRunId: info.sync.run_id ?? undefined },
    },
    {
      title: 'PVE 状态刷新',
      value: pveStates[pve] ?? '状态待确认',
      tone: pve === 'RUNNING' ? '' : pve === 'WAITING' ? 'status-disabled' : 'status-configuring',
      action: '刷新详情',
      route: { name: 'admin-ops-health' },
    },
    {
      title: '文件中转',
      value: capacityStates[capacity] ?? '状态待确认',
      tone: capacity === 'OK' ? '' : capacity === 'DISABLED' ? 'status-disabled' : 'status-configuring',
      action: '中转详情',
      route: { name: 'admin-dashboard', showTransferSettings: true },
    },
  ]
})

async function refresh(): Promise<void> {
  currentRequest?.abort()
  problem.value = ''
  hospitalTotal.value = null
  workspace.value = null
  health.value = null
  attention.value = null
  certificate.value = null
  loading.value = canView.value
  if (!canView.value) return
  const request = new AbortController()
  currentRequest = request
  const api = props.api
  try {
    if (!isAdmin.value) {
      const page = await api.listHospitals(
        { offset: 0, limit: 1 },
        request.signal,
      )
      if (!request.signal.aborted) hospitalTotal.value = page.total
      return
    }
    // Certificate reads must not hold up the other dashboard sections.
    if (api.getHttpsSettings && !props.user.password_change_required) {
      void api.getHttpsSettings(request.signal).then(result => {
        if (!request.signal.aborted) certificate.value = certificateStatus(result.current)
      }).catch(() => {
        if (!request.signal.aborted) certificate.value = certificateStatus(null)
      })
    }
    const [workspaces, system, alerts] = await Promise.allSettled([
      api.getAdminWorkspaceSummary(),
      api.getOpsHealth?.(),
      api.getAdminAttention?.(request.signal),
    ])
    if (request.signal.aborted) return
    if (workspaces.status === 'fulfilled') workspace.value = workspaces.value
    if (system.status === 'fulfilled') health.value = system.value ?? null
    if (alerts.status === 'fulfilled') attention.value = alerts.value ?? null
    if (!workspace.value || !health.value || (api.getAdminAttention && !attention.value))
      problem.value = '有数据暂时无法读取，请刷新重试。'
  } catch (error) {
    if (!request.signal.aborted)
      problem.value = safeErrorMessage(error, '暂时无法读取概览。')
  } finally {
    if (!request.signal.aborted) loading.value = false
  }
}

function refreshDashboard() {
  refreshId.value += 1
  void refresh()
}

watch(
  () => [
    props.api,
    props.user.id,
    props.user.role,
    props.user.status,
    props.user.access_pending,
  ],
  () => {
    void refresh()
  },
  { immediate: true, flush: 'sync' },
)
onBeforeUnmount(() => currentRequest?.abort())
</script>

<template>
  <section
    v-if="canView"
    class="portal-dashboard content-section"
    aria-labelledby="dashboard-title"
  >
    <header class="section-heading dashboard-heading">
      <h1 id="dashboard-title">平台概览</h1>
      <PageRefresh :refreshing="loading" @refresh="refreshDashboard" />
    </header>

    <p v-if="problem" class="notice error-notice" role="alert">{{ problem }}</p>

    <template v-if="isAdmin">
      <p v-if="loading" role="status" class="muted">正在读取平台概览…</p>
      <div v-if="metrics.length" class="dashboard-grid" aria-label="运行概览">
        <a
          v-for="card in metrics"
          :key="card.title"
          :href="routePath(card.route)"
          class="metric-card"
          @click.left.exact.prevent="navigate(card.route)"
        >
          <span>{{ card.title }}</span>
          <strong>{{ card.value }}</strong>
          <span class="card-action">{{ card.action }} <span aria-hidden="true">→</span></span>
        </a>
      </div>

      <section v-if="!loading && api.getAdminAttention" class="attention-panel panel" aria-label="待处理异常">
        <h2>待处理异常</h2>
        <a
          v-if="certificate && certificate.tone !== 'success'"
          :href="routePath(httpsRoute)"
          :class="{ urgent: certificate.tone === 'danger', uncertain: certificate.tone === 'neutral' }"
          @click.left.exact.prevent="navigate(httpsRoute)"
        >
          HTTPS 证书 <strong>{{ certificate.label }}</strong><span aria-hidden="true">→</span>
        </a>
        <span v-else-if="!issues.length" class="muted">
          {{ api.getHttpsSettings && !certificate ? '正在核对证书…' : '当前没有待处理异常' }}
        </span>
        <a
          v-for="issue in issues"
          :key="issue.label"
          :href="routePath(issue.route)"
          :class="{ uncertain: issue.count == null }"
          @click.left.exact.prevent="navigate(issue.route)"
        >
          {{ issue.label }} <strong>{{ issue.count ?? '待确认' }}</strong><span aria-hidden="true">→</span>
        </a>
      </section>

      <VmCapacityDashboard
        v-if="api.getVmCapacity"
        :key="user.id"
        :api="api"
        :refresh-id="refreshId"
      />
      <WorkspaceOccupancyTrend
        v-if="api.getAdminWorkspaceOccupancyTrend"
        :key="user.id"
        :api="api"
        :refresh-id="refreshId"
      />

      <section
        v-if="health"
        class="dashboard-systems panel"
        aria-labelledby="dashboard-systems-title"
      >
        <div class="dashboard-system-heading">
          <h2 id="dashboard-systems-title">系统状态</h2>
          <p class="source-state">
            观测于 {{ formatApiDateTime(health.server_time) }}
          </p>
        </div>
        <dl class="system-list">
          <div v-for="system in services" :key="system.title">
            <dt>{{ system.title }}</dt>
            <dd>
              <span class="status-pill" :class="system.tone">{{ system.value }}</span>
            </dd>
            <dd>
              <a
                :href="routePath(system.route)"
                class="ghost-button compact-button"
                @click.left.exact.prevent="navigate(system.route)"
              >
                {{ system.action }}
              </a>
            </dd>
          </div>
        </dl>
      </section>
    </template>

    <template v-else>
      <div class="dashboard-directory panel">
        <div>
          <h2>医院目录</h2>
          <p v-if="hospitalTotal !== null" class="muted">
            {{ hospitalTotal }} 家可访问医院
          </p>
          <p v-else-if="loading" class="muted" role="status">
            正在核对可访问医院…
          </p>
        </div>
        <a
          :href="routePath({ name: 'directory' })"
          class="primary-button"
          @click.left.exact.prevent="navigate({ name: 'directory' })"
        >
          查找医院
        </a>
      </div>
      <OperatorWorkSummary
        :key="JSON.stringify([user.id, refreshId])"
        :api="api"
        :user="user"
      />
    </template>
  </section>
</template>

<style scoped>
.attention-panel {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px 14px;
  padding: 14px 18px;
}
.attention-panel h2 {
  margin: 0 6px 0 0;
  font-size: 1rem;
}
.attention-panel a {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  padding: 7px 10px;
  color: var(--tone-warning-fg);
  background: var(--tone-warning-bg);
  border-radius: 7px;
  text-decoration: none;
}
.attention-panel a:hover { text-decoration: underline; }
.attention-panel a.urgent {
  color: var(--tone-danger-fg);
  background: var(--tone-danger-bg);
}
.attention-panel a.uncertain {
  color: var(--fe-muted);
  background: var(--fe-surface-soft);
}
.portal-dashboard {
  display: grid;
  gap: 18px;
}
.dashboard-heading {
  align-items: center;
  margin: 0;
}
.dashboard-heading h1,
.dashboard-directory h2,
.dashboard-system-heading :is(h2, p),
.dashboard-directory p {
  margin: 0;
}
.dashboard-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 210px), 1fr));
  gap: 14px;
}
.metric-card {
  text-decoration: none;
  display: grid;
  align-content: start;
  gap: 8px;
  min-width: 0;
  padding: 16px 18px;
  border: 1px solid var(--fe-border);
  border-radius: var(--fe-radius);
  color: var(--fe-muted);
  background: var(--fe-surface);
  text-align: left;
}
.metric-card:hover {
  border-color: var(--fe-brand);
  background: var(--fe-surface-soft);
}
.metric-card:focus-visible {
  outline: 2px solid var(--fe-brand);
  outline-offset: 3px;
}
.metric-card strong {
  color: var(--fe-ink);
  font-size: clamp(1.35rem, 3vw, 2rem);
  font-variant-numeric: tabular-nums;
}
.card-action {
  color: var(--fe-brand-strong);
  font-size: 0.875rem;
  font-weight: 650;
}
.dashboard-directory,
.dashboard-system-heading {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}
.dashboard-directory {
  border-inline-start: 3px solid var(--fe-brand);
  background: var(--fe-brand-soft);
}
.dashboard-directory p {
  margin-top: 3px;
}
.dashboard-system-heading {
  flex-wrap: wrap;
}
.dashboard-system-heading h2,
.dashboard-directory h2 {
  font-size: 1rem;
}
.system-list {
  margin: 8px 0 0;
}
.system-list > div {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(0, 1fr) auto;
  align-items: center;
  gap: 10px;
  padding: 9px 0;
}
.system-list > div + div {
  border-top: 1px solid var(--fe-border);
}
.system-list dd {
  margin: 0;
}
.system-list dt {
  font-weight: 650;
}
.system-list .status-pill {
  white-space: normal;
}
@media (max-width: 380px) {
  .system-list > div {
    grid-template-columns: 1fr auto;
  }
  .system-list dd:first-of-type {
    grid-row: 2;
  }
}
</style>
