<script setup lang="ts">
/* eslint-disable vue/html-indent, vue/html-closing-bracket-newline, vue/html-self-closing, vue/multiline-html-element-content-newline */
import {
  computed,
  nextTick,
  onBeforeUnmount,
  onMounted,
  reactive,
  ref,
  watch,
} from 'vue'

import {
  ApiError,
  type ApiFreshness,
  type AvailabilitySummary,
  type CurrentUser,
  type EnvironmentType,
  type HospitalDetailsResponse,
  type PlatformApi,
  type RemoteEnvironment,
  type RemoteEnvironmentInput,
  type RemoteEnvironmentPatchInput,
  type RemoteEnvironmentStatus,
  type WorkspacePool,
  isPermissionError,
  safeErrorMessage,
} from '@/api/platform'
import { formatApiDateTime, freshnessAgeMs } from '@/dateTime'
import { createBoundedPolling } from '@/freshnessPolling'
import { navigate, navigateToDirectoryPreservingSearch } from '@/router'

import StatePanel from './StatePanel.vue'
import WorkspaceRequestModal from './WorkspaceRequestModal.vue'

const props = defineProps<{
  api: PlatformApi
  user: CurrentUser
  id: string
}>()

const hospital = ref<HospitalDetailsResponse | null>(null)
const freshness = ref<ApiFreshness | null>(null)
const freshnessReceivedAt = ref<number | null>(null)
const environments = ref<RemoteEnvironment[]>([])
const pools = ref<WorkspacePool[]>([])
const poolLoadError = ref('')
const state = ref<'loading' | 'ready' | 'error' | 'forbidden'>('loading')
const errorMessage = ref('')
const refreshing = ref(false)
const editing = ref<RemoteEnvironment | null>(null)
const formOpen = ref(false)
const saving = ref(false)
const saveError = ref('')
const saveNotice = ref('')
const contractAvailable = ref(false)
const availability = ref<Record<string, WorkspaceAvailability>>({})
const requestEnvironment = ref<RemoteEnvironment | null>(null)
const requestNotice = ref('')
let requestTrigger: HTMLElement | null = null
const formDialog = ref<HTMLElement | null>(null)
let formTrigger: HTMLElement | null = null
let requestSequence = 0
let detailMutationRevision = 0
let mounted = false
const AVAILABILITY_POLL_INTERVAL_MS = 15_000
const AVAILABILITY_POLL_WINDOW_MS = 5 * 60_000
const AVAILABILITY_POLL_MAX_ATTEMPTS = 20
let availabilityPollStartedAt: number | null = null
let availabilityPollAttempts = 0

type WorkspaceAvailability =
  'loading' | 'available' | 'refreshable' | 'busy' | 'offline' | 'unknown'

type RemoteEnvironmentForm = Omit<RemoteEnvironmentInput, 'hospital_id'>

const emptyForm = (): RemoteEnvironmentForm => ({
  name: '',
  environment_type: 'PRODUCTION',
  vpn_vendor: null,
  vpn_auth_type: null,
  workspace_policy: 'DEDICATED',
  workspace_pool_id: null,
  status: 'CONFIGURING',
  instructions: null,
  file_upload_enabled: true,
  file_download_enabled: false,
})

const form = reactive<RemoteEnvironmentForm>(emptyForm())
const isEditing = computed(() => editing.value !== null)

const environmentTypeLabels: Record<EnvironmentType, string> = {
  PRODUCTION: '生产',
  TEST: '测试',
  DISASTER_RECOVERY: '灾备',
  OTHER: '其他',
}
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
  offline: '暂不可用',
  unknown: '状态待确认',
}
const availabilitySummaryLabels: Record<string, string> = {
  DISABLED: '已停用',
  CONFIGURATION_ERROR: '配置异常',
  BUSY_OR_BLOCKED: '忙碌或受阻',
  AVAILABLE: '已确认可用',
  CHECK_FAILED: '检查失败',
  PENDING_UPDATE: '待更新',
  NOT_RUNNING: '确定不可用',
}
const availabilitySummaryPollStates = new Set([
  'PENDING_UPDATE',
  'CHECK_FAILED',
])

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
  return '待后端返回'
}

function transferPolicyLabel(
  upload: boolean | undefined,
  download: boolean | undefined,
): string {
  if (upload === undefined || download === undefined) return '待后端返回'
  if (upload && download) return '双向'
  if (upload) return '仅上传'
  if (download) return '仅下载'
  return '未启用'
}

function environmentAvailability(
  environment: RemoteEnvironment,
): WorkspaceAvailability {
  if (environment.requestable === true) return 'available'
  if (environment.requestable === false) {
    if (
      environment.status === 'ENABLED' &&
      environment.availability_error_code === 'VM_EXTERNAL_STATUS_UNSAFE'
    ) {
      return 'refreshable'
    }
    return environment.computed_state === 'CONFIGURATION_ERROR'
      ? 'unknown'
      : 'offline'
  }
  return 'unknown'
}

function loadAvailability(items: RemoteEnvironment[]) {
  availability.value = Object.fromEntries(
    items.map((item) => [item.id, environmentAvailability(item)]),
  )
}

function environmentAvailabilityLabel(environment: RemoteEnvironment): string {
  const summaryState = environment.availability_summary?.state
  if (summaryState) {
    return availabilitySummaryLabels[summaryState] ?? availabilityLabels.unknown
  }
  return availabilityLabels.unknown
}

function environmentCapacityLabel(
  summary: AvailabilitySummary | null | undefined,
): string {
  if (!summary) return '容量状态待确认'
  if (summary.capacity_state === 'EXACT') {
    return `已确认可用 ${summary.capacity_confirmed_available}/${summary.capacity_total}`
  }
  return `已确认 ${summary.capacity_confirmed_available}、待确认 ${summary.capacity_unknown}、不可用 ${summary.capacity_unavailable}`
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

function openRequest(environment: RemoteEnvironment, event?: MouseEvent) {
  requestNotice.value = ''
  requestTrigger = (event?.currentTarget as HTMLElement | null) ?? null
  requestEnvironment.value = environment
}

function handleAcquired() {
  // Refresh in place. Calling load() here would set the whole page to
  // `loading`, unmounting this modal while its handoff promise is still
  // running; the child would then be remounted with the modal still open.
  void refreshAfterAcquired()
}

async function refreshAfterAcquired() {
  const requestId = ++requestSequence
  const mutationRevision = detailMutationRevision
  try {
    const result = await props.api.getHospital(props.id)
    if (
      requestId !== requestSequence ||
      mutationRevision !== detailMutationRevision ||
      !mounted
    ) {
      return
    }
    hospital.value = result
    applyFreshness(result.freshness)
    environments.value = result.remote_environments ?? []
    contractAvailable.value = result.remote_environments !== undefined
    availabilityPollBudgetAvailable()
    if (contractAvailable.value && props.user.role !== 'ADMIN') {
      await loadAvailability(environments.value)
    }
  } catch {
    // The handoff owns the primary user action. Keep the loaded detail page
    // and let its normal retry affordance handle a failed background refresh.
  }
}

function handleOpened() {
  requestNotice.value =
    '工作空间已在新标签页打开，可在“我的会话”管理重连或释放。'
  closeRequest()
}

function handleReleased() {
  requestNotice.value = '工作空间租约已释放。'
  closeRequest()
}

function closeRequest() {
  requestEnvironment.value = null
  void nextTick(() => {
    requestTrigger?.focus()
    requestTrigger = null
  })
}

function resetForm(environment?: RemoteEnvironment) {
  const next = environment
    ? {
        name: environment.name,
        environment_type: environment.environment_type,
        vpn_vendor: environment.vpn_vendor,
        vpn_auth_type: environment.vpn_auth_type,
        workspace_policy: environment.workspace_policy,
        workspace_pool_id: environment.workspace_pool_id ?? null,
        status: environment.status,
        instructions: environment.instructions,
        file_upload_enabled: environment.file_upload_enabled ?? false,
        file_download_enabled: environment.file_download_enabled ?? false,
      }
    : emptyForm()
  Object.assign(form, next)
}

function openCreate(event?: MouseEvent) {
  formTrigger = (event?.currentTarget as HTMLElement | null) ?? null
  editing.value = null
  resetForm()
  saveError.value = ''
  saveNotice.value = ''
  formOpen.value = true
}

function openEdit(environment: RemoteEnvironment, event?: MouseEvent) {
  formTrigger = (event?.currentTarget as HTMLElement | null) ?? null
  editing.value = environment
  resetForm(environment)
  saveError.value = ''
  saveNotice.value = ''
  formOpen.value = true
}

function closeForm(force = false) {
  if (saving.value && !force) return
  formOpen.value = false
  editing.value = null
  saveError.value = ''
  saveNotice.value = ''
  void nextTick(() => {
    formTrigger?.focus()
    formTrigger = null
  })
}

function environmentSaveError(error: unknown): string {
  if (
    error instanceof ApiError &&
    error.code === 'REMOTE_ENVIRONMENT_NOT_READY'
  ) {
    return '环境配置检查未通过，暂不能启用；请先在工作空间资源页修复失败检查项。'
  }
  return safeErrorMessage(
    error,
    '远程环境保存失败。请确认后端配置接口已部署后重试。',
  )
}

function changeWorkspacePolicy(event: Event): void {
  if ((event.target as HTMLSelectElement).value === 'DEDICATED') {
    form.workspace_pool_id = null
  }
}

function handleFormKeydown(event: KeyboardEvent): void {
  if (event.key === 'Escape') {
    event.preventDefault()
    closeForm()
    return
  }
  if (event.key !== 'Tab' || !formDialog.value) return
  const controls = Array.from(
    formDialog.value.querySelectorAll<HTMLElement>(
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

async function saveEnvironment() {
  if (!form.name.trim()) {
    saveError.value = '请填写远程环境名称。'
    return
  }
  if (form.workspace_policy === 'POOL' && !form.workspace_pool_id) {
    saveError.value = '请选择共享池。'
    return
  }
  if (form.workspace_policy === 'DEDICATED') form.workspace_pool_id = null
  saving.value = true
  detailMutationRevision += 1
  saveError.value = ''
  try {
    const saved = editing.value
      ? await props.api.updateRemoteEnvironment(editing.value.id, {
          ...form,
          name: form.name.trim(),
        } satisfies RemoteEnvironmentPatchInput)
      : await props.api.createRemoteEnvironment({
          ...form,
          hospital_id: props.id,
          name: form.name.trim(),
        })
    environments.value = editing.value
      ? environments.value.map((item) => (item.id === saved.id ? saved : item))
      : [...environments.value, saved]
    availabilityPollBudgetAvailable()
    closeForm(true)
    contractAvailable.value = true
    saveNotice.value = '远程环境扩展配置已保存。'
  } catch (error) {
    saveError.value = environmentSaveError(error)
  } finally {
    saving.value = false
    polling.reschedule()
  }
}

async function loadPools(): Promise<void> {
  if (props.user.role !== 'ADMIN' || !props.api.listWorkspacePools) {
    pools.value = []
    poolLoadError.value = ''
    return
  }
  poolLoadError.value = ''
  try {
    pools.value = await props.api.listWorkspacePools({
      enabled: true,
      limit: 100,
    })
  } catch (error) {
    pools.value = []
    poolLoadError.value = safeErrorMessage(error, '共享池列表加载失败')
  }
}

async function load(preserveView = false) {
  const requestId = ++requestSequence
  const mutationRevision = detailMutationRevision
  const hasVisibleData = hospital.value !== null
  if (!preserveView || !hasVisibleData) state.value = 'loading'
  refreshing.value = preserveView
  errorMessage.value = ''
  try {
    const result = await props.api.getHospital(props.id)
    if (
      requestId !== requestSequence ||
      mutationRevision !== detailMutationRevision
    ) {
      return false
    }
    hospital.value = result
    applyFreshness(result.freshness)
    environments.value = result.remote_environments ?? []
    contractAvailable.value = result.remote_environments !== undefined
    availabilityPollBudgetAvailable()
    await loadPools()
    if (contractAvailable.value && props.user.role !== 'ADMIN') {
      await loadAvailability(environments.value)
    }
    if (
      requestId !== requestSequence ||
      mutationRevision !== detailMutationRevision
    ) {
      return false
    }
    state.value = 'ready'
    return true
  } catch (error) {
    if (
      requestId !== requestSequence ||
      mutationRevision !== detailMutationRevision
    ) {
      return false
    }
    state.value =
      preserveView && hasVisibleData
        ? 'ready'
        : isPermissionError(error)
          ? 'forbidden'
          : 'error'
    errorMessage.value = safeErrorMessage(error, '医院详情加载失败')
    return false
  } finally {
    if (requestId === requestSequence) {
      refreshing.value = false
      polling.reschedule()
    }
  }
}

watch(
  () => props.id,
  () => {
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
    !refreshing.value &&
    !saving.value,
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

watch(formOpen, (open) => {
  if (open) {
    void nextTick(() =>
      formDialog.value
        ?.querySelector<HTMLElement>('input, select, textarea, button')
        ?.focus(),
    )
  }
})

onMounted(() => {
  mounted = true
  void load().finally(() => {
    if (mounted) polling.start()
  })
})

onBeforeUnmount(() => {
  mounted = false
  polling.stop()
  requestTrigger = null
  formTrigger = null
})
</script>

<template>
  <section class="content-section" aria-labelledby="detail-title">
    <button
      class="back-link"
      type="button"
      @click="navigateToDirectoryPreservingSearch"
    >
      ← 返回医院目录
    </button>

    <StatePanel
      v-if="state === 'loading'"
      title="正在加载医院详情"
      message="正在读取医院主数据与远程环境信息。"
    />
    <StatePanel
      v-else-if="state === 'forbidden'"
      title="无权查看该医院"
      message="服务端拒绝了当前账号的医院详情请求。"
      action-label="重试"
      @retry="load"
    />
    <StatePanel
      v-else-if="state === 'error'"
      title="医院详情加载失败"
      :message="errorMessage"
      action-label="重试"
      @retry="load"
    />

    <template v-else-if="hospital">
      <div class="section-heading detail-heading">
        <div>
          <p class="eyebrow">医院详情</p>
          <h1 id="detail-title">{{ hospital.name }}</h1>
          <p class="muted">
            医院主数据只读，名称和唯一标识由飞书同步结果决定。
          </p>
          <p
            v-if="freshness || freshnessIsStale"
            class="source-state freshness-status"
          >
            最近成功刷新：{{
              formatDate(freshness?.last_successful_refresh_at)
            }}； 服务端数据时间：{{ formatDate(freshness?.data_updated_at) }}
            <span v-if="freshnessIsStale" class="form-error">
              状态可能陈旧，请点击“刷新状态”重试。
            </span>
          </p>
        </div>
        <span
          :class="[
            'status-pill',
            `status-${hospital.remote_status.toLowerCase()}`,
          ]"
        >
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
              <p class="muted">
                {{
                  user.role === 'ADMIN'
                    ? 'VPN、堡垒机和凭据字段只显示脱敏状态。'
                    : '优先处理工作空间申请；VPN、堡垒机和凭据字段只显示脱敏状态。'
                }}
              </p>
            </div>
            <button
              v-if="user.role === 'ADMIN'"
              class="primary-button compact-button"
              type="button"
              :disabled="!contractAvailable"
              @click="openCreate($event)"
            >
              {{ contractAvailable ? '新建远程环境' : '配置入口待后端契约' }}
            </button>
          </div>

          <div
            v-if="user.role === 'ADMIN' && !contractAvailable"
            class="notice warning-notice"
          >
            当前后端详情接口尚未返回远程环境扩展字段，VPN 入口和堡垒机 URL
            字段也待后端契约明确；配置入口将在契约合入后启用，不会回显原始地址。
          </div>
          <StatePanel
            v-if="!contractAvailable"
            title="远程环境数据待后端契约"
            message="当前详情接口没有返回 remote_environments，不能判断该医院是否存在远程环境；这不是确认过的空列表。"
          />
          <StatePanel
            v-else-if="environments.length === 0"
            title="暂无远程环境"
            message="后端已返回远程环境列表，当前列表为空。"
          />
          <div v-else class="environment-list">
            <article
              v-for="environment in environments"
              :key="environment.id"
              class="environment-card"
            >
              <div class="card-topline">
                <span class="status-pill">{{
                  statusLabels[environment.status]
                }}</span>
                <span class="source-state">
                  {{ environmentTypeLabels[environment.environment_type] }}
                  <template v-if="user.role !== 'ADMIN'">
                    ·
                    {{ environmentAvailabilityLabel(environment) }}
                  </template>
                </span>
              </div>
              <h3>{{ environment.name }}</h3>
              <p
                v-if="user.role !== 'ADMIN' && environment.availability_message"
                class="muted availability-message"
                data-testid="environment-availability-message"
              >
                {{ environment.availability_message }}
                <span
                  v-if="environment.availability_error_code"
                  class="source-state availability-code"
                  data-testid="environment-availability-code"
                >
                  状态码：{{ environment.availability_error_code }}
                </span>
              </p>
              <p
                v-if="user.role !== 'ADMIN' && environment.occupancy"
                class="muted occupancy-summary"
                data-testid="environment-occupancy-summary"
              >
                <template v-if="environment.occupancy.state === 'SELF'">
                  你正在使用{{
                    environment.occupancy.phase
                      ? ` · ${environment.occupancy.phase}`
                      : ''
                  }}
                  <span v-if="environment.occupancy.expected_end_at">
                    · 预计结束（仅供参考）：{{
                      formatDate(environment.occupancy.expected_end_at)
                    }}
                  </span>
                  <a
                    class="occupancy-self-link"
                    href="/sessions"
                    data-testid="self-occupancy-sessions-link"
                    @click.prevent="navigate({ name: 'sessions' })"
                  >
                    查看我的会话
                  </a>
                </template>
                <template
                  v-else-if="environment.occupancy.state === 'OCCUPIED'"
                >
                  {{ environment.occupancy.display_name || '其他用户' }}正在使用
                  <span v-if="environment.occupancy.phase">
                    · {{ environment.occupancy.phase }}</span
                  >
                  <span v-if="environment.occupancy.expected_end_at">
                    · 预计结束（仅供参考）：{{
                      formatDate(environment.occupancy.expected_end_at)
                    }}
                  </span>
                </template>
                <template
                  v-else-if="environment.occupancy.state === 'RELEASING'"
                >
                  释放处理中
                </template>
                <template
                  v-else-if="environment.occupancy.state === 'CAPACITY'"
                >
                  {{
                    environmentCapacityLabel(environment.availability_summary)
                  }}（仅显示容量摘要）
                </template>
                <template
                  v-else-if="environment.occupancy.state === 'AVAILABLE'"
                >
                  当前无人占用
                </template>
                <template v-else>占用状态待确认，请稍后刷新。</template>
              </p>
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
                  <dt>工作空间策略</dt>
                  <dd>
                    {{
                      environment.workspace_policy === 'POOL'
                        ? '共享池'
                        : '固定工作空间'
                    }}
                  </dd>
                </div>
                <div>
                  <dt>VPN 入口</dt>
                  <dd>
                    {{ configuredLabel(environment.vpn_entry_configured) }}
                  </dd>
                </div>
                <div>
                  <dt>堡垒机 URL（仅状态）</dt>
                  <dd>{{ configuredLabel(environment.bastion_configured) }}</dd>
                </div>
                <div>
                  <dt>认证凭据</dt>
                  <dd>
                    {{ configuredLabel(environment.credential_configured) }}
                  </dd>
                </div>
                <div>
                  <dt>文件中转</dt>
                  <dd data-testid="environment-file-transfer-policy">
                    {{
                      transferPolicyLabel(
                        environment.file_upload_enabled,
                        environment.file_download_enabled,
                      )
                    }}
                  </dd>
                </div>
              </dl>
              <p v-if="environment.instructions" class="instructions">
                {{ environment.instructions }}
              </p>
              <div v-if="user.role !== 'ADMIN'" class="workspace-actions">
                <button
                  class="primary-button"
                  type="button"
                  :disabled="
                    environment.status !== 'ENABLED' ||
                    !['available', 'refreshable'].includes(
                      availability[environment.id] || 'unknown',
                    )
                  "
                  @click="openRequest(environment, $event)"
                >
                  {{
                    availability[environment.id] === 'available'
                      ? '申请工作空间'
                      : availabilityLabels[
                          availability[environment.id] || 'unknown'
                        ]
                  }}
                </button>
                <button
                  class="secondary-button"
                  type="button"
                  @click="navigate({ name: 'sessions' })"
                >
                  我的会话
                </button>
              </div>
              <button
                v-if="user.role === 'ADMIN'"
                class="secondary-button"
                type="button"
                @click="openEdit(environment, $event)"
              >
                编辑扩展配置
              </button>
            </article>
          </div>
        </section>

        <section
          class="panel master-data-panel"
          aria-labelledby="master-data-title"
        >
          <div class="panel-heading">
            <div>
              <h2 id="master-data-title">医院主数据</h2>
              <p class="muted">仅展示同步缓存，不提供新增、改名或删除操作。</p>
            </div>
            <button
              class="secondary-button"
              type="button"
              :disabled="refreshing"
              data-testid="refresh-hospital"
              @click="polling.refreshManually"
            >
              {{ refreshing ? '刷新中…' : '刷新状态' }}
            </button>
          </div>
          <dl class="data-list">
            <div>
              <dt>唯一标识</dt>
              <dd>{{ hospital.external_hospital_id }}</dd>
            </div>
            <div>
              <dt>飞书记录标识</dt>
              <dd>{{ hospital.feishu_record_id || '未提供' }}</dd>
            </div>
            <div>
              <dt>源状态</dt>
              <dd>{{ hospital.source_status }}</dd>
            </div>
            <div>
              <dt>最近同步</dt>
              <dd>{{ formatDate(hospital.last_synced_at) }}</dd>
            </div>
          </dl>
        </section>
      </div>

      <p v-if="requestNotice" class="notice" role="status">
        {{ requestNotice }}
      </p>
      <p v-if="saveNotice" class="notice" role="status">{{ saveNotice }}</p>

      <WorkspaceRequestModal
        v-if="requestEnvironment"
        :api="api"
        :environment="requestEnvironment"
        @acquired="handleAcquired"
        @opened="handleOpened"
        @released="handleReleased"
        @close="closeRequest"
      />

      <div v-if="formOpen" class="modal-backdrop" role="presentation">
        <section
          ref="formDialog"
          class="modal-card"
          role="dialog"
          aria-modal="true"
          aria-labelledby="environment-form-title"
          @keydown="handleFormKeydown"
        >
          <div class="panel-heading">
            <div>
              <h2 id="environment-form-title">
                {{ isEditing ? '编辑远程环境' : '新建远程环境' }}
              </h2>
              <p class="muted">只维护运维扩展元数据；秘密值由受控后端管理。</p>
            </div>
            <button
              class="icon-button"
              type="button"
              :disabled="saving"
              aria-label="关闭"
              @click="() => closeForm()"
            >
              ×
            </button>
          </div>
          <form class="environment-form" @submit.prevent="saveEnvironment">
            <label
              >环境名称<input v-model="form.name" required maxlength="255"
            /></label>
            <label
              >环境类型<select v-model="form.environment_type">
                <option value="PRODUCTION">生产</option>
                <option value="TEST">测试</option>
                <option value="DISASTER_RECOVERY">灾备</option>
                <option value="OTHER">其他</option>
              </select></label
            >
            <label
              >VPN 厂商（元数据）<input
                v-model="form.vpn_vendor"
                maxlength="128"
            /></label>
            <label
              >认证方式（元数据）<input
                v-model="form.vpn_auth_type"
                maxlength="128"
            /></label>
            <label
              >工作空间策略<select
                v-model="form.workspace_policy"
                data-testid="environment-policy"
                @change="changeWorkspacePolicy"
              >
                <option value="DEDICATED">固定工作空间</option>
                <option value="POOL">共享池</option>
              </select></label
            >
            <label v-if="form.workspace_policy === 'POOL'"
              >共享池<select
                v-model="form.workspace_pool_id"
                data-testid="environment-pool"
                required
              >
                <option :value="null" disabled>请选择共享池</option>
                <option v-for="pool in pools" :key="pool.id" :value="pool.id">
                  {{ pool.name }}
                </option>
              </select>
              <span v-if="poolLoadError" class="muted">{{
                poolLoadError
              }}</span>
            </label>
            <label
              >状态<select v-model="form.status">
                <option value="CONFIGURING">配置中</option>
                <option value="ENABLED">已启用</option>
                <option value="MAINTENANCE">维护中</option>
                <option value="DISABLED">停用</option>
              </select></label
            >
            <fieldset class="full-width transfer-policy-fieldset">
              <legend>文件中转策略</legend>
              <p class="muted">
                只影响新申请的租约；已申请的租约会保留原有策略。默认仅允许上传。
              </p>
              <label class="checkbox-label">
                <input v-model="form.file_upload_enabled" type="checkbox" />
                允许上传到 Windows 文件中转目录
              </label>
              <label class="checkbox-label">
                <input v-model="form.file_download_enabled" type="checkbox" />
                允许从 Windows 文件中转目录下载
              </label>
            </fieldset>
            <label class="full-width"
              >使用说明<textarea
                v-model="form.instructions"
                rows="4"
                maxlength="2000"
              />
            </label>
            <p v-if="saveError" class="form-error" role="alert">
              {{ saveError }}
            </p>
            <div class="form-actions">
              <button
                class="secondary-button"
                type="button"
                @click="() => closeForm()"
              >
                取消</button
              ><button class="primary-button" type="submit" :disabled="saving">
                {{ saving ? '保存中…' : '保存扩展配置' }}
              </button>
            </div>
          </form>
        </section>
      </div>
    </template>
  </section>
</template>
