<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'

import {
  ApiError,
  type ApiFreshness,
  type CurrentUser,
  type HospitalDetailsResponse,
  type PlatformApi,
  type RemoteEnvironment,
  type RemoteEnvironmentStatus,
  isPermissionError,
  safeErrorMessage,
} from '@/api/platform'
import { formatApiDateTime, freshnessAgeMs } from '@/dateTime'
import { createBoundedPolling } from '@/freshnessPolling'
import { directoryPathWithPreservedSearch, helpPath, navigate, navigateToDirectoryPreservingSearch, routePath } from '@/router'
import { statusTone } from '@/statusTone'
import {
  blockedPoolDetails,
  workspaceAssetCapacity,
  type WorkspaceOccupancyReadback,
} from '@/workspaceOccupancy'
import { durationLabel, useWorkspaceDuration } from '@/workspaceRequestDuration'

import StatePanel from './StatePanel.vue'
import PageRefresh from './PageRefresh.vue'
import EnvironmentTypeBadge from './EnvironmentTypeBadge.vue'
import WorkspaceAssetCapacity from './WorkspaceAssetCapacity.vue'
import WorkspaceOccupancySummary from './WorkspaceOccupancySummary.vue'
import WorkspaceRequestModal from './WorkspaceRequestModal.vue'

const props = defineProps<{
  api: PlatformApi
  user: CurrentUser
  id: string
  initialEnvironmentId?: string
}>()

const canUseOperatorGuidance = computed(
  () => props.user.role === 'OPERATOR' && props.user.status === 'ACTIVE',
)
const { options: durationOptions } = useWorkspaceDuration(
  () => props.api, () => canUseOperatorGuidance.value && props.user.id,
)
const workspaceDurationLabel = computed(() => {
  const options = durationOptions.value.map(({ minutes }) => minutes)
  if (!options.length) return '待确认'
  const min = Math.min(...options)
  const max = Math.max(...options)
  return min === max ? durationLabel(min) : `${durationLabel(min)}–${durationLabel(max)}`
})

const hospital = ref<HospitalDetailsResponse | null>(null)
const freshness = ref<ApiFreshness | null>(null)
const freshnessReceivedAt = ref<number | null>(null)
const environments = ref<RemoteEnvironment[]>([])
const state = ref<'loading' | 'ready' | 'error' | 'forbidden'>('loading')
const errorMessage = ref('')
const refreshing = ref(false)
const contractAvailable = ref(false)
const poolDetailsCurrent = ref(false)
const requestEnvironment = ref<RemoteEnvironment | null>(null)
const busyReadbackStatus = ref<WorkspaceOccupancyReadback['status'] | null>(null)
const requestNotice = ref<{ environmentId: string; message: string } | null>(null)
const hasRequestNoticeCard = computed(() =>
  environments.value.some(({ id }) => id === requestNotice.value?.environmentId),
)
const shortcutNotice = ref('')
const detailSection = ref<HTMLElement | null>(null)
const copyNotice = ref('')
let copyAttempt = 0
let pendingShortcutId: string | undefined
let requestTrigger: HTMLElement | null = null
let requestSequence = 0
let requestViewRevision = 0
let detailMutationRevision = 0
let mounted = false
const AVAILABILITY_POLL_INTERVAL_MS = 15_000
const AVAILABILITY_POLL_WINDOW_MS = 5 * 60_000
const AVAILABILITY_POLL_MAX_ATTEMPTS = 20
let availabilityPollStartedAt: number | null = null
let availabilityPollAttempts = 0

type WorkspaceAvailability =
  'loading' | 'available' | 'refreshable' | 'busy' | 'empty' | 'offline' | 'unknown'

const statusLabels: Record<RemoteEnvironmentStatus, string> = {
  CONFIGURING: '配置中',
  ENABLED: '已启用',
  MAINTENANCE: '维护中',
  DISABLED: '停用',
}

const availabilityLabels: Record<WorkspaceAvailability, string> = {
  loading: '检查工作空间…',
  available: '可申请',
  refreshable: '申请工作空间（申请时自动刷新状态）',
  busy: '当前占用',
  empty: '暂无可申请资产',
  offline: '暂不可用',
  unknown: '状态待确认',
}
const availabilitySummaryLabels: Record<string, string> = {
  DISABLED: '已停用',
  CONFIGURATION_ERROR: '配置异常',
  BUSY_OR_BLOCKED: '忙碌或受阻',
  AVAILABLE: '已确认可用',
  WAKEABLE: '可申请，需启动',
  CHECK_FAILED: '检查失败',
  PENDING_UPDATE: '待更新',
  NOT_RUNNING: '确定不可用',
}
const availabilitySummaryPollStates = new Set([
  'PENDING_UPDATE',
  'CHECK_FAILED',
])

const masterDataStatus = computed(() => {
  if (hospital.value?.source_status === 'MISSING') return { label: '源记录缺失', tone: 'tone-warning' }
  if (hospital.value?.enabled === true) return { label: '已启用', tone: 'tone-success' }
  if (hospital.value?.enabled === false) return { label: '已停用', tone: 'tone-neutral' }
  return { label: '状态待确认', tone: 'tone-warning' }
})

const masterDataIdentifiers = computed(() => [
  { label: '唯一标识', value: hospital.value?.external_hospital_id },
  { label: '飞书记录标识', value: hospital.value?.feishu_record_id },
])

async function copyIdentifier(label: string, value: string): Promise<void> {
  if (props.user.role !== 'ADMIN' || !hospital.value) return
  const attempt = ++copyAttempt
  const currentHospitalId = hospital.value.id
  copyNotice.value = ''
  let message: string
  try {
    await navigator.clipboard.writeText(value)
    message = `已复制${label}。`
  } catch {
    message = '无法复制，请手动选中标识后复制。'
  }
  if (attempt !== copyAttempt || props.user.role !== 'ADMIN' || hospital.value?.id !== currentHospitalId) return
  copyNotice.value = message
}

function formatDate(value: string | null | undefined): string {
  return value ? formatApiDateTime(value) : '暂无记录'
}

function applyFreshness(value: ApiFreshness | null | undefined): void {
  freshness.value = value ?? null
  freshnessReceivedAt.value = freshness.value ? Date.now() : null
}

function configuredLabel(value: boolean | null | undefined): string {
  if (value === true) return '已配置'
  if (value === false) return '未配置'
  return '待确认'
}

function transferPolicyLabel(
  upload: boolean | undefined,
  download: boolean | undefined,
): string {
  if (upload === undefined || download === undefined) return '待确认'
  if (upload && download) return '双向'
  if (upload) return '仅上传'
  if (download) return '仅下载'
  return '未启用'
}

function environmentAvailability(
  environment: RemoteEnvironment,
): WorkspaceAvailability {
  const hasOccupants = poolDetailsCurrent.value && blockedPoolDetails(environment)?.occupants.length
  if (workspaceAssetCapacity(environment, true).empty) {
    return hasOccupants ? 'busy' : 'empty'
  }
  if (environment.requestable === true) return 'available'
  if (environment.requestable === false) {
    if (
      environment.status === 'ENABLED' &&
      environment.availability_error_code === 'VM_EXTERNAL_STATUS_UNSAFE'
    ) {
      return 'refreshable'
    }
    if (hasOccupants) return 'busy'
    return environment.computed_state === 'CONFIGURATION_ERROR'
      ? 'unknown'
      : 'offline'
  }
  return 'unknown'
}

function isEnvironmentList(value: unknown, hospitalId: string): value is RemoteEnvironment[] {
  const ids = new Set<string>()
  return (
    Array.isArray(value) &&
    value.every((item) => {
      if (!item || typeof item !== 'object' || Array.isArray(item)) return false
      const { id, name, status, hospital_id } = item as Record<string, unknown>
      if (
        typeof id !== 'string' ||
        !id.trim() ||
        ids.has(id) ||
        typeof name !== 'string' ||
        typeof status !== 'string' ||
        !Object.hasOwn(statusLabels, status) ||
        (hospital_id !== undefined && hospital_id !== hospitalId)
      ) {
        return false
      }
      ids.add(id)
      return true
    })
  )
}

function applyHospitalReadback(result: HospitalDetailsResponse): void {
  const remoteEnvironments: unknown = result.remote_environments
  if (isEnvironmentList(remoteEnvironments, result.id)) {
    contractAvailable.value = true
    environments.value = remoteEnvironments
  } else {
    contractAvailable.value = false
    environments.value = []
  }
  hospital.value = result
  poolDetailsCurrent.value = contractAvailable.value && result.enabled === true
  if (busyReadbackStatus.value !== null) {
    busyReadbackStatus.value = poolDetailsCurrent.value ? 'ready' : 'unknown'
  }
  applyFreshness(result.freshness)
  availabilityPollBudgetAvailable()
}

function environmentAvailabilityLabel(environment: RemoteEnvironment): string {
  const summaryState = environment.availability_summary?.state
  if (summaryState) {
    return availabilitySummaryLabels[summaryState] ?? availabilityLabels.unknown
  }
  return availabilityLabels.unknown
}

const availabilitySummaryNeedsPolling = computed(() =>
  environments.value.some((environment) =>
    availabilitySummaryPollStates.has(
      environment.availability_summary?.state ?? '',
    ),
  ),
)

function resetAvailabilityPollBudget(): void {
  availabilityPollStartedAt = null
  availabilityPollAttempts = 0
}

function availabilityPollBudgetAvailable(): boolean {
  if (!availabilitySummaryNeedsPolling.value) {
    resetAvailabilityPollBudget()
    return false
  }
  if (availabilityPollStartedAt === null) {
    availabilityPollStartedAt = Date.now()
    availabilityPollAttempts = 0
  }
  return (
    availabilityPollAttempts < AVAILABILITY_POLL_MAX_ATTEMPTS &&
    Date.now() - availabilityPollStartedAt <= AVAILABILITY_POLL_WINDOW_MS
  )
}

function beginAvailabilityPollAttempt(): boolean {
  if (!availabilitySummaryNeedsPolling.value) return true
  if (!availabilityPollBudgetAvailable()) return false
  availabilityPollAttempts += 1
  return true
}

function canRequest(environment: RemoteEnvironment): boolean {
  return (
    canUseOperatorGuidance.value &&
    hospital.value?.enabled === true &&
    environment.status === 'ENABLED' &&
    ['available', 'refreshable'].includes(environmentAvailability(environment))
  )
}

function openRequest(
  environment: RemoteEnvironment,
  trigger: HTMLElement | null = null,
) {
  if (!canRequest(environment)) return
  requestViewRevision += 1
  requestNotice.value = null
  busyReadbackStatus.value = null
  requestTrigger = trigger
  requestEnvironment.value = environment
}

function findShortcutEnvironment(environmentId: string): RemoteEnvironment | undefined {
  return environments.value.find(
    (item) =>
      item.id === environmentId &&
      (item.hospital_id === undefined || item.hospital_id === props.id),
  )
}

const requestCapacityEnvironment = computed(() => {
  const request = requestEnvironment.value
  return request ? findShortcutEnvironment(request.id) : undefined
})

const busyReadback = computed<WorkspaceOccupancyReadback | null>(() => {
  const status = busyReadbackStatus.value
  const request = requestEnvironment.value
  if (!status || !request || props.user.role !== 'OPERATOR') return null
  if (status !== 'ready') return { status }
  const environment = findShortcutEnvironment(request.id)
  return environment?.status === 'ENABLED'
    ? { status: 'ready', environment }
    : { status: 'unknown' }
})

function updateShortcutNotice(environment?: RemoteEnvironment): void {
  if (!contractAvailable.value) {
    shortcutNotice.value = '该环境的申请状态待确认，请刷新后再试。'
  } else if (!environment) {
    shortcutNotice.value = '未在当前可见配置中找到该环境，请核对环境状态和访问权限。'
  } else if (hospital.value?.enabled !== true || environment.status !== 'ENABLED') {
    shortcutNotice.value = '该环境当前未启用，暂不可申请。'
  } else if (canRequest(environment)) {
    shortcutNotice.value = ''
  } else if (environmentAvailability(environment) === 'busy' ||
             environment.availability_error_code === 'WORKSPACE_BUSY') {
    shortcutNotice.value = '工作空间当前占用，请稍后再试。'
  } else if (environmentAvailability(environment) === 'empty') {
    shortcutNotice.value = '暂无可申请资产，请刷新状态后再试。'
  } else {
    shortcutNotice.value = `当前暂不可申请：${environmentAvailabilityLabel(environment)}。`
  }
}

function followRequestShortcut(): void {
  const requestedId = pendingShortcutId
  if (!requestedId || requestedId !== props.initialEnvironmentId || !canUseOperatorGuidance.value) return
  pendingShortcutId = undefined
  const environment = findShortcutEnvironment(requestedId)
  updateShortcutNotice(environment)
  if (!environment) return
  const card = Array.from(
    detailSection.value?.querySelectorAll<HTMLElement>('[data-environment-id]') ?? [],
  ).find((item) => item.dataset.environmentId === requestedId)
  if (!shortcutNotice.value) {
    openRequest(environment, card?.querySelector('button.primary-button') ?? null)
    return
  }
  card?.focus()
}

function handleAcquired() {
  // Refresh in place. Calling load() here would set the whole page to
  // `loading`, unmounting this modal while its handoff promise is still
  // running; the child would then be remounted with the modal still open.
  void refreshAfterAcquired()
}

function handleBusy(environmentId: string): void {
  const request = requestEnvironment.value
  if (props.user.role !== 'OPERATOR' || request?.id !== environmentId) return
  busyReadbackStatus.value = 'loading'
  void load(true, requestViewRevision)
}

async function refreshAfterAcquired() {
  const requestId = ++requestSequence
  const mutationRevision = detailMutationRevision
  const hospitalId = props.id
  const userId = props.user.id
  const role = props.user.role
  const status = props.user.status
  const api = props.api
  const initialEnvironmentId = props.initialEnvironmentId
  try {
    const result = await api.getHospital(hospitalId)
    if (
      requestId !== requestSequence ||
      mutationRevision !== detailMutationRevision ||
      !mounted ||
      props.id !== hospitalId ||
      props.user.id !== userId ||
      props.user.role !== role ||
      props.user.status !== status ||
      props.api !== api ||
      props.initialEnvironmentId !== initialEnvironmentId ||
      result.id !== hospitalId
    ) {
      return
    }
    applyHospitalReadback(result)
  } catch {
    // The handoff owns the primary user action. Keep the loaded detail page
    // and let its normal retry affordance handle a failed background refresh.
  }
}

function handleOpened() {
  if (requestEnvironment.value) {
    requestNotice.value = {
      environmentId: requestEnvironment.value.id,
      message: '工作空间已在新标签页打开，可在“我的会话”管理重连或释放。',
    }
  }
  closeRequest()
}

function handleReleased() {
  if (requestEnvironment.value) {
    requestNotice.value = {
      environmentId: requestEnvironment.value.id,
      message: '工作空间租约已释放。',
    }
  }
  closeRequest()
}

function closeRequest() {
  requestViewRevision += 1
  requestEnvironment.value = null
  busyReadbackStatus.value = null
  void nextTick(() => {
    requestTrigger?.focus()
    requestTrigger = null
  })
}

async function load(preserveView = false, requestScope?: number) {
  const requestId = ++requestSequence
  const mutationRevision = detailMutationRevision
  const hospitalId = props.id
  const userId = props.user.id
  const role = props.user.role
  const status = props.user.status
  const api = props.api
  const initialEnvironmentId = props.initialEnvironmentId
  const isCurrent = () =>
    mounted &&
    requestId === requestSequence &&
    mutationRevision === detailMutationRevision &&
    props.id === hospitalId &&
    props.user.id === userId &&
    props.user.role === role &&
    props.user.status === status &&
    props.api === api &&
    props.initialEnvironmentId === initialEnvironmentId &&
    (requestScope === undefined || requestViewRevision === requestScope)
  const hasVisibleData = hospital.value?.id === hospitalId
  if (!preserveView || !hasVisibleData) state.value = 'loading'
  refreshing.value = preserveView
  errorMessage.value = ''
  poolDetailsCurrent.value = false
  if (busyReadbackStatus.value !== null) busyReadbackStatus.value = 'loading'
  try {
    const result = await api.getHospital(hospitalId)
    if (!isCurrent()) return false
    if (result.id !== hospitalId) throw new Error('医院身份未读回')
    applyHospitalReadback(result)
    if (!isCurrent()) return false
    state.value = 'ready'
    if (pendingShortcutId) {
      await nextTick()
      if (!isCurrent()) return false
      followRequestShortcut()
    } else if (shortcutNotice.value && initialEnvironmentId) {
      updateShortcutNotice(findShortcutEnvironment(initialEnvironmentId))
    }
    return true
  } catch (error) {
    if (!isCurrent()) return false
    if (busyReadbackStatus.value !== null) busyReadbackStatus.value = 'unknown'
    const forbidden = isPermissionError(error)
    const missing = error instanceof ApiError && error.status === 404
    if (forbidden || missing) {
      hospital.value = null
      contractAvailable.value = false
      environments.value = []
      applyFreshness(null)
      if (requestEnvironment.value) closeRequest()
    }
    if (canUseOperatorGuidance.value && initialEnvironmentId) {
      if (forbidden) shortcutNotice.value = '当前账号无权查看原医院，请从目录重新选择。'
      else if (missing) shortcutNotice.value = '当前可见目录中找不到原医院，请从目录重新选择。'
      else shortcutNotice.value = '暂时无法核对原环境的申请状态，请刷新后重试。'
    }
    state.value =
      forbidden ? 'forbidden' : preserveView && hasVisibleData && !missing ? 'ready' : 'error'
    errorMessage.value = safeErrorMessage(error, '医院详情加载失败')
    return false
  } finally {
    if (requestId === requestSequence) {
      refreshing.value = false
      polling.reschedule()
    }
  }
}

function resetRequestShortcut(): void {
  requestViewRevision += 1
  pendingShortcutId = canUseOperatorGuidance.value ? props.initialEnvironmentId : undefined
  shortcutNotice.value = ''
  requestNotice.value = null
  requestEnvironment.value = null
  busyReadbackStatus.value = null
  requestTrigger = null
  copyAttempt += 1
  copyNotice.value = ''
}

watch(
  [() => props.id, () => props.initialEnvironmentId, () => props.user.id, () => props.user.role, () => props.user.status, () => props.api],
  ([id, , owner, role, status, api], [previousId, , previousOwner, previousRole, previousStatus, previousApi]) => {
    if (id !== previousId || owner !== previousOwner || role !== previousRole || status !== previousStatus || api !== previousApi) {
      hospital.value = null
      environments.value = []
      poolDetailsCurrent.value = false
      applyFreshness(null)
    }
    resetRequestShortcut()
    if (mounted) void load()
  },
)

const hasDetailTransition = computed(
  () =>
    hospital.value?.remote_status === 'CONFIGURING' ||
    environments.value.some((environment) =>
      ['CONFIGURING', 'MAINTENANCE'].includes(environment.status),
    ),
)

const detailPollIntervalMs = computed(() =>
  availabilitySummaryNeedsPolling.value ? AVAILABILITY_POLL_INTERVAL_MS : 5_000,
)

const polling = createBoundedPolling({
  isActive: () =>
    (hasDetailTransition.value || availabilityPollBudgetAvailable()) &&
    !refreshing.value,
  intervalMs: () => detailPollIntervalMs.value,
  refresh: async (source) => {
    if (source === 'manual') resetAvailabilityPollBudget()
    else if (!beginAvailabilityPollAttempt()) return false
    return load(true)
  },
})

const freshnessIsStale = computed(() => {
  if (polling.stale.value) return true
  const age = freshnessAgeMs(freshness.value, freshnessReceivedAt.value)
  return Boolean(age !== null && age > detailPollIntervalMs.value * 2)
})

onMounted(() => {
  mounted = true
  resetRequestShortcut()
  void load().finally(() => {
    if (mounted) polling.start()
  })
})

onBeforeUnmount(() => {
  mounted = false
  polling.stop()
  requestTrigger = null
  copyAttempt += 1
})
</script>

<template>
  <section ref="detailSection" class="content-section" aria-labelledby="detail-title">
    <nav class="breadcrumb" aria-label="当前位置">
      <a
        :href="directoryPathWithPreservedSearch()"
        @click.left.exact.prevent="navigateToDirectoryPreservingSearch"
      >医院目录</a>
      <span aria-hidden="true">/</span>
      <span aria-current="page">{{ hospital?.name ?? '医院详情' }}</span>
    </nav>
    <h1 v-if="state !== 'ready'" id="detail-title">医院详情</h1>

    <div
      v-if="canUseOperatorGuidance && shortcutNotice"
      class="notice"
      data-testid="request-shortcut-recovery"
    >
      <p role="status">{{ shortcutNotice }}</p>
      <div class="form-actions">
        <button
          class="secondary-button"
          type="button"
          data-testid="request-shortcut-directory"
          @click="navigateToDirectoryPreservingSearch"
        >
          回目录重新选择
        </button>
        <button
          class="secondary-button"
          type="button"
          data-testid="request-shortcut-history"
          @click="navigate({ name: 'sessions', showHistory: true })"
        >
          查看本人会话历史
        </button>
      </div>
    </div>

    <StatePanel
      v-if="state === 'loading'"
      loading
      :heading-level="2"
      title="正在加载医院详情"
      message="正在读取医院主数据与远程环境信息。"
    />
    <StatePanel
      v-else-if="state === 'forbidden'"
      variant="forbidden"
      title="无权查看该医院"
      message="请联系平台管理员开通医院访问权限。"
      action-label="返回医院目录"
      @retry="navigateToDirectoryPreservingSearch"
    />
    <StatePanel
      v-else-if="state === 'error'"
      title="医院详情加载失败"
      severity="error"
      :message="errorMessage"
      action-label="重试"
      @retry="load"
    />

    <template v-else-if="hospital">
      <div class="section-heading detail-heading">
        <div>
          <div class="hospital-identity">
            <h1 id="detail-title">{{ hospital.name }}</h1>
            <span :class="['status-pill', statusTone(hospital.remote_status)]">
              {{
                hospital.remote_status === 'ENABLED'
                  ? '已接入'
                  : hospital.remote_status === 'CONFIGURING'
                    ? '配置中'
                    : hospital.remote_status === 'PAUSED'
                      ? '已暂停'
                      : '未接入'
              }}
            </span>
          </div>
          <p v-if="user.role === 'ADMIN'" class="muted">
            医院主数据只读，名称和唯一标识由飞书同步结果决定。
          </p>
          <PageRefresh
            :freshness="freshness"
            :received-at="freshnessReceivedAt"
            :stale="freshnessIsStale"
            :refreshing="refreshing"
            :show-data-time="user.role === 'ADMIN'"
            button-test-id="refresh-hospital"
            @refresh="polling.refreshManually"
          />
        </div>
        <div class="detail-heading-actions">
          <a
            :href="helpPath('request-workspace')"
            class="ghost-button"
            data-testid="hospital-manual-link"
            @click.left.exact.prevent="navigate({ name: 'help', chapterId: 'request-workspace' })"
          >
            <svg class="detail-help-icon" viewBox="0 0 24 24" aria-hidden="true">
              <circle cx="12" cy="12" r="9" />
              <path d="M9.75 9.25a2.25 2.25 0 1 1 3.75 1.68c-.9.8-1.5 1.12-1.5 2.32m0 3v.01" />
            </svg>
            查看操作指南
          </a>
          <a
            v-if="canUseOperatorGuidance"
            :href="routePath({ name: 'sessions' })"
            class="secondary-button"
            @click.left.exact.prevent="navigate({ name: 'sessions' })"
          >我的会话</a>
          <button
            v-if="user.role === 'ADMIN'"
            class="primary-button"
            type="button"
            data-testid="manage-hospital-remote-access"
            @click="
              navigate({
                name: 'admin-resources',
                initialHospitalId: hospital.id,
              })
            "
          >
            集中配置远程访问
          </button>
        </div>
      </div>

      <p v-if="errorMessage" class="notice error-notice" role="alert">
        {{ errorMessage }}
      </p>
      <div class="detail-grid">
        <section
          class="panel environment-panel"
          aria-labelledby="environment-title"
        >
          <div class="panel-heading">
            <div>
              <h2 id="environment-title">
                {{ user.role === 'ADMIN' ? '远程环境配置' : '可申请远程环境' }}
              </h2>
            </div>
          </div>

          <p v-if="requestNotice && !hasRequestNoticeCard" class="notice" role="status">
            {{ requestNotice.message }}
          </p>
          <StatePanel
            v-if="!contractAvailable"
            title="远程环境暂时无法读取"
            :heading-level="3"
            message="请刷新后重试。如持续出现，请联系平台管理员。"
            severity="error"
          />
          <StatePanel
            v-else-if="environments.length === 0"
            title="暂无远程环境"
            :heading-level="3"
            :message="user.role === 'ADMIN' ? '可通过页头的集中配置入口添加远程环境。' : '当前没有可查看的远程环境。如需接入，请联系平台管理员。'"
          />
          <div v-else class="environment-list">
            <article
              v-for="environment in environments"
              :key="environment.id"
              class="environment-card"
              :data-environment-id="environment.id"
              :tabindex="initialEnvironmentId === environment.id ? -1 : undefined"
            >
              <div class="environment-overview">
                <div class="environment-overview-title">
                  <div class="card-topline environment-identity">
                    <h3>{{ environment.name }}</h3>
                    <EnvironmentTypeBadge :type="environment.environment_type" />
                    <span :class="['status-pill', statusTone(environment.status)]">
                      {{ statusLabels[environment.status] }}
                    </span>
                    <span
                      v-if="user.role !== 'ADMIN' && (environment.availability_summary ? environment.availability_summary.state !== 'AVAILABLE' : !environment.requestable)"
                      :class="['status-pill', statusTone(environment.availability_summary?.state ?? 'UNKNOWN')]"
                      data-testid="environment-runtime-status"
                    >{{ environmentAvailabilityLabel(environment) }}</span>
                  </div>
                  <div class="environment-meta muted">
                    <WorkspaceAssetCapacity
                      v-if="canUseOperatorGuidance"
                      :environment="environment"
                      :current="poolDetailsCurrent"
                    />
                    <span v-if="!environment.asset_list_enabled">
                      工作空间策略 {{ environment.workspace_policy === 'POOL' ? '共享池' : '固定工作空间' }}
                    </span>
                    <span>
                      文件中转
                      <span data-testid="environment-file-transfer-policy">
                        {{ transferPolicyLabel(environment.file_upload_enabled, environment.file_download_enabled) }}
                      </span>
                    </span>
                    <span v-if="canUseOperatorGuidance" data-testid="workspace-request-guidance">时长 {{ workspaceDurationLabel }}</span>
                  </div>
                </div>
                <div v-if="canUseOperatorGuidance" class="workspace-actions">
                  <button
                    class="primary-button"
                    type="button"
                    :disabled="!canRequest(environment)"
                    @click="openRequest(environment, $event.currentTarget as HTMLElement)"
                  >
                    {{
                      environmentAvailability(environment) === 'available'
                        ? '申请工作空间'
                        : availabilityLabels[environmentAvailability(environment)]
                    }}
                  </button>
                </div>
              </div>
              <p v-if="requestNotice?.environmentId === environment.id" class="notice" role="status">
                {{ requestNotice.message }}
              </p>
              <p
                v-if="user.role !== 'ADMIN' && environment.availability_message"
                class="muted availability-message"
                data-testid="environment-availability-message"
              >
                {{ environment.availability_message }}
              </p>
              <WorkspaceOccupancySummary
                v-if="user.role === 'OPERATOR' && environment.occupancy"
                :environment="environment"
                :pool-details-current="poolDetailsCurrent"
              />
              <div v-if="environment.instructions" class="environment-instructions">
                <h4>使用须知</h4>
                <p class="instructions">{{ environment.instructions }}</p>
              </div>
              <details
                class="environment-connection-details"
                :open="user.role === 'ADMIN' ? true : undefined"
              >
                <summary>连接配置状态</summary>
                <dl class="compact-details">
                  <div>
                    <dt>VPN 厂商</dt>
                    <dd>{{ environment.vpn_vendor || '未配置' }}</dd>
                  </div>
                  <div>
                    <dt>认证方式</dt>
                    <dd>{{ environment.vpn_auth_type || '未配置' }}</dd>
                  </div>
                  <div>
                    <dt>VPN 入口</dt>
                    <dd>{{ configuredLabel(environment.vpn_entry_configured) }}</dd>
                  </div>
                  <div>
                    <dt>堡垒机 URL（仅状态）</dt>
                    <dd>{{ configuredLabel(environment.bastion_configured) }}</dd>
                  </div>
                  <div>
                    <dt>认证凭据</dt>
                    <dd>{{ configuredLabel(environment.credential_configured) }}</dd>
                  </div>
                </dl>
              </details>
              <button
                v-if="user.role === 'ADMIN'"
                class="ghost-button"
                type="button"
                data-testid="edit-exact-hospital-environment"
                @click="
                  navigate({
                    name: 'admin-resources',
                    initialHospitalId: hospital.id,
                    initialEnvironmentId: environment.id,
                  })
                "
              >
                在集中页编辑
              </button>
            </article>
          </div>
        </section>

        <component
          :is="user.role === 'ADMIN' ? 'section' : 'details'"
          class="panel master-data-panel"
          aria-labelledby="master-data-title"
        >
          <h2 v-if="user.role === 'ADMIN'" id="master-data-title">医院主数据</h2>
          <summary v-else id="master-data-title">医院信息</summary>
          <dl class="data-list">
            <template v-if="user.role === 'ADMIN'">
              <div v-for="entry in masterDataIdentifiers" :key="entry.label">
                <dt>{{ entry.label }}</dt>
                <dd class="master-data-identifier">
                  <code v-if="entry.value">{{ entry.value }}</code>
                  <span v-else>未提供</span>
                  <button
                    v-if="entry.value"
                    class="ghost-button compact-button"
                    type="button"
                    :aria-label="`复制${entry.label}`"
                    @click="copyIdentifier(entry.label, entry.value)"
                  >
                    复制
                  </button>
                </dd>
              </div>
            </template>
            <div>
              <dt>源状态</dt>
              <dd><span :class="['status-pill', masterDataStatus.tone]">{{ masterDataStatus.label }}</span></dd>
            </div>
            <div>
              <dt>最近同步</dt>
              <dd>{{ formatDate(hospital.last_synced_at) }}</dd>
            </div>
          </dl>
          <p v-if="user.role === 'ADMIN' && copyNotice" class="muted" role="status">{{ copyNotice }}</p>
        </component>
      </div>

      <WorkspaceRequestModal
        v-if="requestEnvironment"
        :api="api"
        :environment="requestEnvironment"
        :hospital-name="hospital.name"
        :capacity-environment="requestCapacityEnvironment"
        :capacity-current="poolDetailsCurrent && Boolean(requestCapacityEnvironment)"
        :user-id="user.id"
        :busy-readback="busyReadback"
        @acquired="handleAcquired"
        @busy="handleBusy"
        @opened="handleOpened"
        @released="handleReleased"
        @close="closeRequest"
      />
    </template>
  </section>
</template>

<style scoped>
.breadcrumb a {
  color: var(--fe-muted);
  text-decoration: none;
}

.breadcrumb a:hover {
  color: var(--fe-brand);
  text-decoration: underline;
}

.breadcrumb [aria-current='page'] {
  margin: 0;
  color: var(--fe-ink);
  overflow-wrap: anywhere;
}

.detail-heading {
  align-items: flex-start;
}

.detail-heading-actions {
  margin-top: var(--space-1);
}

.detail-help-icon {
  width: 1rem;
  height: 1rem;
  fill: none;
  stroke: currentColor;
  stroke-width: 1.75;
  stroke-linecap: round;
  stroke-linejoin: round;
}

.hospital-identity {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--space-2);
}

.hospital-identity h1 {
  margin: 0;
  overflow-wrap: anywhere;
}

.master-data-panel summary {
  font-weight: 600;
  cursor: pointer;
}

.master-data-panel .data-list dt {
  flex: none;
  white-space: nowrap;
}

.master-data-panel .data-list dd {
  min-width: 0;
  overflow-wrap: anywhere;
}

.master-data-identifier {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: flex-end;
  gap: var(--space-1) var(--space-2);
  min-width: 0;
}

.master-data-identifier code {
  font-family: ui-monospace, 'Cascadia Mono', Consolas, monospace;
  overflow-wrap: anywhere;
}

.environment-panel .environment-list {
  gap: 0;
}

.environment-panel .environment-card {
  border: 0;
  border-top: 1px solid var(--fe-border);
  border-radius: 0;
  box-shadow: none;
  padding: var(--space-5) 0;
}

@media (min-width: 1280px) {
  .detail-grid {
    grid-template-columns: minmax(0, 2fr) minmax(0, 1fr);
    align-items: start;
  }
  .environment-panel,
  .master-data-panel {
    grid-column: auto;
  }
  .master-data-panel {
    position: sticky;
    top: 88px;
  }
}

.environment-overview {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.75rem 1rem;
  margin-bottom: 0.75rem;
}

.environment-overview-title {
  min-width: 0;
  flex: 1 1 14rem;
  overflow-wrap: anywhere;
}

.environment-identity {
  justify-content: flex-start;
  flex-wrap: wrap;
  gap: var(--space-2);
  margin-bottom: var(--space-2);
}

.environment-identity h3 {
  margin: 0;
  overflow-wrap: anywhere;
}

.environment-meta {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: var(--space-1) var(--space-3);
  font-size: var(--text-sm);
}

.environment-meta :deep(p) {
  margin: 0;
}

.environment-overview .workspace-actions {
  max-width: 100%;
  margin-top: 0;
}

.environment-overview .workspace-actions > button {
  width: auto;
  max-width: 100%;
  min-width: 0;
  flex: 0 1 auto;
  white-space: normal;
}

.environment-instructions {
  margin: 0.75rem 0;
}

.environment-instructions h4 {
  margin: 0 0 0.25rem;
}

.environment-instructions .instructions {
  margin: 0;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.environment-connection-details {
  margin-top: 0.75rem;
  border-top: 1px solid var(--fe-border);
  padding-top: 0.5rem;
}

.environment-connection-details summary {
  width: fit-content;
  padding: 0.25rem 0;
  color: var(--fe-muted);
  cursor: pointer;
}
</style>
