<script setup lang="ts">
import {
  computed,
  onBeforeUnmount,
  onMounted,
  ref,
  shallowRef,
  watch,
} from 'vue'

import {
  ApiError,
  type CurrentUser,
  type PlatformApi,
  type ProxmoxRefreshReason,
  type ProxmoxRefreshState,
  type ProxmoxRefreshStatus,
  isAuthenticationError,
  isPermissionError,
  isProxmoxRefreshStatus,
  safeErrorMessage,
} from '@/api/platform'
import { formatApiDateTime } from '@/dateTime'
import {
  createBoundedPolling,
  type PollRefreshSource,
} from '@/freshnessPolling'
import { navigate } from '@/router'

import StatePanel from './StatePanel.vue'

const props = defineProps<{
  api: PlatformApi
  user: CurrentUser
}>()

type ViewState = 'idle' | 'loading' | 'ready' | 'error' | 'forbidden'

const state = ref<ViewState>('idle')
const status = ref<ProxmoxRefreshStatus | null>(null)
const errorMessage = ref('')
const refreshing = ref(false)
const requestInFlight = ref(false)
const unknownResponse = ref(false)
const authStopped = ref(false)
const isAdmin = computed(() => props.user.role === 'ADMIN')
const ownerDocument = typeof document === 'undefined' ? undefined : document
let mounted = false
let identityRevision = 0
let requestSerial = 0
let activeRequest: { serial: number; revision: number } | null = null
const locallyExpired = ref(false)
let reportAgeAtReceipt: number | null = null
let receivedAt = 0
let expiryTimer: ReturnType<typeof setTimeout> | null = null

function clearExpiryTimer(): void {
  if (expiryTimer !== null) clearTimeout(expiryTimer)
  expiryTimer = null
}

function clearReportClock(): void {
  clearExpiryTimer()
  reportAgeAtReceipt = null
  locallyExpired.value = false
}

function scheduleExpiry(): void {
  clearExpiryTimer()
  if (reportAgeAtReceipt === null || status.value === null) {
    locallyExpired.value = status.value !== null
    return
  }
  const elapsed = Math.max(0, Date.now() - receivedAt)
  const remaining = 45_000 - reportAgeAtReceipt - elapsed
  locallyExpired.value = remaining < 0
  if (!locallyExpired.value && !ownerDocument?.hidden) {
    expiryTimer = setTimeout(() => {
      expiryTimer = null
      locallyExpired.value = true
    }, remaining + 1)
  }
}

function acceptReportClock(value: ProxmoxRefreshStatus): void {
  receivedAt = Date.now()
  reportAgeAtReceipt =
    value.report_at === null
      ? null
      : Math.max(0, Date.parse(value.server_time) - Date.parse(value.report_at))
  scheduleExpiry()
}

function handleExpiryVisibility(): void {
  if (ownerDocument?.hidden) clearExpiryTimer()
  else scheduleExpiry()
}

const stateLabels: Record<ProxmoxRefreshState, string> = {
  RUNNING: '运行中',
  WAITING: '等待下一轮',
  DEGRADED: '部分异常',
  PROTECTED: '保护中',
  STOPPED: '已停止',
  DRAINING: '停止排空中',
  DRAIN_BLOCKED: '停止受阻',
  UNAVAILABLE: '无法确认状态',
}

const reasonLabels: Record<ProxmoxRefreshReason, string> = {
  STATE_INCONSISTENT: '状态不一致',
  TIME_INVALID: '时间无效',
  DRAIN_IN_PROGRESS: '正在排空',
  DRAIN_TIMEOUT: '排空超时',
  OPERATIONS_OR_PROTECTION_STOPPED: '运维或保护机制已停止',
  TIME_BLOCK: '时间保护',
  CIRCUIT_OPEN: '熔断保护',
  NO_RUNTIME_REPORT: '暂无运行报告',
  HEARTBEAT_STALE: '运行报告已过期',
  REPORT_VERSION_UNSUPPORTED: '运行报告版本不支持',
  CAPABILITY_DISABLED: '后台能力未启用',
  REFRESH_FAILED: '刷新未正常完成',
  METRICS_UNAVAILABLE: '统计暂不可用',
  SNAPSHOT_STALE: '快照已过期',
  NO_ELIGIBLE_TARGET: '无符合条件实例',
  WAITING_SCHEDULE: '等待下一轮',
  NONE: '无',
}

function formatCount(value: number | null): string {
  return value === null ? '未知' : String(value)
}

function formatLastSuccess(value: string | null): string {
  return value ? formatApiDateTime(value) : '暂无后台成功记录'
}

function formatReportTime(value: string | null): string {
  return value ? formatApiDateTime(value) : '暂无报告'
}

function isCurrentRequest(serial: number, revision: number): boolean {
  return (
    mounted && serial === activeRequest?.serial && revision === identityRevision
  )
}

function statusErrorIsInvalid(error: unknown): boolean {
  return (
    error instanceof ApiError && error.code === 'INVALID_PVE_REFRESH_STATUS'
  )
}

async function load(
  _source: PollRefreshSource = 'manual',
  expectedRevision = identityRevision,
  controller = polling.value,
): Promise<boolean> {
  void _source
  if (!isAdmin.value || expectedRevision !== identityRevision) return true
  if (requestInFlight.value && activeRequest?.revision === expectedRevision) {
    return false
  }

  const serial = ++requestSerial
  activeRequest = { serial, revision: expectedRevision }
  requestInFlight.value = true
  const hasVisibleData = status.value !== null
  if (!hasVisibleData) state.value = 'loading'
  else refreshing.value = true
  errorMessage.value = ''

  try {
    const result = await props.api.getProxmoxRefreshStatus()
    if (!isCurrentRequest(serial, expectedRevision)) return true
    if (!isProxmoxRefreshStatus(result)) {
      clearReportClock()
      status.value = null
      unknownResponse.value = true
      state.value = 'ready'
      errorMessage.value = '无法确认状态'
      return false
    }
    status.value = result
    acceptReportClock(result)
    unknownResponse.value = false
    authStopped.value = false
    state.value = 'ready'
    return true
  } catch (error) {
    if (!isCurrentRequest(serial, expectedRevision)) return true
    if (statusErrorIsInvalid(error)) {
      clearReportClock()
      status.value = null
      unknownResponse.value = true
      state.value = 'ready'
      errorMessage.value = '无法确认状态'
      return false
    }
    if (isAuthenticationError(error) || isPermissionError(error)) {
      status.value = null
      unknownResponse.value = false
      state.value = isPermissionError(error) ? 'forbidden' : 'error'
      errorMessage.value = safeErrorMessage(error, '状态读取失败')
      authStopped.value = true
      clearReportClock()
      controller.stop()
      return false
    }
    const message = safeErrorMessage(error, 'PVE 自动刷新状态加载失败')
    if (hasVisibleData) {
      state.value = 'ready'
      errorMessage.value = message
    } else {
      state.value = 'error'
      errorMessage.value = message
    }
    return false
  } finally {
    if (isCurrentRequest(serial, expectedRevision)) {
      activeRequest = null
      requestInFlight.value = false
      refreshing.value = false
      controller.reschedule()
    }
  }
}

function createIdentityPolling(revision: number) {
  const controller = createBoundedPolling({
    isActive: () =>
      mounted &&
      revision === identityRevision &&
      isAdmin.value &&
      !requestInFlight.value &&
      !authStopped.value,
    intervalMs: () => 15_000,
    refresh: (source) => load(source, revision, controller),
    document: ownerDocument,
  })
  return controller
}

const polling = shallowRef(createIdentityPolling(identityRevision))

const cardIsStale = computed(
  () =>
    status.value !== null &&
    (status.value.report_fresh === false ||
      locallyExpired.value ||
      polling.value.stale.value ||
      Boolean(errorMessage.value)),
)

const displayedState = computed(() => {
  if (unknownResponse.value) return '无法确认状态'
  if (status.value) return stateLabels[status.value.state]
  if (state.value === 'loading') return '正在加载'
  return '无法确认状态'
})

const displayedReason = computed(() => {
  if (unknownResponse.value) return '状态响应无法验证'
  if (status.value) return reasonLabels[status.value.reason_code]
  return '状态响应无法验证'
})

function navigateToResources(): void {
  navigate({ name: 'admin-resources' })
}

function clearForIdentityChange(): void {
  polling.value.stop()
  clearReportClock()
  identityRevision += 1
  activeRequest = null
  requestInFlight.value = false
  refreshing.value = false
  status.value = null
  unknownResponse.value = false
  errorMessage.value = ''
  authStopped.value = false
  state.value = isAdmin.value ? 'idle' : 'forbidden'
  polling.value = createIdentityPolling(identityRevision)

  if (!mounted || !isAdmin.value) return
  polling.value.start()
  if (!ownerDocument?.hidden) void polling.value.refreshManually()
}

watch(
  () => [props.user.id, props.user.role, props.user.status],
  () => clearForIdentityChange(),
)

onMounted(() => {
  mounted = true
  ownerDocument?.addEventListener('visibilitychange', handleExpiryVisibility)
  if (!isAdmin.value) return
  polling.value.start()
  if (!ownerDocument?.hidden) void polling.value.refreshManually()
})

onBeforeUnmount(() => {
  mounted = false
  identityRevision += 1
  activeRequest = null
  requestInFlight.value = false
  polling.value.stop()
  clearExpiryTimer()
  ownerDocument?.removeEventListener('visibilitychange', handleExpiryVisibility)
})
</script>

<template>
  <section
    v-if="isAdmin"
    class="panel pve-refresh-card"
    :class="{ 'pve-refresh-card--stale': cardIsStale }"
    data-testid="pve-refresh-card"
    aria-labelledby="pve-refresh-title"
  >
    <div class="panel-heading pve-refresh-heading">
      <div>
        <p class="eyebrow">只读观察</p>
        <h2 id="pve-refresh-title">PVE 自动刷新</h2>
        <p class="muted">仅展示后台采样状态，不会开启、停用或立即刷新 PVE。</p>
      </div>
      <div class="pve-refresh-actions">
        <button
          class="secondary-button"
          type="button"
          data-testid="pve-refresh-display"
          :disabled="refreshing || requestInFlight || authStopped"
          @click="polling.refreshManually"
        >
          {{ refreshing ? '刷新中…' : '刷新显示' }}
        </button>
        <button
          class="secondary-button"
          type="button"
          data-testid="pve-resources-link"
          @click="navigateToResources"
        >
          前往资源页
        </button>
      </div>
    </div>

    <StatePanel
      v-if="state === 'forbidden'"
      variant="forbidden"
      :heading-level="3"
      title="无权查看 PVE 自动刷新状态"
      message="请联系平台管理员开通所需权限。"
    />
    <StatePanel
      v-else-if="state === 'error'"
      variant="error"
      :heading-level="3"
      title="PVE 自动刷新状态加载失败"
      :message="errorMessage"
      action-label="重试"
      @retry="polling.refreshManually"
    />
    <template v-else>
      <p
        v-if="cardIsStale"
        class="notice warning-notice pve-stale-notice"
        role="alert"
      >
        数据过期/无法确认；以下状态为最近一次读取结果。
      </p>
      <p v-if="errorMessage" class="form-error" role="alert">
        {{ errorMessage }}
      </p>

      <div class="pve-status-summary">
        <div>
          <span class="source-state">当前状态</span>
          <strong data-testid="pve-state">{{ displayedState }}</strong>
        </div>
        <div>
          <span class="source-state">固定理由</span>
          <strong data-testid="pve-reason">{{ displayedReason }}</strong>
        </div>
      </div>

      <dl class="pve-refresh-details">
        <div>
          <dt>最近后台成功</dt>
          <dd data-testid="pve-last-success">
            {{ formatLastSuccess(status?.last_success_at ?? null) }}
          </dd>
        </div>
        <div>
          <dt>符合刷新条件实例</dt>
          <dd data-testid="pve-eligible-count">
            {{ formatCount(status?.eligible_count ?? null) }}
          </dd>
        </div>
        <div>
          <dt>快照过期数</dt>
          <dd data-testid="pve-stale-count">
            {{ formatCount(status?.stale_count ?? null) }}
          </dd>
        </div>
        <div>
          <dt>报告更新时间</dt>
          <dd data-testid="pve-report-at">
            {{ formatReportTime(status?.report_at ?? null) }}
          </dd>
        </div>
        <div>
          <dt>目标周期</dt>
          <dd>5分钟</dd>
        </div>
        <div>
          <dt>快照有效期</dt>
          <dd>15分钟</dd>
        </div>
      </dl>
      <StatePanel
        v-if="state === 'loading'"
        variant="loading"
        :heading-level="3"
        title="正在读取 PVE 自动刷新状态"
      />
    </template>
  </section>
</template>

<style scoped>
.pve-refresh-card {
  margin-top: 1.5rem;
}

.pve-refresh-card--stale {
  opacity: 0.7;
}

.pve-refresh-heading {
  align-items: flex-start;
  gap: 1rem;
}

.pve-refresh-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 0.5rem;
}

.pve-stale-notice {
  margin: 1rem 0;
}

.pve-status-summary {
  display: grid;
  gap: 1rem;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  margin: 1.25rem 0;
}

.pve-status-summary > div,
.pve-refresh-details > div {
  display: grid;
  gap: 0.3rem;
}

.pve-refresh-details {
  display: grid;
  gap: 1rem;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  margin: 0;
}

.pve-refresh-details dt {
  color: var(--fe-muted);
  font-size: 0.85rem;
}

.pve-refresh-details dd {
  margin: 0;
}

@media (max-width: 720px) {
  .pve-status-summary,
  .pve-refresh-details {
    grid-template-columns: 1fr;
  }
}
</style>
