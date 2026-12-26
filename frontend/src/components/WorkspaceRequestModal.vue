<script setup lang="ts">
/* eslint-disable vue/html-self-closing */
import {
  computed,
  nextTick,
  onBeforeUnmount,
  onMounted,
  reactive,
  ref,
  useId,
  watch,
} from 'vue'

import type { PlatformApi, RemoteEnvironment, WorkspaceLease, WorkspaceWakeRequest } from '@/api/platform'
import { createBoundedPolling } from '@/freshnessPolling'
import WorkspaceWakeStatus from './WorkspaceWakeStatus.vue'
import { validationField } from '@/api/validationField'
import {
  desktopOperationBusyGuidance, desktopPopupGuidance, DesktopOperationBusy, isDesktopOperationBusy,
  prepareDesktopHandoff, runDesktopOperation, type DesktopHandoff, type DesktopOpenMode,
} from '@/desktopTab'
import {
  clearEnterOperationKey,
  createIdempotencyKey,
  enterWorkspace,
  getOrCreateEnterOperationKey,
  workspaceErrorMessage,
} from '@/workspaceFlow'
import {
  createWorkspaceSupportReport,
  isWorkspaceLeaseId,
  type WorkspaceSupportReport,
  workspaceEntryAction,
} from '@/workspaceSupportReport'
import { navigate } from '@/router'
import { isProductionEnvironment, productionImpactWarning } from '@/environmentType'
import { workspaceAssetCapacity, type WorkspaceOccupancyReadback } from '@/workspaceOccupancy'
import { useWorkspaceDuration } from '@/workspaceRequestDuration'
import LeaseSupportReference from './LeaseSupportReference.vue'
import WorkspaceOccupancySummary from './WorkspaceOccupancySummary.vue'
import WorkspaceAssetCapacity from './WorkspaceAssetCapacity.vue'
import ConfirmationTarget from './ConfirmationTarget.vue'
import EnvironmentTypeBadge from './EnvironmentTypeBadge.vue'

const props = defineProps<{
  api: PlatformApi
  environment: RemoteEnvironment
  hospitalName?: string
  capacityEnvironment?: RemoteEnvironment
  capacityCurrent?: boolean
  userId: string
  busyReadback?: WorkspaceOccupancyReadback | null
}>()

const emit = defineEmits<{
  close: []
  acquired: [lease: WorkspaceLease]
  opened: [lease: WorkspaceLease]
  released: [lease: WorkspaceLease]
  busy: [environmentId: string]
}>()

type RequestState =
  | 'EDITING'
  | 'ACQUIRING'
  | 'WAITING'
  | 'LEASE_ACQUIRED'
  | 'CONNECTING'
  | 'OPENED'
  | 'CONNECT_FAILED'
  | 'RELEASING'

const { policy, error: durationError, reload: reloadDuration, options: durationOptions } = useWorkspaceDuration(
  () => props.api, () => props.userId,
)
const form = reactive({
  reason: '',
  ticketNo: '',
  durationMinutes: 0,
})
watch(policy, value => { form.durationMinutes = value?.default_request_minutes ?? 0 }, { immediate: true })
let acquireKey = createIdempotencyKey('lease-acquire')
let requestRevision = 0
let pendingHandoff: DesktopHandoff | null = null
const requestState = ref<RequestState>('EDITING')
const popupBlocked = ref(false)
const lease = ref<WorkspaceLease | null>(null)
const wake = ref<WorkspaceWakeRequest | null>(null)
let wakeRead: AbortController | undefined
const wakePolling = createBoundedPolling({
  isActive: () => wake.value?.state === 'STARTING',
  intervalMs: () => 5_000,
  refresh: async () => {
    const pending = wake.value
    if (!pending) return null
    const owner = new AbortController()
    wakeRead = owner
    const page = await props.api.listMyLeases(0, 20, 'current', undefined, owner.signal)
    if (owner.signal.aborted || pending.request_id !== wake.value?.request_id) return null
    if (!Array.isArray(page.wake_requests)) return false
    const current = page.wake_requests.find(item =>
      item.request_id === pending.request_id && item.remote_environment_id === pending.remote_environment_id,
    )
    if (current) wake.value = current
    // A missing request may also mean cancellation or lost access. Never infer a lease
    // from the environment name or open a desktop without an explicit user action.
    else goToSessions()
    return true
  },
})
const wakeStale = computed(() => wakePolling.stale.value)
function stopWaiting() {
  wakeRead?.abort()
  wakePolling.stop()
  wake.value = null
}
const errorMessage = ref('')
const supportReport = ref<WorkspaceSupportReport | null>(null)
const busyRejected = computed(() =>
  supportReport.value?.action === 'acquire' &&
  supportReport.value.outcome === 'rejected' &&
  supportReport.value.code === 'WORKSPACE_BUSY',
)
const currentEnvironment = computed(() => props.capacityEnvironment ?? props.environment)
const production = computed(() => isProductionEnvironment(currentEnvironment.value.environment_type))
const showHospitalName = computed(() => Boolean(props.hospitalName && props.hospitalName !== props.environment.name))
const capacityBlocked = computed(() =>
  !lease.value && workspaceAssetCapacity(currentEnvironment.value, true).empty,
)
const dialog = ref<HTMLElement | null>(null)
const reasonInput = ref<HTMLTextAreaElement | null>(null)
const ticketInput = ref<HTMLInputElement | null>(null)
const reasonId = useId()
const reasonErrorId = useId()
const ticketId = useId()
const ticketErrorId = useId()
const fieldError = ref<{ field: 'reason' | 'ticket_no'; message: string } | null>(null)
const reasonError = computed(() => fieldError.value?.field === 'reason' ? fieldError.value.message : '')
const ticketError = computed(() => fieldError.value?.field === 'ticket_no' ? fieldError.value.message : '')
const submitting = computed(
  () =>
    requestState.value === 'ACQUIRING' ||
    requestState.value === 'CONNECTING' ||
    requestState.value === 'RELEASING',
)

const stateMessage: Record<Exclude<RequestState, 'EDITING'>, string> = {
  ACQUIRING: '正在确认工作空间状态',
  WAITING: '申请已提交，可关闭此窗口并在“我的会话”中查看进度。',
  LEASE_ACQUIRED: '租约已取得，正在准备远程桌面连接。',
  CONNECTING: '正在连接远程桌面，请稍候。',
  OPENED: '工作空间已在新标签页打开。',
  CONNECT_FAILED:
    '租约已保留但连接未完成，可以重试连接，或前往“我的会话”处理该租约。',
  RELEASING: '正在释放已取得租约，请稍候；释放完成前不能关闭此窗口。',
}

const requestSteps = ['填写申请', '取得租约', '连接远程桌面', '完成或恢复']
const requestStep = computed(() => {
  if (requestState.value === 'EDITING') return 1
  if (['ACQUIRING', 'LEASE_ACQUIRED', 'WAITING'].includes(requestState.value)) return 2
  if (requestState.value === 'CONNECTING') return 3
  return 4
})
const releaseConfirmOpen = ref(false)
const releaseConfirmDialog = ref<HTMLElement | null>(null)
const releaseConfirmTrigger = ref<HTMLElement | null>(null)
const releaseTarget = computed(() => {
  const confirmed = lease.value
  if (confirmed?.hospital_access_revoked) return '医院访问授权已失效的租约'
  return [
    props.hospitalName || confirmed?.hospital_name || '医院信息待同步',
    props.environment.name || confirmed?.environment_name || '远程环境',
    confirmed?.workspace_name,
  ].filter(Boolean).join(' · ')
})

function showFieldError(field: 'reason' | 'ticket_no', message: string): void {
  fieldError.value = { field, message }
  const revision = requestRevision
  void nextTick(() => {
    if (revision === requestRevision) (field === 'reason' ? reasonInput.value : ticketInput.value)?.focus()
  })
}

function reportMissingReason(): void {
  showFieldError('reason', '请填写使用原因。')
}

function clearFieldError(field: 'reason' | 'ticket_no'): void {
  if (fieldError.value?.field === field) fieldError.value = null
}

function clearFailure(): void {
  errorMessage.value = ''
  fieldError.value = null
  supportReport.value = null
}

function recordFailure(
  action: WorkspaceSupportReport['action'],
  error: unknown,
  leaseId?: string,
): void {
  errorMessage.value = workspaceErrorMessage(error)
  supportReport.value = createWorkspaceSupportReport(action, error, leaseId)
}

function retryDurationSelection(): void {
  if (requestState.value !== 'EDITING' || !supportReport.value || supportReport.value.outcome !== 'rejected' || supportReport.value.code !== 'LEASE_DURATION_INVALID') return
  acquireKey = createIdempotencyKey('lease-acquire')
  clearFailure()
  reloadDuration()
}

async function connect(handoff: DesktopHandoff, mode: DesktopOpenMode): Promise<void> {
  const confirmed = lease.value
  if (!confirmed) return
  const revision = requestRevision
  requestState.value = 'CONNECTING'
  clearFailure()
  try {
    await runDesktopOperation(() => enterWorkspace(
      props.api, confirmed, getOrCreateEnterOperationKey(confirmed.id), handoff,
    ))
    if (revision !== requestRevision) return
    requestState.value = 'OPENED'
    if (mode === 'new-tab') emit('opened', confirmed)
    // The parent owns the v-if and receives close only after the handoff is
    // complete, so the request dialog is actually unmounted on success.
    emit('close')
  } catch (error) {
    if (revision !== requestRevision) return
    requestState.value = 'CONNECT_FAILED'
    if (error instanceof DesktopOperationBusy) errorMessage.value = error.message
    else recordFailure(workspaceEntryAction(confirmed.status), error, confirmed.id)
  }
}

async function submit(mode: DesktopOpenMode = 'new-tab'): Promise<void> {
  if (wake.value || submitting.value || busyRejected.value || capacityBlocked.value) return
  if (releaseConfirmOpen.value || (mode === 'current-page' && !popupBlocked.value)) return
  clearFailure()
  const reason = form.reason.trim()
  if (!lease.value) {
    if (!policy.value || !policy.value.options_minutes.includes(form.durationMinutes)) return
    if (!reason) {
      reportMissingReason()
      return
    }
    // Match the API before opening a tab, including pasted invisible characters.
    if (/[\p{Cc}\p{Cs}\p{Zl}\p{Zp}]/u.test(form.reason.replace(/[\r\n]/gu, ''))) {
      showFieldError('reason', '使用原因含有不可用的控制字符，请删除后重试。')
      return
    }
    if (/[\p{Cc}\p{Cs}\p{Zl}\p{Zp}]/u.test(form.ticketNo)) {
      showFieldError('ticket_no', '工单号须为单行文本，请删除换行或控制字符。')
      return
    }
  }
  if (isDesktopOperationBusy()) {
    popupBlocked.value = false
    errorMessage.value = desktopOperationBusyGuidance
    return
  }
  const handoff = prepareDesktopHandoff(mode)
  if (!handoff) {
    popupBlocked.value = true
    return
  }
  popupBlocked.value = false
  pendingHandoff = handoff
  const revision = requestRevision
  try {
    // A failed handoff always reuses the acquired lease.
    if (lease.value) {
      await connect(handoff, mode)
      return
    }
    requestState.value = 'ACQUIRING'
    const acquired = await props.api.acquireLease(props.environment.id, {
      duration_minutes: form.durationMinutes,
      idempotency_key: acquireKey,
      reason,
      ticket_no: form.ticketNo.trim() || null,
    })
    if (revision !== requestRevision) return
    if (acquired && 'request_id' in acquired) {
      if (acquired.state !== 'STARTING' || acquired.remote_environment_id !== props.environment.id ||
          !isWorkspaceLeaseId(acquired.request_id)) {
        requestState.value = 'EDITING'
        recordFailure('acquire', undefined)
        return
      }
      if (!acquired.stage) {
        goToSessionsAfterSubmit()
        return
      }
      wake.value = acquired
      requestState.value = 'WAITING'
      wakePolling.start()
      await nextTick()
      dialog.value?.querySelector<HTMLElement>('[data-testid="wake-sessions"]')?.focus()
      return
    }
    if (
      !acquired ||
      acquired.user_id !== props.userId ||
      acquired.remote_environment_id !== props.environment.id ||
      !isWorkspaceLeaseId(acquired.id)
    ) {
      requestState.value = 'EDITING'
      recordFailure('acquire', undefined)
      return
    }
    lease.value = acquired
    requestState.value = 'LEASE_ACQUIRED'
    emit('acquired', acquired)
    await connect(handoff, mode)
  } catch (error) {
    if (revision !== requestRevision) return
    requestState.value = 'EDITING'
    recordFailure('acquire', error)
    const invalidField = validationField(error, ['reason', 'ticket_no'] as const)
    if (invalidField) {
      errorMessage.value = ''
      showFieldError(invalidField, invalidField === 'reason' ? '请核对使用原因，最多填写 500 字。' : '请核对工单号，最多填写 128 字。')
    }
    if (busyRejected.value) emit('busy', props.environment.id)
  } finally {
    handoff.cancel()
    if (pendingHandoff === handoff) pendingHandoff = null
  }
}

async function releaseAcquiredLease(): Promise<void> {
  const confirmed = lease.value
  if (!releaseConfirmOpen.value || !confirmed || submitting.value) return
  const revision = requestRevision
  const trigger = releaseConfirmTrigger.value
  releaseConfirmTrigger.value = null
  requestState.value = 'RELEASING'
  releaseConfirmOpen.value = false
  clearFailure()
  try {
    const released = await props.api.releaseLease(confirmed.id)
    if (revision !== requestRevision) return
    clearEnterOperationKey(confirmed.id)
    emit('released', released)
    emit('close')
  } catch (error) {
    if (revision !== requestRevision) return
    requestState.value = 'CONNECT_FAILED'
    recordFailure('release', error, confirmed.id)
    void nextTick(() => {
      if (revision === requestRevision) trigger?.focus()
    })
  }
}

async function requestReleaseConfirmation(): Promise<void> {
  if (releaseConfirmOpen.value || !lease.value || submitting.value) return
  releaseConfirmTrigger.value = document.activeElement as HTMLElement | null
  releaseConfirmOpen.value = true
  await nextTick()
  releaseConfirmDialog.value
    ?.querySelector<HTMLElement>(
      '[data-testid="workspace-release-cancel"], [data-testid="workspace-release-confirm"]',
    )
    ?.focus()
}

async function cancelReleaseConfirmation(): Promise<void> {
  if (submitting.value) return
  const revision = requestRevision
  releaseConfirmOpen.value = false
  await nextTick()
  if (revision === requestRevision) {
    releaseConfirmTrigger.value?.focus()
    releaseConfirmTrigger.value = null
  }
}

function close(): void {
  if (releaseConfirmOpen.value || submitting.value) return
  stopWaiting()
  emit('close')
}

function retryPreparation(): void {
  if (wake.value?.state !== 'FAILED' || submitting.value || lease.value) return
  stopWaiting()
  acquireKey = createIdempotencyKey('lease-acquire')
  requestState.value = 'EDITING'
  clearFailure()
  void nextTick(() => reasonInput.value?.focus())
}

function goToSessions(): void {
  if (releaseConfirmOpen.value || submitting.value) return
  goToSessionsAfterSubmit()
}

function goToSessionsAfterSubmit(): void {
  stopWaiting()
  emit('close')
  navigate({ name: 'sessions' })
}

function handleDialogKeydown(event: KeyboardEvent): void {
  if (event.key === 'Escape') {
    event.preventDefault()
    if (releaseConfirmOpen.value) void cancelReleaseConfirmation()
    else close()
    return
  }
  const focusRoot = releaseConfirmOpen.value ? releaseConfirmDialog.value : dialog.value
  if (event.key !== 'Tab' || !focusRoot) return
  const controls = Array.from(
    focusRoot.querySelectorAll<HTMLElement>(
      'button:not([disabled]), input:not([disabled]), textarea:not([disabled]), select:not([disabled]), a[href]',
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

watch(
  [() => props.api, () => props.userId, () => props.environment.id, () => props.environment.hospital_id],
  () => {
    stopWaiting()
    requestRevision += 1
    pendingHandoff?.cancel()
    pendingHandoff = null
    popupBlocked.value = false
    acquireKey = createIdempotencyKey('lease-acquire')
    lease.value = null
    requestState.value = 'EDITING'
    releaseConfirmOpen.value = false
    releaseConfirmTrigger.value = null
    Object.assign(form, {
      reason: '',
      ticketNo: '',
      durationMinutes: policy.value?.default_request_minutes ?? 0,
    })
    clearFailure()
  },
  { flush: 'sync' },
)
onBeforeUnmount(() => {
  stopWaiting()
  requestRevision += 1
  pendingHandoff?.cancel()
})

onMounted(async () => {
  await nextTick()
  reasonInput.value?.focus()
})
</script>

<template>
  <div class="modal-backdrop" role="presentation">
    <section
      ref="dialog"
      class="modal-card workspace-request-modal"
      role="dialog"
      aria-modal="true"
      :aria-labelledby="showHospitalName ? 'workspace-request-hospital workspace-request-title' : 'workspace-request-title'"
      @keydown="handleDialogKeydown"
    >
      <div class="panel-heading" :inert="releaseConfirmOpen || undefined">
        <div>
          <p class="eyebrow">工作空间申请</p>
          <h2 id="workspace-request-title">{{ environment.name }}</h2>
          <p v-if="showHospitalName" id="workspace-request-hospital" class="muted">{{ hospitalName }}</p>
          <EnvironmentTypeBadge :type="currentEnvironment.environment_type" />
          <WorkspaceAssetCapacity
            v-if="requestState === 'EDITING' && !(busyRejected && busyReadback)"
            :environment="currentEnvironment"
            :current="capacityCurrent ?? true"
          />
          <div v-if="requestState === 'EDITING' && capacityBlocked && !busyRejected" role="status">
            <p class="muted">{{ capacityCurrent !== false ? '暂无可申请资产。' : '请先刷新环境状态。' }}</p>
            <WorkspaceOccupancySummary
              v-if="capacityCurrent !== false && currentEnvironment.occupancy"
              :environment="currentEnvironment"
              :pool-details-current="true"
            />
          </div>
          <p
            v-if="requestState !== 'EDITING' && wake?.state !== 'FAILED'"
            class="notice"
            :class="{ 'error-notice': requestState === 'CONNECT_FAILED' }"
            role="status"
            aria-live="polite"
            data-testid="workspace-request-status"
          >
            {{ stateMessage[requestState] }}
          </p>
          <p class="muted">
            平台为此环境分配一台可申请的资产，申请成功后可进入受控远程桌面。
          </p>
        </div>
        <button
          class="icon-button"
          type="button"
          aria-label="关闭"
          :disabled="submitting"
          @click="close"
        >
          ×
        </button>
      </div>

      <ol class="request-progress" aria-label="申请进度">
        <li
          v-for="(step, index) in requestSteps"
          :key="step"
          :class="{ active: requestStep === index + 1, done: requestStep > index + 1 }"
          :aria-current="requestStep === index + 1 ? 'step' : undefined"
        >
          <span aria-hidden="true">{{ requestStep > index + 1 ? '✓' : index + 1 }}</span>{{ step }}
        </li>
      </ol>

      <p v-if="production && requestState === 'EDITING'" class="notice warning-notice" role="note">
        {{ productionImpactWarning }}请核对使用原因和工单后再申请。
      </p>
      <div v-if="wake">
        <WorkspaceWakeStatus
          :api="api"
          :item="wake"
          :stale="wakeStale"
          @cancelled="close"
          @refresh="wakePolling.refreshManually()"
        />
        <p v-if="wakeStale" class="form-error" role="alert">
          进度暂未更新，请刷新或前往“我的会话”核对。
          <button class="link-button" type="button" @click="wakePolling.refreshManually()">刷新进度</button>
        </p>
        <div class="form-actions">
          <button class="secondary-button" type="button" @click="close">关闭窗口</button>
          <button
            v-if="wake.state === 'FAILED' && wake.network_reason && !wakeStale"
            class="secondary-button"
            type="button"
            data-testid="network-retry"
            @click="retryPreparation"
          >
            重新申请
          </button>
          <button class="primary-button" type="button" data-testid="wake-sessions" @click="goToSessions">前往我的会话</button>
        </div>
      </div>
      <form v-else class="environment-form" :inert="releaseConfirmOpen || undefined" @submit.prevent="submit()">
        <div class="request-field full-width">
          <label :for="reasonId">使用原因（必填）</label>
          <textarea
            :id="reasonId"
            ref="reasonInput"
            v-model="form.reason"
            rows="3"
            maxlength="500"
            required
            placeholder="例如：处理医院报修或执行计划内巡检"
            :disabled="requestState !== 'EDITING'"
            :aria-invalid="Boolean(reasonError) || undefined"
            :aria-describedby="reasonError ? reasonErrorId : undefined"
            @invalid.prevent="reportMissingReason"
            @input="clearFieldError('reason')"
          />
          <p v-if="reasonError" :id="reasonErrorId" class="field-error" role="alert">{{ reasonError }}</p>
        </div>
        <div class="request-field">
          <label :for="ticketId">工单号（可选）</label>
          <input
            :id="ticketId"
            ref="ticketInput"
            v-model="form.ticketNo"
            maxlength="128"
            autocomplete="off"
            :disabled="requestState !== 'EDITING'"
            :aria-invalid="Boolean(ticketError) || undefined"
            :aria-describedby="ticketError ? ticketErrorId : undefined"
            @input="clearFieldError('ticket_no')"
          />
          <p v-if="ticketError" :id="ticketErrorId" class="field-error" role="alert">{{ ticketError }}</p>
        </div>
        <label>
          预计时长
          <select
            v-model.number="form.durationMinutes"
            :disabled="requestState !== 'EDITING'"
          >
            <option
              v-for="option in durationOptions"
              :key="option.minutes"
              :value="option.minutes"
            >
              {{ option.label }}
            </option>
          </select>
        </label>
        <p class="muted full-width">到期后会断开远程桌面并释放租约。</p>
        <p v-if="!policy" class="full-width muted" role="status">
          {{ durationError || '正在读取申请时长…' }}
          <button v-if="durationError" type="button" class="secondary-button" @click="reloadDuration">重试</button>
        </p>
        <p
          v-if="errorMessage"
          class="form-error"
          role="alert"
          data-testid="workspace-connection-failure"
        >
          {{ busyRejected && busyReadback ? '提交申请时暂无可用工作空间。' : errorMessage }}
          <button
            v-if="supportReport?.code === 'LEASE_DURATION_INVALID' && supportReport.outcome === 'rejected'"
            type="button" class="secondary-button" @click="retryDurationSelection"
          >
            重新读取可选时长
          </button>
        </p>
        <div v-if="busyRejected && busyReadback" class="full-width" aria-live="polite" data-testid="request-occupancy-readback">
          <p v-if="busyReadback.status === 'loading'" class="muted">正在刷新占用情况…</p>
          <template v-else-if="busyReadback.status === 'ready'">
            <WorkspaceAssetCapacity :environment="busyReadback.environment" />
            <p v-if="busyReadback.environment.requestable === true" class="muted">
              当前已有可用工作空间。请关闭弹窗后重新申请。
            </p>
            <WorkspaceOccupancySummary
              v-else-if="busyReadback.environment.occupancy"
              :environment="busyReadback.environment"
              :pool-details-current="true"
            />
            <p v-else class="muted">占用状态待确认，请稍后刷新。</p>
          </template>
          <p v-else class="muted">暂无法确认当前占用，请返回环境卡刷新。</p>
        </div>
        <p v-if="supportReport?.action === 'acquire'" class="full-width muted" role="status">
          {{
            supportReport.outcome === 'rejected'
              ? '申请未通过，尚无已确认的租约编号。'
              : '是否取得租约尚未确认，请在“我的会话”核对后再处理。'
          }}
        </p>
        <LeaseSupportReference
          v-if="supportReport"
          class="full-width"
          :report="supportReport"
        />
        <p v-if="popupBlocked" class="notice warning-notice full-width" role="status">
          {{ desktopPopupGuidance }}
        </p>
        <div class="form-actions">
          <button
            class="secondary-button"
            type="button"
            :disabled="submitting"
            @click="close"
          >
            {{ lease ? '关闭（租约仍保留）' : '取消' }}
          </button>
          <button
            v-if="requestState === 'CONNECT_FAILED'"
            class="secondary-button danger-button"
            type="button"
            :disabled="submitting"
            data-testid="workspace-release-trigger"
            @click="requestReleaseConfirmation"
          >
            释放租约
          </button>
          <button
            v-if="requestState === 'CONNECT_FAILED'"
            class="secondary-button"
            type="button"
            :disabled="submitting"
            @click="goToSessions"
          >
            前往我的会话
          </button>
          <button
            v-if="popupBlocked"
            class="secondary-button"
            type="button"
            :disabled="submitting || busyRejected || capacityBlocked || (!lease && !policy)"
            @click="submit('current-page')"
          >
            在本页打开
          </button>
          <button class="primary-button" type="submit" :disabled="submitting || busyRejected || capacityBlocked || (!lease && !policy)">
            {{
              requestState === 'CONNECT_FAILED'
                ? '重试连接'
                : popupBlocked
                  ? '重试打开新标签页'
                  : requestState === 'ACQUIRING'
                    ? '申请中…'
                    : requestState === 'CONNECTING'
                      ? '连接中…'
                      : requestState === 'RELEASING'
                        ? '释放中…'
                        : '申请并进入工作空间'
            }}
          </button>
        </div>
      </form>
      <div
        v-if="releaseConfirmOpen"
        ref="releaseConfirmDialog"
        class="inline-confirmation"
        role="alertdialog"
        aria-modal="true"
        aria-labelledby="workspace-release-confirm-title"
        aria-describedby="workspace-release-confirm-description"
      >
        <h3 id="workspace-release-confirm-title">确认释放租约</h3>
        <ConfirmationTarget :target="releaseTarget" :production="production && !lease?.hospital_access_revoked" />
        <p id="workspace-release-confirm-description">
          释放后将结束当前申请流程，未完成的远程桌面连接不会继续保留。确定要释放这份已取得的租约吗？
        </p>
        <div class="form-actions">
          <button
            class="secondary-button"
            type="button"
            data-testid="workspace-release-cancel"
            @click="cancelReleaseConfirmation"
          >
            取消
          </button>
          <button
            class="primary-button danger-button"
            type="button"
            data-testid="workspace-release-confirm"
            @click="releaseAcquiredLease"
          >
            确认释放租约
          </button>
        </div>
      </div>
    </section>
  </div>
</template>

<style scoped>
.request-field {
  display: grid;
  gap: var(--space-1);
}
</style>
