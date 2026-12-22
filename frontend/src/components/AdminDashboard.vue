<script setup lang="ts">
/* eslint-disable vue/html-indent, vue/html-closing-bracket-newline, vue/html-self-closing */
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'

import type {
  CurrentUser,
  Hospital,
  LocalUser,
  PlatformApi,
  FileTransferSettings,
} from '@/api/platform'
import { safeErrorMessage } from '@/api/platform'
import { formatApiDateTime, freshnessAgeMs } from '@/dateTime'
import type {
  AdminPlatformApi,
  AdminReleaseRecovery,
  AdminWorkspaceLease,
  AdminWorkspaceLeaseQuery,
  AdminWorkspaceSummary,
} from '@/api/admin'
import type { ApiFreshness } from '@/api/platform'
import { createBoundedPolling } from '@/freshnessPolling'
import { leaseRemaining } from '@/leaseRemaining'
import { leaseStatusLabel } from '@/leaseStatusLabels'
import { navigate } from '@/router'
import { statusTone } from '@/statusTone'
import { createIdempotencyKey } from '@/workspaceFlow'
import StatePanel from './StatePanel.vue'
import DangerConfirmDialog from './DangerConfirmDialog.vue'
import ConfirmationTarget from './ConfirmationTarget.vue'
import PageRefresh from './PageRefresh.vue'
import ActionFeedback from './SessionActionFeedback.vue'
import AccessPagination from './AccessPagination.vue'

type AdminDashboardApi = AdminPlatformApi &
  Pick<PlatformApi, 'listHospitals' | 'listLocalUsers'>

const props = withDefaults(
  defineProps<{
    api: AdminDashboardApi
    user: CurrentUser
    longOccupancyThresholdSeconds?: number
    initialLeaseId?: string
    showTransferSettings?: boolean
  }>(),
  { longOccupancyThresholdSeconds: 4 * 60 * 60, initialLeaseId: undefined },
)

const summary = ref<AdminWorkspaceSummary | null>(null)
const leases = ref<AdminWorkspaceLease[]>([])
const state = ref<'loading' | 'ready' | 'error' | 'forbidden'>('loading')
const errorMessage = ref('')
const selectedLease = ref<AdminWorkspaceLease | null>(null)
const recoveryLease = ref<AdminWorkspaceLease | null>(null)
const recovery = ref<AdminReleaseRecovery | null>(null)
const recoveryLoading = ref(false)
const recoverySubmitting = ref(false)
const recoveryError = ref('')
const recheckNotice = ref('')
type LeaseLookup =
  | { kind: 'idle' | 'loading' | 'empty' }
  | { kind: 'error'; message: string }
  | { kind: 'ready'; lease: AdminWorkspaceLease }
const lookupInput = ref('')
const leaseLookup = ref<LeaseLookup>({ kind: 'idle' })
const lookupRecovery = ref<AdminReleaseRecovery | null>(null)
const lookupRecoveryLoading = ref(false)
const lookupRecoveryError = ref('')
let lookupGeneration = 0
const leaseIdPattern = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/
const releaseReason = ref('')
const releaseConfirmed = ref(false)
const releaseError = ref('')
const releaseSubmitting = ref(false)
const forceReleaseInFlight = ref(false)
const actionNotice = ref('')
const leaseActionNotice = ref<{ leaseId: string; message: string } | null>(null)
const leaseActionOnPage = computed(() =>
  leases.value.some((lease) => lease.lease_id === leaseActionNotice.value?.leaseId),
)
const locatedLeaseOnPage = computed(() => {
  const result = leaseLookup.value
  return result.kind === 'ready' && leases.value.some((lease) => lease.lease_id === result.lease.lease_id)
})
const refreshing = ref(false)
const requestInFlight = ref(false)
const filterError = ref('')
const selectedHospitalId = ref('')
const selectedUserId = ref('')
const startedFrom = ref('')
const startedTo = ref('')
const leaseSort = ref<NonNullable<AdminWorkspaceLeaseQuery['sort']> | ''>('')
const appliedLeaseSort = ref<AdminWorkspaceLeaseQuery['sort']>()
const hospitals = ref<Hospital[]>([])
const users = ref<LocalUser[]>([])
const filterOptionsLoading = ref(false)
const filterOptionsError = ref('')
const transferSettings = ref<FileTransferSettings | null>(null)
const transferSettingsLoading = ref(false)
const transferSettingsSaving = ref(false)
const transferSettingsError = ref('')
let filterOptionsLoaded = false
let filterOptionsRequest: Promise<void> | null = null
let pendingPopState = false
const pageSize = 20
const offset = ref(0)
const total = ref(0)
const dialog = ref<HTMLElement | null>(null)
const releaseReasonInput = ref<HTMLTextAreaElement | null>(null)
const recoveryDialog = ref<HTMLElement | null>(null)
const dashboardHeading = ref<HTMLElement | null>(null)
const activeLeasePanel = ref<HTMLElement | null>(null)
const leaseLookupHeading = ref<HTMLElement | null>(null)
const transferSettingsHeading = ref<HTMLElement | null>(null)
const transferConfirm = ref<InstanceType<typeof DangerConfirmDialog> | null>(null)
const removeGuestConfirm = ref<InstanceType<typeof DangerConfirmDialog> | null>(null)
const transferPanelOpen = ref(props.showTransferSettings === true)
const transferNotice = ref('')
let transferWriteGeneration = 0
let returnFocus: HTMLElement | null = null
let recoveryReturnFocus: HTMLElement | null = null
const freshness = ref<ApiFreshness | null>(null)
const freshnessReceivedAt = ref<number | null>(null)
const leaseClock = ref(Date.now())
let leaseClockTimer: number | undefined
const remainingByLease = computed(() => new Map(leases.value.map((lease) => [
  lease.lease_id,
  lease.expected_end_at && lease.status !== 'RELEASING'
    ? leaseRemaining(lease.expected_end_at, freshness.value, freshnessReceivedAt.value, leaseClock.value)
    : null,
])))
let mutationRevision = 0
let activeLoadCount = 0
let transferReadGeneration = 0

async function loadTransferSettings(): Promise<void> {
  if (props.user.role !== 'ADMIN' || !props.api.getFileTransferSettings || transferSettingsSaving.value) return
  const generation = ++transferReadGeneration
  transferSettingsLoading.value = true
  transferSettingsError.value = ''
  try {
    const settings = await props.api.getFileTransferSettings()
    if (generation === transferReadGeneration) transferSettings.value = settings
  } catch (error) {
    if (generation !== transferReadGeneration) return
    transferSettings.value = null
    transferSettingsError.value = safeErrorMessage(
      error,
      '文件中转状态暂时无法读取。',
    )
  } finally {
    if (generation === transferReadGeneration) transferSettingsLoading.value = false
  }
}

async function toggleTransferKillSwitch(): Promise<void> {
  const api = props.api
  const { id, role, status } = props.user
  const baseline = transferSettings.value
  if (!api.updateFileTransferSettings || !baseline?.state_available || transferSettingsSaving.value ||
      transferSettingsLoading.value) return
  const next = !baseline.kill_switch_enabled
  if (next) {
    const confirmed = await transferConfirm.value?.confirm({
      title: '关闭文件中转',
      target: '全平台文件中转',
      message: '开启紧急开关后，平台会取消活动传输并阻断新传输。远程桌面仍可使用。',
      confirmLabel: '确认开启紧急开关',
    })
    if (!confirmed || api !== props.api || id !== props.user.id || role !== props.user.role ||
        status !== props.user.status || transferSettingsSaving.value) return
    if (transferSettingsLoading.value || baseline !== transferSettings.value) {
      transferSettingsError.value = '文件中转状态正在刷新或已变化，请核对后重新确认。'
      return
    }
  }
  const generation = ++transferWriteGeneration
  const isCurrent = () => generation === transferWriteGeneration && api === props.api &&
    id === props.user.id && role === props.user.role && status === props.user.status
  transferSettingsSaving.value = true
  transferSettingsError.value = ''
  transferNotice.value = ''
  try {
    const settings = await api.updateFileTransferSettings({
      kill_switch_enabled: next,
    })
    if (!isCurrent()) return
    transferSettings.value = settings
    transferNotice.value = next
      ? '文件中转紧急开关已开启，活动传输已取消。'
      : '文件中转紧急开关已关闭，新传输可以按租约策略恢复。'
  } catch (error) {
    if (!isCurrent()) return
    transferSettingsError.value = safeErrorMessage(
      error,
      '文件中转紧急开关更新失败。',
    )
  } finally {
    if (isCurrent()) transferSettingsSaving.value = false
  }
}

const longLeases = computed(() =>
  leases.value.filter(
    (lease) =>
      lease.current_occupancy &&
      lease.occupied_seconds >= props.longOccupancyThresholdSeconds,
  ),
)

function formatDate(value: string | null): string {
  return value ? formatApiDateTime(value) : '暂无'
}

function formatDuration(seconds: number): string {
  const minutes = Math.floor(seconds / 60)
  if (minutes < 60) return `${minutes} 分钟`
  const hours = Math.floor(minutes / 60)
  const remainder = minutes % 60
  return remainder ? `${hours} 小时 ${remainder} 分钟` : `${hours} 小时`
}

function snapshotLabel(
  stateValue: NonNullable<AdminWorkspaceLease['proxmox']>['state'],
): string {
  return {
    FRESH: '正常',
    STALE: '已过期',
    MISSING: '未取得',
    ERROR: '失败',
  }[stateValue]
}

function recoveryStatusLabel(
  status: AdminReleaseRecovery['release_delivery_status'],
): string {
  const labels: Record<string, string> = {
    FAILED: '撤销失败',
    REVOKE_PENDING: '撤销重试中',
    WAITING_FOR_DISCONNECT: '等待远程桌面断开',
    READY_TO_COMPLETE: '等待完成释放',
  }
  return labels[status ?? ''] ?? '状态待确认'
}

function recoveryBlockerLabel(
  blocker: AdminReleaseRecovery['blocker_reason'],
): string {
  const labels: Record<string, string> = {
    REVOKE_DEAD_LETTER: '需要管理员重试撤销',
    REVOKE_PENDING: '等待系统处理撤销任务',
    REVOKE_NOT_QUEUED: '等待服务端建立撤销任务',
    ACTIVE_SESSION: '尚未确认远程会话已断开',
    COLLABORATION_CLOSE_PENDING: '等待协作桌面关闭确认',
    COLLABORATION_FINALIZING: '已收到协作关闭确认，等待系统完成释放',
    EXTERNAL_SESSION_FACT: '仍有外部会话事实',
  }
  return labels[blocker ?? ''] ?? '无阻断原因'
}

function resetLeaseLookup(): void {
  lookupGeneration += 1
  leaseLookup.value = { kind: 'idle' }
  lookupRecovery.value = null
  lookupRecoveryLoading.value = false
  lookupRecoveryError.value = ''
}

watch(
  [
    lookupInput,
    () => props.user.id,
    () => props.user.role,
    () => props.user.status,
  ],
  resetLeaseLookup,
  { flush: 'sync' },
)

async function findLease(readRecovery = false): Promise<void> {
  resetLeaseLookup()
  if (props.user.role !== 'ADMIN') return
  const leaseId = lookupInput.value.trim().toLowerCase()
  if (!leaseIdPattern.test(leaseId)) {
    leaseLookup.value = { kind: 'error', message: '请输入有效的租约 UUID。' }
    return
  }

  const generation = lookupGeneration
  leaseLookup.value = { kind: 'loading' }
  try {
    const page = await props.api.listAdminWorkspaceLeases({
      lease_id: leaseId,
      current_only: false,
      offset: 0,
      limit: 1,
    })
    if (generation !== lookupGeneration) return
    if (Array.isArray(page?.items)) {
      if (page.total === 0 && page.items.length === 0) {
        leaseLookup.value = { kind: 'empty' }
        return
      }
      const lease = page.items[0]
      if (
        page.total === 1 &&
        page.items.length === 1 &&
        lease?.lease_id === leaseId
      ) {
        leaseLookup.value = { kind: 'ready', lease }
        if (readRecovery) void readLookupRecovery()
        return
      }
    }
    leaseLookup.value = {
      kind: 'error',
      message: '查询结果与租约编号不一致，请重新查询。',
    }
  } catch (error) {
    if (generation === lookupGeneration) {
      leaseLookup.value = {
        kind: 'error',
        message: safeErrorMessage(error, '租约查询失败，请重试。'),
      }
    }
  }
}

function applyLeaseTarget(): void {
  lookupInput.value = props.initialLeaseId ?? ''
  if (props.initialLeaseId !== undefined) {
    void findLease(true)
  } else {
    resetLeaseLookup()
  }
}

async function readLookupRecovery(): Promise<void> {
  const result = leaseLookup.value
  if (
    props.user.role !== 'ADMIN' ||
    result.kind !== 'ready' ||
    !props.api.getReleaseRecovery ||
    lookupRecoveryLoading.value
  ) {
    return
  }
  const generation = lookupGeneration
  lookupRecovery.value = null
  lookupRecoveryError.value = ''
  lookupRecoveryLoading.value = true
  try {
    const data = await props.api.getReleaseRecovery(result.lease.lease_id)
    if (generation === lookupGeneration) lookupRecovery.value = data
  } catch (error) {
    if (generation === lookupGeneration) {
      lookupRecoveryError.value = safeErrorMessage(
        error,
        '释放诊断读取失败。',
      )
    }
  } finally {
    if (generation === lookupGeneration) lookupRecoveryLoading.value = false
  }
}

function openLeaseAudit(): void {
  const result = leaseLookup.value
  if (props.user.role === 'ADMIN' && result.kind === 'ready') {
    navigate({ name: 'admin-audit', leaseObjectId: result.lease.lease_id })
  }
}

function openLeaseTimeline(leaseId: string): void {
  if (props.user.role === 'ADMIN') navigate({ name: 'admin-audit', leaseTimelineId: leaseId })
}

function readUrlState(): void {
  if (typeof window === 'undefined') return
  const params = new URLSearchParams(window.location.search)
  selectedHospitalId.value = params.get('hospital_id') ?? ''
  selectedUserId.value = params.get('user_id') ?? ''
  startedFrom.value = params.get('started_from') ?? ''
  startedTo.value = params.get('started_to') ?? ''
  const sort = params.get('sort')
  leaseSort.value = sort === 'due_asc' || sort === 'due_desc' ? sort : ''
  appliedLeaseSort.value = leaseSort.value || undefined
  const parsedOffset = Number.parseInt(params.get('offset') ?? '0', 10)
  offset.value =
    Number.isFinite(parsedOffset) && parsedOffset >= 0 ? parsedOffset : 0
}

function dashboardSearchParams(nextOffset: number): URLSearchParams {
  const params = new URLSearchParams()
  const values: Record<string, string> = {
    hospital_id: selectedHospitalId.value,
    user_id: selectedUserId.value,
    started_from: startedFrom.value,
    started_to: startedTo.value,
    sort: appliedLeaseSort.value ?? '',
  }
  Object.entries(values).forEach(([key, value]) => {
    if (value) params.set(key, value)
  })
  if (nextOffset > 0) params.set('offset', String(nextOffset))
  const current = new URLSearchParams(window.location.search)
  const leaseId = current.get('lease_id')
  if (leaseId) params.set('lease_id', leaseId)
  else if (current.get('section') === 'transfer') params.set('section', 'transfer')
  return params
}

function replaceUrlState(nextOffset: number): void {
  if (typeof window === 'undefined') return
  const params = dashboardSearchParams(nextOffset)
  const search = params.toString()
  window.history.replaceState(
    {},
    '',
    `${window.location.pathname}${search ? `?${search}` : ''}`,
  )
}

function sanitizeControlledSelections(): void {
  let changed = false
  if (
    selectedHospitalId.value &&
    !hospitals.value.some(
      (hospital) => hospital.id === selectedHospitalId.value,
    )
  ) {
    selectedHospitalId.value = ''
    changed = true
  }
  if (
    selectedUserId.value &&
    !users.value.some((localUser) => localUser.id === selectedUserId.value)
  ) {
    selectedUserId.value = ''
    changed = true
  }
  if (changed) replaceUrlState(offset.value)
}

function sanitizeUrlDateRange(): void {
  const fromTimestamp = startedFrom.value
    ? new Date(startedFrom.value).getTime()
    : undefined
  const toTimestamp = startedTo.value
    ? new Date(startedTo.value).getTime()
    : undefined
  const invalidFrom =
    startedFrom.value !== '' &&
    (fromTimestamp === undefined || Number.isNaN(fromTimestamp))
  const invalidTo =
    startedTo.value !== '' &&
    (toTimestamp === undefined || Number.isNaN(toTimestamp))
  if (
    !invalidFrom &&
    !invalidTo &&
    (fromTimestamp === undefined ||
      toTimestamp === undefined ||
      (Number.isFinite(fromTimestamp) &&
        Number.isFinite(toTimestamp) &&
        toTimestamp >= fromTimestamp))
  ) {
    return
  }
  startedFrom.value = ''
  startedTo.value = ''
  filterError.value =
    invalidFrom || invalidTo
      ? 'URL 时间筛选格式无效，已清除时间筛选。'
      : 'URL 日期范围无效，已清除时间筛选。'
  replaceUrlState(offset.value)
}

function writeUrlState(nextOffset: number): void {
  if (typeof window === 'undefined') return
  const params = dashboardSearchParams(nextOffset)
  const search = params.toString()
  window.history.pushState(
    {},
    '',
    `${window.location.pathname}${search ? `?${search}` : ''}`,
  )
}

function validateFilters(): boolean {
  const fromTimestamp = startedFrom.value
    ? new Date(startedFrom.value).getTime()
    : undefined
  const toTimestamp = startedTo.value
    ? new Date(startedTo.value).getTime()
    : undefined
  if (
    (fromTimestamp !== undefined && Number.isNaN(fromTimestamp)) ||
    (toTimestamp !== undefined && Number.isNaN(toTimestamp))
  ) {
    filterError.value = '时间筛选格式无效。'
    return false
  }
  if (
    fromTimestamp !== undefined &&
    toTimestamp !== undefined &&
    toTimestamp < fromTimestamp
  ) {
    filterError.value = '结束时间不能早于开始时间。'
    return false
  }
  filterError.value = ''
  return true
}

function asIsoDateTime(value: string): string | undefined {
  if (!value) return undefined
  const parsed = new Date(value)
  return Number.isNaN(parsed.getTime()) ? undefined : parsed.toISOString()
}

function leaseQuery(requestedOffset: number): AdminWorkspaceLeaseQuery {
  const query: AdminWorkspaceLeaseQuery = {
    current_only: true,
    offset: requestedOffset,
    limit: pageSize,
  }
  if (selectedHospitalId.value) query.hospital_id = selectedHospitalId.value
  if (selectedUserId.value) query.user_id = selectedUserId.value
  const from = asIsoDateTime(startedFrom.value)
  const to = asIsoDateTime(startedTo.value)
  if (from) query.started_from = from
  if (to) query.started_to = to
  if (appliedLeaseSort.value) query.sort = appliedLeaseSort.value
  return query
}

async function loadFilterOptions(): Promise<void> {
  if (filterOptionsLoaded) return
  if (filterOptionsRequest) return filterOptionsRequest
  filterOptionsLoading.value = true
  filterOptionsError.value = ''
  filterOptionsRequest = Promise.all([
    props.api.listHospitals({ offset: 0, limit: 100 }),
    props.api.listLocalUsers(),
  ])
    .then(([hospitalPage, localUsers]) => {
      hospitals.value = hospitalPage.items
      users.value = localUsers
      sanitizeControlledSelections()
      filterOptionsLoaded = true
    })
    .catch((error) => {
      filterOptionsError.value = safeErrorMessage(error, '筛选选项加载失败')
      // Without the controlled option lists, never submit arbitrary URL IDs.
      if (selectedHospitalId.value || selectedUserId.value) {
        selectedHospitalId.value = ''
        selectedUserId.value = ''
        replaceUrlState(offset.value)
      }
    })
    .finally(() => {
      filterOptionsLoading.value = false
      filterOptionsRequest = null
    })
  return filterOptionsRequest
}

async function load(
  requestedOffset = offset.value,
  allowDuringForceRelease = false,
  source: 'manual' | 'auto' = 'manual',
): Promise<boolean> {
  void source
  if (props.user.role !== 'ADMIN') {
    state.value = 'forbidden'
    return false
  }
  if (
    (requestInFlight.value && !allowDuringForceRelease) ||
    (forceReleaseInFlight.value && !allowDuringForceRelease)
  )
    return false
  const requestRevision = mutationRevision
  activeLoadCount += 1
  requestInFlight.value = true
  const hasVisibleData = summary.value !== null || leases.value.length > 0
  if (!hasVisibleData) state.value = 'loading'
  else refreshing.value = true
  errorMessage.value = ''
  try {
    await loadFilterOptions()
    // Popstate can replace URL values after options were initially cached.
    // Re-validate on every load so hand-edited history cannot inject IDs.
    sanitizeControlledSelections()
    sanitizeUrlDateRange()
    const [nextSummary, leasePage] = await Promise.all([
      props.api.getAdminWorkspaceSummary(),
      props.api.listAdminWorkspaceLeases(leaseQuery(requestedOffset)),
    ])
    if (requestRevision !== mutationRevision) return false
    summary.value = nextSummary
    leases.value = leasePage.items
    offset.value = leasePage.offset
    total.value = leasePage.total
    freshness.value = leasePage.freshness ?? nextSummary.freshness ?? null
    freshnessReceivedAt.value = freshness.value ? Date.now() : null
    state.value = 'ready'
    return true
  } catch (error) {
    const message = safeErrorMessage(error, '看板加载失败')
    if (!hasVisibleData) {
      state.value = 'error'
      errorMessage.value = message
    } else {
      actionNotice.value = message
    }
    return false
  } finally {
    refreshing.value = false
    activeLoadCount -= 1
    if (activeLoadCount === 0) {
      requestInFlight.value = false
      polling.reschedule()
    }
    if (pendingPopState) {
      pendingPopState = false
      readUrlState()
      void load(offset.value, false, 'manual')
    }
  }
}

function markMutationStarted(): void {
  mutationRevision += 1
}

const hasActiveDashboardState = computed(
  () =>
    Boolean(summary.value?.active_lease_count) ||
    leases.value.some((lease) =>
      ['LEASED', 'IN_USE', 'DISCONNECTED', 'RELEASING'].includes(lease.status),
    ),
)

const dashboardIntervalMs = computed(() =>
  leases.value.some((lease) => lease.status === 'IN_USE') ? 15_000 : 5_000,
)

const polling = createBoundedPolling({
  isActive: () =>
    hasActiveDashboardState.value &&
    !requestInFlight.value &&
    !forceReleaseInFlight.value &&
    !recoverySubmitting.value &&
    !releaseSubmitting.value,
  intervalMs: () => dashboardIntervalMs.value,
  refresh: async () => load(offset.value, false, 'auto'),
})

const freshnessIsStale = computed(() => {
  if (polling.stale.value) return true
  const age = freshnessAgeMs(freshness.value, freshnessReceivedAt.value)
  return Boolean(age !== null && age > dashboardIntervalMs.value * 2)
})

function handlePopState(): void {
  if (window.location.pathname.replace(/\/+$/, '') !== '/admin/workspaces') {
    resetLeaseLookup()
    return
  }
  if (props.initialLeaseId === undefined) resetLeaseLookup()
  if (requestInFlight.value) {
    pendingPopState = true
    return
  }
  readUrlState()
  void load(offset.value)
}

function changePage(next: number) {
  if (requestInFlight.value || forceReleaseInFlight.value) return
  if (next < 0 || next > 100_000 || next >= total.value || next === offset.value) return
  writeUrlState(next)
  void load(next)
}

async function pollReleasingLease(leaseId: string): Promise<void> {
  for (let attempt = 0; attempt < 5; attempt += 1) {
    const page = await props.api.listAdminWorkspaceLeases({
      ...leaseQuery(offset.value),
    })
    leases.value = page.items
    total.value = page.total
    const current = page.items.find((item) => item.lease_id === leaseId)
    if (!current || current.status !== 'RELEASING') return
    await new Promise((resolve) => window.setTimeout(resolve, 200))
  }
  leaseActionNotice.value = {
    leaseId,
    message: '强制释放仍在等待远程桌面断开，请稍后刷新。在完成前请勿重复提交。',
  }
}

function applyFilters(): void {
  if (requestInFlight.value || forceReleaseInFlight.value) return
  if (!validateFilters()) return
  appliedLeaseSort.value = leaseSort.value || undefined
  writeUrlState(0)
  void load(0)
}

function clearFilters(): void {
  if (requestInFlight.value || forceReleaseInFlight.value) return
  selectedHospitalId.value = ''
  selectedUserId.value = ''
  startedFrom.value = ''
  startedTo.value = ''
  leaseSort.value = ''
  appliedLeaseSort.value = undefined
  filterError.value = ''
  writeUrlState(0)
  void load(0)
}

async function removeGuest(lease: AdminWorkspaceLease) {
  const guest = lease.collaboration_guest
  if (!guest || !props.api.removeCollaborationGuest || forceReleaseInFlight.value) return
  const actor = props.user.id
  const api = props.api
  const stillAdmin = () => mounted && props.user.id === actor && props.user.role === 'ADMIN'
    && props.user.status === 'ACTIVE' && props.api === api
  const confirmed = await removeGuestConfirm.value?.confirm({
    title: '移除协作者',
    target: `${lease.hospital_name} · ${lease.remote_environment_name}`,
    message: `将撤销「${guest.display_name}」的本次协作权限，并中断其文件传输。「${lease.user_name}」的租约将保留。`,
    confirmLabel: '确认移除',
  })
  if (!confirmed || !stillAdmin() || forceReleaseInFlight.value) return
  const leaseId = lease.lease_id
  const current = leases.value.find(item => item.lease_id === leaseId)
  if (current?.collaboration_guest?.collaboration_id !== guest.collaboration_id) {
    leaseActionNotice.value = { leaseId, message: '协作对象已变化，请核对最新状态。' }
    return
  }
  forceReleaseInFlight.value = true
  markMutationStarted()
  leaseActionNotice.value = null
  try {
    await props.api.removeCollaborationGuest(leaseId, guest.collaboration_id)
    if (!stillAdmin()) return
    current.collaboration_guest = null
    leaseActionNotice.value = { leaseId, message: '已撤销本次协作权限，发起人的租约保留。' }
  } catch (error) {
    if (!stillAdmin()) return
    leaseActionNotice.value = { leaseId, message: safeErrorMessage(error, '无法确认移除结果，请刷新核对。') }
  } finally {
    if (stillAdmin() && await load(offset.value, true)) polling.markFresh()
    forceReleaseInFlight.value = false
    if (stillAdmin()) {
      polling.reschedule()
      await nextTick()
      activeLeasePanel.value?.querySelector<HTMLElement>('[data-testid="lease-action-feedback"]')?.focus()
    }
  }
}

async function beginForceRelease(lease: AdminWorkspaceLease) {
  if (lease.status === 'RELEASING' || forceReleaseInFlight.value) return
  returnFocus = document.activeElement as HTMLElement | null
  selectedLease.value = lease
  releaseReason.value = ''
  releaseConfirmed.value = false
  releaseError.value = ''
  await nextTick()
  releaseReasonInput.value?.focus()
}

async function cancelForceRelease() {
  if (releaseSubmitting.value) return
  selectedLease.value = null
  await nextTick()
  returnFocus?.focus()
  returnFocus = null
}

async function openReleaseRecovery(lease: AdminWorkspaceLease): Promise<void> {
  if (!props.api.getReleaseRecovery || recoveryLoading.value) return
  recoveryReturnFocus = document.activeElement as HTMLElement | null
  recoveryLease.value = lease
  recheckNotice.value = ''
  recovery.value = null
  recoveryError.value = ''
  recoveryLoading.value = true
  await nextTick()
  try {
    recovery.value = await props.api.getReleaseRecovery(lease.lease_id)
  } catch (error) {
    recoveryError.value = safeErrorMessage(error, '释放诊断读取失败')
  } finally {
    recoveryLoading.value = false
    await nextTick()
    recoveryDialog.value?.querySelector<HTMLElement>('button')?.focus()
  }
}

function closeReleaseRecovery(): void {
  if (recoverySubmitting.value) return
  recoveryLease.value = null
  recovery.value = null
  recoveryError.value = ''
  void nextTick(() => {
    recoveryReturnFocus?.focus()
    recoveryReturnFocus = null
  })
}

async function recheckReleaseRecovery(): Promise<void> {
  const lease = recoveryLease.value
  if (!lease || recoverySubmitting.value || !props.api.recheckReleaseRecovery ||
      recovery.value?.blocker_reason !== 'COLLABORATION_CLOSE_PENDING') return
  recoverySubmitting.value = true
  recheckNotice.value = ''
  try {
    recovery.value = await props.api.recheckReleaseRecovery(lease.lease_id)
    if (recovery.value.blocker_reason === 'COLLABORATION_CLOSE_PENDING') {
      recheckNotice.value = '尚未收到关闭确认，资产仍保留。请稍后查看，持续未恢复时联系平台维护人员。'
    }
  } catch (error) {
    recheckNotice.value = safeErrorMessage(error, '复核未完成，请重新查看释放状态。')
  } finally {
    recoverySubmitting.value = false
    await nextTick()
    recoveryDialog.value?.querySelector<HTMLElement>('button')?.focus()
  }
}

async function retryReleaseRecovery(): Promise<void> {
  const lease = recoveryLease.value
  if (
    !lease ||
    !recovery.value ||
    recoverySubmitting.value ||
    !props.api.retryReleaseRecovery ||
    recovery.value.blocker_reason !== 'REVOKE_DEAD_LETTER'
  ) {
    return
  }
  recoverySubmitting.value = true
  markMutationStarted()
  recoveryError.value = ''
  try {
    recovery.value = await props.api.retryReleaseRecovery(lease.lease_id, {
      idempotency_key: createIdempotencyKey('release-recovery'),
    })
    if (await load(offset.value, true)) polling.markFresh()
    leaseActionNotice.value = {
      leaseId: lease.lease_id,
      message: '释放撤销重试已提交，请等待系统处理。',
    }
  } catch (error) {
    recoveryError.value = safeErrorMessage(error, '释放撤销重试失败')
  } finally {
    recoverySubmitting.value = false
    polling.reschedule()
  }
}

function handleDialogKeydown(event: KeyboardEvent) {
  if (event.key === 'Escape') {
    event.preventDefault()
    void cancelForceRelease()
    return
  }
  if (event.key !== 'Tab' || !dialog.value) return
  const controls = Array.from(
    dialog.value.querySelectorAll<HTMLElement>(
      'button:not([disabled]), input:not([disabled]), textarea:not([disabled])',
    ),
  )
  if (!controls.length) return
  const first = controls[0]
  const last = controls[controls.length - 1]
  if (event.shiftKey && document.activeElement === first) {
    event.preventDefault()
    last.focus()
  } else if (!event.shiftKey && document.activeElement === last) {
    event.preventDefault()
    first.focus()
  }
}

function handleRecoveryDialogKeydown(event: KeyboardEvent): void {
  if (event.key === 'Escape') {
    event.preventDefault()
    closeReleaseRecovery()
    return
  }
  if (event.key !== 'Tab' || !recoveryDialog.value) return
  const controls = Array.from(
    recoveryDialog.value.querySelectorAll<HTMLElement>(
      'button:not([disabled]), input:not([disabled]), textarea:not([disabled]), select:not([disabled])',
    ),
  )
  if (!controls.length) return
  const first = controls[0]
  const last = controls[controls.length - 1]
  if (event.shiftKey && document.activeElement === first) {
    event.preventDefault()
    last.focus()
  } else if (!event.shiftKey && document.activeElement === last) {
    event.preventDefault()
    first.focus()
  }
}

async function submitForceRelease() {
  const lease = selectedLease.value
  if (!lease || forceReleaseInFlight.value) return
  const reason = releaseReason.value.trim()
  if (!reason || !releaseConfirmed.value) {
    releaseError.value = '必须填写原因并确认影响后才能强制释放。'
    return
  }
  releaseSubmitting.value = true
  forceReleaseInFlight.value = true
  markMutationStarted()
  releaseError.value = ''
  actionNotice.value = ''
  leaseActionNotice.value = null
  try {
    const released = await props.api.forceReleaseLease(lease.lease_id, {
      reason,
      confirmed: true,
    })
    selectedLease.value = null
    if (await load(offset.value, true)) polling.markFresh()
    const releaseStatus =
      typeof released === 'object' && released !== null && 'status' in released
        ? released.status
        : undefined
    leaseActionNotice.value = {
      leaseId: lease.lease_id,
      message: releaseStatus === 'RELEASING'
        ? '强制释放已提交，系统正在等待远程桌面断开；请稍后刷新状态。'
        : '工作空间已进入强制释放流程。',
    }
    const current = leases.value.find(
      (item) => item.lease_id === lease.lease_id,
    )
    if (current?.status === 'RELEASING') {
      await pollReleasingLease(lease.lease_id)
    }
    await nextTick()
    const feedback = activeLeasePanel.value?.querySelector<HTMLElement>('[data-testid="lease-action-feedback"]')
    if (feedback) feedback.focus()
    else dashboardHeading.value?.focus()
    returnFocus = null
  } catch (error) {
    releaseError.value = safeErrorMessage(error, '强制释放失败')
  } finally {
    releaseSubmitting.value = false
    forceReleaseInFlight.value = false
    polling.reschedule()
  }
}

let mounted = false

watch(
  () => props.initialLeaseId,
  () => {
    if (mounted) applyLeaseTarget()
  },
  { flush: 'sync' },
)

watch(() => props.showTransferSettings, (show) => {
  if (!show) return
  transferPanelOpen.value = true
  if (mounted && !transferSettingsSaving.value) void loadTransferSettings()
})

watch(
  [() => props.api, () => props.user.id, () => props.user.role, () => props.user.status],
  () => {
    transferConfirm.value?.cancel()
    removeGuestConfirm.value?.cancel()
    transferWriteGeneration += 1
    transferReadGeneration += 1
    transferSettings.value = null
    transferSettingsLoading.value = false
    transferSettingsSaving.value = false
    transferNotice.value = ''
    leaseActionNotice.value = null
    if (mounted) {
      if (props.initialLeaseId !== undefined) applyLeaseTarget()
      void loadTransferSettings()
    }
  },
  { flush: 'sync' },
)

watch(
  [() => props.initialLeaseId, () => props.showTransferSettings, leaseLookupHeading, transferSettingsHeading],
  ([leaseId, showTransferSettings]) => {
    if (leaseId !== undefined) leaseLookupHeading.value?.focus()
    else if (showTransferSettings) transferSettingsHeading.value?.focus()
  },
  { flush: 'post' },
)

onMounted(() => {
  mounted = true
  leaseClockTimer = window.setInterval(() => { leaseClock.value = Date.now() }, 15_000)
  readUrlState()
  if (props.initialLeaseId !== undefined) applyLeaseTarget()
  void loadTransferSettings()
  void load(offset.value).finally(() => {
    if (mounted) polling.start()
  })
  window.addEventListener('popstate', handlePopState)
})
onBeforeUnmount(() => {
  mounted = false
  window.clearInterval(leaseClockTimer)
  lookupGeneration += 1
  transferReadGeneration += 1
  transferWriteGeneration += 1
  polling.stop()
  window.removeEventListener('popstate', handlePopState)
})
</script>

<template>
  <section
    class="content-section"
    aria-labelledby="admin-dashboard-title"
  >
    <div class="section-heading dashboard-heading">
      <div>
        <h1 id="admin-dashboard-title" ref="dashboardHeading" tabindex="-1">会话与占用</h1>
        <PageRefresh
          v-if="user.role === 'ADMIN' && state === 'ready'"
          data-testid="dashboard-freshness"
          :freshness="freshness"
          :received-at="freshnessReceivedAt"
          :stale="freshnessIsStale"
          :refreshing="refreshing"
          :disabled="requestInFlight || forceReleaseInFlight"
          show-data-time
          @refresh="polling.refreshManually"
        />
      </div>
      <div v-if="user.role === 'ADMIN' && state === 'ready'" class="dashboard-header-actions">
        <button
          v-if="api.getFileTransferSettings || showTransferSettings"
          class="ghost-button"
          type="button"
          aria-controls="dashboard-transfer-settings"
          :aria-expanded="transferPanelOpen"
          @click="transferPanelOpen = !transferPanelOpen"
        >
          文件中转 · {{ !transferSettings?.state_available ? '待确认' : transferSettings.kill_switch_enabled ? '已紧急关闭' : '正常' }}
        </button>
      </div>
    </div>

    <StatePanel
      v-if="user.role !== 'ADMIN' || state === 'forbidden'"
      variant="forbidden"
      :heading-level="3"
      title="无权查看管理员看板"
      message="请联系平台管理员开通看板权限。"
    />
    <StatePanel
      v-else-if="state === 'loading'"
      variant="loading"
      :heading-level="3"
      title="正在加载工作空间看板"
      message="正在读取工作空间和外部状态快照。"
    />
    <StatePanel
      v-else-if="state === 'error'"
      variant="error"
      :heading-level="3"
      title="管理员看板加载失败"
      :message="errorMessage"
      action-label="重试"
      @retry="load"
    />
    <template v-else>
    <DangerConfirmDialog ref="transferConfirm" />
    <DangerConfirmDialog ref="removeGuestConfirm" />
    <section
      v-if="api.getFileTransferSettings || showTransferSettings"
      v-show="transferPanelOpen"
      id="dashboard-transfer-settings"
      class="panel transfer-settings-panel"
      aria-labelledby="transfer-settings-title"
      data-testid="file-transfer-settings"
    >
      <div class="panel-heading">
        <div>
          <h2 id="transfer-settings-title" ref="transferSettingsHeading" tabindex="-1">文件中转紧急开关</h2>
          <p class="muted">
            仅影响文件传输，不会关闭现有 RDP；开启后会取消活动传输并阻断新传输。
          </p>
        </div>
        <button
          class="secondary-button"
          type="button"
          :disabled="
            transferSettingsLoading ||
            transferSettingsSaving ||
            !transferSettings?.state_available
          "
          @click="loadTransferSettings"
        >
          {{ transferSettingsLoading ? '读取中…' : '刷新状态' }}
        </button>
      </div>
      <ActionFeedback
        :notice="transferNotice"
        :error="transferSettingsError"
        @dismiss="transferSettingsError = ''"
      />
      <template v-if="transferSettings">
        <div class="transfer-settings-summary">
          <span
            :class="[
              'status-pill',
              transferSettings.kill_switch_enabled
                ? 'status-error'
                : 'status-enabled',
            ]"
          >
            {{ transferSettings.kill_switch_enabled ? '已停止传输' : '正常' }}
          </span>
          <span class="source-state">
            活动传输 {{ transferSettings.active_transfer_count }} 个
          </span>
          <span class="source-state">
            最后修改：{{ transferSettings.updated_by_name }} ·
            {{ formatDate(transferSettings.updated_at) }}
          </span>
        </div>
        <button
          v-if="api.updateFileTransferSettings"
          class="secondary-button"
          type="button"
          :disabled="
            transferSettingsSaving ||
            transferSettingsLoading ||
            !transferSettings.state_available
          "
          data-testid="toggle-file-transfer-kill-switch"
          @click="toggleTransferKillSwitch"
        >
          {{
            transferSettingsSaving
              ? '更新中…'
              : transferSettings.kill_switch_enabled
                ? '关闭紧急开关'
                : '开启紧急开关'
          }}
        </button>
      </template>
      <p v-else-if="!transferSettingsLoading" class="muted">
        文件中转状态暂时不可用，系统按安全策略阻断新传输。
      </p>
    </section>

    <div v-if="summary" class="stats-grid" aria-label="工作空间状态摘要">
      <article class="stat-card">
        <span>工作空间总数</span><strong>{{ summary.workspace_total }}</strong>
      </article>
      <button
        class="stat-card stat-action"
        type="button"
        aria-label="查看全部当前占用"
        :disabled="requestInFlight || forceReleaseInFlight"
        @click="clearFilters(); activeLeasePanel?.focus()"
      >
        <span>当前占用</span><strong>{{ summary.occupied_count }}</strong>
      </button>
      <article class="stat-card">
        <span>可用</span><strong>{{ summary.available_count }}</strong>
      </article>
      <article class="stat-card">
        <span>维护/离线</span
        ><strong>{{
          summary.maintenance_count + summary.offline_count
        }}</strong>
      </article>
      <article class="stat-card" :class="{ 'dashboard-stat-warning': summary.abnormal_count > 0 }">
        <span>异常</span><strong>{{ summary.abnormal_count }}</strong>
      </article>
      <article class="stat-card" :class="{ 'dashboard-stat-danger': summary.error_count > 0 }">
        <span>错误</span><strong>{{ summary.error_count }}</strong>
      </article>
      <article class="stat-card" :class="{ 'dashboard-stat-warning': summary.snapshot_stale_count > 0 }">
        <span>快照异常</span><strong>{{ summary.snapshot_stale_count }}</strong>
      </article>
    </div>

    <section ref="activeLeasePanel" class="panel active-lease-panel" aria-labelledby="active-lease-title" tabindex="-1">
      <div class="panel-heading active-lease-heading">
        <div>
          <h2 id="active-lease-title">当前占用</h2>
          <span class="source-state">{{ total }} 条租约</span>
        </div>
        <div class="dashboard-header-actions">
        <button class="ghost-button" type="button" @click="leaseLookupHeading?.focus()">按租约定位</button>
        <button
          class="ghost-button"
          type="button"
          data-testid="dashboard-release-issues"
          @click="navigate({ name: 'admin-ops-health', showLeaseReleases: true })"
        >
          释放异常
        </button>
        </div>
      </div>
      <p v-if="actionNotice" class="notice" role="status">{{ actionNotice }}</p>
      <p
        v-if="leaseActionNotice && !leaseActionOnPage"
        class="notice"
        role="status"
        tabindex="-1"
        data-testid="lease-action-feedback"
      >
        {{ leaseActionNotice.message }}
      </p>
      <form
        class="toolbar dashboard-filters"
        data-testid="dashboard-filter-form"
        @submit.prevent="applyFilters"
      >
        <label
          >医院名称<select
            v-model="selectedHospitalId"
            data-testid="dashboard-hospital-filter"
            :disabled="
              requestInFlight || forceReleaseInFlight || filterOptionsLoading
            "
          >
            <option value="">全部医院</option>
            <option
              v-for="hospital in hospitals"
              :key="hospital.id"
              :value="hospital.id"
            >
              {{ hospital.name }}
            </option>
          </select></label
        >
        <label
          >用户<select
            v-model="selectedUserId"
            data-testid="dashboard-user-filter"
            :disabled="
              requestInFlight || forceReleaseInFlight || filterOptionsLoading
            "
          >
            <option value="">全部用户</option>
            <option
              v-for="localUser in users"
              :key="localUser.id"
              :value="localUser.id"
            >
              {{ localUser.name }}
            </option>
          </select></label
        >
        <label
          >开始时间<input
            v-model="startedFrom"
            data-testid="dashboard-started-from"
            type="datetime-local"
            :disabled="requestInFlight || forceReleaseInFlight"
        /></label>
        <label
          >结束时间<input
            v-model="startedTo"
            data-testid="dashboard-started-to"
            type="datetime-local"
            :disabled="requestInFlight || forceReleaseInFlight"
        /></label>
        <label class="control-field">
          排序
          <select
            v-model="leaseSort"
            data-testid="dashboard-sort"
            :disabled="requestInFlight || forceReleaseInFlight"
          >
            <option value="">最近开始</option>
            <option value="due_asc">预计结束时间从早到晚</option>
            <option value="due_desc">预计结束时间从晚到早</option>
          </select>
        </label>
        <div class="form-actions">
          <button
            class="secondary-button"
            type="submit"
            :disabled="requestInFlight || forceReleaseInFlight"
          >
            筛选
          </button>
          <button
            class="secondary-button"
            type="button"
            :disabled="requestInFlight || forceReleaseInFlight"
            @click="clearFilters"
          >
            清空
          </button>
        </div>
      </form>
      <p v-if="filterError" class="form-error" role="alert">{{ filterError }}</p>
      <p v-if="filterOptionsError" class="form-error" role="alert">
        {{ filterOptionsError }}
      </p>

      <div v-if="longLeases.length" class="notice warning-notice" role="status">
        本页有
        {{ longLeases.length }}
        个工作空间已超过提醒阈值；平台不会自动释放活动会话。
      </div>

      <StatePanel
        v-if="leases.length === 0"
        title="当前没有活动租约"
        message="已释放租约不会计入当前占用。"
      />
      <div v-else class="table-wrap active-lease-table-wrap">
        <table class="active-lease-table" role="table">
          <thead role="rowgroup">
            <tr role="row">
              <th id="active-lease-environment" role="columnheader" scope="col">医院 / 环境</th>
              <th id="active-lease-user" role="columnheader" scope="col">占用人</th>
              <th id="active-lease-status" role="columnheader" scope="col">租约状态</th>
              <th id="active-lease-expected-end" role="columnheader" scope="col">预计结束</th>
              <th id="active-lease-actions" role="columnheader" scope="col">操作</th>
            </tr>
          </thead>
          <tbody role="rowgroup">
            <tr v-for="lease in leases" :key="lease.lease_id" role="row">
              <td class="lease-environment" headers="active-lease-environment" role="cell">
                <strong>{{ lease.hospital_name }}</strong>
                <small>{{ lease.remote_environment_name }} · {{ lease.vm_name || '原目标未记录' }}</small>
              </td>
              <td class="lease-user" headers="active-lease-user" role="cell">
                <span class="lease-mobile-label" aria-hidden="true">占用人</span>
                {{ lease.user_name }}
                <small v-if="lease.collaboration_guest">
                  临时协作 · {{ lease.collaboration_guest.display_name }}
                </small>
              </td>
              <td class="lease-state" headers="active-lease-status" role="cell">
                <span
                  :class="['status-pill', statusTone(lease.status)]"
                >
                  {{ lease.status === 'DISCONNECTED' && lease.current_occupancy
                    ? `${leaseStatusLabel(lease.status)}，仍占用`
                    : leaseStatusLabel(lease.status) }}
                </span>
                <small>{{ formatDuration(lease.occupied_seconds) }}</small>
                <small
                  v-if="lease.consistency !== 'CONSISTENT'"
                  class="form-error"
                  >租约状态异常</small
                >
                <details class="lease-runtime-details">
                  <summary>运行详情</summary>
                  <small class="status-code">{{ lease.status }}</small>
                  <small v-if="lease.consistency !== 'CONSISTENT'" class="status-code">{{ lease.consistency }}</small>
                  <small>开始时间 {{ formatDate(lease.started_at) }}</small>
                  <small>最后活动 {{ formatDate(lease.last_activity_at) }}</small>
                  <small v-if="lease.historical_binding">
                    {{ lease.historical_binding.proxmox_node }} / VM
                    {{ lease.historical_binding.proxmox_vm_id }} /
                    {{ lease.historical_binding.guacamole_connection_id }}
                  </small>
                  <small v-if="!lease.current_occupancy && lease.current_business_name">
                    当前业务名称 {{ lease.current_business_name }}
                  </small>
                  <template v-if="lease.current_occupancy && lease.proxmox">
                    <small>Proxmox 观测 {{ snapshotLabel(lease.proxmox.state) }} · {{ lease.proxmox.state }}</small>
                    <small>采集时间 {{ formatDate(lease.proxmox.last_synced_at) }}</small>
                    <small v-if="lease.proxmox.error_code" class="form-error">
                      {{ lease.proxmox.error_code }}
                    </small>
                  </template>
                  <small v-else>Proxmox 观测未记录 / 不适用</small>
                </details>
              </td>
              <td class="lease-expiry table-numeric" headers="active-lease-expected-end" role="cell">
                <span class="lease-mobile-label" aria-hidden="true">预计结束</span>
                <strong
                  v-if="remainingByLease.get(lease.lease_id)?.label"
                  :class="{ 'dashboard-expiry-warning': remainingByLease.get(lease.lease_id)?.expiringSoon }"
                >{{ remainingByLease.get(lease.lease_id)?.label }}</strong>
                <span>{{ formatDate(lease.expected_end_at) }}</span>
                <small v-if="lease.expected_end_at && !remainingByLease.get(lease.lease_id)">到期自动断开</small>
              </td>
              <td class="lease-actions" headers="active-lease-actions" role="cell">
                <div class="table-actions">
                <button
                  class="ghost-button compact-button"
                  type="button"
                  data-testid="open-lease-audit-timeline"
                  @click="openLeaseTimeline(lease.lease_id)"
                >
                  查看租约详情
                </button>
                <button
                  v-if="lease.collaboration_guest && api.removeCollaborationGuest && lease.status === 'IN_USE'"
                  type="button"
                  class="ghost-button compact-button"
                  :disabled="forceReleaseInFlight"
                  data-testid="remove-collaboration-guest"
                  @click="removeGuest(lease)"
                >
                  移除协作者
                </button>
                <button
                  class="secondary-button danger-button compact-button"
                  type="button"
                  :disabled="
                    lease.status === 'RELEASING' || forceReleaseInFlight
                  "
                  @click="beginForceRelease(lease)"
                >
                  {{ lease.status === 'RELEASING' ? '释放处理中' : '强制释放' }}
                </button>
                <button
                  v-if="lease.status === 'RELEASING' && api.getReleaseRecovery"
                  class="ghost-button compact-button"
                  type="button"
                  data-testid="release-recovery-open"
                  :disabled="forceReleaseInFlight || recoveryLoading"
                  @click="openReleaseRecovery(lease)"
                >
                  查看释放状态
                </button>
                </div>
                <p
                  v-if="leaseLookup.kind === 'ready' && leaseLookup.lease.lease_id === lease.lease_id"
                  class="source-state"
                  role="status"
                  data-testid="located-lease-feedback"
                >
                  已定位此租约
                </p>
                <p
                  v-if="leaseActionNotice?.leaseId === lease.lease_id"
                  class="notice lease-row-notice"
                  role="status"
                  tabindex="-1"
                  data-testid="lease-action-feedback"
                >
                  {{ leaseActionNotice.message }}
                </p>
                <small v-if="lease.status === 'RELEASING'">
                  {{
                    api.getReleaseRecovery
                      ? '请查看释放状态诊断。'
                      : '等待远程会话断开，请刷新。'
                  }}
                </small>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <AccessPagination
        always
        show-page-number
        label="当前占用分页"
        :offset="offset"
        :limit="pageSize"
        :total="total"
        :disabled="requestInFlight || forceReleaseInFlight"
        @update:offset="changePage"
      />
    </section>

    <section class="panel lease-lookup-panel" aria-labelledby="lease-lookup-title">
      <h2 id="lease-lookup-title" ref="leaseLookupHeading" tabindex="-1">按租约定位</h2>
      <form
        class="lease-lookup-form"
        data-testid="lease-lookup-form"
        @submit.prevent="findLease()"
      >
        <label class="control-field">
          租约编号
          <input
            v-model="lookupInput"
            data-testid="lease-lookup-input"
            type="text"
            autocomplete="off"
            spellcheck="false"
          />
        </label>
        <button
          class="primary-button"
          type="submit"
          :disabled="leaseLookup.kind === 'loading'"
        >
          {{ leaseLookup.kind === 'loading' ? '查询中…' : '查找租约' }}
        </button>
      </form>
      <p v-if="leaseLookup.kind === 'error'" class="form-error" role="alert">
        {{ leaseLookup.message }}
      </p>
      <p v-else-if="leaseLookup.kind === 'empty'" role="status">未找到该租约。</p>
      <div v-else-if="leaseLookup.kind === 'ready'" data-testid="lease-lookup-result">
        <p v-if="!locatedLeaseOnPage" class="source-state" role="status">
          已定位此租约。当前占用列表未显示此租约。
        </p>
        <dl class="compact-details">
          <div>
            <dt>租约编号</dt>
            <dd class="lease-lookup-value">{{ leaseLookup.lease.lease_id }}</dd>
          </div>
          <div>
            <dt>医院 / 环境</dt>
            <dd>{{ leaseLookup.lease.hospital_name }} / {{ leaseLookup.lease.remote_environment_name }}</dd>
          </div>
          <div>
            <dt>工作空间</dt>
            <dd>{{ leaseLookup.lease.vm_name || '原目标未记录' }}</dd>
          </div>
          <div><dt>使用人</dt><dd>{{ leaseLookup.lease.user_name }}</dd></div>
          <div>
            <dt>状态</dt>
            <dd>{{ leaseStatusLabel(leaseLookup.lease.status) }}</dd>
          </div>
          <div><dt>开始时间</dt><dd>{{ formatDate(leaseLookup.lease.started_at) }}</dd></div>
          <div><dt>释放时间</dt><dd>{{ formatDate(leaseLookup.lease.released_at) }}</dd></div>
        </dl>
        <div class="form-actions">
          <button
            v-if="api.getReleaseRecovery"
            class="secondary-button"
            type="button"
            data-testid="lease-lookup-diagnosis"
            :disabled="lookupRecoveryLoading"
            @click="readLookupRecovery"
          >
            {{ lookupRecoveryLoading ? '读取中…' : '查看释放诊断' }}
          </button>
          <button
            class="secondary-button"
            type="button"
            data-testid="open-lease-audit-timeline"
            @click="openLeaseTimeline(leaseLookup.lease.lease_id)"
          >
            查看租约详情
          </button>
          <button
            class="secondary-button"
            type="button"
            data-testid="lease-lookup-audit"
            @click="openLeaseAudit"
          >
            查看租约对象审计
          </button>
        </div>
        <p class="muted">审计入口仅筛选该租约对象的记录。</p>
        <p v-if="lookupRecoveryError" class="form-error" role="alert">{{ lookupRecoveryError }}</p>
        <section
          v-if="lookupRecovery"
          aria-labelledby="lease-lookup-diagnosis-title"
          data-testid="lease-lookup-diagnosis-result"
        >
          <h3 id="lease-lookup-diagnosis-title">释放状态诊断</h3>
          <dl class="compact-details">
            <div><dt>租约状态</dt><dd>{{ leaseStatusLabel(lookupRecovery.lease_status) }}</dd></div>
            <div><dt>释放状态</dt><dd>{{ lookupRecovery.release_delivery_status ? recoveryStatusLabel(lookupRecovery.release_delivery_status) : '—' }}</dd></div>
            <div><dt>阻断原因</dt><dd>{{ recoveryBlockerLabel(lookupRecovery.blocker_reason) }}</dd></div>
            <div>
              <dt>撤销计数</dt>
              <dd>
                必需 {{ lookupRecovery.required_count }}、成功 {{ lookupRecovery.succeeded_count }}、
                待处理 {{ lookupRecovery.pending_count }}、失败 {{ lookupRecovery.failed_count }}
              </dd>
            </div>
          </dl>
        </section>
      </div>
    </section>



    <div v-if="selectedLease" class="modal-backdrop" role="presentation">
      <section
        ref="dialog"
        class="modal-card"
        role="alertdialog"
        aria-modal="true"
        aria-labelledby="force-release-title"
        aria-describedby="force-release-target force-release-effect"
        @keydown="handleDialogKeydown"
      >
        <h2 id="force-release-title">确认强制释放</h2>
        <ConfirmationTarget
          id="force-release-target"
          :target="[selectedLease.hospital_name || '医院信息待同步', selectedLease.remote_environment_name || '远程环境', selectedLease.vm_name].filter(Boolean).join(' · ')"
        />
        <p>
          当前用户：{{ selectedLease.user_name }}；状态：
          <strong>{{ leaseStatusLabel(selectedLease.status) }}</strong>
        </p>
        <p>最后活动 {{ formatDate(selectedLease.last_activity_at) }}</p>
        <p id="force-release-effect" class="warning-text">
          这会中断当前租约。释放后需重新读取服务端事实，不能恢复当前会话。
        </p>
        <form @submit.prevent="submitForceRelease">
          <label
            >原因（必填）<textarea
              ref="releaseReasonInput"
              v-model="releaseReason"
              maxlength="500"
              rows="3"
              required
              autofocus
            />
          </label>
          <label class="checkbox-label"
            ><input v-model="releaseConfirmed" type="checkbox" />
            我确认已通知相关人员并承担中断影响</label
          >
          <p v-if="releaseError" class="form-error" role="alert">
            {{ releaseError }}
          </p>
          <div class="form-actions">
            <button
              class="secondary-button"
              type="button"
              :disabled="releaseSubmitting"
              @click="cancelForceRelease"
            >
              取消
            </button>
            <button
              class="primary-button danger-button"
              type="submit"
              :disabled="releaseSubmitting || !releaseReason.trim() || !releaseConfirmed"
            >
              {{ releaseSubmitting ? '释放中…' : '确认强制释放' }}
            </button>
          </div>
        </form>
      </section>
    </div>
    <div v-if="recoveryLease" class="modal-backdrop" role="presentation">
      <section
        ref="recoveryDialog"
        class="modal-card"
        role="dialog"
        aria-modal="true"
        aria-labelledby="release-recovery-title"
        @keydown="handleRecoveryDialogKeydown"
      >
        <h2 id="release-recovery-title">释放状态诊断</h2>
        <p class="muted">
          仅展示当前释放代际的固定状态和计数，不显示内部标识或远程凭据。
        </p>
        <p v-if="recoveryLoading">正在读取释放状态…</p>
        <p v-else-if="recoveryError" class="form-error" role="alert">
          {{ recoveryError }}
        </p>
        <template v-else-if="recovery">
          <dl class="compact-details">
            <div>
              <dt>释放状态</dt>
              <dd>
                {{ recoveryStatusLabel(recovery.release_delivery_status) }}
              </dd>
            </div>
            <div>
              <dt>阻断原因</dt>
              <dd>{{ recoveryBlockerLabel(recovery.blocker_reason) }}</dd>
            </div>
            <div>
              <dt>撤销计数</dt>
              <dd>
                必需 {{ recovery.required_count }}；成功
                {{ recovery.succeeded_count }}； 待处理
                {{ recovery.pending_count }}；失败 {{ recovery.failed_count }}
              </dd>
            </div>
          </dl>
          <p v-if="recovery.rearmed_count" class="notice" role="status">
            已重新排队 {{ recovery.rearmed_count }} 项撤销任务。
          </p>
          <p v-if="recovery.blocker_reason === 'COLLABORATION_CLOSE_PENDING'" class="muted">
            系统会自动核对关闭记录。手动复核只查询已有记录，不会中断连接或强制分配资产。
          </p>
          <p v-if="recheckNotice" class="notice" role="status">{{ recheckNotice }}</p>
        </template>
        <div class="form-actions">
          <button
            class="secondary-button"
            type="button"
            :disabled="recoverySubmitting"
            @click="closeReleaseRecovery"
          >
            关闭
          </button>
          <button
            v-if="recovery?.blocker_reason === 'COLLABORATION_CLOSE_PENDING' && api.recheckReleaseRecovery"
            type="button"
            class="primary-button"
            :disabled="recoverySubmitting || recoveryLoading"
            data-testid="release-recovery-recheck"
            @click="recheckReleaseRecovery"
          >
            {{ recoverySubmitting ? '复核中…' : '复核协作关闭状态' }}
          </button>
          <button
            v-if="
              recovery?.blocker_reason === 'REVOKE_DEAD_LETTER' &&
              api.retryReleaseRecovery
            "
            class="primary-button"
            type="button"
            data-testid="release-recovery-retry"
            :disabled="recoveryLoading || recoverySubmitting"
            @click="retryReleaseRecovery"
          >
            {{ recoverySubmitting ? '提交中…' : '重试撤销' }}
          </button>
        </div>
      </section>
    </div>
    </template>
  </section>
</template>

<style scoped>
.dashboard-header-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--space-2);
}

.stat-action {
  text-align: start;
}

.stat-action:hover:not(:disabled) {
  border-color: var(--fe-brand);
  background-color: var(--fe-brand-soft);
}

.dashboard-stat-warning {
  color: var(--tone-warning-fg);
  background: var(--tone-warning-bg);
}

.dashboard-stat-danger {
  color: var(--tone-danger-fg);
  background: var(--tone-danger-bg);
}

.dashboard-stat-warning strong,
.dashboard-stat-danger strong {
  color: inherit;
}

.dashboard-expiry-warning {
  color: var(--tone-warning-fg);
}

.dashboard-heading {
  align-items: center;
  flex-direction: row;
  margin-bottom: 12px;
}

.dashboard-heading h1,
.active-lease-heading h2 {
  margin-bottom: 0;
}

.active-lease-heading {
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.lease-lookup-panel {
  padding: 14px 18px;
  margin-bottom: 14px;
}

.lease-lookup-form {
  display: flex;
  align-items: end;
  flex-wrap: wrap;
  gap: 10px;
}

.lease-lookup-form label {
  display: grid;
  flex: 1 1 20rem;
  min-width: 0;
  max-width: 32rem;
  gap: 6px;
}

.lease-lookup-form input {
  width: 100%;
  min-width: 0;
}

.lease-lookup-value {
  overflow-wrap: anywhere;
}

.active-lease-table {
  min-width: 0;
}

.active-lease-table td {
  vertical-align: top;
  white-space: normal;
  overflow-wrap: anywhere;
}

.active-lease-table td small {
  display: block;
  margin-top: 4px;
  color: var(--fe-muted);
}

.active-lease-table td small.form-error {
  color: #a23b32;
}

.active-lease-table td .status-pill {
  white-space: normal;
}

.lease-environment {
  width: 28%;
}

.lease-state,
.lease-expiry {
  width: 19%;
}

.lease-runtime-details {
  margin-top: 6px;
}

.lease-runtime-details summary {
  width: fit-content;
  color: var(--fe-brand-strong);
  cursor: pointer;
}

.lease-row-notice {
  margin: var(--space-2) 0 0;
}

.lease-mobile-label {
  display: none;
}

@media (max-width: 760px) {
  .active-lease-table-wrap {
    overflow: visible;
  }

  .active-lease-table,
  .active-lease-table tbody {
    display: block;
  }

  .active-lease-table thead {
    position: absolute;
    width: 1px;
    height: 1px;
    overflow: hidden;
    clip-path: inset(50%);
  }

  .active-lease-table tbody tr {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    align-items: start;
    gap: 10px 16px;
    padding: 14px;
  }

  .active-lease-table tbody tr + tr {
    border-top: 1px solid var(--fe-border);
  }

  .active-lease-table td {
    width: auto;
    padding: 0;
    border: 0;
  }

  .lease-environment,
  .lease-actions {
    grid-column: 1 / -1;
  }

  .lease-mobile-label {
    display: block;
    margin-bottom: 3px;
    color: var(--fe-muted);
  }
}
</style>
