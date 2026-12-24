<script setup lang="ts">
/* eslint-disable vue/html-self-closing */
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import {
  desktopOperationBusyGuidance, desktopPopupGuidance, isDesktopOperationBusy,
  prepareDesktopHandoff, runDesktopOperation, type DesktopHandoff, type DesktopOpenMode,
} from '@/desktopTab'

import type {
  ApiFreshness,
  CollaborationSession,
  CurrentUser,
  LeaseListFilters,
  LeaseScope,
  PlatformApi,
  WorkspaceLease,
  WorkspaceWakeRequest,
} from '@/api/platform'
import StatePanel from '@/components/StatePanel.vue'
import PageRefresh from '@/components/PageRefresh.vue'
import AccessPagination from '@/components/AccessPagination.vue'
import {
  formatApiDateTime,
  freshnessAgeMs,
  localCalendarRange,
  parseApiDateTime,
  validCalendarDay,
} from '@/dateTime'
import { createBoundedPolling } from '@/freshnessPolling'
import WorkspaceWakeStatus from './WorkspaceWakeStatus.vue'
import { estimatedServerTime, leaseRemaining } from '@/leaseRemaining'
import { leaseStatusLabel, leaseStatusLabels } from '@/leaseStatusLabels'
import { helpPath, navigate } from '@/router'
import { collaborationStateLabel, useSessionCollaboration } from '@/sessionCollaboration'
import { statusTone } from '@/statusTone'
import {
  clearRememberedLease,
  closeHandoffWindow,
  clearDisconnectOperationKey,
  clearEnterOperationKey,
  createIdempotencyKey,
  enterWorkspace,
  getOrCreateDisconnectOperationKey,
  getOrCreateEnterOperationKey,
  getHandoffLeaseIds,
  getRememberedLeaseId,
  workspaceErrorMessage,
} from '@/workspaceFlow'
import {
  createWorkspaceSupportReport,
  type WorkspaceSupportReport,
  workspaceEntryAction,
} from '@/workspaceSupportReport'
import { durationLabel, useWorkspaceDuration } from '@/workspaceRequestDuration'
import SessionActionFeedback from './SessionActionFeedback.vue'
import ConfirmationTarget from './ConfirmationTarget.vue'

const props = defineProps<{
  api: PlatformApi
  user: CurrentUser
  initialLeaseId?: string
  initialSection?: 'invitations' | 'history'
  sectionNavigationId?: number
}>()
const emit = defineEmits<{ invitationsChanged: []; leasesChanged: [] }>()
const guestOnly = computed(() => props.user.access_pending === true)
const { policy: durationPolicy, error: durationError, reload: reloadDuration } = useWorkspaceDuration(
  () => props.api, () => !guestOnly.value && props.user.status === 'ACTIVE' && props.user.id,
)
const isActiveOperator = computed(
  () => props.user.role === 'OPERATOR' &&
    props.user.status === 'ACTIVE' && !props.user.password_change_required,
)

const leases = ref<WorkspaceLease[]>([])
const scope = ref<LeaseScope>('current')
type HistoryLeaseStatus = 'RELEASED' | 'EXPIRED' | 'FORCE_RELEASED'
const historyStatus = ref<HistoryLeaseStatus | ''>('')
const historyFrom = ref('')
const historyTo = ref('')
const historyFilterError = ref('')
type HistorySearch = {
  filters: LeaseListFilters
  localDates?: { from: string; to: string }
}
const appliedHistorySearch = ref<HistorySearch>()
const appliedHistoryFilters = computed(() => appliedHistorySearch.value?.filters)
const historyLeaseId = ref<string | null>(null)
const historyDialog = ref<HTMLDialogElement | null>(null)
let historyReturnFocus: HTMLElement | null = null
const pageSize = 20
const offset = ref(0)
const historicalLeases = computed(() => leases.value.filter(({ status }) => isHistoryStatus(status)))
const historyLease = computed(() => scope.value === 'history'
  ? historicalLeases.value.find((lease) => lease.id === historyLeaseId.value && lease.user_id === props.user.id)
  : undefined,
)
const wakeRequests = ref<WorkspaceWakeRequest[]>([])
const wakeNotice = ref('')
function wakeCancelled(id: string) {
  wakeRequests.value = wakeRequests.value.filter(item => item.request_id !== id)
  wakeNotice.value = '已取消本次工作空间申请。'
  void load(0, 'manual', true)
}
const total = ref(0)
const state = ref<'loading' | 'ready' | 'error'>('loading')
const errorMessage = ref('')
const actionError = ref('')
const actionErrorLeaseId = ref<string | null>(null)
const actionNotice = ref<{ leaseId: string; message: string } | null>(null)
const failedAction = ref<{ leaseId: string; report: WorkspaceSupportReport } | null>(null)
const visibleLeaseIds = computed(() => new Set(
  scope.value === 'current' ? leases.value.map(({ id }) => id) : [],
))
const showPageNotice = computed(() =>
  actionNotice.value !== null && !visibleLeaseIds.value.has(actionNotice.value.leaseId),
)
const showPageError = computed(() =>
  actionErrorLeaseId.value === null || !visibleLeaseIds.value.has(actionErrorLeaseId.value),
)
const sessionSection = ref<HTMLElement | null>(null)
const invitationHeading = ref<HTMLHeadingElement | null>(null)
let pendingShortcutLeaseId: string | undefined
const connectionFailureLeaseId = computed(() => {
  const failure = failedAction.value
  return failure &&
    (failure.report.action === 'connect' || failure.report.action === 'reconnect') &&
    leases.value.some((lease) => lease.id === failure.leaseId && canEnter(lease))
    ? failure.leaseId
    : null
})
const refreshing = ref(false)
const requestInFlight = ref(false)
type LeaseAction = 'connect' | 'renew' | 'disconnect' | 'release'
const working = ref(new Map<string, LeaseAction>())
const openingLeaseDesktop = computed(() => [...working.value.values()].includes('connect'))
const popupBlockedLeaseId = ref<string | null>(null)
let pendingLeaseDesktop: DesktopHandoff | null = null
const rememberedLeaseId = ref<string | null>(getRememberedLeaseId())
const handoffLeaseIds = ref(new Set<string>(getHandoffLeaseIds()))
const releasePendingId = ref<string | null>(null)
const releaseDialog = ref<HTMLElement | null>(null)
const disconnectPendingId = ref<string | null>(null)
const disconnectDialog = ref<HTMLElement | null>(null)
const releasePending = computed(() => ownLeaseForConfirmation(releasePendingId.value))
const disconnectPending = computed(() => ownLeaseForConfirmation(disconnectPendingId.value))
let releaseReturnFocus: HTMLElement | null = null
let disconnectReturnFocus: HTMLElement | null = null
let collaborationReturnFocus: HTMLElement | null = null
const freshness = ref<ApiFreshness | null>(null)
const freshnessReceivedAt = ref<number | null>(null)
const clockNow = ref(Date.now())
let mutationRevision = 0
let actionViewRevision = 0
let activeLoadCount = 0
let latestLoadSequence = 0

const {
  status: collaborationStatus,
  notice: collaborationNotice,
  entering: enteringInvitation,
  observedAt: collaborationObservedAt,
  error: collaborationError,
  stale: collaborationStale,
  working: collaborationWorking,
  pairing,
  inviteLease,
  pairingMode,
  recipientQuery,
  recipientOptions,
  pairingInput,
  recipient,
  endSession,
  start: startCollaboration,
  refresh: refreshCollaboration,
  setInviteLease,
  setPairingMode,
  generateCode,
  searchRecipients,
  inviteRecipient,
  confirmRecipient,
  invite,
  accept,
  decline,
  connect: connectCollaboration,
  cancelDesktopConnect: cancelCollaborationDesktop,
  isDesktopPopupBlocked: isCollaborationPopupBlocked,
  leave,
  end: endCollaboration,
} = useSessionCollaboration(
  () => isActiveOperator.value ? props.api.collaboration : undefined,
  () => void load(offset.value, 'auto', true),
  () => scope.value === 'current' && !openingLeaseDesktop.value,
  () => emit('invitationsChanged'),
)

const ownedCollaborations = computed(() => new Map(collaborationStatus.value.collaborations
  .filter((session) => session.role === 'owner' && session.state !== 'closed')
  .map((session) => [session.lease_id, session])))
const guestCollaborations = computed(() => collaborationStatus.value.collaborations
  .filter((session) => session.role === 'guest' && !['invited', 'closed'].includes(session.state)))

const activeEndConfirmation = computed(() =>
  isActiveOperator.value && scope.value === 'current' && endSession.value !== null &&
  [...ownedCollaborations.value.values()].some(
    (session) => session.id === endSession.value && session.capabilities.end &&
      visibleLeaseIds.value.has(session.lease_id),
  ),
)
watch(activeEndConfirmation, async (open) => {
  await nextTick()
  if (!mounted || open !== activeEndConfirmation.value) return
  if (open) {
    sessionSection.value
      ?.querySelector<HTMLElement>('[data-testid="end-collaboration-dialog"] button')
      ?.focus()
  } else {
    if (endSession.value && !collaborationWorking.value) endSession.value = null
    const target = collaborationReturnFocus
    collaborationReturnFocus = null
    if (target?.isConnected) target.focus()
  }
})

watch(pairingInput, () => { recipient.value = null }, { flush: 'sync' })
watch(recipientQuery, () => { recipientOptions.value = null }, { flush: 'sync' })

function refreshSessions() {
  void refreshCollaboration()
  void polling.refreshManually()
}

const historyHasFilters = computed(() =>
  Boolean(historyStatus.value || historyFrom.value || historyTo.value),
)
const historyDateRangeInvalid = computed(
  () =>
    Boolean(historyFrom.value && historyTo.value) &&
    historyFrom.value > historyTo.value,
)

function draftHistorySearch(): HistorySearch | undefined {
  const localDates = { from: historyFrom.value, to: historyTo.value }
  const range = localCalendarRange(localDates.from, localDates.to)
  if (!range) return undefined
  const filters: LeaseListFilters = {}
  if (historyStatus.value) filters.status = historyStatus.value
  if (range.endedAtFrom) filters.ended_at_from = range.endedAtFrom
  if (range.endedAtBefore) filters.ended_at_before = range.endedAtBefore
  return {
    filters,
    localDates: localDates.from || localDates.to ? localDates : undefined,
  }
}

function isHistoryStatus(status: WorkspaceLease['status'] | undefined): status is HistoryLeaseStatus {
  return status === 'RELEASED' || status === 'EXPIRED' || status === 'FORCE_RELEASED'
}

const hasActiveLeases = computed(() =>
  leases.value.some((lease) =>
    ['LEASED', 'IN_USE', 'DISCONNECTED', 'RELEASING'].includes(lease.status),
  ),
)

const refreshIntervalMs = computed(() =>
  leases.value.some((lease) => lease.status === 'IN_USE') ? 15_000 : 5_000,
)

const polling = createBoundedPolling({
  isActive: () =>
    (hasActiveLeases.value || wakeRequests.value.some(item => item.state !== 'FAILED')) &&
    !requestInFlight.value && working.value.size === 0,
  intervalMs: () => refreshIntervalMs.value,
  refresh: async () => {
    syncHandoffLeaseIds()
    return load(offset.value, 'auto')
  },
})

const freshnessIsStale = computed(() => {
  if (polling.stale.value) return true
  const age = freshnessAgeMs(freshness.value, freshnessReceivedAt.value)
  return Boolean(age !== null && age > refreshIntervalMs.value * 2)
})

function formatDate(value: string | null): string {
  return value ? formatApiDateTime(value) : '暂无记录'
}

const tableDateFormatter = new Intl.DateTimeFormat('sv-SE', {
  year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit',
})
function formatTableDate(value: string | null): string {
  if (!value) return '暂无记录'
  const date = parseApiDateTime(value)
  return date ? tableDateFormatter.format(date) : '时间格式异常'
}

function duration(lease: WorkspaceLease): string {
  const historical = scope.value === 'history'
  if (historical && !lease.released_at) return '未记录'
  const end = lease.released_at
    ? parseApiDateTime(lease.released_at)
    : new Date(estimatedServerTime(freshness.value, freshnessReceivedAt.value, clockNow.value) ?? clockNow.value)
  const start = parseApiDateTime(lease.started_at)
  if (!start || !end) return '时间格式异常'
  const elapsed = end.getTime() - start.getTime()
  if (historical && elapsed < 0) return '时间格式异常'
  if (historical && elapsed > 0 && elapsed < 60_000) return '少于 1 分钟'
  const minutes = Math.max(
    0,
    Math.floor(elapsed / 60_000),
  )
  if (minutes < 60) return `${minutes} 分钟`
  return `${Math.floor(minutes / 60)} 小时 ${minutes % 60} 分钟`
}

function historyEndMethod(lease: WorkspaceLease): string {
  if (lease.status === 'EXPIRED') return '租约到期'
  if (lease.status === 'FORCE_RELEASED') return '管理员释放'
  if (lease.hospital_access_revoked) return '未记录'
  if (lease.release_reason === 'user_release') return '主动释放'
  if (lease.release_reason === 'hospital_access_revoked') return '访问授权撤销'
  if (lease.release_reason === 'p2_003e_launch_failed_before_handoff') return '连接启动失败'
  return '未记录'
}

function canReapply(
  lease: WorkspaceLease,
): lease is WorkspaceLease & { hospital_id: string; remote_environment_id: string } {
  return isActiveOperator.value && !props.user.access_pending && lease.user_id === props.user.id &&
    isHistoryStatus(lease.status) &&
    !lease.hospital_access_revoked && Boolean(lease.hospital_id?.trim() && lease.remote_environment_id?.trim())
}

function reapply(lease: WorkspaceLease): void {
  if (!canReapply(lease)) return
  if (window.location.pathname === '/sessions') {
    window.history.replaceState({
      ...window.history.state,
      personalHistory: {
        owner: props.user.id,
        offset: offset.value,
        filters: appliedHistoryFilters.value ? { ...appliedHistoryFilters.value } : undefined,
        ...(appliedHistorySearch.value?.localDates
          ? { localDates: { ...appliedHistorySearch.value.localDates } } : {}),
      },
    }, '', '/sessions?section=history')
  }
  navigate({ name: 'hospital', id: lease.hospital_id, initialEnvironmentId: lease.remote_environment_id })
}

function openHistoryDetail(lease: WorkspaceLease, event: MouseEvent): void {
  if (scope.value !== 'history' || lease.user_id !== props.user.id || !isHistoryStatus(lease.status)) return
  historyReturnFocus = event.currentTarget instanceof HTMLElement ? event.currentTarget : null
  historyLeaseId.value = lease.id
  void nextTick(() => {
    if (historyLeaseId.value === lease.id) historyDialog.value?.showModal?.()
  })
}

function closeHistoryDetail(): void {
  if (!historyLeaseId.value) return
  historyDialog.value?.close?.()
  historyLeaseId.value = null
  const opener = historyReturnFocus
  historyReturnFocus = null
  void nextTick(() => {
    if (opener?.isConnected) opener.focus()
  })
}

function statusLabel(lease: WorkspaceLease): string {
  const label = leaseStatusLabel(lease.status)
  if (lease.status === 'DISCONNECTED' && !lease.hospital_access_revoked) return `${label}（可重连）`
  if (lease.status === 'RELEASING') {
    return `${label}（${lease.disconnect_requested_at ? '等待断开' : '自动清理'}）`
  }
  return label
}

function transferPolicyLabel(lease: WorkspaceLease): string {
  if (lease.file_transfer_label) {
    return {
      NO_FILE: '未启用',
      UPLOAD_ONLY: '仅上传',
      DOWNLOAD_ONLY: '仅下载',
      BOTH: '双向',
    }[lease.file_transfer_label]
  }
  if (
    lease.file_upload_enabled === undefined ||
    lease.file_download_enabled === undefined
  ) {
    return '状态待确认'
  }
  if (lease.file_upload_enabled && lease.file_download_enabled) return '双向'
  if (lease.file_upload_enabled) return '仅上传'
  if (lease.file_download_enabled) return '仅下载'
  return '未启用'
}

function canEnter(lease: WorkspaceLease): boolean {
  return (
    ['LEASED', 'IN_USE', 'DISCONNECTED'].includes(lease.status) &&
    !lease.hospital_access_revoked &&
    !isDisconnecting(lease)
  )
}

function showEnterButton(lease: WorkspaceLease): boolean {
  const collaboration = ownedCollaborations.value.get(lease.id)
  return canEnter(lease) && (!collaboration || collaboration.state === 'invited')
}

function isDisconnecting(lease: WorkspaceLease): boolean {
  return Boolean(lease.disconnect_requested_at)
}

function canDisconnect(lease: WorkspaceLease): boolean {
  return lease.status === 'IN_USE' && !isDisconnecting(lease)
}

function canRelease(lease: WorkspaceLease): boolean {
  return ['LEASED', 'DISCONNECTED'].includes(lease.status)
}

function canRenew(lease: WorkspaceLease): boolean {
  return (
    !lease.hospital_access_revoked &&
    !isDisconnecting(lease) &&
    ['LEASED', 'IN_USE', 'DISCONNECTED'].includes(lease.status)
  )
}

const remainingByLeaseId = computed(() => {
  const result = new Map<string, NonNullable<ReturnType<typeof leaseRemaining>>>()
  if (scope.value !== 'current') return result
  for (const lease of leases.value) {
    if (!canRenew(lease)) continue
    const remaining = leaseRemaining(lease.expected_end_at, freshness.value,
      freshnessReceivedAt.value, clockNow.value)
    if (remaining) result.set(lease.id, remaining)
  }
  return result
})
function presenceLabel(session: CollaborationSession) {
  if (collaborationStale.value) return '协作状态待确认'
  if (session.presence !== 'away' || session.owner_remaining_ms == null) return collaborationStateLabel(session)
  const age = Math.max(0, clockNow.value - collaborationObservedAt.value)
  const seconds = Math.ceil((session.owner_remaining_ms - age) / 1000)
  return age < 8000 && seconds > 0
    ? `发起人已断线，等待恢复 · 约剩 ${seconds} 秒`
    : '发起人已断线，正在核对协作状态'
}

watch(() => scope.value === 'current' && (leases.value.some(canRenew) ||
  collaborationStatus.value.collaborations.some(item => item.presence === 'away')), (showRemaining, _, cleanup) => {
  if (!showRemaining) return
  clockNow.value = Date.now()
  const timer = window.setInterval(() => { clockNow.value = Date.now() }, 1_000)
  cleanup(() => window.clearInterval(timer))
})

const pageNumber = computed(() => Math.floor(offset.value / pageSize) + 1)
const pageCount = computed(() => Math.max(1, Math.ceil(total.value / pageSize)))
const showPagination = computed(
  () => state.value === 'ready' && total.value > 0,
)
const pageSummary = computed(
  () => `共 ${total.value} 条，第 ${pageNumber.value} / ${pageCount.value} 页`,
)
const shortcutMissing = computed(
  () =>
    props.user.role === 'OPERATOR' &&
    Boolean(props.initialLeaseId) &&
    scope.value === 'current' &&
    state.value === 'ready' &&
    offset.value === 0 &&
    !requestInFlight.value &&
    !leases.value.some((lease) => lease.id === props.initialLeaseId),
)

function updateLifecycleNotice(
  previous: WorkspaceLease[],
  next: WorkspaceLease[],
) {
  const nextById = new Map(next.map((lease) => [lease.id, lease]))
  for (const before of previous) {
    const after = nextById.get(before.id)
    if (!after) continue
    if (
      before.disconnect_requested_at &&
      !after.disconnect_requested_at &&
      after.status === 'DISCONNECTED'
    ) {
      actionNotice.value = {
        leaseId: after.id,
        message: after.hospital_access_revoked
          ? '远程桌面已断开。'
          : '远程桌面已断开，租约仍保留，可按需重连。',
      }
      return
    }
    if (
      before.status === 'RELEASING' &&
      ['RELEASED', 'FORCE_RELEASED'].includes(after.status)
    ) {
      actionNotice.value = { leaseId: after.id, message: '工作空间已释放。' }
      return
    }
  }
}

function focusSessionShortcut(): void {
  const requestedId = pendingShortcutLeaseId
  if (!requestedId || requestedId !== props.initialLeaseId || scope.value !== 'current') {
    return
  }
  pendingShortcutLeaseId = undefined
  const card = Array.from(
    sessionSection.value?.querySelectorAll<HTMLElement>('[data-lease-id]') ?? [],
  ).find((item) => item.dataset.leaseId === requestedId)
  card?.focus()
}

async function load(
  requestedOffset = offset.value,
  source: 'manual' | 'auto' = 'manual',
  allowConcurrent = false,
  requestedScope: LeaseScope = scope.value,
  requestedSearch: HistorySearch | undefined = requestedScope === 'history'
    ? appliedHistorySearch.value : undefined,
): Promise<boolean> {
  if (guestOnly.value || (requestInFlight.value && !allowConcurrent)) return false
  void source
  const requestId = ++latestLoadSequence
  const requestRevision = mutationRevision
  const filters = requestedSearch && Object.keys(requestedSearch.filters).length > 0
    ? requestedSearch.filters : undefined
  const owner = props.user.id
  const role = props.user.role
  const initialLeaseId = props.initialLeaseId
  const isCurrent = () =>
    mounted &&
    requestId === latestLoadSequence &&
    requestRevision === mutationRevision &&
    props.user.id === owner &&
    props.user.role === role &&
    props.initialLeaseId === initialLeaseId
  activeLoadCount += 1
  requestInFlight.value = true
  const hasVisibleLeases = leases.value.length > 0 || (requestedScope === 'current' && wakeRequests.value.length > 0)
  if (!hasVisibleLeases) state.value = 'loading'
  else refreshing.value = true
  errorMessage.value = ''
  try {
    const page = filters
      ? await props.api.listMyLeases(
          requestedOffset,
          pageSize,
          requestedScope,
          filters,
        )
      : await props.api.listMyLeases(requestedOffset, pageSize, requestedScope)
    if (!isCurrent()) return false
    if (
      page.items.length === 0 &&
      page.total > 0 &&
      requestedOffset >= page.total
    ) {
      const lastOffset = Math.floor((page.total - 1) / pageSize) * pageSize
      if (lastOffset !== requestedOffset) {
        return load(lastOffset, source, true, requestedScope, requestedSearch)
      }
    }
    const ownLeases = page.items.filter((lease) => lease.user_id === owner)
    updateLifecycleNotice(leases.value, ownLeases)
    leases.value = ownLeases
    if (historyLeaseId.value && !historyLease.value) closeHistoryDetail()
    wakeRequests.value = requestedScope === 'current' ? page.wake_requests ?? [] : []
    offset.value = page.total === 0 ? 0 : page.offset
    total.value = page.total
    if (requestedScope === 'history') appliedHistorySearch.value = filters ? requestedSearch : undefined
    freshness.value = page.freshness ?? null
    freshnessReceivedAt.value = freshness.value ? Date.now() : null
    clockNow.value = Date.now()
    state.value = 'ready'
    if (!failedAction.value) clearActionError()
    if (requestedScope === 'current' && pendingShortcutLeaseId) {
      await nextTick()
      if (!isCurrent()) return false
      focusSessionShortcut()
    }
    return true
  } catch (error) {
    if (!isCurrent()) return false
    const message = workspaceErrorMessage(error)
    if (hasVisibleLeases) {
      if (!failedAction.value) {
        actionError.value = message
        actionErrorLeaseId.value = null
      }
    } else {
      state.value = 'error'
      errorMessage.value = message
    }
    return false
  } finally {
    if (requestId === latestLoadSequence) refreshing.value = false
    activeLoadCount -= 1
    if (activeLoadCount === 0) {
      requestInFlight.value = false
      polling.reschedule()
    }
  }
}

function markMutationStarted(): void {
  mutationRevision += 1
}

function clearActionError(): void {
  actionError.value = ''
  actionErrorLeaseId.value = null
  failedAction.value = null
}

function invalidateActionView(): void {
  actionViewRevision += 1
  cancelPendingDesktopView()
  clearActionError()
  releasePendingId.value = null
  disconnectPendingId.value = null
  endSession.value = null
  closeHistoryDetail()
}

function changePage(nextOffset: number) {
  if (
    requestInFlight.value ||
    nextOffset < 0 ||
    nextOffset > 100_000 ||
    nextOffset >= total.value ||
    nextOffset === offset.value
  )
    return
  invalidateActionView()
  void load(nextOffset)
}

function changeScope(nextScope: LeaseScope): void {
  if (scope.value === nextScope) return
  scope.value = nextScope
  offset.value = 0
  invalidateActionView()
  actionNotice.value = null
  pendingShortcutLeaseId = undefined
  historyFilterError.value = ''
  void load(
    0,
    'manual',
    true,
    nextScope,
    nextScope === 'history' ? appliedHistorySearch.value : undefined,
  )
}

function handleScopeKeydown(event: KeyboardEvent): void {
  if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return
  if (!(event.currentTarget instanceof HTMLElement)) return
  const nextScope = event.key === 'Home' || event.key === 'End'
    ? (event.key === 'Home' ? 'current' : 'history')
    : (scope.value === 'current' ? 'history' : 'current')
  event.preventDefault()
  changeScope(nextScope)
  event.currentTarget.querySelector<HTMLElement>(`[data-testid="scope-${nextScope}"]`)?.focus()
}

function applyHistoryFilters(): void {
  if (scope.value !== 'history') return
  if (historyDateRangeInvalid.value) {
    historyFilterError.value = '结束日期范围无效：起始日期不能晚于结束日期。'
    return
  }
  const search = draftHistorySearch()
  if (!search) {
    historyFilterError.value = '结束日期超出可查询范围，请调整为有效的本地日期。'
    return
  }
  invalidateActionView()
  actionNotice.value = null
  historyFilterError.value = ''
  // Passing no filters here means clearing them, even when a previous page
  // was loaded with filters. Keep the successful selection until the readback.
  void load(0, 'manual', true, 'history', search)
}

function clearHistoryFilters(): void {
  historyStatus.value = ''
  historyFrom.value = ''
  historyTo.value = ''
  applyHistoryFilters()
}

function setWorking(leaseId: string, action?: LeaseAction) {
  const next = new Map(working.value)
  if (action) next.set(leaseId, action)
  else next.delete(leaseId)
  working.value = next
}

function syncHandoffLeaseIds(): void {
  handoffLeaseIds.value = new Set(getHandoffLeaseIds())
}

async function readBackAfterMutation(): Promise<void> {
  if (await load(offset.value, 'manual', true)) polling.markFresh()
}

function beginLeaseAction(leaseId: string, action: LeaseAction) {
  setWorking(leaseId, action)
  markMutationStarted()
  clearActionError()
  const revision = mutationRevision
  const viewRevision = actionViewRevision
  const owner = props.user.id
  const role = props.user.role
  const initialLeaseId = props.initialLeaseId
  const viewStillCurrent = () =>
    mounted &&
    actionViewRevision === viewRevision &&
    props.user.id === owner &&
    props.user.role === role &&
    props.initialLeaseId === initialLeaseId
  return {
    viewStillCurrent,
    resultStillCurrent: () =>
      viewStillCurrent() && mutationRevision === revision,
  }
}

async function finishLeaseAction(
  action: ReturnType<typeof beginLeaseAction>,
  leaseId: string,
  error: string,
  report?: WorkspaceSupportReport,
): Promise<void> {
  if (action.viewStillCurrent()) await readBackAfterMutation()
  if (error && action.resultStillCurrent()) {
    actionError.value = error
    actionErrorLeaseId.value = leaseId
    failedAction.value = report ? { leaseId, report } : null
  }
  setWorking(leaseId)
  polling.reschedule()
}

function cancelPendingDesktopView(): void {
  popupBlockedLeaseId.value = null
  pendingLeaseDesktop?.cancel()
  pendingLeaseDesktop = null
  cancelCollaborationDesktop()
}

async function enter(lease: WorkspaceLease, mode: DesktopOpenMode = 'new-tab', retryFailed = false) {
  const normalEntry = showEnterButton(lease)
  if (
    !isActiveOperator.value || scope.value !== 'current' ||
    lease.user_id !== props.user.id ||
    !canEnter(lease) ||
    working.value.has(lease.id) || openingLeaseDesktop.value || collaborationWorking.value ||
    (!normalEntry && (!retryFailed || mode !== 'new-tab' || connectionFailureLeaseId.value !== lease.id)) ||
    (mode === 'current-page' && popupBlockedLeaseId.value !== lease.id)
  ) return
  if (isDesktopOperationBusy()) {
    popupBlockedLeaseId.value = null
    actionError.value = desktopOperationBusyGuidance
    actionErrorLeaseId.value = lease.id
    return
  }
  const handoff = prepareDesktopHandoff(mode)
  if (!handoff) {
    if (normalEntry) {
      clearActionError()
      popupBlockedLeaseId.value = lease.id
    } else {
      actionError.value = '浏览器未能打开新标签页。请允许本站打开弹出式窗口后重试。'
      actionErrorLeaseId.value = lease.id
    }
    return
  }
  popupBlockedLeaseId.value = null
  pendingLeaseDesktop = handoff
  const action = beginLeaseAction(lease.id, 'connect')
  actionNotice.value = null
  let operationError = ''
  let report: WorkspaceSupportReport | undefined
  try {
    await runDesktopOperation(() => enterWorkspace(
      props.api,
      lease,
      getOrCreateEnterOperationKey(lease.id),
      handoff,
    ))
    if (action.viewStillCurrent()) syncHandoffLeaseIds()
  } catch (error) {
    report = createWorkspaceSupportReport(workspaceEntryAction(lease.status), error, lease.id)
    operationError = workspaceErrorMessage(error)
  } finally {
    handoff.cancel()
    if (pendingLeaseDesktop === handoff) pendingLeaseDesktop = null
    await finishLeaseAction(action, lease.id, operationError, report)
  }
}

async function renew(lease: WorkspaceLease) {
  const minutes = durationPolicy.value?.default_renew_minutes
  if (!minutes || !props.api.getWorkspaceDurationPolicy) return
  if (
    lease.user_id !== props.user.id ||
    !canRenew(lease) ||
    working.value.has(lease.id)
  ) return
  const action = beginLeaseAction(lease.id, 'renew')
  let operationError = ''
  try {
    const current = await props.api.getWorkspaceDurationPolicy()
    if (!action.viewStillCurrent()) return
    if (current.default_renew_minutes !== minutes) {
      durationPolicy.value = current
      operationError = '续用时长已更新，请核对后再次续用。'
      return
    }
    const updated = await props.api.renewLease(lease.id, {
      duration_minutes: minutes,
      idempotency_key: createIdempotencyKey('lease-renew'),
    })
    if (!action.viewStillCurrent()) return
    leases.value = leases.value.map((item) =>
      item.id === updated.id ? { ...item, ...updated } : item,
    )
    if (action.resultStillCurrent()) {
      actionNotice.value = {
        leaseId: lease.id, message: `工作空间租约已续用 ${durationLabel(minutes)}。`,
      }
      emit('leasesChanged')
    }
  } catch (error) {
    operationError = workspaceErrorMessage(error)
  } finally {
    await finishLeaseAction(action, lease.id, operationError)
  }
}

function ownLeaseForConfirmation(id: string | null): WorkspaceLease | null {
  if (!id || scope.value !== 'current') return null
  return leases.value.find((lease) => lease.id === id && lease.user_id === props.user.id) ?? null
}

function leaseConfirmationTarget(lease: WorkspaceLease): string {
  if (lease.hospital_access_revoked) return '医院访问授权已失效的租约'
  return [
    lease.hospital_name || '医院信息待同步',
    lease.environment_name || '远程环境',
    lease.workspace_name,
  ].filter(Boolean).join(' · ')
}

function beginEndCollaboration(session: CollaborationSession, event: MouseEvent): void {
  if (!isActiveOperator.value || scope.value !== 'current' || !session.capabilities.end ||
      collaborationWorking.value || endSession.value) return
  collaborationReturnFocus = event.currentTarget as HTMLElement
  endSession.value = session.id
}

function cancelEndCollaboration(): void {
  if (!collaborationWorking.value) endSession.value = null
}

watch(leases, () => {
  if (releasePendingId.value && !releasePending.value) cancelRelease()
  if (disconnectPendingId.value && !disconnectPending.value) cancelDisconnect()
  if (endSession.value && !activeEndConfirmation.value && !collaborationWorking.value) {
    endSession.value = null
  }
})

async function release(lease: WorkspaceLease) {
  if (!canRelease(lease) || working.value.has(lease.id) || releasePendingId.value || disconnectPendingId.value) return
  releaseReturnFocus = document.activeElement as HTMLElement | null
  releasePendingId.value = lease.id
  await nextTick()
  releaseDialog.value?.querySelector<HTMLElement>('button')?.focus()
}

async function disconnect(lease: WorkspaceLease) {
  if (!canDisconnect(lease) || working.value.has(lease.id) || releasePendingId.value || disconnectPendingId.value) return
  disconnectReturnFocus = document.activeElement as HTMLElement | null
  disconnectPendingId.value = lease.id
  await nextTick()
  disconnectDialog.value?.querySelector<HTMLElement>('button')?.focus()
}

function cancelRelease(): void {
  releasePendingId.value = null
  void nextTick(() => {
    releaseReturnFocus?.focus()
    releaseReturnFocus = null
  })
}

function handleReleaseDialogKeydown(event: KeyboardEvent): void {
  if (event.key === 'Escape') {
    event.preventDefault()
    cancelRelease()
    return
  }
  if (event.key !== 'Tab' || !releaseDialog.value) return
  const controls = Array.from(
    releaseDialog.value.querySelectorAll<HTMLElement>('button:not([disabled])'),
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

function cancelDisconnect(): void {
  disconnectPendingId.value = null
  void nextTick(() => {
    disconnectReturnFocus?.focus()
    disconnectReturnFocus = null
  })
}

function handleDisconnectDialogKeydown(event: KeyboardEvent): void {
  if (event.key === 'Escape') {
    event.preventDefault()
    cancelDisconnect()
    return
  }
  if (event.key !== 'Tab' || !disconnectDialog.value) return
  const controls = Array.from(
    disconnectDialog.value.querySelectorAll<HTMLElement>(
      'button:not([disabled])',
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

async function confirmRelease(): Promise<void> {
  const lease = releasePending.value
  if (
    !lease ||
    lease.user_id !== props.user.id ||
    !canRelease(lease) ||
    working.value.has(lease.id)
  ) return
  releasePendingId.value = null
  const action = beginLeaseAction(lease.id, 'release')
  actionNotice.value = null
  let operationError = ''
  let report: WorkspaceSupportReport | undefined
  try {
    const updated = await props.api.releaseLease(lease.id)
    clearRememberedLease(lease.id)
    clearEnterOperationKey(lease.id)
    closeHandoffWindow(lease.id)
    if (!action.viewStillCurrent()) return
    leases.value = leases.value.map((item) =>
      item.id === updated.id ? { ...item, ...updated } : item,
    )
    syncHandoffLeaseIds()
    rememberedLeaseId.value = getRememberedLeaseId()
    if (action.resultStillCurrent()) {
      actionNotice.value = {
        leaseId: lease.id, message: '工作空间已进入释放流程。',
      }
      emit('leasesChanged')
    }
  } catch (error) {
    report = createWorkspaceSupportReport('release', error, lease.id)
    operationError = workspaceErrorMessage(error)
  } finally {
    await finishLeaseAction(action, lease.id, operationError, report)
  }
}

async function confirmDisconnect(): Promise<void> {
  const lease = disconnectPending.value
  if (
    !lease ||
    lease.user_id !== props.user.id ||
    !canDisconnect(lease) ||
    working.value.has(lease.id)
  ) return
  disconnectPendingId.value = null
  const action = beginLeaseAction(lease.id, 'disconnect')
  actionNotice.value = null
  let operationError = ''
  let report: WorkspaceSupportReport | undefined
  try {
    if (!props.api.disconnectLease) {
      throw new Error('disconnect endpoint unavailable')
    }
    const updated = await props.api.disconnectLease(lease.id, {
      idempotency_key: getOrCreateDisconnectOperationKey(lease.id),
    })
    clearDisconnectOperationKey(lease.id)
    closeHandoffWindow(lease.id)
    if (!action.viewStillCurrent()) return
    leases.value = leases.value.map((item) =>
      item.id === updated.id ? { ...item, ...updated } : item,
    )
    syncHandoffLeaseIds()
    if (action.resultStillCurrent()) {
      actionNotice.value = {
        leaseId: lease.id,
        message: updated.status === 'DISCONNECTED'
          ? '远程桌面已断开，租约仍保留，可按需重连。'
          : '已请求断开远程桌面，正在等待服务端确认。',
      }
    }
  } catch (error) {
    report = createWorkspaceSupportReport('disconnect', error, lease.id)
    operationError = workspaceErrorMessage(error)
  } finally {
    await finishLeaseAction(action, lease.id, operationError, report)
  }
}

function retryFailedConnection(): void {
  const leaseId = connectionFailureLeaseId.value
  if (!leaseId) return
  const lease = leases.value.find((item) => item.id === leaseId)
  if (lease) void enter(lease, 'new-tab', true)
}

watch([leases, ownedCollaborations], () => {
  if (popupBlockedLeaseId.value && !leases.value.some((lease) =>
    lease.id === popupBlockedLeaseId.value && showEnterButton(lease),
  )) popupBlockedLeaseId.value = null
})

let mounted = false

function resetSessionShortcut(): void {
  pendingShortcutLeaseId =
    isActiveOperator.value ? props.initialLeaseId : undefined
}

function restoreHistorySearch(): void {
  if (window.location.pathname !== '/sessions') return
  const saved = window.history.state?.personalHistory as
    | ({ owner: string; offset: number } & Partial<HistorySearch>)
    | undefined
  if (saved?.owner !== props.user.id) return
  if (Number.isSafeInteger(saved.offset) && saved.offset >= 0 && saved.offset <= 100_000 &&
      saved.offset % pageSize === 0) {
    offset.value = saved.offset
  }
  const status = saved.filters?.status
  historyStatus.value = isHistoryStatus(status) ? status : ''
  historyFrom.value = validCalendarDay(saved.localDates ? saved.localDates.from : saved.filters?.ended_from)
  historyTo.value = validCalendarDay(saved.localDates ? saved.localDates.to : saved.filters?.ended_to)
  if (historyDateRangeInvalid.value) {
    historyFrom.value = ''
    historyTo.value = ''
  }
  const localSearch = saved.localDates ? draftHistorySearch() : undefined
  if (localSearch && Object.keys(localSearch.filters).length > 0) {
    appliedHistorySearch.value = localSearch
  } else {
    // A browser history entry saved by an older client still means UTC days.
    const filters: LeaseListFilters = {}
    if (historyStatus.value) filters.status = historyStatus.value
    if (saved.localDates) {
      historyFrom.value = ''
      historyTo.value = ''
    } else {
      if (historyFrom.value) filters.ended_from = historyFrom.value
      if (historyTo.value) filters.ended_to = historyTo.value
    }
    appliedHistorySearch.value = Object.keys(filters).length > 0 ? { filters } : undefined
  }
}

function setLinkedSection(): void {
  scope.value = props.initialSection === 'history' ? 'history' : 'current'
  if (scope.value === 'history') restoreHistorySearch()
  if (!isActiveOperator.value || props.initialSection !== 'invitations') return
  const owner = props.user.id
  const navigation = props.sectionNavigationId
  void nextTick(() => {
    if (mounted && isActiveOperator.value && props.user.id === owner &&
        props.initialSection === 'invitations' && props.sectionNavigationId === navigation &&
        scope.value === 'current') {
      invitationHeading.value?.focus()
    }
  })
}

watch(
  [() => props.initialLeaseId, () => props.initialSection, () => props.sectionNavigationId,
    () => props.api, () => props.user.id, () => props.user.role, isActiveOperator],
  ([, , , api, owner, role, operator], [, , , previousApi, previousOwner, previousRole, previousOperator]) => {
    invalidateActionView()
    wakeNotice.value = ''
    if (api !== previousApi || owner !== previousOwner || role !== previousRole || operator !== previousOperator) {
      if (mounted) startCollaboration()
      leases.value = []
      wakeRequests.value = []
      total.value = 0
      freshness.value = null
      freshnessReceivedAt.value = null
      actionNotice.value = null
      appliedHistorySearch.value = undefined
      historyStatus.value = ''
      historyFrom.value = ''
      historyTo.value = ''
      historyFilterError.value = ''
    }
    resetSessionShortcut()
    offset.value = 0
    setLinkedSection()
    if (mounted) void load(offset.value, 'manual', true, scope.value)
  },
)

onMounted(() => {
  mounted = true
  startCollaboration()
  if (guestOnly.value) return
  resetSessionShortcut()
  setLinkedSection()
  void load().finally(() => {
    if (mounted) polling.start()
  })
})
onBeforeUnmount(() => {
  cancelPendingDesktopView()
  historyDialog.value?.close?.()
  historyReturnFocus = null
  releasePendingId.value = null
  releaseReturnFocus = null
  disconnectPendingId.value = null
  disconnectReturnFocus = null
  collaborationReturnFocus = null
  mounted = false
  polling.stop()
})
</script>

<template>
  <section ref="sessionSection" class="content-section" :class="{ 'guest-only': guestOnly }" aria-labelledby="sessions-title">
    <h1 v-if="guestOnly" id="sessions-title">我的协作</h1>
    <div v-else class="section-heading sessions-heading">
      <div class="sessions-heading-copy">
        <h1 id="sessions-title">我的会话</h1>
        <PageRefresh
          data-testid="session-freshness"
          :freshness="freshness"
          :received-at="freshnessReceivedAt"
          :stale="freshnessIsStale"
          :refreshing="refreshing"
          :disabled="requestInFlight"
          @refresh="refreshSessions"
        />
      </div>
      <div class="session-toolbar">
        <div class="session-scope-tabs segmented-control" role="tablist" aria-label="会话范围" @keydown="handleScopeKeydown">
          <button
            class="secondary-button"
            :class="{ 'active-tab': scope === 'current' }"
            type="button"
            role="tab"
            data-testid="scope-current"
            :aria-selected="scope === 'current'"
            :tabindex="scope === 'current' ? 0 : -1"
            @click="changeScope('current')"
          >
            当前会话
          </button>
          <button
            class="secondary-button"
            :class="{ 'active-tab': scope === 'history' }"
            type="button"
            role="tab"
            data-testid="scope-history"
            :aria-selected="scope === 'history'"
            :tabindex="scope === 'history' ? 0 : -1"
            @click="changeScope('history')"
          >
            历史记录
          </button>
        </div>
        <div class="session-toolbar-actions">
          <a
            :href="helpPath('session-lifecycle')"
            class="ghost-button"
            data-testid="sessions-manual-link"
            @click.exact.prevent="navigate({ name: 'help', chapterId: 'session-lifecycle' })"
          >
            查看操作指南
          </a>
        </div>
      </div>
    </div>

    <section
      v-if="scope === 'current' && isActiveOperator && (guestOnly || collaborationStatus.enabled || initialSection === 'invitations')"
      class="session-card collaboration-panel"
      aria-labelledby="collaboration-invitations-title"
      data-testid="collaboration-invitations"
    >
      <h2 id="collaboration-invitations-title" ref="invitationHeading" tabindex="-1">协作邀请</h2>
      <div class="session-actions">
        <button class="secondary-button" type="button" :disabled="collaborationWorking" @click="refreshCollaboration">
          刷新协作状态
        </button>
        <details v-if="collaborationStatus.enabled && !guestOnly">
          <summary>其他邀请方式</summary>
          <button class="ghost-button" type="button" :disabled="collaborationWorking" @click="generateCode">
            生成配对码
          </button>
        </details>
      </div>
      <p v-if="!collaborationStatus.enabled && !collaborationStale" class="muted" role="status">协作邀请暂不可用，请刷新协作状态。</p>
      <p v-else-if="(guestOnly || initialSection === 'invitations') && !collaborationStatus.invitations.length && !collaborationStale" class="muted" role="status">暂无待处理邀请。</p>
      <p v-if="pairing" role="status">
        配对码 <strong>{{ pairing.code }}</strong>，有效至 {{ formatDate(pairing.expires_at) }}。请发给当前桌面的持有人。
      </p>
      <div v-for="invitation in collaborationStatus.invitations" :key="invitation.id" class="collaboration-row">
        <div class="invitation-copy">
          <strong>{{ invitation.owner_display_name }} 邀请你共同操作远程桌面</strong>
          <p v-if="invitation.hospital_name || invitation.environment_name">
            {{ [invitation.hospital_name, invitation.environment_name].filter(Boolean).join(' · ') }}
          </p>
          <p class="muted">邀请有效至 {{ formatDate(invitation.expires_at) }}。仅限本次协作，不会新增医院访问权限。</p>
        </div>
        <div class="session-actions">
          <button class="primary-button" type="button" :disabled="collaborationWorking || collaborationStale || !!enteringInvitation" @click="accept(invitation)">
            接受并进入
          </button>
          <button class="secondary-button" type="button" :disabled="collaborationWorking || collaborationStale" @click="decline(invitation)">
            拒绝
          </button>
        </div>
      </div>
    </section>
    <p v-if="scope === 'current' && (enteringInvitation || collaborationNotice)" class="notice" role="status">
      {{ enteringInvitation ? '正在准备协作桌面，请保留新标签页。' : collaborationNotice }}
    </p>
    <p v-if="scope === 'current' && (collaborationError || collaborationStale)" class="notice error-notice" role="alert">
      {{ collaborationError || '协作状态暂时无法刷新。' }}
    </p>
    <section
      v-if="scope === 'current' && guestCollaborations.length"
      class="session-card collaboration-panel"
      aria-labelledby="active-collaboration-title"
    >
      <h2 id="active-collaboration-title">协作中</h2>
      <p class="muted">发起人需保持桌面连接。退出后需重新受邀才能加入。文件上传和下载遵循本次租约的设置。</p>
      <div v-for="session in guestCollaborations" :key="session.id" class="collaboration-row">
        <p role="status">
          {{ session.owner_display_name }} 的桌面 · {{ presenceLabel(session) }}
        </p>
        <div class="session-actions">
          <button
            v-if="session.capabilities.connect && enteringInvitation !== session.id"
            class="primary-button"
            type="button"
            :disabled="collaborationWorking || collaborationStale || openingLeaseDesktop"
            @click="connectCollaboration(session)"
          >
            {{ isCollaborationPopupBlocked(session) ? '重试打开新标签页' : '打开协作桌面' }}
          </button>
          <button
            v-if="session.capabilities.connect && isCollaborationPopupBlocked(session)"
            class="secondary-button"
            type="button"
            :disabled="collaborationWorking || collaborationStale || openingLeaseDesktop"
            @click="connectCollaboration(session, 'current-page')"
          >
            在本页打开
          </button>
          <button
            v-if="session.capabilities.leave"
            class="secondary-button"
            type="button"
            :disabled="collaborationWorking"
            @click="leave(session)"
          >
            退出协作
          </button>
        </div>
        <p v-if="session.capabilities.connect && isCollaborationPopupBlocked(session)" class="notice warning-notice" role="status">
          {{ desktopPopupGuidance }}
        </p>
      </div>
    </section>


    <p v-if="!guestOnly && durationError && leases.some(canRenew)" class="notice" role="status">
      {{ durationError }} <button class="secondary-button" type="button" @click="reloadDuration">重新读取续用时长</button>
    </p>
    <SessionActionFeedback
      v-if="!guestOnly"
      :notice="showPageNotice ? actionNotice?.message : undefined"
      :error="showPageError ? actionError : undefined"
      :report="showPageError && user.role === 'OPERATOR' ? failedAction?.report : undefined"
      @dismiss="clearActionError"
    />
    <p v-if="!guestOnly && shortcutMissing" class="notice" role="status">
      未在当前会话中读到该租约。请刷新状态或查看历史记录。
    </p>
    <form
      v-if="!guestOnly && scope === 'history'"
      class="session-history-filters control-grid"
      data-testid="history-filters"
      @submit.prevent="applyHistoryFilters"
    >
      <label class="control-field">
        <span>结束状态</span>
        <select v-model="historyStatus" data-testid="history-status-filter">
          <option value="">全部结束状态</option>
          <option value="RELEASED">{{ leaseStatusLabels.RELEASED }}</option>
          <option value="EXPIRED">{{ leaseStatusLabels.EXPIRED }}</option>
          <option value="FORCE_RELEASED">{{ leaseStatusLabels.FORCE_RELEASED }}</option>
        </select>
      </label>
      <label class="control-field">
        <span>实际结束时间从</span>
        <input
          v-model="historyFrom"
          type="date"
          min="1000-01-01"
          max="9999-12-31"
          data-testid="history-from-filter"
        />
      </label>
      <label class="control-field">
        <span>实际结束时间至</span>
        <input
          v-model="historyTo"
          type="date"
          min="1000-01-01"
          max="9999-12-31"
          data-testid="history-to-filter"
        />
      </label>
      <div class="filter-actions">
        <button
          class="primary-button"
          type="submit"
          data-testid="history-apply-filters"
        >
          筛选
        </button>
        <button
          class="ghost-button"
          type="button"
          :disabled="!historyHasFilters && !historyFilterError"
          data-testid="history-clear-filters"
          @click="clearHistoryFilters"
        >
          清空
        </button>
      </div>
      <p class="source-state session-history-filter-help">
        <template v-if="appliedHistoryFilters?.ended_from || appliedHistoryFilters?.ended_to">
          已恢复旧的 UTC 日期筛选。重新筛选后按本地日期查询。
        </template>
        <template v-else>按本地结束日期查询。清空日期可查看未记录结束时间的会话。</template>
      </p>
      <p
        v-if="historyFilterError"
        class="form-error"
        role="alert"
        data-testid="history-filter-error"
      >
        {{ historyFilterError }}
      </p>
    </form>

    <template v-if="!guestOnly && scope === 'current'">
      <p v-if="wakeNotice" role="status" class="notice">{{ wakeNotice }}</p>
      <WorkspaceWakeStatus
        v-for="item in wakeRequests"
        :key="`${user.id}-${item.request_id}`"
        :api="api"
        :item="item"
        :stale="freshnessIsStale"
        @cancelled="wakeCancelled(item.request_id)"
        @refresh="load(0, 'manual', true)"
      />
    </template>
    <StatePanel
      v-if="!guestOnly && state === 'loading'"
      :title="scope === 'current' ? '正在读取当前会话' : '正在读取历史记录'"
      variant="loading"
      :message="
        scope === 'current'
          ? '正在读取当前账号的活动租约。'
          : '正在读取当前账号的历史租约。'
      "
    />
    <StatePanel
      v-else-if="!guestOnly && state === 'error'"
      title="我的会话加载失败"
      variant="error"
      severity="error"
      :message="errorMessage"
      action-label="重试"
      @retry="load"
    />
    <StatePanel
      v-else-if="!guestOnly && leases.length === 0 && !(scope === 'current' && wakeRequests.length)"
      :title="
        scope === 'current'
          ? '暂无当前会话'
          : appliedHistoryFilters
            ? '没有符合条件的历史记录'
            : '暂无历史记录'
      "
      :message="
        scope === 'current'
          ? '从医院详情选择一个已启用的远程环境，即可申请工作空间。'
          : appliedHistoryFilters
            ? '请调整结束状态或日期后重试。'
            : '工作空间使用结束后，记录会显示在这里。'
      "
      :action-label="scope === 'current' && isActiveOperator ? '去医院目录' : undefined"
      @retry="navigate({ name: 'directory' })"
    />
    <div
      v-else-if="!guestOnly && scope === 'history'"
      class="session-history-table-wrap"
      data-testid="history-table-wrap"
    >
      <table class="session-history-table responsive-table" role="table" data-testid="history-table">
        <thead>
          <tr>
            <th scope="col">医院和环境</th>
            <th scope="col" class="history-number">实际结束</th>
            <th scope="col" class="history-number">实际占用</th>
            <th scope="col">操作</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="lease in historicalLeases" :key="lease.id">
            <td class="history-identity">
              <span v-if="lease.hospital_access_revoked" class="muted">访问授权已失效</span>
              <template v-else>
                <span class="history-title">
                  <strong>{{ lease.hospital_name || '医院信息待同步' }}</strong>
                  <span :class="['status-pill', statusTone(lease.status)]">{{ statusLabel(lease) }}</span>
                </span>
                <span class="history-secondary">{{ lease.environment_name || '远程环境未记录' }}</span>
              </template>
            </td>
            <td class="history-number" data-label="实际结束">
              <div>
                <time v-if="lease.released_at" :datetime="lease.released_at">{{ formatTableDate(lease.released_at) }}</time>
                <template v-else>暂无记录</template>
                <span class="history-secondary">
                  {{ historyEndMethod(lease) === '未记录' ? '结束方式未记录' : historyEndMethod(lease) }}
                </span>
              </div>
            </td>
            <td class="history-number" data-label="实际占用"><span>{{ duration(lease) }}</span></td>
            <td class="history-action-cell">
              <div class="history-actions">
                <button type="button" class="ghost-button compact-button" @click="openHistoryDetail(lease, $event)">
                  查看详情
                </button>
                <button v-if="canReapply(lease)" type="button" class="secondary-button compact-button" @click="reapply(lease)">
                  再次申请
                </button>
              </div>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
    <div v-else-if="!guestOnly" class="session-list">
      <article
        v-for="lease in leases"
        :key="lease.id"
        :data-lease-id="lease.id"
        :tabindex="initialLeaseId === lease.id ? -1 : undefined"
        :class="[
          'session-card',
          { highlighted: lease.id === rememberedLeaseId || lease.id === initialLeaseId },
        ]"
      >
        <header class="lease-card-heading">
          <div class="lease-card-identity">
            <h2>{{ lease.hospital_name || '医院信息待同步' }}</h2>
            <p class="session-environment">
              {{ lease.environment_name || '远程环境' }} ·
              {{ lease.workspace_name || '工作空间' }}
            </p>
          </div>
          <div class="lease-card-status">
            <span :class="['status-pill', statusTone(lease.status)]">{{ statusLabel(lease) }}</span>
            <span v-if="remainingByLeaseId.get(lease.id)?.expiringSoon" class="status-pill tone-warning">
              即将到期
            </span>
          </div>
        </header>
        <div v-if="canRenew(lease)" class="lease-renewal" :class="{ 'lease-renewal-warning': remainingByLeaseId.get(lease.id)?.expiringSoon }">
          <div class="lease-renewal-time">
            <p v-if="remainingByLeaseId.has(lease.id)" class="lease-remaining" data-testid="lease-remaining">
              {{ remainingByLeaseId.get(lease.id)?.label }}
            </p>
            <p class="source-state">
              预计结束 {{ formatDate(lease.expected_end_at) }} · 到期自动断开
            </p>
          </div>
          <button
            class="secondary-button"
            type="button"
            :disabled="working.has(lease.id) || !durationPolicy"
            @click="renew(lease)"
          >
            <template v-if="working.get(lease.id) === 'renew'">续用中…</template>
            <template v-else>续用{{ durationPolicy ? ' ' + durationLabel(durationPolicy.default_renew_minutes) : '' }}</template>
          </button>
        </div>
        <p v-if="lease.hospital_access_revoked" class="muted">医院访问授权已失效。</p>
        <div v-if="scope === 'current'" class="session-actions">
          <button
            v-if="showEnterButton(lease)"
            class="primary-button"
            type="button"
            :disabled="working.has(lease.id) || openingLeaseDesktop || collaborationWorking"
            @click="enter(lease)"
          >
            {{
              working.get(lease.id) === 'connect'
                ? '连接中…'
                : popupBlockedLeaseId === lease.id
                  ? '重试打开新标签页'
                  : connectionFailureLeaseId === lease.id
                    ? '重试连接'
                    : lease.status === 'DISCONNECTED'
                      ? '重连'
                      : '进入工作空间'
            }}
          </button>
          <button
            v-if="showEnterButton(lease) && popupBlockedLeaseId === lease.id"
            class="secondary-button"
            type="button"
            :disabled="working.has(lease.id) || openingLeaseDesktop || collaborationWorking"
            @click="enter(lease, 'current-page')"
          >
            在本页打开
          </button>
          <button
            v-if="canDisconnect(lease)"
            class="secondary-button"
            type="button"
            :disabled="working.has(lease.id)"
            @click="disconnect(lease)"
          >
            {{ working.get(lease.id) === 'disconnect' ? '断开中…' : '断开连接' }}
          </button>
          <button
            v-else-if="isDisconnecting(lease)"
            class="secondary-button"
            type="button"
            disabled
          >
            断开中…
          </button>
          <button
            v-if="canRelease(lease)"
            class="secondary-button danger-button"
            type="button"
            :disabled="working.has(lease.id)"
            @click="release(lease)"
          >
            {{ working.get(lease.id) === 'release' ? '释放中…' : '释放工作空间' }}
          </button>
        </div>
        <p v-if="scope === 'current' && showEnterButton(lease) && popupBlockedLeaseId === lease.id" class="notice warning-notice" role="status">
          {{ desktopPopupGuidance }}
        </p>
        <SessionActionFeedback
          v-if="actionNotice?.leaseId === lease.id || actionErrorLeaseId === lease.id"
          :notice="actionNotice?.leaseId === lease.id ? actionNotice.message : undefined"
          :error="actionErrorLeaseId === lease.id ? actionError : undefined"
          :report="user.role === 'OPERATOR' && failedAction?.leaseId === lease.id ? failedAction.report : undefined"
          :can-retry="connectionFailureLeaseId === lease.id && !showEnterButton(lease)"
          :retrying="working.get(lease.id) === 'connect'"
          @retry="retryFailedConnection"
          @dismiss="clearActionError"
        />
        <dl class="compact-details">
          <div>
            <dt>开始时间</dt>
            <dd>{{ formatDate(lease.started_at) }}</dd>
          </div>
          <div>
            <dt>已用时长</dt>
            <dd>{{ duration(lease) }}</dd>
          </div>
          <div v-if="lease.ticket_no">
            <dt>工单号</dt>
            <dd>{{ lease.ticket_no }}</dd>
          </div>
          <div v-if="lease.reason">
            <dt>使用原因</dt>
            <dd>{{ lease.reason }}</dd>
          </div>
          <div v-if="!lease.hospital_access_revoked">
            <dt>文件中转</dt>
            <dd>
              {{ transferPolicyLabel(lease) }}
              <span v-if="lease.file_transfer_available === false && transferPolicyLabel(lease) !== '未启用'" class="muted">
                · 暂不可用
              </span>
            </dd>
          </div>
        </dl>
        <template v-if="scope === 'current'">
          <div v-if="ownedCollaborations.has(lease.id)" class="collaboration-panel">
            <template v-for="session in [ownedCollaborations.get(lease.id)!]" :key="session.id">
              <h3>桌面协作<span v-if="!lease.hospital_access_revoked"> · {{ session.guest_display_name }}</span></h3>
              <p role="status">
                {{ presenceLabel(session) }}
                <span v-if="session.state === 'invited' && session.invitation_expires_at">
                  · 有效至 {{ formatDate(session.invitation_expires_at) }}
                </span>
              </p>
              <div class="session-actions">
                <button
                  v-if="session.capabilities.connect && !lease.hospital_access_revoked"
                  class="secondary-button"
                  type="button"
                  :disabled="collaborationWorking || collaborationStale || openingLeaseDesktop"
                  @click="connectCollaboration(session)"
                >
                  {{ isCollaborationPopupBlocked(session) ? '重试打开新标签页' : '打开协作桌面' }}
                </button>
                <button
                  v-if="session.capabilities.connect && !lease.hospital_access_revoked && isCollaborationPopupBlocked(session)"
                  class="secondary-button"
                  type="button"
                  :disabled="collaborationWorking || collaborationStale || openingLeaseDesktop"
                  @click="connectCollaboration(session, 'current-page')"
                >
                  在本页打开
                </button>
                <button
                  v-if="session.capabilities.end"
                  class="secondary-button danger-button"
                  type="button"
                  :disabled="collaborationWorking || endSession !== null"
                  @click="beginEndCollaboration(session, $event)"
                >
                  结束协作
                </button>
              </div>
              <p v-if="session.capabilities.connect && !lease.hospital_access_revoked && isCollaborationPopupBlocked(session)" class="notice warning-notice" role="status">
                {{ desktopPopupGuidance }}
              </p>
              <div
                v-if="endSession === session.id && session.capabilities.end"
                class="inline-confirmation"
                role="alertdialog"
                aria-modal="false"
                :aria-labelledby="`end-collaboration-title-${session.id}`"
                :aria-describedby="`end-collaboration-target-${session.id} end-collaboration-effect-${session.id}`"
                data-testid="end-collaboration-dialog"
                @keydown.esc.prevent.stop="cancelEndCollaboration"
              >
                <h4 :id="`end-collaboration-title-${session.id}`">确认结束协作</h4>
                <ConfirmationTarget
                  :id="`end-collaboration-target-${session.id}`"
                  :target="leaseConfirmationTarget(lease)"
                />
                <p :id="`end-collaboration-effect-${session.id}`">结束后，两人的远程桌面都会断开。</p>
                <div class="session-actions">
                  <button class="secondary-button" type="button" :disabled="collaborationWorking" @click="cancelEndCollaboration">
                    取消
                  </button>
                  <button
                    class="secondary-button"
                    type="button"
                    :disabled="collaborationWorking"
                    @click="endCollaboration(session, false)"
                  >
                    结束并保留租约
                  </button>
                  <button
                    class="primary-button danger-button"
                    type="button"
                    :disabled="collaborationWorking"
                    @click="endCollaboration(session, true)"
                  >
                    结束协作并释放
                  </button>
                </div>
              </div>
            </template>
          </div>
          <div v-else-if="collaborationStatus.enabled && lease.collaboration_available" class="collaboration-panel">
            <button
              v-if="inviteLease !== lease.id"
              class="secondary-button"
              type="button"
              :disabled="collaborationWorking"
              @click="setInviteLease(lease.id)"
            >
              发起协作
            </button>
            <template v-else-if="!pairingMode">
              <p class="muted">可邀请没有该医院权限的同事共同操作本次桌面。协作结束后，临时权限自动失效。</p>
              <form class="session-actions" @submit.prevent="searchRecipients(lease.id)">
                <label>
                  姓名或账号
                  <input
                    v-model="recipientQuery"
                    type="search"
                    maxlength="80"
                    placeholder="至少输入 2 个字符"
                    autocomplete="off"
                    :disabled="collaborationWorking"
                  />
                </label>
                <button
                  class="secondary-button"
                  type="submit"
                  :disabled="collaborationWorking || recipientQuery.trim().length < 2"
                >
                  搜索
                </button>
                <button
                  class="ghost-button"
                  type="button"
                  :disabled="collaborationWorking"
                  @click="setPairingMode(true)"
                >
                  使用配对码
                </button>
                <button
                  class="secondary-button"
                  type="button"
                  :disabled="collaborationWorking"
                  @click="setInviteLease(null)"
                >
                  取消
                </button>
              </form>
              <p v-if="recipientOptions?.length === 0" role="status">没有匹配的运维账号。</p>
              <div
                v-for="option in recipientOptions"
                :key="option.user_id"
                class="collaboration-row"
              >
                <p>
                  <strong>{{ option.display_name }}</strong>
                  <span class="muted"> · {{ option.account_hint }}</span>
                </p>
                <button
                  class="primary-button"
                  type="button"
                  :aria-label="`邀请 ${option.display_name}（${option.account_hint}）`"
                  :disabled="collaborationWorking"
                  @click="inviteRecipient(lease.id, option.user_id)"
                >
                  邀请
                </button>
              </div>
            </template>
            <template v-else>
              <form class="session-actions" @submit.prevent="confirmRecipient(lease.id)">
                <label>
                  对方的配对码
                  <input v-model="pairingInput" type="text" maxlength="32" autocomplete="off" :disabled="collaborationWorking" />
                </label>
                <button class="secondary-button" type="submit" :disabled="collaborationWorking || !pairingInput.trim()">
                  核对受邀人
                </button>
                <button class="secondary-button" type="button" :disabled="collaborationWorking" @click="setPairingMode(false)">
                  搜索账号
                </button>
                <button class="secondary-button" type="button" :disabled="collaborationWorking" @click="setInviteLease(null)">
                  取消
                </button>
              </form>
              <div v-if="recipient" class="collaboration-row">
                <p>邀请 <strong>{{ recipient.display_name }}</strong> 共同操作当前桌面？</p>
                <button class="primary-button" type="button" :disabled="collaborationWorking" @click="invite(lease.id)">
                  确认邀请
                </button>
              </div>
            </template>
          </div>
        </template>
        <p
          v-if="scope === 'current' && lease.status === 'UNKNOWN'"
          class="muted"
          data-testid="unknown-lease-hint"
        >
          状态待确认，请联系管理员。
        </p>
        <p
          v-if="scope === 'current' && lease.status === 'RELEASING'"
          class="muted"
          data-testid="release-recovery-hint"
        >
          系统正在完成受控释放；如长时间未完成，请联系管理员处理。请勿重复申请同一工作空间。
        </p>
        <div
          v-if="scope === 'current' && handoffLeaseIds.has(lease.id)"
          class="handoff-actions"
        >
          <p class="muted" role="status">
            远程桌面已在新标签页打开。请切换标签页使用远程桌面，在此页管理断开与释放。
          </p>
        </div>
      </article>
    </div>
    <dialog
      v-if="!guestOnly && historyLease"
      ref="historyDialog"
      class="modal-card history-dialog"
      aria-labelledby="history-detail-title"
      @cancel.prevent="closeHistoryDetail"
    >
      <h2 id="history-detail-title">申请历史详情</h2>
      <p v-if="historyLease.hospital_access_revoked" class="notice">
        医院访问授权已失效。此处仅保留本次申请的时间和状态。
      </p>
      <dl class="compact-details">
        <template v-if="!historyLease.hospital_access_revoked">
          <div>
            <dt>医院和环境</dt>
            <dd>
              {{ historyLease.hospital_name || '医院信息未记录' }} ·
              {{ historyLease.environment_name || '远程环境未记录' }}
            </dd>
          </div>
          <div>
            <dt>原工作空间</dt>
            <dd>{{ historyLease.binding_history_state === 'RECORDED' ? '已记录历史绑定' : '原工作空间未记录' }}</dd>
          </div>
          <div v-if="historyLease.workspace_name">
            <dt>当前业务名称</dt>
            <dd>{{ historyLease.workspace_name }}</dd>
          </div>
        </template>
        <div>
          <dt>状态</dt>
          <dd>{{ statusLabel(historyLease) }}</dd>
        </div>
        <div>
          <dt>结束方式</dt>
          <dd>{{ historyEndMethod(historyLease) }}</dd>
        </div>
        <div>
          <dt>租约开始</dt>
          <dd>{{ formatDate(historyLease.started_at) }}</dd>
        </div>
        <div>
          <dt>实际结束</dt>
          <dd>{{ formatDate(historyLease.released_at) }}</dd>
        </div>
        <div>
          <dt>实际占用</dt>
          <dd>{{ duration(historyLease) }}</dd>
        </div>
      </dl>
      <p
        v-if="!historyLease.hospital_access_revoked && !canReapply(historyLease) && isActiveOperator"
        class="muted"
      >
        当前无法定位可申请的环境，可前往医院目录查找。
      </p>
      <div class="form-actions history-dialog-actions">
        <button class="secondary-button" type="button" autofocus @click="closeHistoryDetail">
          关闭
        </button>
        <button v-if="canReapply(historyLease)" class="primary-button" type="button" @click="reapply(historyLease)">
          再次申请
        </button>
      </div>
    </dialog>
    <div v-if="!guestOnly && releasePending" class="modal-backdrop" role="presentation">
      <section
        ref="releaseDialog"
        class="modal-card confirmation-dialog"
        role="alertdialog"
        aria-modal="true"
        aria-labelledby="release-confirm-title"
        aria-describedby="release-confirm-target release-confirm-effect"
        data-testid="release-dialog"
        @keydown="handleReleaseDialogKeydown"
      >
        <h2 id="release-confirm-title">确认释放工作空间？</h2>
        <ConfirmationTarget id="release-confirm-target" :target="leaseConfirmationTarget(releasePending)" />
        <p id="release-confirm-effect" class="muted">
          正在进行的远程操作可能会中断，释放后可按状态重新申请。
        </p>
        <p v-if="releasePending?.workspace_policy === 'POOL'" class="muted">
          共享池释放前，请确认已退出 VPN，并已处理 Windows 本地文件。
        </p>
        <div class="form-actions">
          <button class="secondary-button" type="button" @click="cancelRelease">
            取消
          </button>
          <button
            class="primary-button danger-button"
            type="button"
            :disabled="!canRelease(releasePending) || working.has(releasePending.id)"
            @click="confirmRelease"
          >
            {{
              working.get(releasePending.id) === 'release'
                ? '释放中…'
                : '确认释放工作空间'
            }}
          </button>
        </div>
      </section>
    </div>
    <div v-if="!guestOnly && disconnectPending" class="modal-backdrop" role="presentation">
      <section
        ref="disconnectDialog"
        class="modal-card confirmation-dialog"
        role="alertdialog"
        aria-modal="true"
        aria-labelledby="disconnect-confirm-title"
        aria-describedby="disconnect-confirm-target disconnect-confirm-effect"
        data-testid="disconnect-dialog"
        @keydown="handleDisconnectDialogKeydown"
      >
        <h2 id="disconnect-confirm-title">确认断开远程桌面？</h2>
        <ConfirmationTarget id="disconnect-confirm-target" :target="leaseConfirmationTarget(disconnectPending)" />
        <p id="disconnect-confirm-effect" class="muted">
          断开远程桌面后，租约会保留，可按需重连。工作完成后可单独释放工作空间。
        </p>
        <div class="form-actions">
          <button
            class="secondary-button"
            type="button"
            @click="cancelDisconnect"
          >
            取消
          </button>
          <button
            class="primary-button"
            type="button"
            :disabled="!canDisconnect(disconnectPending) || working.has(disconnectPending.id)"
            data-testid="confirm-disconnect"
            @click="confirmDisconnect"
          >
            {{ working.get(disconnectPending.id) === 'disconnect' ? '断开中…' : '确认断开' }}
          </button>
        </div>
      </section>
    </div>
    <AccessPagination
      v-if="!guestOnly && showPagination"
      always
      label="分页"
      :offset="offset"
      :limit="pageSize"
      :total="total"
      :disabled="requestInFlight"
      @update:offset="changePage"
    >
      <template #summary><span class="muted">{{ pageSummary }}</span></template>
    </AccessPagination>
  </section>
</template>

<style scoped>
.guest-only {
  width: min(100%, 720px);
  margin: var(--space-6) auto;
}
.guest-only h1 {
  font-size: 1.25rem;
}
.invitation-copy {
  flex: 1 1 18rem;
  min-width: 0;
  overflow-wrap: anywhere;
}
.invitation-copy p {
  margin: 0.3rem 0 0;
}
.sessions-heading {
  flex-wrap: wrap;
  gap: var(--space-4) var(--space-6);
}
.sessions-heading-copy {
  flex: 1 1 20rem;
  min-width: 0;
}
.session-toolbar,
.session-toolbar-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--space-2);
}
.session-scope-tabs {
  flex-wrap: nowrap;
}
.session-toolbar button {
  white-space: nowrap;
}
.lease-card-heading,
.lease-card-status,
.lease-renewal {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-start;
  gap: var(--space-2) var(--space-3);
}
.lease-card-heading,
.lease-renewal {
  justify-content: space-between;
}
.lease-card-identity {
  min-width: 0;
  flex: 1 1 12rem;
  overflow-wrap: anywhere;
}
.lease-card-heading h2,
.lease-card-heading p,
.lease-renewal p {
  margin: 0;
}
.lease-card-heading .session-environment {
  margin-top: var(--space-1);
}
.lease-renewal {
  align-items: center;
  margin-block: var(--space-4);
  padding: var(--space-3);
  background: var(--fe-page);
  border-radius: var(--fe-radius);
  font-variant-numeric: tabular-nums;
}
.lease-renewal-time {
  min-width: 0;
  flex: 1 1 12rem;
}
.lease-remaining {
  font-size: var(--text-md);
  font-weight: 600;
}
.lease-renewal-warning {
  background: var(--tone-warning-bg);
  color: var(--tone-warning-fg);
}
.session-history-filter-help,
.session-history-filters .form-error {
  grid-column: 1 / -1;
}
.session-history-table {
  min-width: 0;
  table-layout: fixed;
}
.session-history-table th:first-child {
  width: 38%;
}
.session-history-table th:last-child {
  width: 26%;
}
.session-history-table td {
  overflow-wrap: anywhere;
}
.history-secondary {
  display: block;
  margin-top: var(--space-1);
  color: var(--fe-muted);
}
.history-title {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--space-1) var(--space-2);
}
.history-number {
  text-align: end;
  font-variant-numeric: tabular-nums;
}
.history-number time {
  white-space: nowrap;
}
.history-actions {
  display: flex;
  flex-wrap: wrap;
  gap: var(--space-2);
}
.history-dialog-actions {
  margin-top: var(--space-4);
}
@media (max-width: 640px) {
  .sessions-heading-copy {
    flex-basis: 100%;
  }
  .session-history-table-wrap {
    border: 0;
    background: transparent;
  }
  .session-history-table.responsive-table tbody {
    display: grid;
    gap: var(--space-3);
  }
  .session-history-table.responsive-table tbody tr {
    border: 1px solid var(--fe-border);
    border-radius: var(--fe-radius);
    background: var(--fe-surface);
  }
  .history-number::before {
    text-align: start;
  }
  .history-action-cell .history-actions {
    width: 100%;
  }
}
.collaboration-panel {
  margin-block: 0.75rem;
}
.inline-confirmation {
  margin-block-start: var(--space-3);
  padding: var(--space-3);
  border: 1px solid var(--fe-border);
  border-radius: var(--fe-radius);
}
.collaboration-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 0.75rem;
}
</style>
