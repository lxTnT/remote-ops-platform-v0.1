<script setup lang="ts">
/* eslint-disable vue/html-indent, vue/html-closing-bracket-newline, vue/html-self-closing, vue/multiline-html-element-content-newline */
import {
  computed,
  nextTick,
  onBeforeUnmount,
  onMounted,
  reactive,
  ref,
} from 'vue'

import {
  ApiError,
  type CurrentUser,
  type PlatformApi,
  type RemoteEnvironment,
  type WorkspaceInstance,
  type WorkspaceInstanceCreateInput,
  type WorkspaceInstanceStatus,
  type WorkspacePool,
  type WorkspaceReuseStatus,
  safeErrorMessage,
} from '@/api/platform'
import type { ApiFreshness } from '@/api/platform'
import { formatApiDateTime, freshnessAgeMs } from '@/dateTime'
import { createBoundedPolling } from '@/freshnessPolling'
import { navigate } from '@/router'
import StatePanel from './StatePanel.vue'

const props = defineProps<{
  api: PlatformApi
  user: CurrentUser
}>()

type ViewState = 'loading' | 'ready' | 'error' | 'forbidden'
type InstanceMode = 'create' | 'edit' | null

const state = ref<ViewState>('loading')
const pools = ref<WorkspacePool[]>([])
const instances = ref<WorkspaceInstance[]>([])
const environments = ref<RemoteEnvironment[]>([])
const errorMessage = ref('')
const noticeMessage = ref('')
const requestInFlight = ref(false)
const poolSubmitting = ref(false)
const instanceSubmitting = ref(false)
const modalError = ref('')
const poolDialog = ref(false)
const instanceMode = ref<InstanceMode>(null)
const selectedInstance = ref<WorkspaceInstance | null>(null)
const reuseCandidate = ref<WorkspaceInstance | null>(null)
const modal = ref<HTMLElement | null>(null)
let returnFocus: HTMLElement | null = null
const freshness = ref<ApiFreshness | null>(null)
const freshnessReceivedAt = ref<number | null>(null)
let mutationRevision = 0
let activeLoadCount = 0

const poolForm = reactive({ name: '', compatibility_key: '' })
const instanceForm = reactive({
  pool_id: '',
  dedicated_environment_id: '',
  proxmox_node: '',
  proxmox_vm_id: '',
  vm_name: '',
  compatibility_key: '',
  vm_ip: '',
  guacamole_connection_id: '',
  status: 'PROVISIONING' as WorkspaceInstanceStatus,
})

const isAdmin = computed(() => props.user.role === 'ADMIN')
const poolLabel = (id: string | null): string =>
  pools.value.find((item) => item.id === id)?.name ?? '未命名共享池'
const environmentLabel = (id: string | null): string =>
  environments.value.find((item) => item.id === id)?.name ?? '专属环境'

const reuseLabels: Record<WorkspaceReuseStatus, string> = {
  READY: '可复用',
  CLEANUP_REQUIRED: '待复核',
  BLOCKED: '已阻断',
}
const instanceStatusLabels: Record<string, string> = {
  PROVISIONING: '准备中',
  AVAILABLE: '可用',
  MAINTENANCE: '维护中',
  OFFLINE: '离线',
  ERROR: '错误',
  LEASED: '已分配',
  IN_USE: '使用中',
  DISCONNECTED: '已断开',
  RELEASING: '释放中',
}
const proxmoxStatusLabels: Record<string, string> = {
  RUNNING: '运行中',
  STOPPED: '已停止',
  PAUSED: '已暂停',
  UNKNOWN: '状态待确认',
  ERROR: '读取失败',
}
const resourceStateLabels: Record<string, string> = {
  READY: '可申请',
  AVAILABLE: '可申请',
  UNAVAILABLE: '暂不可申请',
  CONFIGURATION_ERROR: '配置异常',
  DISABLED: '未启用',
}
const resourceCheckLabels: Record<string, string> = {
  HOSPITAL_SOURCE: '医院主数据已同步且启用',
  ENVIRONMENT_ENABLED: '环境已启用',
  WORKSPACE_POLICY_BINDING: '工作空间策略绑定正确',
  POOL_ENABLED: '共享池已启用',
  POOL_COMPATIBILITY: '共享池兼容性已配置',
}

function resourceStateLabel(state: string | undefined): string {
  return resourceStateLabels[state ?? 'UNAVAILABLE'] ?? '状态待确认'
}

function resourceCheckLabel(key: string): string {
  return resourceCheckLabels[key] ?? key
}

function proxmoxStatusLabel(status: string | null): string {
  if (!status) return '未同步'
  return proxmoxStatusLabels[status] ?? '状态待确认'
}
const manageableInstanceStatuses: WorkspaceInstanceStatus[] = [
  'PROVISIONING',
  'AVAILABLE',
  'MAINTENANCE',
  'OFFLINE',
  'ERROR',
]
const instanceStatusesForForm = computed<WorkspaceInstanceStatus[]>(() => {
  const current = selectedInstance.value?.status
  if (current && !manageableInstanceStatuses.includes(current)) {
    return [current, ...manageableInstanceStatuses]
  }
  return manageableInstanceStatuses
})

function resetPoolForm(): void {
  poolForm.name = ''
  poolForm.compatibility_key = ''
}

function resetInstanceForm(): void {
  Object.assign(instanceForm, {
    pool_id: '',
    dedicated_environment_id: '',
    proxmox_node: '',
    proxmox_vm_id: '',
    vm_name: '',
    compatibility_key: '',
    vm_ip: '',
    guacamole_connection_id: '',
    status: 'PROVISIONING' as WorkspaceInstanceStatus,
  })
}

function errorText(error: unknown, fallback: string): string {
  if (error instanceof ApiError) {
    const messages: Record<string, string> = {
      FORBIDDEN: '当前账号没有工作空间资源管理权限。',
      WORKSPACE_POOL_NOT_READY: '共享池必须先有一个完成复用复核的池内实例。',
      WORKSPACE_IN_USE: '工作空间仍有活动事实，暂不能修改。',
      VM_EXTERNAL_STATUS_UNSAFE:
        'Proxmox 状态不是新鲜的 RUNNING，不能标记可复用。',
      WORKSPACE_CONFIGURATION_INCOMPLETE:
        '工作空间配置不完整，不能标记可复用。',
      WORKSPACE_COMPATIBILITY_INVALID: '兼容性配置与共享池不一致。',
      WORKSPACE_POOL_COMPATIBILITY_LOCKED:
        '共享池已有池内实例，兼容性配置不可修改。',
    }
    return messages[error.code] ?? safeErrorMessage(error, fallback)
  }
  return safeErrorMessage(error, fallback)
}

function formatDate(value: string | null | undefined): string {
  return value ? formatApiDateTime(value) : '暂无记录'
}

async function load(
  force = false,
  source: 'manual' | 'auto' = 'manual',
): Promise<boolean> {
  void source
  if (!isAdmin.value) {
    state.value = 'forbidden'
    return false
  }
  if (requestInFlight.value && !force) return false
  const requestRevision = mutationRevision
  activeLoadCount += 1
  requestInFlight.value = true
  state.value = state.value === 'ready' ? state.value : 'loading'
  errorMessage.value = ''
  try {
    if (
      !props.api.listWorkspacePools ||
      !props.api.listWorkspaceInstances ||
      !props.api.listRemoteEnvironments
    ) {
      throw new Error('资源管理接口尚未加载')
    }
    const [poolItems, instanceItems, environmentItems] = await Promise.all([
      props.api.listWorkspacePools(),
      props.api.listWorkspaceInstances({ limit: 100 }),
      props.api.listRemoteEnvironments({ limit: 100 }),
    ])
    if (requestRevision !== mutationRevision) return false
    pools.value = poolItems
    instances.value = instanceItems
    environments.value = environmentItems
    const nextFreshness =
      poolItems.freshness ??
      instanceItems.freshness ??
      environmentItems.freshness ??
      null
    if (nextFreshness) {
      freshness.value = nextFreshness
      freshnessReceivedAt.value = Date.now()
    }
    state.value = 'ready'
    return true
  } catch (error) {
    const hasVisibleData =
      pools.value.length > 0 ||
      instances.value.length > 0 ||
      environments.value.length > 0
    if (error instanceof ApiError && error.status === 403 && !hasVisibleData)
      state.value = 'forbidden'
    else if (!hasVisibleData) {
      state.value = 'error'
      errorMessage.value = errorText(error, '工作空间资源读取失败')
    } else {
      state.value = 'ready'
      errorMessage.value = errorText(error, '工作空间资源刷新失败')
    }
    return false
  } finally {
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

const hasActiveResourceState = computed(() =>
  instances.value.some((instance) =>
    ['LEASED', 'IN_USE', 'DISCONNECTED', 'RELEASING'].includes(instance.status),
  ),
)

const resourceIntervalMs = computed(() =>
  instances.value.some((instance) => instance.status === 'IN_USE')
    ? 15_000
    : 5_000,
)

const polling = createBoundedPolling({
  isActive: () =>
    hasActiveResourceState.value &&
    !requestInFlight.value &&
    !poolSubmitting.value &&
    !instanceSubmitting.value,
  intervalMs: () => resourceIntervalMs.value,
  refresh: async () => load(false, 'auto'),
})

const freshnessIsStale = computed(() => {
  if (polling.stale.value) return true
  const age = freshnessAgeMs(freshness.value, freshnessReceivedAt.value)
  return Boolean(age !== null && age > resourceIntervalMs.value * 2)
})

function openPoolDialog(): void {
  modalError.value = ''
  resetPoolForm()
  returnFocus = document.activeElement as HTMLElement | null
  poolDialog.value = true
  void nextTick(() => modal.value?.querySelector<HTMLElement>('input')?.focus())
}

function closeModal(force = false): void {
  if (!force && (poolSubmitting.value || instanceSubmitting.value)) return
  poolDialog.value = false
  instanceMode.value = null
  selectedInstance.value = null
  reuseCandidate.value = null
  modalError.value = ''
  const target = returnFocus
  returnFocus = null
  void nextTick(() => target?.focus())
}

function handleCloseModal(): void {
  closeModal()
}

function openInstanceDialog(instance?: WorkspaceInstance): void {
  modalError.value = ''
  resetInstanceForm()
  selectedInstance.value = instance ?? null
  instanceMode.value = instance ? 'edit' : 'create'
  if (instance) {
    instanceForm.pool_id = instance.pool_id ?? ''
    instanceForm.dedicated_environment_id =
      instance.dedicated_environment_id ?? ''
    instanceForm.vm_name = instance.vm_name
    instanceForm.status = instance.status
  }
  returnFocus = document.activeElement as HTMLElement | null
  void nextTick(() => modal.value?.querySelector<HTMLElement>('input')?.focus())
}

function requestReuse(instance: WorkspaceInstance): void {
  reuseCandidate.value = instance
  returnFocus = document.activeElement as HTMLElement | null
  void nextTick(() =>
    modal.value?.querySelector<HTMLElement>('button')?.focus(),
  )
}

async function submitPool(): Promise<void> {
  if (poolSubmitting.value || !props.api.createWorkspacePool) return
  if (!poolForm.name.trim()) {
    modalError.value = '请输入共享池名称。'
    return
  }
  poolSubmitting.value = true
  markMutationStarted()
  modalError.value = ''
  try {
    await props.api.createWorkspacePool({
      name: poolForm.name.trim(),
      compatibility_key: poolForm.compatibility_key.trim() || null,
    })
    noticeMessage.value = '共享池已创建，默认保持停用；请先准备并复核池内实例。'
    closeModal(true)
    if (await load(true)) polling.markFresh()
  } catch (error) {
    modalError.value = errorText(error, '共享池创建失败')
  } finally {
    poolSubmitting.value = false
    polling.reschedule()
  }
}

async function togglePool(pool: WorkspacePool): Promise<void> {
  if (requestInFlight.value || !props.api.updateWorkspacePool) return
  activeLoadCount += 1
  requestInFlight.value = true
  markMutationStarted()
  errorMessage.value = ''
  try {
    await props.api.updateWorkspacePool(pool.id, { enabled: !pool.enabled })
    noticeMessage.value = pool.enabled ? '共享池已停用。' : '共享池已启用。'
    if (await load(true)) polling.markFresh()
  } catch (error) {
    errorMessage.value = errorText(error, '共享池状态更新失败')
  } finally {
    activeLoadCount -= 1
    if (activeLoadCount === 0) requestInFlight.value = false
    polling.reschedule()
  }
}

function instancePayload(): Record<string, unknown> {
  const payload: Record<string, unknown> = {
    vm_name: instanceForm.vm_name.trim(),
  }
  const currentStatus = selectedInstance.value?.status
  if (
    instanceMode.value === 'create' ||
    (currentStatus &&
      manageableInstanceStatuses.includes(currentStatus) &&
      instanceForm.status !== currentStatus)
  ) {
    payload.status = instanceForm.status
  }
  if (instanceMode.value === 'create') {
    payload.proxmox_node = instanceForm.proxmox_node.trim()
    payload.proxmox_vm_id = Number(instanceForm.proxmox_vm_id)
    payload.vm_ip = instanceForm.vm_ip.trim() || null
    payload.guacamole_connection_id =
      instanceForm.guacamole_connection_id.trim() || null
  } else {
    if (instanceForm.proxmox_node.trim()) {
      payload.proxmox_node = instanceForm.proxmox_node.trim()
    }
    if (instanceForm.proxmox_vm_id.trim()) {
      payload.proxmox_vm_id = Number(instanceForm.proxmox_vm_id)
    }
    if (instanceForm.vm_ip.trim()) payload.vm_ip = instanceForm.vm_ip.trim()
    if (instanceForm.guacamole_connection_id.trim()) {
      payload.guacamole_connection_id =
        instanceForm.guacamole_connection_id.trim()
    }
  }
  if (instanceForm.pool_id) {
    payload.pool_id = instanceForm.pool_id
    payload.dedicated_environment_id = null
    if (instanceForm.compatibility_key.trim()) {
      payload.compatibility_key = instanceForm.compatibility_key.trim()
    }
  } else {
    payload.pool_id = null
    payload.dedicated_environment_id = instanceForm.dedicated_environment_id
  }
  return payload
}

function statusCanBeEdited(): boolean {
  const status = selectedInstance.value?.status
  return !status || manageableInstanceStatuses.includes(status)
}

function configuredHint(
  configured: boolean | null | undefined,
  label: string,
): string {
  if (instanceMode.value !== 'edit') return ''
  return configured
    ? `${label}：已配置（脱敏）；留空保持不变`
    : `${label}：未配置`
}

function hasSensitiveChanges(): boolean {
  return [
    instanceForm.proxmox_node,
    instanceForm.proxmox_vm_id,
    instanceForm.compatibility_key,
    instanceForm.vm_ip,
    instanceForm.guacamole_connection_id,
  ].some((value) => value.trim().length > 0)
}

function changeAssignment(event: Event): void {
  const value = (event.target as HTMLSelectElement).value
  if (value === 'POOL') {
    instanceForm.pool_id = pools.value[0]?.id ?? ''
    instanceForm.dedicated_environment_id = ''
  } else {
    instanceForm.pool_id = ''
    instanceForm.dedicated_environment_id = environments.value[0]?.id ?? ''
  }
}

async function submitInstance(): Promise<void> {
  if (instanceSubmitting.value) return
  const payload = instancePayload()
  if (!String(payload.vm_name).trim()) {
    modalError.value = '请填写工作空间名称。'
    return
  }
  if (
    instanceMode.value === 'create' &&
    (!Number.isInteger(payload.proxmox_vm_id) ||
      !String(payload.proxmox_node).trim())
  ) {
    modalError.value = '请填写有效的 Proxmox VM 配置。'
    return
  }
  if (!instanceForm.pool_id && !instanceForm.dedicated_environment_id) {
    modalError.value = '请选择共享池或专属环境。'
    return
  }
  if (
    instanceMode.value === 'edit' &&
    hasSensitiveChanges() &&
    !window.confirm('你正在替换已脱敏的基础设施配置，确认继续吗？')
  ) {
    modalError.value = '未确认替换脱敏配置，已保留原配置。'
    return
  }
  instanceSubmitting.value = true
  markMutationStarted()
  modalError.value = ''
  try {
    if (
      instanceMode.value === 'edit' &&
      selectedInstance.value &&
      props.api.updateWorkspaceInstance
    ) {
      await props.api.updateWorkspaceInstance(
        selectedInstance.value.id,
        payload,
      )
      noticeMessage.value = '工作空间资源已更新。'
    } else if (props.api.createWorkspaceInstance) {
      await props.api.createWorkspaceInstance(
        payload as unknown as WorkspaceInstanceCreateInput,
      )
      noticeMessage.value = '工作空间资源已创建。'
    } else throw new Error('资源写接口尚未加载')
    closeModal(true)
    if (await load(true)) polling.markFresh()
  } catch (error) {
    modalError.value = errorText(error, '工作空间资源保存失败')
  } finally {
    instanceSubmitting.value = false
    polling.reschedule()
  }
}

async function confirmReuse(): Promise<void> {
  const instance = reuseCandidate.value
  if (!instance || !props.api.verifyWorkspaceReuse) return
  instanceSubmitting.value = true
  markMutationStarted()
  modalError.value = ''
  try {
    await props.api.verifyWorkspaceReuse(instance.id, {
      idempotency_key: `workspace-reuse-${instance.id}-${Date.now()}`,
      confirmed: true,
    })
    noticeMessage.value = '复用复核完成，资源已进入可分配状态。'
    closeModal(true)
    if (await load(true)) polling.markFresh()
  } catch (error) {
    modalError.value = errorText(error, '复用复核失败')
  } finally {
    instanceSubmitting.value = false
    polling.reschedule()
  }
}

async function refreshInstance(instance: WorkspaceInstance): Promise<void> {
  if (requestInFlight.value || !props.api.refreshWorkspaceInstance) return
  activeLoadCount += 1
  requestInFlight.value = true
  markMutationStarted()
  errorMessage.value = ''
  try {
    await props.api.refreshWorkspaceInstance(instance.id)
    noticeMessage.value = 'Proxmox 状态已刷新。'
    if (await load(true)) polling.markFresh()
  } catch (error) {
    errorMessage.value = errorText(error, 'Proxmox 状态刷新失败')
  } finally {
    activeLoadCount -= 1
    if (activeLoadCount === 0) requestInFlight.value = false
    polling.reschedule()
  }
}

function trapModal(event: KeyboardEvent): void {
  if (event.key === 'Escape') {
    event.preventDefault()
    closeModal()
    return
  }
  if (event.key !== 'Tab' || !modal.value) return
  const controls = Array.from(
    modal.value.querySelectorAll<HTMLElement>(
      'button:not([disabled]), input:not([disabled]), select:not([disabled])',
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

let mounted = false

onMounted(() => {
  mounted = true
  void load().finally(() => {
    if (mounted) polling.start()
  })
})
onBeforeUnmount(() => {
  returnFocus = null
  mounted = false
  polling.stop()
})
</script>

<template>
  <section class="content-section" aria-labelledby="workspace-resources-title">
    <div class="section-heading">
      <div>
        <p class="eyebrow">管理员资源管理</p>
        <h1 id="workspace-resources-title">工作空间资源</h1>
        <p class="muted">
          管理共享池、专属实例、复用复核和 Proxmox
          状态；不展示连接凭据或原始密钥。
        </p>
      </div>
      <div class="page-actions">
        <button
          class="secondary-button"
          type="button"
          :disabled="requestInFlight || !isAdmin"
          data-testid="refresh-resources"
          @click="polling.refreshManually"
        >
          {{ requestInFlight ? '刷新中…' : '刷新状态' }}
        </button>
        <button
          v-if="isAdmin"
          class="secondary-button"
          type="button"
          data-testid="view-current-occupancy"
          @click="navigate({ name: 'admin-dashboard' })"
        >
          查看当前占用
        </button>
        <button
          class="primary-button"
          type="button"
          :disabled="requestInFlight || !isAdmin"
          @click="openPoolDialog"
        >
          新建共享池
        </button>
        <button
          class="secondary-button"
          type="button"
          :disabled="requestInFlight || !isAdmin"
          @click="openInstanceDialog()"
        >
          新建工作空间
        </button>
      </div>
    </div>

    <p v-if="noticeMessage" class="notice" role="status">{{ noticeMessage }}</p>
    <p v-if="errorMessage" class="form-error" role="alert">
      {{ errorMessage }}
    </p>
    <p
      v-if="freshness || freshnessIsStale"
      class="source-state freshness-status"
      data-testid="resource-freshness"
    >
      最近成功刷新：{{ formatDate(freshness?.last_successful_refresh_at) }}；
      服务端数据时间：{{ formatDate(freshness?.data_updated_at) }}
      <span v-if="freshnessIsStale" class="form-error">
        状态可能陈旧，请点击“刷新状态”重试。
      </span>
    </p>
    <StatePanel
      v-if="state === 'loading'"
      title="正在读取工作空间资源"
      message="请稍候。"
    />
    <StatePanel
      v-else-if="state === 'forbidden'"
      title="无权管理工作空间资源"
      message="仅管理员可以查看和修改资源配置。"
    />
    <StatePanel
      v-else-if="state === 'error'"
      title="工作空间资源读取失败"
      :message="errorMessage"
      action-label="重试"
      @retry="load"
    />
    <template v-else>
      <section
        class="panel"
        aria-labelledby="resource-checklist-title"
        data-testid="resource-checklist-panel"
      >
        <div class="panel-heading">
          <div>
            <h2 id="resource-checklist-title">环境配置检查</h2>
            <p class="muted">
              检查清单由服务端统一评估；启用环境出现动态故障时不会自动停用，申请仍会安全阻断。
            </p>
          </div>
          <span class="source-state">{{ environments.length }} 个</span>
        </div>
        <StatePanel
          v-if="!environments.length"
          title="暂无远程环境"
          message="请先在医院详情中创建远程环境。"
        />
        <div v-else class="resource-checklist-list">
          <article
            v-for="environment in environments"
            :key="environment.id"
            class="resource-checklist-card"
          >
            <div class="card-topline">
              <strong>{{ environment.name }}</strong>
              <span
                :class="[
                  'status-pill',
                  environment.requestable ? '' : 'status-configuring',
                ]"
              >
                {{ resourceStateLabel(environment.computed_state) }}
              </span>
            </div>
            <p
              v-if="environment.evaluation"
              class="muted"
              data-testid="resource-checklist-summary"
            >
              安全成员 {{ environment.evaluation.safe_member_count }}/
              {{ environment.evaluation.member_count }}
              <span v-if="environment.evaluation.reason_codes.length">
                · {{ environment.evaluation.reason_codes[0] }}
              </span>
            </p>
            <ul v-if="environment.evaluation" class="resource-checklist">
              <li
                v-for="check in environment.evaluation.checks"
                :key="check.key"
                :class="check.passed ? 'check-pass' : 'check-fail'"
              >
                <span>{{ check.passed ? '✓' : '!' }}</span>
                <span>{{ resourceCheckLabel(check.key) }}</span>
                <small v-if="check.reason_code" class="status-code">
                  {{ check.reason_code }}
                </small>
              </li>
            </ul>
            <ul
              v-if="environment.evaluation?.members.length"
              class="resource-checklist-members"
            >
              <li
                v-for="member in environment.evaluation.members"
                :key="member.instance_id"
                :class="member.safe ? 'check-pass' : 'check-fail'"
              >
                <span>{{ member.safe ? '✓' : '!' }}</span>
                <span>
                  {{ member.safe ? '安全成员' : '已排除成员' }}
                  <small class="status-code">{{ member.instance_id }}</small>
                </span>
                <small class="status-code">
                  {{
                    member.reason_codes.length
                      ? member.reason_codes.join('、')
                      : 'READY'
                  }}
                </small>
              </li>
            </ul>
            <p v-else-if="!environment.evaluation" class="muted">
              服务端尚未返回配置检查清单。
            </p>
          </article>
        </div>
      </section>

      <section class="panel" aria-labelledby="pool-list-title">
        <div class="panel-heading">
          <div>
            <h2 id="pool-list-title">共享池</h2>
            <p class="muted">
              新池默认停用；只有存在已复核池内实例时才允许启用。
            </p>
          </div>
          <span class="source-state">{{ pools.length }} 个</span>
        </div>
        <StatePanel
          v-if="!pools.length"
          title="暂无共享池"
          message="请先创建一个停用的共享池。"
        />
        <div v-else class="table-wrap">
          <table class="data-table">
            <thead>
              <tr>
                <th>名称</th>
                <th>状态</th>
                <th>池内实例</th>
                <th>可复用实例</th>
                <th>兼容性</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="pool in pools" :key="pool.id">
                <td>{{ pool.name }}</td>
                <td>
                  <span
                    :class="[
                      'status-pill',
                      pool.enabled ? '' : 'status-disabled',
                    ]"
                    >{{ pool.enabled ? '启用' : '停用' }}</span
                  >
                </td>
                <td>{{ pool.member_count }}</td>
                <td>{{ pool.ready_member_count }}</td>
                <td>
                  {{ pool.compatibility_configured ? '已配置' : '未配置' }}
                </td>
                <td>
                  <button
                    class="secondary-button compact-button"
                    type="button"
                    :disabled="requestInFlight"
                    @click="togglePool(pool)"
                  >
                    {{ pool.enabled ? '停用' : '启用' }}
                  </button>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </section>

      <section class="panel" aria-labelledby="instance-list-title">
        <div class="panel-heading">
          <div>
            <h2 id="instance-list-title">工作空间实例</h2>
            <p class="muted">
              池内实例必须完成复用复核后才会再次进入分配候选。
            </p>
          </div>
          <span class="source-state">{{ instances.length }} 个</span>
        </div>
        <StatePanel
          v-if="!instances.length"
          title="暂无工作空间实例"
          message="请先创建或绑定一个工作空间资源。"
        />
        <div v-else class="table-wrap">
          <table class="data-table">
            <thead>
              <tr>
                <th>名称</th>
                <th>归属</th>
                <th>状态</th>
                <th>复用状态</th>
                <th>Proxmox</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="instance in instances" :key="instance.id">
                <td>{{ instance.vm_name }}</td>
                <td>
                  {{
                    instance.assignment_type === 'POOL'
                      ? poolLabel(instance.pool_id)
                      : environmentLabel(instance.dedicated_environment_id)
                  }}
                </td>
                <td>
                  <span
                    :class="[
                      'status-pill',
                      instance.status === 'ERROR' ? 'audit-failure' : '',
                      instance.status === 'MAINTENANCE' ||
                      instance.status === 'RELEASING'
                        ? 'status-configuring'
                        : '',
                    ]"
                  >
                    {{
                      instanceStatusLabels[instance.status] ?? instance.status
                    }}
                  </span>
                  <small class="status-code">{{ instance.status }}</small>
                </td>
                <td>
                  <span
                    :class="[
                      'status-pill',
                      instance.reuse_status === 'READY'
                        ? ''
                        : instance.reuse_status === 'BLOCKED'
                          ? 'audit-failure'
                          : 'status-configuring',
                    ]"
                    >{{ reuseLabels[instance.reuse_status] }}</span
                  >
                </td>
                <td>
                  <span>{{ proxmoxStatusLabel(instance.proxmox_status) }}</span>
                  <small v-if="instance.proxmox_status" class="status-code">{{
                    instance.proxmox_status
                  }}</small>
                </td>
                <td class="actions-cell">
                  <button
                    class="secondary-button compact-button"
                    type="button"
                    :disabled="requestInFlight"
                    @click="openInstanceDialog(instance)"
                  >
                    编辑
                  </button>
                  <button
                    class="secondary-button compact-button"
                    type="button"
                    :disabled="requestInFlight"
                    @click="refreshInstance(instance)"
                  >
                    刷新
                  </button>
                  <button
                    v-if="
                      instance.assignment_type === 'POOL' &&
                      instance.reuse_status !== 'READY'
                    "
                    class="primary-button compact-button"
                    type="button"
                    :disabled="requestInFlight || instanceSubmitting"
                    @click="requestReuse(instance)"
                  >
                    复用复核
                  </button>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </section>
    </template>

    <div
      v-if="poolDialog || instanceMode || reuseCandidate"
      class="modal-backdrop"
      role="presentation"
      @keydown="trapModal"
    >
      <section
        ref="modal"
        class="modal-card"
        role="dialog"
        aria-modal="true"
        aria-labelledby="resource-dialog-title"
      >
        <div class="panel-heading">
          <h2 id="resource-dialog-title">
            {{
              reuseCandidate
                ? '确认复用复核'
                : poolDialog
                  ? '新建共享池'
                  : instanceMode === 'edit'
                    ? '编辑工作空间'
                    : '新建工作空间'
            }}
          </h2>
          <button
            class="icon-button"
            type="button"
            :disabled="poolSubmitting || instanceSubmitting"
            aria-label="关闭"
            @click="handleCloseModal"
          >
            ×
          </button>
        </div>
        <p v-if="reuseCandidate">
          确认已完成外部清理、配置核对和最新 Proxmox 状态确认后，才能将“{{
            reuseCandidate.vm_name
          }}”标记为可复用。
        </p>
        <form v-if="poolDialog" @submit.prevent="submitPool">
          <label
            >共享池名称<input v-model="poolForm.name" required maxlength="255"
          /></label>
          <label
            >兼容性配置（写入后不回显）<input
              v-model="poolForm.compatibility_key"
              type="password"
              autocomplete="off"
          /></label>
          <p class="muted">
            创建后默认停用，池内实例绑定后兼容性配置不可修改。
          </p>
          <p v-if="modalError" class="form-error" role="alert">
            {{ modalError }}
          </p>
          <div class="form-actions">
            <button
              class="secondary-button"
              type="button"
              :disabled="poolSubmitting"
              @click="handleCloseModal"
            >
              取消</button
            ><button
              class="primary-button"
              type="submit"
              :disabled="poolSubmitting"
            >
              {{ poolSubmitting ? '保存中…' : '创建' }}
            </button>
          </div>
        </form>
        <form v-else-if="instanceMode" @submit.prevent="submitInstance">
          <label
            >工作空间名称<input
              v-model="instanceForm.vm_name"
              required
              maxlength="255"
          /></label>
          <label
            >状态<select
              v-model="instanceForm.status"
              data-testid="instance-status"
              :disabled="instanceMode === 'edit' && !statusCanBeEdited()"
            >
              <option
                v-for="status in instanceStatusesForForm"
                :key="status"
                :value="status"
              >
                {{ instanceStatusLabels[status] }}
              </option>
            </select>
            <span
              v-if="instanceMode === 'edit' && !statusCanBeEdited()"
              class="muted"
              >当前仍有活动租约或会话，只能由生命周期流程修改状态。</span
            ></label
          >
          <label
            >归属类型<select
              :value="instanceForm.pool_id ? 'POOL' : 'DEDICATED'"
              @change="changeAssignment"
            >
              <option value="POOL">共享池</option>
              <option value="DEDICATED">专属环境</option>
            </select></label
          >
          <label v-if="instanceForm.pool_id"
            >共享池<select v-model="instanceForm.pool_id" required>
              <option value="" disabled>请选择共享池</option>
              <option v-for="pool in pools" :key="pool.id" :value="pool.id">
                {{ pool.name }}
              </option>
            </select></label
          >
          <label v-else
            >专属环境<select
              v-model="instanceForm.dedicated_environment_id"
              required
            >
              <option value="" disabled>请选择环境</option>
              <option
                v-for="environment in environments"
                :key="environment.id"
                :value="environment.id"
              >
                {{ environment.name }}
              </option>
            </select></label
          >
          <label v-if="instanceForm.pool_id"
            >兼容性配置（写入后不回显）<input
              v-model="instanceForm.compatibility_key"
              type="password"
              autocomplete="off"
            /><span v-if="instanceMode === 'edit'" class="muted">{{
              configuredHint(
                selectedInstance?.compatibility_configured,
                '兼容性配置',
              )
            }}</span></label
          >
          <div class="form-grid">
            <label
              >Proxmox 节点<input
                v-model="instanceForm.proxmox_node"
                data-testid="instance-proxmox-node"
                :required="instanceMode === 'create'"
                :placeholder="
                  instanceMode === 'edit' &&
                  selectedInstance?.proxmox_configured
                    ? '已配置（脱敏），留空保持不变'
                    : ''
                "
              /><span v-if="instanceMode === 'edit'" class="muted">{{
                configuredHint(
                  selectedInstance?.proxmox_configured,
                  'Proxmox 节点',
                )
              }}</span></label
            ><label
              >VM ID<input
                v-model="instanceForm.proxmox_vm_id"
                data-testid="instance-proxmox-vm-id"
                :required="instanceMode === 'create'"
                :placeholder="
                  instanceMode === 'edit' &&
                  selectedInstance?.proxmox_configured
                    ? '已配置（脱敏），留空保持不变'
                    : ''
                "
                inputmode="numeric"
              /><span v-if="instanceMode === 'edit'" class="muted">{{
                configuredHint(selectedInstance?.proxmox_configured, 'VM ID')
              }}</span></label
            >
          </div>
          <div class="form-grid">
            <label
              >VM 地址（可选）<input
                v-model="instanceForm.vm_ip"
                :placeholder="
                  instanceMode === 'edit' && selectedInstance?.vm_ip_configured
                    ? '已配置（脱敏），留空保持不变'
                    : ''
                "
              /><span v-if="instanceMode === 'edit'" class="muted">{{
                configuredHint(selectedInstance?.vm_ip_configured, 'VM 地址')
              }}</span></label
            ><label
              >Guacamole 连接标识（可选）<input
                v-model="instanceForm.guacamole_connection_id"
                :placeholder="
                  instanceMode === 'edit' &&
                  selectedInstance?.guacamole_configured
                    ? '已配置（脱敏），留空保持不变'
                    : ''
                "
              /><span v-if="instanceMode === 'edit'" class="muted">{{
                configuredHint(
                  selectedInstance?.guacamole_configured,
                  'Guacamole 连接标识',
                )
              }}</span></label
            >
          </div>
          <p class="muted">池内实例保存后会进入“待复核”，不会立即参与分配。</p>
          <p v-if="modalError" class="form-error" role="alert">
            {{ modalError }}
          </p>
          <div class="form-actions">
            <button
              class="secondary-button"
              type="button"
              :disabled="instanceSubmitting"
              @click="handleCloseModal"
            >
              取消</button
            ><button
              class="primary-button"
              type="submit"
              :disabled="instanceSubmitting"
            >
              {{ instanceSubmitting ? '保存中…' : '保存' }}
            </button>
          </div>
        </form>
        <div v-else>
          <p v-if="modalError" class="form-error" role="alert">
            {{ modalError }}
          </p>
          <div class="form-actions">
            <button
              class="secondary-button"
              type="button"
              :disabled="instanceSubmitting"
              @click="handleCloseModal"
            >
              取消</button
            ><button
              class="primary-button"
              type="button"
              :disabled="instanceSubmitting"
              @click="confirmReuse"
            >
              确认复用复核
            </button>
          </div>
        </div>
      </section>
    </div>
  </section>
</template>
