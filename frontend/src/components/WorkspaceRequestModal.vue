<script setup lang="ts">
/* eslint-disable vue/html-self-closing */
import { computed, nextTick, onMounted, reactive, ref } from 'vue'

import type {
  PlatformApi,
  RemoteEnvironment,
  WorkspaceLease,
} from '@/api/platform'
import {
  createIdempotencyKey,
  enterWorkspace,
  workspaceErrorMessage,
} from '@/workspaceFlow'
import { createUuid } from '@/uuid'
import { navigate } from '@/router'

const props = defineProps<{
  api: PlatformApi
  environment: RemoteEnvironment
}>()

const emit = defineEmits<{
  close: []
  acquired: [lease: WorkspaceLease]
  opened: [lease: WorkspaceLease]
  released: [lease: WorkspaceLease]
}>()

type RequestState =
  | 'EDITING'
  | 'ACQUIRING'
  | 'LEASE_ACQUIRED'
  | 'CONNECTING'
  | 'OPENED'
  | 'CONNECT_FAILED'
  | 'RELEASING'

const form = reactive({
  reason: '',
  ticketNo: '',
  durationMinutes: 240,
})
const acquireKey = createIdempotencyKey('lease-acquire')
const launchKey = createUuid()
const requestState = ref<RequestState>('EDITING')
const lease = ref<WorkspaceLease | null>(null)
const errorMessage = ref('')
const dialog = ref<HTMLElement | null>(null)
const submitting = computed(
  () =>
    requestState.value === 'ACQUIRING' ||
    requestState.value === 'CONNECTING' ||
    requestState.value === 'RELEASING',
)

const stateMessage: Record<Exclude<RequestState, 'EDITING'>, string> = {
  ACQUIRING: '正在确认工作空间状态',
  LEASE_ACQUIRED: '租约已取得，正在准备远程桌面连接。',
  CONNECTING: '正在连接远程桌面，请稍候。',
  OPENED: '工作空间已在新标签页打开。',
  CONNECT_FAILED:
    '租约已保留但连接未完成，可以重试连接，或前往“我的会话”处理该租约。',
  RELEASING: '正在释放已取得租约，请稍候；释放完成前不能关闭此窗口。',
}

const requestStep = computed(() => {
  if (requestState.value === 'EDITING') return 1
  if (requestState.value === 'ACQUIRING') return 1
  if (requestState.value === 'LEASE_ACQUIRED') return 2
  if (requestState.value === 'CONNECTING') return 3
  return 4
})
const releaseConfirmOpen = ref(false)
const releaseConfirmDialog = ref<HTMLElement | null>(null)
const releaseConfirmTrigger = ref<HTMLElement | null>(null)

async function connect(): Promise<void> {
  if (!lease.value) return
  requestState.value = 'CONNECTING'
  errorMessage.value = ''
  try {
    await enterWorkspace(props.api, lease.value, launchKey)
    requestState.value = 'OPENED'
    emit('opened', lease.value)
    // The parent owns the v-if and receives close only after the handoff is
    // complete, so the request dialog is actually unmounted on success.
    emit('close')
  } catch (error) {
    requestState.value = 'CONNECT_FAILED'
    errorMessage.value = workspaceErrorMessage(error)
  }
}

async function submit(): Promise<void> {
  // A failed handoff must never acquire a second lease. It reuses the same
  // lease and operation key until the handoff succeeds or the user releases it.
  if (lease.value) {
    await connect()
    return
  }
  const reason = form.reason.trim()
  if (!reason) {
    errorMessage.value = '请填写使用原因。'
    return
  }
  requestState.value = 'ACQUIRING'
  errorMessage.value = ''
  try {
    const acquired = await props.api.acquireLease(props.environment.id, {
      duration_minutes: form.durationMinutes,
      idempotency_key: acquireKey,
      reason,
      ticket_no: form.ticketNo.trim() || null,
    })
    lease.value = acquired
    requestState.value = 'LEASE_ACQUIRED'
    emit('acquired', acquired)
    await connect()
  } catch (error) {
    requestState.value = lease.value ? 'CONNECT_FAILED' : 'EDITING'
    errorMessage.value = workspaceErrorMessage(error)
  }
}

async function releaseAcquiredLease(): Promise<void> {
  if (!lease.value || submitting.value) return
  requestState.value = 'RELEASING'
  releaseConfirmOpen.value = false
  errorMessage.value = ''
  try {
    const released = await props.api.releaseLease(lease.value.id)
    emit('released', released)
    emit('close')
  } catch (error) {
    requestState.value = 'CONNECT_FAILED'
    errorMessage.value = workspaceErrorMessage(error)
  }
}

async function requestReleaseConfirmation(): Promise<void> {
  if (!lease.value || submitting.value) return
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
  releaseConfirmOpen.value = false
  await nextTick()
  releaseConfirmTrigger.value?.focus()
  releaseConfirmTrigger.value = null
}

function close(): void {
  if (submitting.value) return
  emit('close')
}

function goToSessions(): void {
  if (submitting.value) return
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
  if (event.key !== 'Tab' || !dialog.value) return
  const controls = Array.from(
    dialog.value.querySelectorAll<HTMLElement>(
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

onMounted(async () => {
  await nextTick()
  dialog.value
    ?.querySelector<HTMLElement>('textarea, input, select, button')
    ?.focus()
})
</script>

<template>
  <div class="modal-backdrop" role="presentation">
    <section
      ref="dialog"
      class="modal-card workspace-request-modal"
      role="dialog"
      aria-modal="true"
      aria-labelledby="workspace-request-title"
      @keydown="handleDialogKeydown"
    >
      <div class="panel-heading">
        <div>
          <p class="eyebrow">工作空间申请</p>
          <h2 id="workspace-request-title">{{ environment.name }}</h2>
          <p
            v-if="requestState !== 'EDITING'"
            class="notice"
            :class="{ 'error-notice': requestState === 'CONNECT_FAILED' }"
            role="status"
            aria-live="polite"
            data-testid="workspace-request-status"
          >
            {{ stateMessage[requestState] }}
          </p>
          <p class="muted">
            申请成功后将进入受控远程桌面；VPN、堡垒机和资产选择仍在医院环境内完成。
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
        <li :class="{ active: requestStep >= 1 }"><span>1</span>填写申请</li>
        <li :class="{ active: requestStep >= 2 }"><span>2</span>取得租约</li>
        <li :class="{ active: requestStep >= 3 }">
          <span>3</span>连接远程桌面
        </li>
        <li :class="{ active: requestStep >= 4 }"><span>4</span>完成或恢复</li>
      </ol>

      <form class="environment-form" @submit.prevent="submit">
        <label class="full-width">
          使用原因（必填）
          <textarea
            v-model="form.reason"
            rows="3"
            maxlength="500"
            required
            placeholder="例如：处理医院报修或执行计划内巡检"
            :disabled="requestState !== 'EDITING'"
          />
        </label>
        <label>
          工单号（可选）
          <input
            v-model="form.ticketNo"
            maxlength="128"
            autocomplete="off"
            :disabled="requestState !== 'EDITING'"
          />
        </label>
        <label>
          预计时长
          <select
            v-model.number="form.durationMinutes"
            :disabled="requestState !== 'EDITING'"
          >
            <option :value="30">30 分钟</option>
            <option :value="60">1 小时</option>
            <option :value="120">2 小时</option>
            <option :value="240">4 小时（默认）</option>
            <option :value="480">8 小时</option>
          </select>
        </label>
        <p
          v-if="errorMessage"
          class="form-error"
          role="alert"
          data-testid="workspace-connection-failure"
        >
          {{ errorMessage }}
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
          <button class="primary-button" type="submit" :disabled="submitting">
            {{
              requestState === 'CONNECT_FAILED'
                ? '重试连接'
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
        aria-modal="false"
        aria-labelledby="workspace-release-confirm-title"
        aria-describedby="workspace-release-confirm-description"
      >
        <h3 id="workspace-release-confirm-title">确认释放租约</h3>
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
            class="secondary-button danger-button"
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
