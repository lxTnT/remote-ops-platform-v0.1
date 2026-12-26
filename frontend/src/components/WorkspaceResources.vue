<script setup lang="ts">
/* eslint-disable vue/html-indent, vue/html-closing-bracket-newline, vue/html-self-closing, vue/multiline-html-element-content-newline */
import { statusTone } from '@/statusTone'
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
  type AssetActivity,
  type ApiCollection,
  type AppliedSummaryQuery,
  type AvailabilitySummary,
  type AvailabilitySummaryState,
  type CurrentUser,
  type PlatformApi,
  type RemoteEnvironment,
  type RemoteEnvironmentOption,
  type RemoteEnvironmentStatus,
  type RemoteEnvironmentStatusCategory,
  type WorkspaceInstanceAdmin,
  type WorkspaceInstanceCreateInput,
  type WorkspaceInstanceStatus,
  type WorkspacePool,
  type WorkspaceReuseStatus,
  type RegistrationVm,
  type RegistrationRdpOption,
  safeErrorMessage,
  isAppliedSummaryQuery,
} from '@/api/platform'
import type { ApiFreshness } from '@/api/platform'
import { formatApiDateTime, freshnessAgeMs, parseApiDateTime } from '@/dateTime'
import { createBoundedPolling } from '@/freshnessPolling'
import { helpPath, navigate } from '@/router'
import AssetPowerManagement from './AssetPowerManagement.vue'
import AssetNetworkStatus from './AssetNetworkStatus.vue'
import { addressLabel, networkIssue, networkLabel } from '@/assetNetwork'
import AssetOperationHistory from './AssetOperationHistory.vue'
import { connectionUpdateLabels, connectionUpdateMessage, hasConnectionUpdate } from './connectionUpdate'
import AssetPowerPreference from './AssetPowerPreference.vue'
import AssetSnapshotDialog from './AssetSnapshotDialog.vue'
import ResourceOnboardingWizard from './ResourceOnboardingWizard.vue'
import HospitalRemoteAccessAdmin from './HospitalRemoteAccessAdmin.vue'
import WorkspaceRebindDialog from './WorkspaceRebindDialog.vue'
import StatePanel from './StatePanel.vue'
import EnvironmentTypeBadge from './EnvironmentTypeBadge.vue'
import DangerConfirmDialog from './DangerConfirmDialog.vue'
import PageRefresh from './PageRefresh.vue'
import type {
  HospitalResourceAction,
  HospitalResourceContext,
} from './hospitalResourceActions'

const props = defineProps<{
  api: PlatformApi
  user: CurrentUser
  initialHospitalId?: string
  initialEnvironmentId?: string
  initialAssetId?: string
  initialAssetSection?: 'operations' | 'unavailable' | 'power' | 'network'
}>()

type ViewState = 'loading' | 'ready' | 'error' | 'forbidden'
type InstanceMode = 'create' | 'edit' | null
type PoolReadback =
  { kind: 'compatibility' } | { kind: 'enabled'; enabled: boolean }
type RegistrationReadback = {
  connectionId: string
  powerEnabled?: boolean
  poolId: string | null
  environmentId: string | null
}

const state = ref<ViewState>('loading')
const pools = ref<WorkspacePool[]>([])
const poolsLoaded = ref(false)
const inventoryPoolId = ref<string>()
const preparingApprovedRegistration = ref(false)
const approvedRegistrationInventory = ref<WorkspacePool | null>(null)
const hospitalAccessOpen = ref(Boolean(props.initialHospitalId))
const hospitalAccessMounted = ref(hospitalAccessOpen.value)
const hospitalResourceAction = ref<HospitalResourceAction | null>(null)
const resourceReturn = ref<HospitalResourceContext>()
const resourceSection = ref<HTMLElement | null>(null)
const resourceActionHeading = ref<HTMLElement | null>(null)
const infrastructureConfirm = ref<InstanceType<typeof DangerConfirmDialog> | null>(null)
const resourceActionConfirmed = ref(false)
const pendingPoolCreations = reactive(new Set<string>())
const pendingPoolReadbacks = reactive(new Map<string, PoolReadback>())
const pendingRegistrationReadbacks = reactive(
  new Map<string, RegistrationReadback>(),
)
const pendingReuseReadbacks = reactive(new Set<string>())
const togglingPool = ref(false)
const onboardingWizardGeneration = ref(0)
let contextWizardOpened = false
const registrationContext = ref<{
  poolId?: string
  dedicatedEnvironmentId?: string
} | null>(null)
const registrationChoices = ref<HTMLElement | null>(null)
const onboardingWizard = ref<InstanceType<
  typeof ResourceOnboardingWizard
> | null>(null)
const instances = ref<WorkspaceInstanceAdmin[]>([])
const emptyAssetFilters = {
  activity: '' as '' | 'unavailable' | 'power' | 'idle' | 'occupied' | 'wakeable' | 'shutdown' | 'network',
  query: '',
  status: '' as WorkspaceInstanceStatus | '',
  assignment: '' as 'assigned' | 'unassigned' | '',
  reuse: '' as WorkspaceReuseStatus | '',
}
const assetFilters = reactive({ ...emptyAssetFilters })
const operationHistory = ref<{ issues: boolean; asset?: { id: string; vm_name: string } }>()
const inventoryClock = ref(Date.now())
let clockTimer: number | undefined
const assetDetailId = ref<string>()
const assetDetailDialog = ref<HTMLDialogElement | null>(null)
const inventoryReceivedAt = ref<number | null>(null)
let assetDetailOpener: HTMLElement | null = null
const assetEnvironmentOptions = ref<RemoteEnvironmentOption[]>([])
const assetEnvironmentState = ref<'loading' | 'ready' | 'error'>('ready')
let assetEnvironmentRevision = 0
const environments = ref<RemoteEnvironment[]>([])
const environmentOptions = ref<RemoteEnvironmentOption[]>([])
const environmentOptionCache = ref<Record<string, RemoteEnvironmentOption>>({})
const unavailableEnvironmentOptionIds = new Set<string>()
const pendingEnvironmentOptionRequests = reactive(new Map<string, number>())
const environmentOptionName = ref('')
const environmentOptionOffset = ref(0)
const environmentOptionTotal = ref(0)
const environmentOptionLoading = ref(false)
const environmentOptionLookupLoading = ref(false)
const environmentOptionError = ref('')
const optionAccessBlocked = ref(false)
const errorMessage = ref('')
const noticeMessage = ref('')
const requestInFlight = ref(false)
const poolSubmitting = ref(false)
const instanceSubmitting = ref(false)
const instanceDetailLoading = ref(false)
const instanceDetailError = ref(false)
const instanceDetailReadyFor = ref<{
  instanceId: string
  generation: number
} | null>(null)
const modalError = ref('')
const fieldErrors = reactive<Record<string, string>>({})
const poolDialog = ref(false)
const poolEditing = ref<WorkspacePool | null>(null)
const writeUnconfirmed = ref(false)
const instanceMode = ref<InstanceMode>(null)
const selectedInstance = ref<WorkspaceInstanceAdmin | null>(null)
const reuseCandidate = ref<WorkspaceInstanceAdmin | null>(null)
const snapshotAsset = ref<WorkspaceInstanceAdmin | null>(null)
watch(() => props.user.id, () => { snapshotAsset.value = null })
const bindingDialog = ref<{
  instance: WorkspaceInstanceAdmin
  tab: 'replace' | 'history'
} | null>(null)
function bindingUpdated(instance: WorkspaceInstanceAdmin): void {
  mutationRevision += 1
  instances.value = instances.value.map((item) =>
    item.id === instance.id ? instance : item,
  )
  if (bindingDialog.value?.instance.id === instance.id)
    bindingDialog.value.instance = instance
  void load(true)
}

function openHospitalAccess(): void {
  if (!isAdmin.value) return
  hospitalAccessMounted.value = true
  hospitalAccessOpen.value = true
  registrationContext.value = null
}

function closeHospitalAccess(): void {
  hospitalAccessOpen.value = false
  if (props.initialEnvironmentId) navigate({ name: 'admin-resources' })
}

function inspectAsset(id: string): void {
  if (!id || !isAdmin.value) return
  navigate({ name: 'admin-resources', initialAssetId: id })
}

function clearHospitalResourceAction(): void {
  if (contextWizardOpened) {
    onboardingWizardGeneration.value += 1
    contextWizardOpened = false
  }
  hospitalResourceAction.value = null
  resourceActionConfirmed.value = false
  registrationContext.value = null
  loadRevision += 1
}

function returnToHospitalAccess(): void {
  const action = hospitalResourceAction.value
  if (
    !action ||
    !isAdmin.value ||
    poolSubmitting.value ||
    instanceSubmitting.value ||
    togglingPool.value ||
    refreshingInstanceId.value
  ) {
    return
  }
  resourceReturn.value = {
    hospitalId: action.hospitalId,
    environmentId: action.environmentId,
    poolId: action.poolId,
  }
  clearHospitalResourceAction()
  openHospitalAccess()
  void load(true)
}

async function focusAndLoadResourceAction(
  action: HospitalResourceAction,
): Promise<void> {
  await nextTick()
  if (hospitalResourceAction.value !== action) return
  const heading = resourceActionHeading.value
  heading?.focus()
  await load(true)
  await nextTick()
  if (
    hospitalResourceAction.value !== action ||
    !resourceActionConfirmed.value ||
    document.activeElement !== heading
  ) {
    return
  }
  const id = action.kind === 'instance' ? action.instanceId : action.poolId
  const rows = resourceSection.value?.querySelectorAll<HTMLElement>(
    '[data-context-resource-id]',
  )
  Array.from(rows ?? [])
    .find((row) => row.dataset.contextResourceId === id)
    ?.focus()
}

function openHospitalResourceAction(action: HospitalResourceAction): void {
  if (!isAdmin.value || !hospitalAccessOpen.value || !action.hospitalId) return
  if (
    (action.kind === 'register' && !action.poolId && !action.environmentId) ||
    (action.kind === 'pool' && !action.poolId) ||
    (action.kind === 'instance' &&
      (!action.instanceId || (!action.poolId && !action.environmentId)))
  ) {
    return
  }
  resourceReturn.value = undefined
  hospitalResourceAction.value = action
  const context = hospitalResourceAction.value
  resourceActionConfirmed.value = false
  registrationContext.value = null
  hospitalAccessOpen.value = false

  if (context.kind === 'register') {
    openRegistrationChoices(context)
    void load(true)
    return
  }
  if (
    context.kind === 'new-pool' &&
    !pendingPoolCreations.has(context.hospitalId)
  ) {
    openPoolDialog()
    return
  }
  void focusAndLoadResourceAction(context)
}

function selectPoolFromReadback(pool: WorkspacePool): void {
  const action = hospitalResourceAction.value
  if (
    !action ||
    !isAdmin.value ||
    !focusedPoolCreationPending.value ||
    requestInFlight.value ||
    errorMessage.value ||
    !pools.value.some((item) => item.id === pool.id)
  ) {
    return
  }
  hospitalResourceAction.value = { ...action, kind: 'pool', poolId: pool.id }
  resourceActionConfirmed.value = false
  void focusAndLoadResourceAction(hospitalResourceAction.value)
}

function handleHospitalAccessChanged(): void {
  void load(true)
}

function openRegistrationChoices(context: {
  environmentId?: string
  poolId?: string
}): void {
  hospitalAccessOpen.value = false
  registrationContext.value = {
    poolId: context.poolId,
    dedicatedEnvironmentId: context.poolId ? undefined : context.environmentId,
  }
  void nextTick(() => {
    registrationChoices.value
      ?.querySelector<HTMLElement>('[data-testid="context-new-rdp"]')
      ?.focus()
  })
}

async function openContextOnboarding(): Promise<void> {
  const context = registrationContext.value
  if (!context) return
  contextWizardOpened = Boolean(hospitalResourceAction.value)
  const opened = await onboardingWizard.value?.openCreateWithContext(context)
  if (registrationContext.value === context && !opened) {
    errorMessage.value =
      '新增 RDP 连接暂不可用。请查看页面的接入状态，或使用已批准的连接。'
  }
}

function openContextApprovedRegistration(): void {
  const context = registrationContext.value
  if (!context) return
  openInstanceDialog(undefined, undefined, context)
}
const modal = ref<HTMLElement | null>(null)
let returnFocus: HTMLElement | null = null
const freshness = ref<ApiFreshness | null>(null)
const freshnessReceivedAt = ref<number | null>(null)
const environmentNameFilter = ref('')
const environmentStatusFilter = ref<RemoteEnvironmentStatus | ''>('')
const environmentSummaryFilter = ref<AvailabilitySummaryState | ''>('')
const appliedEnvironmentName = ref('')
const appliedEnvironmentStatus = ref<RemoteEnvironmentStatus | ''>('')
const appliedEnvironmentSummary = ref<AvailabilitySummaryState | ''>('')
const summaryQuerySupport = ref<'unknown' | 'supported' | 'unsupported'>(
  'unknown',
)
const confirmedSummaryQuery = ref<AppliedSummaryQuery | null>(null)
const showingLegacyEnvironmentPage = ref(false)
const environmentOffset = ref(0)
const environmentTotal = ref(0)
const environmentFetchedAt = ref<number | null>(null)
const refreshingInstanceId = ref<string | null>(null)
const environmentPageSize = 10
let mutationRevision = 0
let loadRevision = 0
let inventoryFocusRevision = 0
let activeLoadCount = 0
let environmentOptionDialogGeneration = 0
let activeEnvironmentOptionDialogGeneration = 0
let environmentOptionListRevision = 0
let environmentOptionLookupRevision = 0
let instanceDialogGeneration = 0
let activeInstanceDialogGeneration = 0
let modalLifecycleGeneration = 0
const AVAILABILITY_POLL_INTERVAL_MS = 15_000
const AVAILABILITY_POLL_WINDOW_MS = 5 * 60_000
const AVAILABILITY_POLL_MAX_ATTEMPTS = 20
let availabilityPollStartedAt: number | null = null
let availabilityPollAttempts = 0

const environmentPageCount = computed(() =>
  Math.max(1, Math.ceil(environmentTotal.value / environmentPageSize)),
)
const environmentPageNumber = computed(
  () => Math.floor(environmentOffset.value / environmentPageSize) + 1,
)
const environmentLastOffset = computed(
  () => Math.max(0, environmentPageCount.value - 1) * environmentPageSize,
)
const environmentPageStart = computed(() =>
  environmentTotal.value === 0 ? 0 : environmentOffset.value + 1,
)
const environmentPageEnd = computed(() =>
  Math.min(
    environmentOffset.value + environments.value.length,
    environmentTotal.value,
  ),
)
const environmentOptionPageSize = 20
const environmentOptionPageCount = computed(() =>
  Math.max(
    1,
    Math.ceil(environmentOptionTotal.value / environmentOptionPageSize),
  ),
)
const environmentOptionPageNumber = computed(
  () =>
    Math.floor(environmentOptionOffset.value / environmentOptionPageSize) + 1,
)
const environmentOptionLastOffset = computed(
  () =>
    Math.max(0, environmentOptionPageCount.value - 1) *
    environmentOptionPageSize,
)
const displayedEnvironments = computed(() => environments.value)
const displayedEnvironmentTotal = computed(() => environmentTotal.value)

const poolForm = reactive({ name: '', compatibility_key: '' })
const instanceForm = reactive({
  powerEnabled: true,
  pool_id: '',
  dedicated_environment_id: '',
  proxmox_node: '',
  proxmox_vm_id: '',
  vm_name: '',
  compatibility_key: '',
  vm_ip: '',
  guacamole_connection_id: '',
  status: 'PROVISIONING' as WorkspaceInstanceStatus,
  poolReadyConfirmed: false,
})
const registrationVms = ref<RegistrationVm[]>([])
const registrationVmTotal = ref(0)
const registrationVmMarker = ref('')
const registrationSourceMarker = ref('')
const registrationRdpOptions = ref<RegistrationRdpOption[]>([])
const registrationLoading = ref(false)
const registrationError = ref('')
let registrationRdpGeneration = 0

watch(
  [
    registrationVmMarker,
    () => instanceForm.guacamole_connection_id,
    () => instanceForm.pool_id,
    () =>
      pools.value.find((pool) => pool.id === instanceForm.pool_id)
        ?.pool_config_version,
  ],
  () => {
    instanceForm.poolReadyConfirmed = false
  },
  { flush: 'sync' },
)

function clearRegistrationSources(): void {
  registrationRdpGeneration += 1
  registrationVms.value = []
  registrationRdpOptions.value = []
  registrationVmMarker.value = ''
  registrationSourceMarker.value = ''
  registrationVmTotal.value = 0
  registrationLoading.value = false
  registrationError.value = ''
  if (instanceMode.value === 'create') {
    instanceForm.proxmox_node = ''
    instanceForm.proxmox_vm_id = ''
    instanceForm.vm_name = ''
    instanceForm.guacamole_connection_id = ''
  }
}

async function loadRegistrationVms(offset = 0): Promise<void> {
  const generation = activeInstanceDialogGeneration
  if (!isAdmin.value || instanceMode.value !== 'create') return
  if (offset === 0) {
    registrationRdpGeneration += 1
    registrationVmMarker.value = ''
    registrationSourceMarker.value = ''
    registrationRdpOptions.value = []
    instanceForm.guacamole_connection_id = ''
    instanceForm.proxmox_node = ''
    instanceForm.proxmox_vm_id = ''
    instanceForm.vm_name = ''
  }
  registrationLoading.value = true
  registrationError.value = ''
  try {
    if (!props.api.listRegistrationVms) throw new Error('来源接口不可用')
    const page = await props.api.listRegistrationVms(offset)
    if (
      generation !== activeInstanceDialogGeneration ||
      instanceMode.value !== 'create' ||
      !isAdmin.value ||
      optionAccessBlocked.value
    )
      return
    if (page.availability !== 'AVAILABLE') throw new Error('来源查询失败')
    registrationVms.value =
      offset === 0
        ? page.items
        : [
            ...registrationVms.value,
            ...page.items.filter(
              (item) =>
                !registrationVms.value.some(
                  (old) => old.node === item.node && old.vm_id === item.vm_id,
                ),
            ),
          ]
    registrationVmTotal.value = page.total
  } catch (error) {
    if (
      generation !== activeInstanceDialogGeneration ||
      instanceMode.value !== 'create' ||
      !isAdmin.value
    )
      return
    recordEnvironmentOptionError(error)
    registrationError.value =
      '无法读取虚拟机来源，请重试；未观察到不代表资源已删除。'
  } finally {
    if (generation === activeInstanceDialogGeneration)
      registrationLoading.value = false
  }
}

async function selectRegistrationVm(): Promise<void> {
  const generation = ++registrationRdpGeneration
  const dialog = activeInstanceDialogGeneration
  instanceForm.guacamole_connection_id = ''
  registrationSourceMarker.value = ''
  registrationRdpOptions.value = []
  registrationError.value = ''
  const vm = registrationVms.value.find(
    (item) => item.selection_marker === registrationVmMarker.value,
  )
  if (!vm || !isAdmin.value || optionAccessBlocked.value) return
  instanceForm.proxmox_node = vm.node
  instanceForm.proxmox_vm_id = String(vm.vm_id)
  instanceForm.vm_name = vm.name
  try {
    if (!props.api.listRegistrationRdpOptions) throw new Error('来源接口不可用')
    const options = await props.api.listRegistrationRdpOptions(
      vm.node,
      vm.vm_id,
    )
    if (
      generation !== registrationRdpGeneration ||
      dialog !== activeInstanceDialogGeneration ||
      instanceMode.value !== 'create' ||
      !isAdmin.value ||
      optionAccessBlocked.value
    )
      return
    if (options.availability !== 'AVAILABLE')
      throw new Error('受控连接来源不可用')
    registrationRdpOptions.value = options.items
    registrationSourceMarker.value = options.source_version_marker || ''
    if (!options.items.length)
      registrationError.value = '此虚拟机没有已批准且未绑定的 RDP 目标。'
  } catch (error) {
    if (
      generation !== registrationRdpGeneration ||
      dialog !== activeInstanceDialogGeneration ||
      !isAdmin.value
    )
      return
    recordEnvironmentOptionError(error)
    registrationError.value = '受控连接来源不可用，暂时不能登记。'
  }
}

const isAdmin = computed(() => props.user.role === 'ADMIN')
const assetInventoryEnabled = computed(() => Boolean(props.api.listWindowsAssets))
const inventoryPage = computed(() => assetInventoryEnabled.value && !hospitalResourceAction.value)
const unifiedAssetRegistration = computed(() =>
  Boolean(
    inventoryPage.value &&
      props.api.prepareWindowsAssetInventory &&
      props.api.listRegistrationRdpOptions &&
      props.api.createWorkspaceInstance,
  ),
)
const showLegacyResources = computed(() => !inventoryPage.value)
watch(
  () => props.user.role,
  (role) => {
    if (role !== 'ADMIN') {
      snapshotAsset.value = null
      clearHospitalResourceAction()
      poolsLoaded.value = false
      resourceReturn.value = undefined
      state.value = 'forbidden'
      clearRegistrationSources()
      if (poolDialog.value || instanceMode.value || reuseCandidate.value)
        closeModal(true)
    } else if (mounted) {
      void load(true)
    }
  },
)
const displayedPools = computed(() => {
  const action = hospitalResourceAction.value
  if (action?.kind !== 'pool') return pools.value
  return pools.value.filter((pool) => pool.id === action.poolId)
})
const displayedInstances = computed(() => {
  const action = hospitalResourceAction.value
  if (action?.kind === 'pool') {
    return instances.value.filter(
      (instance) =>
        instance.assignment_type === 'POOL' &&
        instance.pool_id === action.poolId,
    )
  }
  if (action?.kind === 'instance') {
    return instances.value.filter((instance) =>
      instanceMatchesAction(instance, action),
    )
  }
  if (inventoryPage.value) {
    return instances.value.filter((instance) =>
      Object.values(assetFilterMatches(instance)).every(Boolean),
    )
  }
  return instances.value
})
const inventoryAssetDetail = computed(() =>
  inventoryPage.value && isAdmin.value && !hospitalAccessOpen.value
    ? instances.value.find((asset) => asset.id === assetDetailId.value)
    : undefined,
)
const assetDetailEnvironmentIds = computed(() =>
  [...new Set(inventoryAssetDetail.value?.linked_environment_ids ?? [])].sort(),
)
watch(
  [() => inventoryAssetDetail.value?.id, () => assetDetailEnvironmentIds.value.join('|')],
  ([id]) => {
    if (!id && assetDetailId.value) closeAssetDetail(false)
    void loadAssetEnvironmentLinks()
  },
  { flush: 'sync' },
)
watch(assetDetailDialog, (dialog) => {
  dialog?.showModal()
  dialog?.querySelector<HTMLElement>('[data-testid="close-asset-detail"]')?.focus()
}, { flush: 'post' })
watch(
  () => [props.api, props.user.id, props.user.role] as const,
  () => {
    closeAssetDetail(false)
    bindingDialog.value = null
    snapshotAsset.value = null
  },
  { flush: 'sync' },
)
const poolMembersNeedReadback = computed(
  () =>
    hospitalResourceAction.value?.kind === 'pool' &&
    displayedPools.value.some(
      (pool) => pool.member_count > displayedInstances.value.length,
    ),
)
const returningToHospitalLocked = computed(() =>
  Boolean(
    poolSubmitting.value ||
    instanceSubmitting.value ||
    togglingPool.value ||
    refreshingInstanceId.value,
  ),
)
const focusedResourceNeedsReadback = computed(() => {
  const action = hospitalResourceAction.value
  return Boolean(
    action &&
    (action.kind === 'pool' || action.kind === 'instance') &&
    !resourceActionConfirmed.value,
  )
})
const focusedResourceUnavailable = computed(
  () => focusedResourceNeedsReadback.value && !requestInFlight.value,
)
const focusedPoolCreationPending = computed(() => {
  const action = hospitalResourceAction.value
  return Boolean(
    action?.kind === 'new-pool' && pendingPoolCreations.has(action.hospitalId),
  )
})
const registrationVmKey = computed(() =>
  physicalVmKey(instanceForm.proxmox_node, Number(instanceForm.proxmox_vm_id)),
)
const registrationReadbackPending = computed(() => {
  const key = registrationVmKey.value
  return (
    instanceMode.value === 'create' &&
    Boolean(key && pendingRegistrationReadbacks.has(key))
  )
})
const contextualRegistration = computed(() =>
  hospitalResourceAction.value && instanceMode.value === 'create'
    ? registrationContext.value
    : null,
)
const contextHasPendingRegistration = computed(() => {
  const action = hospitalResourceAction.value
  if (action?.kind !== 'register' && action?.kind !== 'pool') return false
  return Array.from(pendingRegistrationReadbacks.values()).some((item) =>
    action.poolId
      ? item.poolId === action.poolId
      : item.environmentId === action.environmentId,
  )
})
const instanceFormLocked = computed(
  () =>
    instanceSubmitting.value ||
    optionAccessBlocked.value ||
    instanceDetailLoading.value ||
    instanceDetailError.value,
)
const instanceDetailReady = computed(() => {
  if (instanceMode.value === 'create') return true
  const ready = instanceDetailReadyFor.value
  return Boolean(
    instanceMode.value === 'edit' &&
    selectedInstance.value &&
    ready?.instanceId === selectedInstance.value.id &&
    ready.generation === activeInstanceDialogGeneration,
  )
})
const registrationPool = computed(() => approvedRegistrationInventory.value ??
  pools.value.find((pool) => pool.id === instanceForm.pool_id),
)
const instanceEnvironmentResolved = computed(() => {
  if (instanceForm.pool_id) return true
  const id = instanceForm.dedicated_environment_id
  return Boolean(id && environmentOptionCache.value[id])
})
const powerPreferenceChanged = computed(() =>
  instanceMode.value === 'edit' && props.api.getVmPowerAsset &&
  typeof selectedInstance.value?.vm_power_enabled === 'boolean' &&
  selectedInstance.value.vm_power_enabled !== instanceForm.powerEnabled,
)
const powerOnlyEdit = computed(() =>
  powerPreferenceChanged.value &&
  instanceForm.vm_name.trim() === selectedInstance.value?.vm_name &&
  instanceForm.status === selectedInstance.value?.status &&
  !hasSensitiveChanges(),
)
const instanceSubmitLocked = computed(
  () =>
    writeUnconfirmed.value ||
    registrationReadbackPending.value ||
    instanceFormLocked.value ||
    (!instanceEnvironmentResolved.value && !powerOnlyEdit.value) ||
    (instanceMode.value === 'create' &&
      (!registrationVmMarker.value ||
        !registrationSourceMarker.value ||
        !instanceForm.guacamole_connection_id ||
        registrationLoading.value ||
        (!approvedRegistrationInventory.value && registrationPool.value?.pool_config_version &&
          !instanceForm.poolReadyConfirmed))) ||
    !instanceDetailReady.value,
)
const poolLabel = (id: string | null): string =>
  id === inventoryPoolId.value
    ? '未分配'
    : pools.value.find((item) => item.id === id)?.name ?? '未命名共享池'
const environmentLabel = (id: string | null): string => {
  if (!id) return '专属环境'
  return environmentOptionCache.value[id]?.name ?? '环境名称无法读取'
}
function isUnassignedAsset(instance: WorkspaceInstanceAdmin): boolean {
  return instance.asset_is_unassigned ?? (Array.isArray(instance.linked_environment_ids)
    ? instance.linked_environment_ids.length === 0
    : Boolean(inventoryPoolId.value && instance.pool_id === inventoryPoolId.value))
}
function assetLinkLabel(instance: WorkspaceInstanceAdmin): string {
  if (Array.isArray(instance.linked_environment_ids)) {
    const count = instance.linked_environment_ids.length
    if (count && instance.activity) return `${instance.activity.hospital_count} 家医院 · ${count} 个环境`
    return count ? `${count} 个环境` : '未分配'
  }
  return isUnassignedAsset(instance) ? '未分配' : '关联待确认'
}

function activityMatches(instance: WorkspaceInstanceAdmin) {
  if (!assetFilters.activity) return true
  if (assetFilters.activity === 'network') return networkIssue(instance.network)
  const activity = instance.activity
  if (!activity) return false
  switch (assetFilters.activity) {
    case 'unavailable': return activity.unavailable
    case 'power': return !!activity.power_issue
    case 'occupied': return activity.occupied
    case 'idle': return !activity.occupied && !!activity.idle_since
    case 'wakeable': return activity.wakeable
    case 'shutdown': return !!activity.idle_due_at
  }
}

function activityTime(activity: AssetActivity, value: string, due: boolean): string {
  const instant = parseApiDateTime(value)
  const observed = parseApiDateTime(activity.observed_at)
  if (!instant || !observed || !inventoryReceivedAt.value) return '时间待确认'
  const elapsed = Math.max(0, inventoryClock.value - inventoryReceivedAt.value)
  const delta = instant.getTime() - observed.getTime() - elapsed
  if (due) return delta <= 0 ? '已到关机时间，等待确认' : `约 ${Math.ceil(delta / 60000)} 分钟后关机`
  if (delta > 0) return '闲置时间待确认'
  const minutes = Math.floor(-delta / 60000)
  if (minutes >= 1440) return `闲置 ${Math.floor(minutes / 1440)} 天`
  if (minutes >= 60) return `闲置 ${Math.floor(minutes / 60)} 小时`
  return minutes ? `闲置 ${minutes} 分钟` : '闲置不足 1 分钟'
}

function powerLabel(activity: AssetActivity): string {
  if (activity.power_issue === 'BINDING_CHANGED') return '托管目标已变更'
  if (activity.power_issue === 'WORKER_UNAVAILABLE') return '启停服务失联'
  if (activity.power_issue) return '自动启停待检查'
  if (activity.idle_due_at) return activityTime(activity, activity.idle_due_at, true)
  if (activity.wakeable) return '可唤醒'
  if (activity.power_phase === 'STARTING') return '正在启动'
  if (activity.power_phase === 'STOPPING') return '正在关机'
  return ''
}

function showAssetOperations(asset?: WorkspaceInstanceAdmin) {
  if (!isAdmin.value || !inventoryPage.value || !props.api.listAssetOperations) return
  if (assetDetailId.value) closeAssetDetail(false)
  operationHistory.value = {
    issues: false,
    asset: asset ? { id: asset.id, vm_name: asset.vm_name } : undefined,
  }
}

function returnToInventory(id?: string) {
  operationHistory.value = undefined
  if (props.initialAssetSection === 'operations') {
    navigate({ name: 'admin-resources', initialAssetId: id })
  } else if (id) {
    void focusInventoryAsset({ id }, 'link')
  }
}

function assetFilterMatches(instance: WorkspaceInstanceAdmin) {
  const query = assetFilters.query.trim().normalize('NFKC').toLowerCase()
  const vmNumber = /^(?:vm\s*)?(\d+)$/.exec(query)?.[1]
  const assignment = isUnassignedAsset(instance)
    ? 'unassigned'
    : instance.asset_is_unassigned === false || Boolean(instance.linked_environment_ids?.length)
      ? 'assigned'
      : undefined
  return {
    activity: activityMatches(instance),
    query: !query || instance.vm_name.normalize('NFKC').toLowerCase().includes(query) ||
      (vmNumber !== undefined && Number(vmNumber) === instance.proxmox_vm_id),
    status: !assetFilters.status || instance.status === assetFilters.status,
    assignment: !assetFilters.assignment || assetFilters.assignment === assignment,
    reuse: !assetFilters.reuse || instance.reuse_status === assetFilters.reuse,
  }
}

function revealInventoryAsset(instance: WorkspaceInstanceAdmin): void {
  const matches = assetFilterMatches(instance)
  for (const key of Object.keys(matches) as (keyof typeof matches)[]) {
    if (!matches[key]) assetFilters[key] = ''
  }
}

function openAssetDetail(instance: WorkspaceInstanceAdmin, event: Event): void {
  if (!isAdmin.value || !inventoryPage.value || hospitalAccessOpen.value) return
  assetDetailOpener = event.currentTarget instanceof HTMLElement ? event.currentTarget : null
  assetDetailId.value = instance.id
}

function closeAssetDetail(restoreFocus = true): void {
  const opener = assetDetailOpener
  assetDetailOpener = null
  assetDetailDialog.value?.close()
  assetDetailId.value = undefined
  if (!restoreFocus) return
  void nextTick(() => {
    if (!mounted || !isAdmin.value || assetDetailId.value) return
    const fallback = resourceSection.value?.querySelector<HTMLElement>('[data-testid="refresh-resources"]')
    const target = opener?.isConnected ? opener : fallback
    target?.focus()
  })
}

async function openAssetDetailAction(action: 'snapshots' | 'replace' | 'history' | 'connection'): Promise<void> {
  const asset = inventoryAssetDetail.value
  if (!asset) return
  const scopeStillCurrent = currentResourceScope()
  const userId = props.user.id
  const api = props.api
  closeAssetDetail()
  await nextTick()
  if (!scopeStillCurrent() || props.user.id !== userId || props.api !== api || assetDetailId.value) return
  const current = instances.value.find((item) => item.id === asset.id)
  if (!current) return
  if (action === 'connection') {
    if (isAdmin.value && inventoryPage.value) void onboardingWizard.value?.openUpdateWizard(current)
  } else if (action === 'snapshots') {
    if (props.api.getVmSnapshots && !requestInFlight.value) snapshotAsset.value = current
  } else if (action === 'history' || (!requestInFlight.value && !instanceSubmitting.value && !isUnassignedAsset(current))) {
    bindingDialog.value = { instance: current, tab: action }
  }
}

async function loadAssetEnvironmentLinks(): Promise<void> {
  const revision = ++assetEnvironmentRevision
  const assetId = inventoryAssetDetail.value?.id
  const ids = assetDetailEnvironmentIds.value
  const idsKey = ids.join('|')
  const listOptions = props.api.listRemoteEnvironmentOptions
  assetEnvironmentOptions.value = []
  assetEnvironmentState.value = 'ready'
  if (!assetId || !ids.length) return
  if (!listOptions) {
    assetEnvironmentState.value = 'error'
    return
  }
  const isCurrent = () => mounted && revision === assetEnvironmentRevision &&
    inventoryAssetDetail.value?.id === assetId && assetDetailEnvironmentIds.value.join('|') === idsKey
  assetEnvironmentState.value = 'loading'
  try {
    const pages = await readEnvironmentOptionPages(listOptions, ids)
    if (!isCurrent()) return
    const options = pages.flatMap((page) => page.items)
    const byId = new Map<string, RemoteEnvironmentOption>()
    const duplicates = new Set<string>()
    for (const option of options) {
      if (byId.has(option.id)) duplicates.add(option.id)
      byId.set(option.id, option)
    }
    assetEnvironmentOptions.value = ids.flatMap((id) => {
      const option = byId.get(id)
      return option && !duplicates.has(id) && option.hospital_id && option.name ? [option] : []
    })
  } catch {
    if (isCurrent()) assetEnvironmentState.value = 'error'
    return
  }
  assetEnvironmentState.value = 'ready'
}

function openLinkedEnvironment(option: RemoteEnvironmentOption): void {
  if (assetEnvironmentState.value !== 'ready' || !assetDetailEnvironmentIds.value.includes(option.id) ||
      !assetEnvironmentOptions.value.includes(option)) return
  closeAssetDetail(false)
  navigate({
    name: 'admin-resources',
    initialHospitalId: option.hospital_id,
    initialEnvironmentId: option.id,
  })
}
const selectedEnvironmentOptionIsMissing = (): boolean => {
  const id = instanceForm.dedicated_environment_id
  return Boolean(id && !environmentOptions.value.some((item) => item.id === id))
}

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
const resourceCheckLabels: Record<string, string> = {
  HOSPITAL_SOURCE: '医院主数据已同步且启用',
  ENVIRONMENT_ENABLED: '环境已启用',
  WORKSPACE_POLICY_BINDING: '工作空间策略绑定正确',
  POOL_ENABLED: '共享池已启用',
  POOL_COMPATIBILITY: '共享池兼容性已配置',
}
const environmentStatusLabels: Record<string, string> = {
  CONFIGURING: '配置中',
  ENABLED: '已启用',
  MAINTENANCE: '维护中',
  DISABLED: '已停用',
}
const resourceStatusCategoryLabels: Record<string, string> = {
  AVAILABLE: '可申请',
  CONFIGURATION_ERROR: '配置异常',
  REUSE_PENDING: '待复用检查',
  STALE_STATUS: '运行状态过期',
  OCCUPIED: '已占用',
  MAINTENANCE: '维护中',
  DISABLED: '已停用',
  UNKNOWN: '状态待确认',
}
const availabilitySummaryStateLabels: Record<AvailabilitySummaryState, string> =
  {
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
const resourceReasonLabels: Record<string, string> = {
  RESOURCE_ONBOARDING_IN_PROGRESS: '此资产的连接配置正在处理，请查看操作记录',
  CATALOG_OPTION_SOURCE_UNAVAILABLE: '受控资源来源未启用或已失效',
  HOSPITAL_NOT_AVAILABLE: '医院主数据不可用',
  ENVIRONMENT_NOT_ENABLED: '环境尚未启用',
  WORKSPACE_ASSIGNMENT_INVALID: '工作空间归属配置异常',
  WORKSPACE_POOL_INVALID: '共享池配置不可用',
  WORKSPACE_POOL_DISABLED: '共享池已停用',
  WORKSPACE_POOL_COMPATIBILITY_UNAVAILABLE: '共享池兼容性未配置',
  INSTANCE_ASSIGNMENT_INVALID: '工作空间归属不匹配',
  INSTANCE_PROXMOX_CONFIGURATION_INCOMPLETE: '运行资源配置不完整',
  INSTANCE_GUACAMOLE_MAPPING_INCOMPLETE: '连接映射不完整',
  INSTANCE_COMPATIBILITY_MISMATCH: '共享池兼容性不匹配',
  INSTANCE_REUSE_NOT_READY: '工作空间清理未完成，待复用检查',
  INSTANCE_SNAPSHOT_OPERATION: '资产有待完成的快照操作，暂时无法申请',
  INSTANCE_POWER_OPERATION: '请核对自动启停状态',
  INSTANCE_NOT_AVAILABLE: '工作空间当前不可分配',
  INSTANCE_OFFLINE: '工作空间处于离线状态',
  INSTANCE_ACTIVE_FACTS: '工作空间仍有活动事实',
  INSTANCE_PROXMOX_NOT_RUNNING: 'VM 当前未处于运行状态',
  INSTANCE_PROXMOX_STALE: 'VM 运行状态已过期',
  INSTANCE_PROXMOX_ERROR: 'VM 运行状态读取失败',
  VM_EXTERNAL_STATUS_UNSAFE: 'VM 运行状态不安全',
  WORKSPACE_BUSY: '当前没有可用工作空间',
  ENVIRONMENT_NO_SAFE_MEMBER: '没有满足安全门禁的工作空间成员',
  RESOURCE_STATUS_UNAVAILABLE: '资源状态暂不可用',
  WORKSPACE_INCOMPATIBLE: '工作空间配置不兼容',
  VM_OFFLINE: '工作空间处于离线状态',
}

function resourceCheckLabel(key: string): string {
  return resourceCheckLabels[key] ?? key
}

function resourceReasonLabel(code: string | null | undefined): string {
  return code
    ? (resourceReasonLabels[code] ?? '状态待确认，请查看管理员诊断')
    : '检查通过'
}

function availabilitySummaryLabel(
  summary: AvailabilitySummary | null | undefined,
): string {
  return summary
    ? (availabilitySummaryStateLabels[summary.state] ?? '状态待确认')
    : '状态待确认'
}

function availabilitySummaryDetail(
  summary: AvailabilitySummary | null | undefined,
): string {
  if (!summary) return '状态待确认'
  const cold = summary.capacity_wakeable ? `、可唤醒 ${summary.capacity_wakeable}` : ''
  return `已确认 ${summary.capacity_confirmed_available}${cold}、待确认 ${summary.capacity_unknown}、不可用 ${summary.capacity_unavailable}`
}

const availabilitySummaryNeedsPolling = computed(
  () =>
    summaryQuerySupport.value !== 'unsupported' &&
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

function environmentStatusCategory(
  environment: RemoteEnvironment,
): RemoteEnvironmentStatusCategory {
  if (environment.status_category) return environment.status_category
  if (environment.status === 'DISABLED') return 'DISABLED'
  if (environment.status === 'MAINTENANCE') return 'MAINTENANCE'
  const reasons = [
    ...(environment.evaluation?.reason_codes ?? []),
    ...(environment.evaluation?.members.flatMap(
      (member) => member.reason_codes,
    ) ?? []),
  ]
  if (
    reasons.some((reason) =>
      [
        'HOSPITAL_NOT_AVAILABLE',
        'ENVIRONMENT_NOT_ENABLED',
        'WORKSPACE_ASSIGNMENT_INVALID',
        'WORKSPACE_POOL_INVALID',
        'WORKSPACE_POOL_DISABLED',
        'WORKSPACE_POOL_COMPATIBILITY_UNAVAILABLE',
        'WORKSPACE_INCOMPATIBLE',
        'INSTANCE_ASSIGNMENT_INVALID',
        'INSTANCE_PROXMOX_CONFIGURATION_INCOMPLETE',
        'INSTANCE_GUACAMOLE_MAPPING_INCOMPLETE',
        'INSTANCE_COMPATIBILITY_MISMATCH',
      ].includes(reason),
    )
  ) {
    return 'CONFIGURATION_ERROR'
  }
  if (reasons.includes('INSTANCE_REUSE_NOT_READY')) return 'REUSE_PENDING'
  if (
    reasons.some((reason) =>
      [
        'INSTANCE_PROXMOX_STALE',
        'INSTANCE_PROXMOX_ERROR',
        'INSTANCE_PROXMOX_NOT_RUNNING',
      ].includes(reason),
    )
  ) {
    return 'STALE_STATUS'
  }
  if (
    environment.occupancy?.state === 'OCCUPIED' ||
    environment.occupancy?.state === 'RELEASING'
  ) {
    return 'OCCUPIED'
  }
  if (environment.occupancy?.state === 'UNKNOWN') return 'UNKNOWN'
  if (
    environment.occupancy?.state === 'CAPACITY' &&
    environment.occupancy.capacity_available === 0
  ) {
    return 'OCCUPIED'
  }
  return environment.requestable ? 'AVAILABLE' : 'UNKNOWN'
}

function environmentStatusCategoryLabel(
  environment: RemoteEnvironment,
): string {
  return (
    resourceStatusCategoryLabels[environmentStatusCategory(environment)] ??
    '状态待确认'
  )
}

function environmentPrimaryReason(environment: RemoteEnvironment): string {
  const reasons = [
    ...(environment.evaluation?.reason_codes ?? []),
    ...(environment.evaluation?.members.flatMap(
      (member) => member.reason_codes,
    ) ?? []),
  ]
  const code =
    [
      'HOSPITAL_NOT_AVAILABLE',
      'ENVIRONMENT_NOT_ENABLED',
      'WORKSPACE_ASSIGNMENT_INVALID',
      'WORKSPACE_POOL_INVALID',
      'WORKSPACE_POOL_DISABLED',
      'WORKSPACE_POOL_COMPATIBILITY_UNAVAILABLE',
      'WORKSPACE_INCOMPATIBLE',
      'INSTANCE_ASSIGNMENT_INVALID',
      'INSTANCE_PROXMOX_CONFIGURATION_INCOMPLETE',
      'INSTANCE_GUACAMOLE_MAPPING_INCOMPLETE',
      'INSTANCE_COMPATIBILITY_MISMATCH',
      'INSTANCE_SNAPSHOT_OPERATION',
      'INSTANCE_REUSE_NOT_READY',
      'INSTANCE_PROXMOX_STALE',
      'INSTANCE_PROXMOX_ERROR',
      'INSTANCE_PROXMOX_NOT_RUNNING',
      'ENVIRONMENT_NO_SAFE_MEMBER',
    ].find((candidate) => reasons.includes(candidate)) ??
    environment.availability_error_code ??
    null
  if (code) return resourceReasonLabel(code)
  return environmentStatusCategory(environment) === 'AVAILABLE'
    ? '配置检查通过，可申请'
    : environmentStatusCategoryLabel(environment)
}

function failedChecks(environment: RemoteEnvironment) {
  return environment.evaluation?.checks.filter((check) => !check.passed) ?? []
}

function passedChecks(environment: RemoteEnvironment) {
  return environment.evaluation?.checks.filter((check) => check.passed) ?? []
}

function formatLocalTime(value: number | null): string {
  return value === null
    ? '暂无记录'
    : formatApiDateTime(new Date(value).toISOString())
}

function proxmoxStatusLabel(status: string | null): string {
  if (!status) return '未同步'
  return proxmoxStatusLabels[status] ?? '状态待确认'
}

function assetObservationLabel(instance: WorkspaceInstanceAdmin): string {
  if (!instance.proxmox_configured) return '尚未配置 PVE'
  if (instance.proxmox_status_reason === 'binding_changed') return '绑定已变更，待重新观测'
  if (instance.proxmox_status === 'ERROR') return '读取失败，状态待确认'
  const observedAt = instance.proxmox_last_synced_at && parseApiDateTime(instance.proxmox_last_synced_at)
  const errorAt = instance.proxmox_last_error_at && parseApiDateTime(instance.proxmox_last_error_at)
  const failed = Boolean(errorAt && (!observedAt || errorAt > observedAt))
  if (!observedAt || !instance.proxmox_status ||
      !['RUNNING', 'STOPPED', 'PAUSED'].includes(instance.proxmox_status)) {
    return failed ? '读取失败，状态待确认' : '状态待确认'
  }
  const label = proxmoxStatusLabel(instance.proxmox_status)
  if (failed) return `最近读取失败（上次：${label}）`
  const age = freshnessAgeMs(
    instance.freshness
      ? { server_time: instance.freshness.server_time, last_successful_refresh_at: observedAt.toISOString() }
      : null,
    inventoryReceivedAt.value,
  )
  if (age === null) return `观测时效待确认（上次：${label}）`
  // PVE 周期刷新状态的既有合约以 900 秒为观测有效期。
  if (age > 900_000) return `观测已陈旧（上次：${label}）`
  return label
}
const manageableInstanceStatuses: WorkspaceInstanceStatus[] = [
  'PROVISIONING',
  'AVAILABLE',
  'MAINTENANCE',
  'OFFLINE',
  'ERROR',
]
const editingInventoryAsset = computed(() =>
  instanceMode.value === 'edit' && Boolean(inventoryPoolId.value) &&
  selectedInstance.value?.pool_id === inventoryPoolId.value,
)
const unassignedInventoryAsset = computed(() =>
  editingInventoryAsset.value && selectedInstance.value?.asset_is_unassigned === true,
)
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

const resourceFieldLabels: Record<string, string> = {
  'pool.name': '共享池名称',
  'pool.compatibility_key': '兼容性配置',
  'instance.vm_name': '工作空间名称',
  'instance.status': '状态',
  'instance.assignment_type': '归属类型',
  'instance.pool_id': '共享池',
  'instance.poolReadyConfirmed': '共享池准备确认',
  'instance.dedicated_environment_id': '专属环境',
  'instance.compatibility_key': '兼容性配置',
  'instance.proxmox_node': 'Proxmox 节点',
  'instance.proxmox_vm_id': 'VM ID',
  'instance.vm_ip': 'VM 地址',
  'instance.guacamole_connection_id': 'Guacamole 连接标识',
}

const resourceFieldControlIds: Record<string, string> = {
  'pool.name': 'pool-name',
  'pool.compatibility_key': 'pool-compatibility',
  'instance.vm_name': 'instance-vm-name',
  'instance.status': 'instance-status',
  'instance.assignment_type': 'instance-assignment-type',
  'instance.pool_id': 'instance-pool',
  'instance.dedicated_environment_id': 'instance-environment',
  'instance.compatibility_key': 'instance-compatibility',
  'instance.proxmox_node': 'instance-proxmox-node',
  'instance.proxmox_vm_id': 'instance-proxmox-vm-id',
  'instance.vm_ip': 'instance-vm-ip',
  'instance.guacamole_connection_id': 'instance-guacamole-id',
}

function clearFieldErrors(): void {
  Object.keys(fieldErrors).forEach((field) => delete fieldErrors[field])
}

function clearModalErrors(): void {
  modalError.value = ''
  clearFieldErrors()
}

function fieldErrorId(field: string): string {
  return `resource-field-error-${field.replace(/[^a-z0-9]+/gi, '-')}`
}

function fieldHasError(field: string): boolean {
  return Boolean(fieldErrors[field])
}

function fieldDescribedBy(field: string): string | undefined {
  return fieldHasError(field) ? fieldErrorId(field) : undefined
}

function focusField(field: string): void {
  const controlId = resourceFieldControlIds[field]
  if (!controlId) return
  void nextTick(() => document.getElementById(controlId)?.focus())
}

function setFieldError(field: string, message: string): void {
  clearFieldErrors()
  modalError.value = ''
  fieldErrors[field] = message
  focusField(field)
}

function setFieldErrors(errors: Record<string, string>): void {
  clearFieldErrors()
  modalError.value = ''
  Object.assign(fieldErrors, errors)
  const firstField = Object.keys(errors)[0]
  if (firstField) focusField(firstField)
}

function serverFieldKey(name: string): string | null {
  const exact = Object.prototype.hasOwnProperty.call(
    resourceFieldControlIds,
    name,
  )
    ? name
    : null
  if (exact) return exact
  if (name === 'name') return poolDialog.value ? 'pool.name' : null
  if (name === 'compatibility_key') {
    return poolDialog.value
      ? 'pool.compatibility_key'
      : instanceMode.value
        ? 'instance.compatibility_key'
        : null
  }
  const instanceField = `instance.${name}`
  if (
    instanceMode.value &&
    Object.prototype.hasOwnProperty.call(resourceFieldControlIds, instanceField)
  ) {
    return instanceField
  }
  return null
}

function validationMessage(field: string, rawMessage: string | null): string {
  const label = resourceFieldLabels[field] ?? '此字段'
  if (!rawMessage || /required|missing/i.test(rawMessage)) {
    return `请填写${label}。`
  }
  if (/at least|blank|empty/i.test(rawMessage)) {
    return `请填写有效的${label}。`
  }
  return rawMessage
}

function applyServerFieldErrors(error: unknown): boolean {
  if (!(error instanceof ApiError)) return false
  const details = error.details
  const detailItems: unknown[] = Array.isArray(details)
    ? details
    : details && typeof details === 'object'
      ? (() => {
          const record = details as Record<string, unknown>
          const fieldErrors = record.field_errors
          if (Array.isArray(fieldErrors)) return fieldErrors
          if (fieldErrors && typeof fieldErrors === 'object') {
            return Object.entries(fieldErrors).map(([field, message]) => ({
              field,
              message,
            }))
          }
          return []
        })()
      : []
  const mapped: Record<string, string> = {}
  for (const detail of detailItems) {
    if (!detail || typeof detail !== 'object') continue
    const item = detail as {
      field?: unknown
      loc?: unknown
      msg?: unknown
      message?: unknown
    }
    const location = Array.isArray(item.loc)
      ? item.loc.filter((part): part is string => typeof part === 'string')
      : []
    const candidate =
      (typeof item.field === 'string' && item.field) || location.at(-1) || null
    if (!candidate) continue
    const field = serverFieldKey(candidate)
    if (!field) continue
    const rawMessage =
      typeof item.message === 'string'
        ? item.message
        : typeof item.msg === 'string'
          ? item.msg
          : null
    mapped[field] = validationMessage(field, rawMessage)
  }
  if (!Object.keys(mapped).length) return false
  setFieldErrors(mapped)
  return true
}

function applyModalError(error: unknown, fallback: string): void {
  if (applyServerFieldErrors(error)) return
  clearFieldErrors()
  modalError.value = errorText(error, fallback)
}

function resetInstanceForm(): void {
  Object.assign(instanceForm, {
    powerEnabled: true,
    pool_id: '',
    dedicated_environment_id: '',
    proxmox_node: '',
    proxmox_vm_id: '',
    vm_name: '',
    compatibility_key: '',
    vm_ip: '',
    guacamole_connection_id: '',
    status: 'PROVISIONING' as WorkspaceInstanceStatus,
    poolReadyConfirmed: false,
  })
}

function errorText(error: unknown, fallback: string): string {
  if (error instanceof ApiError) {
    const messages: Record<string, string> = {
      POWER_POLICY_CONFLICT: '自动启停设置已被更新。请关闭并重新打开编辑页，核对后再保存。',
      FORBIDDEN: '当前账号没有工作空间资源管理权限。',
      WORKSPACE_POOL_NOT_READY: '共享池必须先有一个完成复用复核的池内实例。',
      WORKSPACE_IN_USE: '工作空间仍有活动事实，暂不能修改。',
      VM_EXTERNAL_STATUS_UNSAFE:
        'Proxmox 状态不是新鲜的 RUNNING，不能标记可复用。',
      WORKSPACE_CONFIGURATION_INCOMPLETE:
        '工作空间配置不完整，不能标记可复用。',
      WORKSPACE_COMPATIBILITY_INVALID: '兼容性配置与共享池不一致。',
      WINDOWS_ASSET_NOT_ASSIGNED: '请先在医院的远程环境中选择该资产，再保存并启用。',
      WORKSPACE_COMPATIBILITY_UNAVAILABLE:
        '共享池还没有兼容性配置，请先补填后再登记。',
      WORKSPACE_POOL_CONFIGURATION_CHANGED:
        '共享池配置已变化，请刷新列表后重新选择。',
      WORKSPACE_POOL_COMPATIBILITY_LOCKED:
        '共享池已有池内实例，兼容性配置不可修改。',
    }
    return messages[error.code] ?? safeErrorMessage(error, fallback)
  }
  return safeErrorMessage(error, fallback)
}

function cacheEnvironmentOptions(items: RemoteEnvironmentOption[]): void {
  if (optionAccessBlocked.value || !items.length) return
  const next = { ...environmentOptionCache.value }
  items.forEach((item) => {
    if (!unavailableEnvironmentOptionIds.has(item.id)) next[item.id] = item
  })
  environmentOptionCache.value = next
}

function cacheVisibleEnvironmentOptions(items: RemoteEnvironment[]): void {
  cacheEnvironmentOptions(
    items.map((environment) => ({
      id: environment.id,
      name: environment.name,
      hospital_id: environment.hospital_id ?? '',
      status: environment.status,
      workspace_policy: environment.workspace_policy,
    })),
  )
}

function optionRequestIsCurrent(
  generation: number,
  requestId: number,
): boolean {
  return (
    mounted &&
    isAdmin.value &&
    instanceMode.value !== null &&
    generation === activeEnvironmentOptionDialogGeneration &&
    requestId === environmentOptionListRevision
  )
}

function optionLookupIsCurrent(
  requestId: number,
  generation?: number,
): boolean {
  if (
    !mounted ||
    !isAdmin.value ||
    requestId !== environmentOptionLookupRevision
  ) {
    return false
  }
  return (
    generation === undefined ||
    (instanceMode.value !== null &&
      generation === activeEnvironmentOptionDialogGeneration)
  )
}

function clearEnvironmentOptionAccess(): void {
  clearRegistrationSources()
  optionAccessBlocked.value = true
  environmentOptionListRevision += 1
  environmentOptionLookupRevision += 1
  environmentOptionCache.value = {}
  environmentOptions.value = []
  environmentOptionLoading.value = false
  environmentOptionLookupLoading.value = false
  unavailableEnvironmentOptionIds.clear()
  pendingEnvironmentOptionRequests.clear()
}

function recordEnvironmentOptionError(error: unknown): void {
  if (error instanceof ApiError && [401, 403].includes(error.status)) {
    clearEnvironmentOptionAccess()
  }
  environmentOptionError.value = errorText(error, '环境选项读取失败')
}

async function loadEnvironmentOptions(
  offset = environmentOptionOffset.value,
  generation = activeEnvironmentOptionDialogGeneration,
): Promise<void> {
  if (!isAdmin.value || instanceMode.value === null || generation === 0) return
  const requestId = ++environmentOptionListRevision
  environmentOptionLoading.value = true
  environmentOptionError.value = ''
  const listOptions = props.api.listRemoteEnvironmentOptions
  if (!listOptions) {
    const needle = environmentOptionName.value.trim().toLocaleLowerCase()
    const all = Object.values(environmentOptionCache.value)
      .filter((item) => item.name.toLocaleLowerCase().includes(needle))
      .sort(
        (left, right) =>
          left.name.localeCompare(right.name) ||
          left.id.localeCompare(right.id),
      )
    if (!optionRequestIsCurrent(generation, requestId)) return
    environmentOptionTotal.value = all.length
    environmentOptionOffset.value = Math.min(
      offset,
      Math.max(0, Math.ceil(all.length / environmentOptionPageSize) - 1) *
        environmentOptionPageSize,
    )
    environmentOptions.value = all.slice(
      environmentOptionOffset.value,
      environmentOptionOffset.value + environmentOptionPageSize,
    )
    environmentOptionLoading.value = false
    return
  }
  try {
    const page = await listOptions({
      name: environmentOptionName.value.trim() || undefined,
      offset,
      limit: environmentOptionPageSize,
    })
    if (!optionRequestIsCurrent(generation, requestId)) return
    cacheEnvironmentOptions(page.items)
    environmentOptions.value = page.items
    environmentOptionTotal.value = page.total
    environmentOptionOffset.value = page.offset
    optionAccessBlocked.value = false
  } catch (error) {
    if (!optionRequestIsCurrent(generation, requestId)) return
    recordEnvironmentOptionError(error)
  } finally {
    if (optionRequestIsCurrent(generation, requestId)) {
      environmentOptionLoading.value = false
    }
  }
}

function readEnvironmentOptionPages(
  listOptions: NonNullable<PlatformApi['listRemoteEnvironmentOptions']>,
  ids: string[],
) {
  const chunks: string[][] = []
  for (let index = 0; index < ids.length; index += 50) {
    chunks.push(ids.slice(index, index + 50))
  }
  return Promise.all(chunks.map((chunk) => listOptions({ ids: chunk, limit: 50 })))
}

async function loadEnvironmentOptionIds(
  ids: string[],
  generation?: number,
): Promise<void> {
  const uniqueIds = [...new Set(ids.filter(Boolean))]
  const listOptions = props.api.listRemoteEnvironmentOptions
  if (!uniqueIds.length || !listOptions) return
  const requestId = ++environmentOptionLookupRevision
  uniqueIds.forEach((id) => pendingEnvironmentOptionRequests.set(id, requestId))
  environmentOptionLookupLoading.value = true
  environmentOptionError.value = ''
  try {
    const pages = await readEnvironmentOptionPages(listOptions, uniqueIds)
    if (!optionLookupIsCurrent(requestId, generation)) return
    const foundIds = new Set(
      pages.flatMap((page) => page.items.map((item) => item.id)),
    )
    const nextCache = { ...environmentOptionCache.value }
    uniqueIds.forEach((id) => {
      if (!foundIds.has(id)) {
        unavailableEnvironmentOptionIds.add(id)
        delete nextCache[id]
      } else {
        unavailableEnvironmentOptionIds.delete(id)
      }
    })
    environmentOptionCache.value = nextCache
    environmentOptions.value = environmentOptions.value.filter(
      (item) => !uniqueIds.includes(item.id) || foundIds.has(item.id),
    )
    pages.forEach((page) => cacheEnvironmentOptions(page.items))
    optionAccessBlocked.value = false
  } catch (error) {
    if (!optionLookupIsCurrent(requestId, generation)) return
    recordEnvironmentOptionError(error)
  } finally {
    if (optionLookupIsCurrent(requestId, generation)) {
      environmentOptionLookupLoading.value = false
    }
    uniqueIds.forEach((id) => {
      if (pendingEnvironmentOptionRequests.get(id) === requestId) {
        pendingEnvironmentOptionRequests.delete(id)
      }
    })
  }
}

function applyEnvironmentOptionSearch(): void {
  environmentOptionOffset.value = 0
  void loadEnvironmentOptions(0)
}

function retryEnvironmentOptions(): void {
  optionAccessBlocked.value = false
  environmentOptionOffset.value = Math.min(
    environmentOptionOffset.value,
    environmentOptionLastOffset.value,
  )
  void loadEnvironmentOptions(environmentOptionOffset.value)
  const currentId = instanceForm.dedicated_environment_id
  if (currentId) {
    void loadEnvironmentOptionIds(
      [currentId],
      activeEnvironmentOptionDialogGeneration,
    )
  }
}

function goEnvironmentOptionPage(offset: number): void {
  const nextOffset = Math.max(
    0,
    Math.min(offset, environmentOptionLastOffset.value),
  )
  if (nextOffset === environmentOptionOffset.value) return
  environmentOptionOffset.value = nextOffset
  void loadEnvironmentOptions(nextOffset)
}

function formatDate(value: string | null | undefined): string {
  return value ? formatApiDateTime(value) : '暂无记录'
}

function instanceMatchesAction(
  instance: WorkspaceInstanceAdmin,
  action: HospitalResourceAction,
): boolean {
  if (
    instance.id !== action.instanceId ||
    instance.workspace_instance_id !== instance.id
  )
    return false
  return action.poolId
    ? instance.assignment_type === 'POOL' && instance.pool_id === action.poolId
    : instance.assignment_type === 'DEDICATED' &&
        instance.dedicated_environment_id === action.environmentId
}

function physicalVmKey(node: string, id: number): string | undefined {
  if (
    typeof node !== 'string' ||
    !node.trim() ||
    !Number.isInteger(id) ||
    id <= 0
  )
    return
  return JSON.stringify([node.trim(), id])
}

function matchesRegistrationReadback(
  instance: WorkspaceInstanceAdmin,
  expected: RegistrationReadback,
): boolean {
  return (
    Boolean(instance.id) &&
    instance.workspace_instance_id === instance.id &&
    instance.guacamole_connection_id === expected.connectionId &&
    (expected.powerEnabled === undefined || instance.vm_power_enabled === expected.powerEnabled) &&
    instance.assignment_type === (expected.poolId ? 'POOL' : 'DEDICATED') &&
    instance.pool_id === expected.poolId &&
    instance.dedicated_environment_id === expected.environmentId
  )
}

function reconcileWriteReadbacks(
  poolItems: WorkspacePool[],
  instanceItems: WorkspaceInstanceAdmin[],
): void {
  for (const pool of poolItems) {
    const pending = pendingPoolReadbacks.get(pool.id)
    if (
      (pending?.kind === 'compatibility' &&
        pool.compatibility_configured === true) ||
      (pending?.kind === 'enabled' && pool.enabled === pending.enabled)
    ) {
      pendingPoolReadbacks.delete(pool.id)
    }
  }
  for (const instance of instanceItems) {
    const key = physicalVmKey(instance.proxmox_node, instance.proxmox_vm_id)
    const expected = key && pendingRegistrationReadbacks.get(key)
    if (key && expected && matchesRegistrationReadback(instance, expected)) {
      pendingRegistrationReadbacks.delete(key)
    }
    if (
      instance.workspace_instance_id === instance.id &&
      instance.assignment_type === 'POOL' &&
      instance.reuse_status === 'READY' &&
      instance.status === 'AVAILABLE'
    ) {
      pendingReuseReadbacks.delete(instance.id)
    }
  }
}

function readAdminInstances(
  action: HospitalResourceAction | null,
): Promise<ApiCollection<WorkspaceInstanceAdmin>> {
  if (action?.kind === 'instance' && action.instanceId) {
    const lookup = props.api.getAdminWorkspaceInstance
    if (!lookup) return Promise.resolve([])
    return lookup(action.instanceId).then((instance) =>
      instanceMatchesAction(instance, action) ? [instance] : [],
    )
  }
  if (action?.kind === 'register' && !action.poolId && action.environmentId) {
    return props.api.listAdminWorkspaceInstances!({
      limit: 100,
      dedicatedEnvironmentId: action.environmentId,
    })
  }
  return props.api.listAdminWorkspaceInstances!({
    limit: 100,
    ...(action?.poolId ? { poolId: action.poolId } : {}),
  })
}

async function load(
  force = false,
  source: 'manual' | 'auto' | 'visible' = 'manual',
  probeSummary = false,
  correctPage = true,
): Promise<boolean> {
  if (!isAdmin.value) {
    state.value = 'forbidden'
    poolsLoaded.value = false
    return false
  }
  if (requestInFlight.value && !force) return false
  const action = hospitalResourceAction.value
  const requestRevision = mutationRevision
  const requestId = ++loadRevision
  const requestUserId = props.user.id
  const requestApi = props.api
  const isCurrentRequest = () =>
    mounted &&
    isAdmin.value &&
    props.user.id === requestUserId &&
    props.api === requestApi &&
    action === hospitalResourceAction.value &&
    requestId === loadRevision &&
    requestRevision === mutationRevision
  const baseEnvironmentQuery = {
    name: appliedEnvironmentName.value || undefined,
    status: appliedEnvironmentStatus.value || undefined,
    offset: environmentOffset.value,
    limit: environmentPageSize,
  }
  const requestsSummary =
    summaryQuerySupport.value !== 'unsupported' || probeSummary
  const expectedSummaryQuery: AppliedSummaryQuery = {
    summary_state: appliedEnvironmentSummary.value || null,
    summary_sort: 'CAPACITY',
  }
  activeLoadCount += 1
  requestInFlight.value = true
  state.value = state.value === 'ready' ? state.value : 'loading'
  errorMessage.value = ''
  try {
    if (
      !props.api.listWorkspacePools ||
      !props.api.listAdminWorkspaceInstances ||
      !props.api.listRemoteEnvironments
    ) {
      throw new Error('资源管理接口尚未加载')
    }
    const readInventory = !action ? props.api.listWindowsAssets : undefined
    const [poolItems, assetReadback, requestedItems] = await Promise.all([
      props.api.listWorkspacePools(),
      readInventory
        ? readInventory()
        : readAdminInstances(action).then((items) => ({
            items,
            inventory_pool_id: undefined,
          })),
      props.api.listRemoteEnvironments({
        ...baseEnvironmentQuery,
        ...(requestsSummary
          ? {
              summary_state: expectedSummaryQuery.summary_state || undefined,
              summary_sort: 'CAPACITY' as const,
            }
          : {}),
      }),
    ])
    if (!isCurrentRequest()) return false
    const instanceItems: ApiCollection<WorkspaceInstanceAdmin> =
      assetReadback.items
    let environmentItems = requestedItems
    let nextOffset = baseEnvironmentQuery.offset
    let nextSummaryQuery: AppliedSummaryQuery | null = null
    if (requestsSummary) {
      const applied = environmentItems.applied_summary_query
      if (
        isAppliedSummaryQuery(applied) &&
        applied.summary_state === expectedSummaryQuery.summary_state &&
        applied.summary_sort === expectedSummaryQuery.summary_sort
      ) {
        nextSummaryQuery = applied
        summaryQuerySupport.value = 'supported'
      } else {
        summaryQuerySupport.value = 'unsupported'
        confirmedSummaryQuery.value = null
        showingLegacyEnvironmentPage.value = false
        // One fallback, retaining every original filter. Start at page one so
        // losing the advanced query cannot trigger another pagination retry.
        nextOffset = 0
        environmentItems = await props.api.listRemoteEnvironments({
          ...baseEnvironmentQuery,
          offset: nextOffset,
        })
        if (!isCurrentRequest()) return false
      }
    }
    const nextTotal = environmentItems.total ?? environmentItems.length
    const nextPageCount = Math.max(
      1,
      Math.ceil(nextTotal / environmentPageSize),
    )
    const nextLastOffset = Math.max(0, nextPageCount - 1) * environmentPageSize
    if (nextOffset > nextLastOffset) {
      if (!correctPage) throw new Error('资源列表页码已变化，请重新刷新')
      environmentOffset.value = nextLastOffset
      return load(true, source, false, false)
    }
    if (assetReadback.inventory_pool_id !== undefined) {
      inventoryPoolId.value = assetReadback.inventory_pool_id
    }
    pools.value = poolItems.filter((pool) => pool.id !== inventoryPoolId.value)
    poolsLoaded.value =
      poolItems.length < (poolItems.limit ?? 100) ||
      (typeof poolItems.total === 'number' &&
        poolItems.total <= poolItems.length)
    instances.value = instanceItems
    if (readInventory) inventoryReceivedAt.value = Date.now()
    reconcileWriteReadbacks(pools.value, instanceItems)
    resourceActionConfirmed.value =
      (action?.kind === 'pool' &&
        pools.value.some((pool) => pool.id === action.poolId)) ||
      (action?.kind === 'instance' && instanceItems.length === 1)
    environments.value = environmentItems
    cacheVisibleEnvironmentOptions(environmentItems)
    if (!readInventory) {
      void loadEnvironmentOptionIds(
        instanceItems
          .map((instance) => instance.dedicated_environment_id ?? '')
          .filter(Boolean),
      )
    }
    environmentOffset.value = nextOffset
    confirmedSummaryQuery.value = nextSummaryQuery
    showingLegacyEnvironmentPage.value = nextSummaryQuery === null
    availabilityPollBudgetAvailable()
    environmentTotal.value = nextTotal
    environmentFetchedAt.value = Date.now()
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
    if (!isCurrentRequest()) return false
    poolsLoaded.value = false
    resourceActionConfirmed.value = false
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

async function applyEnvironmentFilters(): Promise<void> {
  appliedEnvironmentName.value = environmentNameFilter.value.trim()
  appliedEnvironmentStatus.value = environmentStatusFilter.value
  appliedEnvironmentSummary.value = environmentSummaryFilter.value
  environmentOffset.value = 0
  if (await load(true)) polling.markFresh()
}

async function clearEnvironmentFilters(): Promise<void> {
  environmentNameFilter.value = ''
  environmentStatusFilter.value = ''
  environmentSummaryFilter.value = ''
  await applyEnvironmentFilters()
}

async function goEnvironmentPage(offset: number): Promise<void> {
  const nextOffset = Math.max(0, Math.min(offset, environmentLastOffset.value))
  if (nextOffset === environmentOffset.value) return
  environmentOffset.value = nextOffset
  if (await load(true)) polling.markFresh()
}

function markMutationStarted(): void {
  mutationRevision += 1
  poolsLoaded.value = false
}

function currentResourceScope(): () => boolean {
  const action = hospitalResourceAction.value
  const hospitalId = props.initialHospitalId
  const environmentId = props.initialEnvironmentId
  const assetId = props.initialAssetId
  return () =>
    mounted &&
    isAdmin.value &&
    props.initialHospitalId === hospitalId &&
    props.initialEnvironmentId === environmentId &&
    props.initialAssetId === assetId &&
    hospitalResourceAction.value === action
}

function currentResourceModal(): () => boolean {
  const generation = modalLifecycleGeneration
  const scopeStillCurrent = currentResourceScope()
  return () => scopeStillCurrent() && modalLifecycleGeneration === generation
}

async function focusInventoryAsset(
  asset: Pick<WorkspaceInstanceAdmin, 'id'> & Partial<Pick<WorkspaceInstanceAdmin, 'proxmox_node' | 'proxmox_vm_id'>>,
  outcome: 'existing' | 'registered' | 'link',
): Promise<void> {
  const canLocate = () => (outcome === 'link' ? inventoryPage.value : unifiedAssetRegistration.value)
  if (!asset.id || !canLocate() || hospitalAccessOpen.value)
    return
  const modalStillCurrent = currentResourceModal()
  const userId = props.user.id
  const api = props.api
  const revision = ++inventoryFocusRevision
  const stillCurrent = () =>
    modalStillCurrent() &&
    revision === inventoryFocusRevision &&
    api === props.api &&
    userId === props.user.id &&
    canLocate() &&
    !hospitalAccessOpen.value

  await nextTick()
  if (!stillCurrent()) return
  const focusBeforeReload = document.activeElement
  noticeMessage.value = ''
  const loaded = await load(true)
  if (!stillCurrent()) return
  if (loaded) polling.markFresh()
  const matchingAsset = loaded && instances.value.find((instance) =>
    instance.id === asset.id &&
    (outcome === 'link' || (instance.proxmox_node === asset.proxmox_node &&
    instance.proxmox_vm_id === asset.proxmox_vm_id)),
  )
  if (matchingAsset) revealInventoryAsset(matchingAsset)
  await nextTick()
  if (!stillCurrent()) return
  const rows = resourceSection.value?.querySelectorAll<HTMLElement>(
    '[data-windows-asset-id]',
  )
  const row = matchingAsset && Array.from(rows ?? []).find((item) => item.dataset.windowsAssetId === asset.id)
  if (!row) {
    noticeMessage.value = loaded && outcome === 'link'
      ? '未在当前资产库找到该资产。'
      : '暂未能在资产库确认该资产，请刷新列表后核对。'
    return
  }
  noticeMessage.value =
    outcome !== 'registered'
      ? '已定位现有 Windows 资产。'
      : 'Windows 资产已登记，可在医院远程配置中选择。'
  if (document.activeElement === focusBeforeReload || document.activeElement === document.body)
    row.focus()
}

function writeOutcomeUnknown(error: unknown): boolean {
  return (
    !(error instanceof ApiError) ||
    error.code === 'HTTP_ERROR' ||
    ![400, 401, 403, 404, 409, 422].includes(error.status)
  )
}

const hasActiveResourceState = computed(() =>
  instances.value.some((instance) =>
    ['LEASED', 'IN_USE', 'DISCONNECTED', 'RELEASING'].includes(instance.status) ||
    ['QUEUED', 'APPLYING', 'REGISTERING', 'WAITING_FOR_IDLE'].includes(instance.activity?.connection_update_status ?? '') ||
    Boolean(instance.activity?.idle_due_at) ||
    ['STARTING', 'STOPPING'].includes(instance.activity?.power_phase ?? ''),
  ),
)

const resourceIntervalMs = computed(() =>
  availabilitySummaryNeedsPolling.value
    ? AVAILABILITY_POLL_INTERVAL_MS
    : instances.value.some((instance) => instance.status === 'IN_USE' || instance.activity?.idle_due_at)
      ? 15_000
      : 5_000,
)

const polling = createBoundedPolling({
  isActive: () =>
    (hasActiveResourceState.value || availabilityPollBudgetAvailable()) &&
    !requestInFlight.value &&
    !poolSubmitting.value &&
    !instanceSubmitting.value,
  intervalMs: () => resourceIntervalMs.value,
  refresh: async (source) => {
    if (source === 'manual') resetAvailabilityPollBudget()
    else if (!beginAvailabilityPollAttempt()) return false
    return load(false, source, source === 'manual')
  },
})

const freshnessIsStale = computed(() => {
  if (polling.stale.value) return true
  const age = freshnessAgeMs(freshness.value, freshnessReceivedAt.value)
  return Boolean(age !== null && age > resourceIntervalMs.value * 2)
})

function openPoolDialog(): void {
  const generation = ++modalLifecycleGeneration
  clearModalErrors()
  resetPoolForm()
  poolEditing.value = null
  returnFocus = document.activeElement as HTMLElement | null
  poolDialog.value = true
  void nextTick(() => {
    if (
      !mounted ||
      generation !== modalLifecycleGeneration ||
      !poolDialog.value ||
      instanceMode.value ||
      reuseCandidate.value
    ) {
      return
    }
    modal.value?.querySelector<HTMLElement>('input')?.focus()
  })
}

function isActiveInstanceDialog(
  generation: number,
  instanceId: string,
): boolean {
  return (
    mounted &&
    generation === activeInstanceDialogGeneration &&
    instanceMode.value === 'edit' &&
    selectedInstance.value?.id === instanceId
  )
}

function focusInstanceDialog(generation: number): void {
  void nextTick(() => {
    if (
      !mounted ||
      generation !== activeInstanceDialogGeneration ||
      !instanceMode.value ||
      poolDialog.value ||
      reuseCandidate.value
    ) {
      return
    }
    const firstEditable = modal.value?.querySelector<HTMLElement>(
      'input:not([disabled]), select:not([disabled])',
    )
    const target =
      firstEditable ??
      modal.value?.querySelector<HTMLElement>('button:not([disabled])')
    target?.focus()
  })
}

function applySelectedInstance(instance: WorkspaceInstanceAdmin): void {
  instanceForm.powerEnabled = instance.vm_power_enabled ?? true
  instanceForm.pool_id = instance.pool_id ?? ''
  instanceForm.dedicated_environment_id =
    instance.dedicated_environment_id ?? ''
  instanceForm.vm_name = instance.vm_name
  instanceForm.status = instance.status
}

async function loadInstanceDetail(
  instance: WorkspaceInstanceAdmin,
  generation: number,
): Promise<void> {
  if (!isActiveInstanceDialog(generation, instance.id)) return
  instanceDetailReadyFor.value = null
  instanceDetailLoading.value = true
  instanceDetailError.value = false
  modalError.value = ''
  const getAdminWorkspaceInstance = props.api.getAdminWorkspaceInstance
  if (!getAdminWorkspaceInstance) {
    if (isActiveInstanceDialog(generation, instance.id)) {
      instanceDetailLoading.value = false
      instanceDetailError.value = true
      modalError.value = '管理员详情读取能力尚未加载，当前编辑已锁定。'
      focusInstanceDialog(generation)
    }
    return
  }
  try {
    const detailed = await getAdminWorkspaceInstance(instance.id)
    if (!isActiveInstanceDialog(generation, instance.id)) return
    if (
      detailed.id !== instance.id ||
      detailed.workspace_instance_id !== instance.id
    ) {
      clearFieldErrors()
      instanceDetailError.value = true
      modalError.value = '详情返回的实例标识不匹配，当前编辑已锁定。'
      return
    }
    selectedInstance.value = detailed
    applySelectedInstance(detailed)
    instanceDetailReadyFor.value = {
      instanceId: instance.id,
      generation,
    }
  } catch (error) {
    if (!isActiveInstanceDialog(generation, instance.id)) return
    clearFieldErrors()
    instanceDetailReadyFor.value = null
    instanceDetailError.value = true
    modalError.value = errorText(error, '工作空间资源详情读取失败')
  } finally {
    if (isActiveInstanceDialog(generation, instance.id)) {
      instanceDetailLoading.value = false
      focusInstanceDialog(generation)
    }
  }
}

function retryInstanceDetail(): void {
  const instance = selectedInstance.value
  const currentGeneration = activeInstanceDialogGeneration
  if (!instance || !isActiveInstanceDialog(currentGeneration, instance.id)) {
    return
  }
  const generation = ++instanceDialogGeneration
  activeInstanceDialogGeneration = generation
  clearModalErrors()
  void loadInstanceDetail(instance, generation)
}

function closeModal(force = false): void {
  if (!instanceSubmitting.value || force) clearRegistrationSources()
  if (!force && (poolSubmitting.value || instanceSubmitting.value)) return
  infrastructureConfirm.value?.cancel()
  const restoreGeneration = ++modalLifecycleGeneration
  activeEnvironmentOptionDialogGeneration = 0
  environmentOptionDialogGeneration += 1
  environmentOptionListRevision += 1
  environmentOptionLookupRevision += 1
  activeInstanceDialogGeneration = 0
  instanceDialogGeneration += 1
  instanceDetailLoading.value = false
  instanceDetailError.value = false
  instanceDetailReadyFor.value = null
  poolDialog.value = false
  poolEditing.value = null
  writeUnconfirmed.value = false
  instanceMode.value = null
  approvedRegistrationInventory.value = null
  selectedInstance.value = null
  reuseCandidate.value = null
  clearModalErrors()
  const target = returnFocus
  returnFocus = null
  void nextTick(() => {
    if (
      !mounted ||
      restoreGeneration !== modalLifecycleGeneration ||
      poolDialog.value ||
      instanceMode.value ||
      reuseCandidate.value
    ) {
      return
    }
    target?.focus()
  })
}

function handleCloseModal(): void {
  closeModal()
}

function openInstanceDialog(
  instance?: WorkspaceInstanceAdmin,
  event?: MouseEvent,
  preset?: { poolId?: string; dedicatedEnvironmentId?: string; inventoryPool?: WorkspacePool },
): void {
  if (instance && hospitalResourceAction.value) return
  modalLifecycleGeneration += 1
  const optionGeneration = ++environmentOptionDialogGeneration
  activeEnvironmentOptionDialogGeneration = optionGeneration
  const detailGeneration = ++instanceDialogGeneration
  activeInstanceDialogGeneration = detailGeneration
  returnFocus =
    event?.currentTarget instanceof HTMLElement
      ? event.currentTarget
      : (document.activeElement as HTMLElement | null)
  clearModalErrors()
  resetInstanceForm()
  environmentOptionName.value = ''
  environmentOptionOffset.value = 0
  environmentOptionTotal.value = 0
  environmentOptions.value = []
  environmentOptionLoading.value = false
  environmentOptionLookupLoading.value = false
  pendingEnvironmentOptionRequests.clear()
  environmentOptionError.value = ''
  optionAccessBlocked.value = false
  instanceDetailLoading.value = false
  instanceDetailError.value = false
  instanceDetailReadyFor.value = null
  selectedInstance.value = instance ?? null
  instanceMode.value = instance ? 'edit' : 'create'
  approvedRegistrationInventory.value = preset?.inventoryPool ?? null
  if (!instance) instanceForm.status = 'MAINTENANCE'
  clearRegistrationSources()
  if (!instance && preset?.poolId) {
    instanceForm.pool_id = preset.poolId
    instanceForm.dedicated_environment_id = ''
  }
  if (!instance && preset?.dedicatedEnvironmentId) {
    instanceForm.pool_id = ''
    instanceForm.dedicated_environment_id = preset.dedicatedEnvironmentId
  }
  if (!instance) void loadRegistrationVms()
  if (!approvedRegistrationInventory.value) void loadEnvironmentOptions(0, optionGeneration)
  if (instance) {
    applySelectedInstance(instance)
    if (instanceForm.dedicated_environment_id) {
      void loadEnvironmentOptionIds(
        [instanceForm.dedicated_environment_id],
        optionGeneration,
      )
    }
    void loadInstanceDetail(instance, detailGeneration)
  }
  focusInstanceDialog(detailGeneration)
}

async function openApprovedRegistration(event: MouseEvent): Promise<void> {
  if (
    !isAdmin.value ||
    requestInFlight.value ||
    preparingApprovedRegistration.value ||
    unifiedAssetRegistration.value
  ) return
  if (!inventoryPage.value) {
    openInstanceDialog(undefined, event)
    return
  }
  const api = props.api
  if (!api.prepareWindowsAssetInventory) return
  const userId = props.user.id
  const trigger = event.currentTarget instanceof HTMLElement ? event.currentTarget : null
  const stillCurrent = currentResourceModal()
  const mayOpen = () => stillCurrent() && api === props.api && userId === props.user.id &&
    !hospitalAccessOpen.value
  preparingApprovedRegistration.value = true
  noticeMessage.value = ''
  try {
    const pool = await api.prepareWindowsAssetInventory()
    if (!mayOpen()) return
    if (!pool?.id || pool.enabled || !pool.compatibility_configured ||
      !pool.pool_config_version || (inventoryPoolId.value && pool.id !== inventoryPoolId.value)) {
      throw new Error('资产登记入口待确认')
    }
    openInstanceDialog(undefined, undefined, { poolId: pool.id, inventoryPool: pool })
    returnFocus = trigger
  } catch (error) {
    if (mayOpen()) noticeMessage.value = errorText(error, '无法准备资产登记，请刷新后重试。')
  } finally {
    preparingApprovedRegistration.value = false
  }
}

function requestReuse(instance: WorkspaceInstanceAdmin): void {
  if (
    !isAdmin.value ||
    focusedResourceNeedsReadback.value ||
    pendingReuseReadbacks.has(instance.id)
  ) {
    return
  }
  const generation = ++modalLifecycleGeneration
  clearModalErrors()
  reuseCandidate.value = instance
  returnFocus = document.activeElement as HTMLElement | null
  void nextTick(() => {
    if (
      !mounted ||
      generation !== modalLifecycleGeneration ||
      !reuseCandidate.value ||
      poolDialog.value ||
      instanceMode.value
    ) {
      return
    }
    modal.value?.querySelector<HTMLElement>('button')?.focus()
  })
}

function openPoolFillDialog(pool: WorkspacePool): void {
  if (pendingPoolReadbacks.has(pool.id)) return
  const generation = ++modalLifecycleGeneration
  clearModalErrors()
  resetPoolForm()
  poolEditing.value = pool
  returnFocus = document.activeElement as HTMLElement | null
  poolDialog.value = true
  void nextTick(() => {
    if (
      !mounted ||
      generation !== modalLifecycleGeneration ||
      !poolDialog.value ||
      !poolEditing.value
    ) {
      return
    }
    modal.value?.querySelector<HTMLElement>('input')?.focus()
  })
}

async function submitPool(): Promise<void> {
  if (poolSubmitting.value || writeUnconfirmed.value) return
  const editingPool = poolEditing.value
  if (editingPool && pendingPoolReadbacks.has(editingPool.id)) return
  if (!poolEditing.value && !poolForm.name.trim()) {
    modalError.value = '请输入共享池名称。'
    return
  }
  if (!poolForm.compatibility_key.trim()) {
    setFieldError('pool.compatibility_key', '请填写兼容性配置。')
    modalError.value = '请填写兼容性配置。'
    return
  }
  const action = hospitalResourceAction.value
  const fillingForHospital = action && editingPool ? editingPool.id : undefined
  const creatingForHospital =
    !poolEditing.value && action?.kind === 'new-pool' ? action : null
  if (
    creatingForHospital &&
    pendingPoolCreations.has(creatingForHospital.hospitalId)
  )
    return
  const modalStillCurrent = currentResourceModal()
  poolSubmitting.value = true
  markMutationStarted()
  clearModalErrors()
  try {
    if (editingPool) {
      if (!props.api.updateWorkspacePool) return
      await props.api.updateWorkspacePool(editingPool.id, {
        compatibility_key: poolForm.compatibility_key.trim(),
        fill_missing_compatibility: true,
      })
      if (!modalStillCurrent()) return
      noticeMessage.value =
        '共享池兼容性配置已补填；请继续登记首台 VM 并完成复用复核。'
    } else {
      if (!props.api.createWorkspacePool) return
      const created = await props.api.createWorkspacePool({
        name: poolForm.name.trim(),
        compatibility_key: poolForm.compatibility_key.trim(),
      })
      if (creatingForHospital && !created?.id) {
        throw new Error('新建共享池结果未返回池标识')
      }
      if (!modalStillCurrent()) return
      noticeMessage.value =
        '共享池已创建，默认保持停用；请继续登记首台 VM 并完成复用复核。'
      if (
        creatingForHospital &&
        hospitalResourceAction.value === creatingForHospital
      ) {
        hospitalResourceAction.value = {
          ...creatingForHospital,
          kind: 'pool',
          poolId: created.id,
        }
        resourceActionConfirmed.value = false
        const nextAction = hospitalResourceAction.value
        closeModal(true)
        await focusAndLoadResourceAction(nextAction)
        return
      }
    }
    if (!modalStillCurrent()) return
    closeModal(true)
    if (await load(true)) polling.markFresh()
  } catch (error) {
    if (writeOutcomeUnknown(error)) {
      if (creatingForHospital) {
        pendingPoolCreations.add(creatingForHospital.hospitalId)
      }
      if (fillingForHospital) {
        pendingPoolReadbacks.set(fillingForHospital, { kind: 'compatibility' })
      }
      if (!modalStillCurrent()) return
      writeUnconfirmed.value = true
      modalError.value = '共享池保存结果待确认。请返回列表核对当前配置。'
      const loaded = await load(true)
      if (
        modalStillCurrent() &&
        fillingForHospital &&
        loaded &&
        !pendingPoolReadbacks.has(fillingForHospital)
      ) {
        noticeMessage.value = '读回显示共享池当前已配置兼容性。'
        closeModal(true)
      }
    } else {
      if (modalStillCurrent()) applyModalError(error, '共享池保存失败')
    }
  } finally {
    poolSubmitting.value = false
    polling.reschedule()
  }
}

async function togglePool(pool: WorkspacePool): Promise<void> {
  if (
    !isAdmin.value ||
    focusedResourceNeedsReadback.value ||
    pendingPoolReadbacks.has(pool.id) ||
    requestInFlight.value ||
    !props.api.updateWorkspacePool
  ) {
    return
  }
  const contextual = Boolean(hospitalResourceAction.value)
  const enabled = !pool.enabled
  const scopeStillCurrent = currentResourceScope()
  togglingPool.value = true
  activeLoadCount += 1
  requestInFlight.value = true
  markMutationStarted()
  errorMessage.value = ''
  try {
    await props.api.updateWorkspacePool(pool.id, { enabled })
    if (!scopeStillCurrent()) return
    noticeMessage.value = pool.enabled ? '共享池已停用。' : '共享池已启用。'
    if (await load(true)) polling.markFresh()
  } catch (error) {
    if (contextual && writeOutcomeUnknown(error)) {
      pendingPoolReadbacks.set(pool.id, { kind: 'enabled', enabled })
      if (!scopeStillCurrent()) return
      const loaded = await load(true)
      if (scopeStillCurrent() && loaded && !pendingPoolReadbacks.has(pool.id)) {
        noticeMessage.value = enabled
          ? '读回显示共享池当前已启用。'
          : '读回显示共享池当前已停用。'
      }
    } else if (scopeStillCurrent()) {
      errorMessage.value = errorText(error, '共享池状态更新失败')
    }
  } finally {
    togglingPool.value = false
    activeLoadCount -= 1
    if (activeLoadCount === 0) requestInFlight.value = false
    polling.reschedule()
  }
}

async function checkPoolFillReadback(): Promise<void> {
  const id = poolEditing.value?.id
  if (!id || !pendingPoolReadbacks.has(id)) return
  const modalStillCurrent = currentResourceModal()
  const loaded = await load(true)
  if (loaded) polling.markFresh()
  if (modalStillCurrent() && loaded && !pendingPoolReadbacks.has(id)) {
    closeModal(true)
    noticeMessage.value = '读回显示共享池当前已配置兼容性。'
  }
}

function instancePayload(): Record<string, unknown> {
  const payload: Record<string, unknown> = {}
  if (powerPreferenceChanged.value) {
    payload.vm_power_enabled = instanceForm.powerEnabled
    payload.vm_power_revision = selectedInstance.value?.vm_power_revision
    if (powerOnlyEdit.value) return payload
  }
  if (instanceMode.value === 'create' && props.api.getVmPowerAsset)
    payload.vm_power_enabled = instanceForm.powerEnabled
  payload.vm_name = instanceForm.vm_name.trim()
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
    payload.pve_selection_marker = registrationVmMarker.value
    payload.rdp_source_version_marker = registrationSourceMarker.value
    payload.status = 'MAINTENANCE'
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
  if (editingInventoryAsset.value) return payload
  if (instanceForm.pool_id) {
    payload.pool_id = instanceForm.pool_id
    payload.dedicated_environment_id = null
    const pool = registrationPool.value
    if (pool?.pool_config_version) {
      payload.pool_config_version = pool.pool_config_version
    } else if (instanceForm.compatibility_key.trim()) {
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
  if (instanceMode.value === 'edit' || contextualRegistration.value || approvedRegistrationInventory.value) return
  const value = (event.target as HTMLSelectElement).value
  if (value === 'POOL') {
    instanceForm.pool_id =
      pools.value.find((pool) => pool.compatibility_configured)?.id ?? ''
    instanceForm.dedicated_environment_id = ''
    instanceForm.poolReadyConfirmed = false
    modalError.value = instanceForm.pool_id
      ? ''
      : '请先创建共享池或补填空池的兼容性配置。'
  } else {
    instanceForm.pool_id = ''
    instanceForm.dedicated_environment_id = ''
    instanceForm.poolReadyConfirmed = false
    modalError.value = '请从环境选项中选择专属环境。'
  }
}

async function submitInstance(): Promise<void> {
  if (!isAdmin.value || !instanceMode.value || instanceSubmitting.value) return
  const creating = instanceMode.value === 'create'
  if (
    instanceMode.value === 'create' &&
    (!registrationVmMarker.value ||
      !registrationSourceMarker.value ||
      !instanceForm.guacamole_connection_id)
  ) {
    modalError.value = '请选择来源虚拟机和已批准的 RDP 目标。'
    return
  }
  clearModalErrors()
  if (registrationReadbackPending.value) return
  if (instanceSubmitLocked.value) {
    if (!instanceForm.pool_id && instanceForm.dedicated_environment_id) {
      setFieldError(
        'instance.dedicated_environment_id',
        '原绑定环境尚未确认，请重试读取环境选项。',
      )
    }
    return
  }
  const payload = instancePayload()
  if (!instanceForm.vm_name.trim()) {
    setFieldError('instance.vm_name', '请填写工作空间名称。')
    return
  }
  if (
    instanceMode.value === 'create' &&
    (!Number.isInteger(payload.proxmox_vm_id) ||
      !String(payload.proxmox_node).trim())
  ) {
    setFieldErrors({
      'instance.proxmox_node': '请填写 Proxmox 节点。',
      'instance.proxmox_vm_id': '请填写有效的 VM ID。',
    })
    return
  }
  if (!powerOnlyEdit.value && !instanceForm.pool_id && !instanceForm.dedicated_environment_id) {
    setFieldError('instance.assignment_type', '请选择共享池或专属环境。')
    return
  }
  const scopedAssignment = contextualRegistration.value
  if (
    scopedAssignment &&
    (instanceForm.pool_id !== (scopedAssignment.poolId ?? '') ||
      instanceForm.dedicated_environment_id !==
        (scopedAssignment.dedicatedEnvironmentId ?? ''))
  ) {
    modalError.value = '登记归属已变化，请返回原配置重新读取。'
    return
  }
  if (
    instanceMode.value === 'create' &&
    !approvedRegistrationInventory.value && registrationPool.value?.pool_config_version &&
    !instanceForm.poolReadyConfirmed
  ) {
    setFieldError(
      'instance.poolReadyConfirmed',
      '请确认这台 VM 已按共享池要求准备好。',
    )
    return
  }
  const modalStillCurrent = currentResourceModal()
  if (instanceMode.value === 'edit' && hasSensitiveChanges()) {
    const confirmed = await infrastructureConfirm.value?.confirm({
      title: '替换基础设施配置',
      target: selectedInstance.value?.vm_name || '当前工作空间',
      tone: 'default',
      message: '请核对目标资产和新的连接配置，确认后会更新现有配置。',
      confirmLabel: '确认替换',
    })
    if (!modalStillCurrent() || instanceSubmitting.value) return
    if (!confirmed) {
      modalError.value = '未确认替换配置，已保留原配置。'
      return
    }
  }
  const vmKey = registrationVmKey.value
  const expectation: RegistrationReadback = {
    powerEnabled: props.api.getVmPowerAsset ? instanceForm.powerEnabled : undefined,
    connectionId: instanceForm.guacamole_connection_id.trim(),
    poolId: instanceForm.pool_id || null,
    environmentId: instanceForm.dedicated_environment_id || null,
  }
  const contextualWrite = Boolean(
    (scopedAssignment || approvedRegistrationInventory.value) && props.api.createWorkspaceInstance,
  )
  instanceSubmitting.value = true
  markMutationStarted()
  clearModalErrors()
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
      if (!modalStillCurrent()) return
      noticeMessage.value = '工作空间资源已更新。'
    } else if (props.api.createWorkspaceInstance) {
      await props.api.createWorkspaceInstance(
        payload as unknown as WorkspaceInstanceCreateInput,
      )
      if (!modalStillCurrent()) return
      noticeMessage.value = approvedRegistrationInventory.value
        ? 'Windows 资产已登记。可在医院远程配置中选择。'
        : '工作空间资源已创建。实例处于维护中，实际 RDP 待验证。'
    } else throw new Error('资源写接口尚未加载')
    closeModal(true)
    if (await load(true)) polling.markFresh()
  } catch (error) {
    if (creating && writeOutcomeUnknown(error)) {
      if (contextualWrite && vmKey) {
        pendingRegistrationReadbacks.set(vmKey, expectation)
      }
      if (!modalStillCurrent()) return
      writeUnconfirmed.value = true
      const loaded = await load(true)
      if (!modalStillCurrent()) return
      const observed =
        loaded &&
        instances.value.find(
          (instance) =>
            vmKey &&
            physicalVmKey(instance.proxmox_node, instance.proxmox_vm_id) ===
              vmKey &&
            matchesRegistrationReadback(instance, expectation),
        )
      if (observed) {
        closeModal(true)
        noticeMessage.value =
          '已读回相同 VM、连接和归属的登记记录。请在实例列表核对当前状态。'
      } else {
        modalError.value = '登记结果待确认。请返回实例列表核对所选 VM 和连接。'
      }
    } else if (modalStillCurrent()) {
      if (
        error instanceof ApiError &&
        error.code === 'WORKSPACE_POOL_CONFIGURATION_CHANGED'
      ) {
        instanceForm.poolReadyConfirmed = false
        await load(true)
      }
      if (modalStillCurrent()) applyModalError(error, '工作空间资源保存失败')
    }
  } finally {
    instanceSubmitting.value = false
    polling.reschedule()
  }
}

async function checkRegistrationReadback(): Promise<void> {
  const modalStillCurrent = currentResourceModal()
  const key = registrationVmKey.value
  if (!key || !pendingRegistrationReadbacks.has(key)) return
  const loaded = await load(true)
  if (loaded) polling.markFresh()
  if (
    modalStillCurrent() &&
    registrationVmKey.value === key &&
    loaded &&
    !pendingRegistrationReadbacks.has(key)
  ) {
    closeModal(true)
    noticeMessage.value = '已读回相同 VM、连接和归属的登记记录。'
  }
}

async function confirmReuse(): Promise<void> {
  const instance = reuseCandidate.value
  if (
    !isAdmin.value ||
    !instance ||
    instanceSubmitting.value ||
    writeUnconfirmed.value ||
    pendingReuseReadbacks.has(instance.id) ||
    !props.api.verifyWorkspaceReuse
  ) {
    return
  }
  const contextual = Boolean(hospitalResourceAction.value)
  const modalStillCurrent = currentResourceModal()
  instanceSubmitting.value = true
  markMutationStarted()
  clearModalErrors()
  try {
    await props.api.verifyWorkspaceReuse(instance.id, {
      idempotency_key: `workspace-reuse-${instance.id}-${Date.now()}`,
      confirmed: true,
    })
    if (!modalStillCurrent()) return
    noticeMessage.value = '复用复核完成，资源已进入可分配状态。'
    closeModal(true)
    if (await load(true)) polling.markFresh()
  } catch (error) {
    if (contextual && writeOutcomeUnknown(error)) {
      pendingReuseReadbacks.add(instance.id)
      if (!modalStillCurrent()) return
      writeUnconfirmed.value = true
      modalError.value = '复用复核结果待确认。请返回列表刷新并核对。'
      const loaded = await load(true)
      if (
        modalStillCurrent() &&
        loaded &&
        !pendingReuseReadbacks.has(instance.id)
      ) {
        noticeMessage.value = '已读回复用复核状态，请核对当前可用性。'
        closeModal(true)
      }
    } else if (modalStillCurrent()) {
      applyModalError(error, '复用复核失败')
    }
  } finally {
    instanceSubmitting.value = false
    polling.reschedule()
  }
}

async function refreshInstance(
  instance: WorkspaceInstanceAdmin,
): Promise<void> {
  if (
    !isAdmin.value ||
    focusedResourceNeedsReadback.value ||
    requestInFlight.value ||
    !props.api.refreshWorkspaceInstance
  ) {
    return
  }
  const scopeStillCurrent = currentResourceScope()
  activeLoadCount += 1
  requestInFlight.value = true
  refreshingInstanceId.value = instance.id
  markMutationStarted()
  errorMessage.value = ''
  try {
    const refreshed = await props.api.refreshWorkspaceInstance(instance.id)
    if (!scopeStillCurrent()) return
    noticeMessage.value =
      '已更新“' +
      instance.vm_name +
      '”运行状态；观测时间：' +
      formatDate(refreshed.proxmox_last_synced_at) +
      '。'
    if (await load(true)) polling.markFresh()
  } catch (error) {
    if (scopeStillCurrent())
      errorMessage.value =
        errorText(error, '运行状态更新失败') +
        ' 可稍后重试；原有观测结果已保留。'
  } finally {
    activeLoadCount -= 1
    if (activeLoadCount === 0) requestInFlight.value = false
    refreshingInstanceId.value = null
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
  clockTimer = window.setInterval(() => { inventoryClock.value = Date.now() }, 15000)
  const initialLoad = props.initialAssetId && !props.initialHospitalId && inventoryPage.value
    ? focusInventoryAsset({ id: props.initialAssetId }, 'link')
    : load()
  void initialLoad.finally(() => {
    if (mounted) polling.start()
  })
})

watch([() => props.initialAssetSection, () => props.user.id, isAdmin], ([section, , admin]) => {
  operationHistory.value = admin && section === 'operations' ? { issues: true } : undefined
  Object.assign(assetFilters, emptyAssetFilters)
  if (admin && (section === 'power' || section === 'unavailable' || section === 'network')) assetFilters.activity = section
}, { immediate: true })

watch(
  [() => props.initialHospitalId, () => props.initialEnvironmentId, () => props.initialAssetId],
  ([id, , assetId], [previousId]) => {
    const hadResourceAction = Boolean(hospitalResourceAction.value)
    if (hadResourceAction) {
      clearHospitalResourceAction()
      if (poolDialog.value || instanceMode.value || reuseCandidate.value)
        closeModal(true)
      if (!assetId) void load(true)
    }
    resourceReturn.value = undefined
    if (id) openHospitalAccess()
    else if (previousId || assetId) hospitalAccessOpen.value = false
    if (assetId && !id) void focusInventoryAsset({ id: assetId }, 'link')
  },
)
onBeforeUnmount(() => {
  window.clearInterval(clockTimer)
  returnFocus = null
  mounted = false
  activeEnvironmentOptionDialogGeneration = 0
  environmentOptionDialogGeneration += 1
  environmentOptionListRevision += 1
  environmentOptionLookupRevision += 1
  assetEnvironmentRevision += 1
  activeInstanceDialogGeneration = 0
  instanceDialogGeneration += 1
  instanceDetailReadyFor.value = null
  modalLifecycleGeneration += 1
  polling.stop()
})
</script>

<template>
  <HospitalRemoteAccessAdmin
    v-if="isAdmin && hospitalAccessMounted"
    v-show="hospitalAccessOpen"
    :api="props.api"
    :initial-hospital-id="props.initialHospitalId"
    :initial-environment-id="props.initialEnvironmentId"
    :pools="pools"
    :pools-loaded="poolsLoaded"
    :resource-return="resourceReturn"
    @close="closeHospitalAccess"
    @inspect-asset="inspectAsset"
    @changed="handleHospitalAccessChanged"
    @resource-action="openHospitalResourceAction"
  />
  <section
    v-show="!isAdmin || !hospitalAccessOpen"
    ref="resourceSection"
    class="content-section"
    :class="{ 'has-hospital-resource-action': hospitalResourceAction }"
    aria-labelledby="workspace-resources-title"
  >
    <DangerConfirmDialog ref="infrastructureConfirm" />
    <div
      class="section-heading"
      :class="{ 'asset-page-heading': inventoryPage }"
    >
      <div>
        <p class="eyebrow">管理员资源管理</p>
        <h1 id="workspace-resources-title">{{ inventoryPage ? 'Windows 资产库' : '工作空间资源' }}</h1>
        <p v-if="!operationHistory" class="muted">
          {{
            assetInventoryEnabled
              ? '登记 Windows 资产，或为医院选择已登记的资产。'
              : '管理共享池、专属实例、复用复核和 Proxmox 状态。'
          }}
        </p>
        <PageRefresh
          v-if="isAdmin && !operationHistory"
          data-testid="resource-freshness"
          button-test-id="refresh-resources"
          :freshness="freshness"
          :received-at="freshnessReceivedAt"
          :stale="freshnessIsStale"
          :refreshing="requestInFlight"
          show-data-time
          @refresh="polling.refreshManually"
        />
      </div>
      <div v-show="!operationHistory" class="page-actions" :class="{ 'asset-page-actions': inventoryPage }">
        <ResourceOnboardingWizard
          ref="onboardingWizard"
          :key="onboardingWizardGeneration"
          :api="props.api"
          :user="props.user"
          :instances="instances"
          :inventory-pool-id="inventoryPoolId"
          :entry-tone="inventoryPage ? 'primary' : 'secondary'"
          :hide-create-entry="
            assetInventoryEnabled && Boolean(hospitalResourceAction)
          "
          @completed="load(true)"
          @connection-changed="load(true)"
          @open-operations="showAssetOperations"
          @open-existing="focusInventoryAsset($event, 'existing')"
          @asset-registered="focusInventoryAsset($event, 'registered')"
        />
        <button
          v-if="isAdmin && inventoryPage && api.listAssetOperations && !operationHistory"
          class="secondary-button"
          type="button"
          data-testid="open-asset-operations"
          @click="showAssetOperations()"
        >操作记录</button>
        <button
          v-if="isAdmin && !hospitalResourceAction"
          :class="inventoryPage ? 'secondary-button' : 'primary-button'"
          type="button"
          :disabled="requestInFlight"
          data-testid="open-hospital-remote-access"
          @click="openHospitalAccess"
        >
          配置医院远程访问
        </button>
        <button
          v-if="!hospitalResourceAction && showLegacyResources"
          class="secondary-button"
          type="button"
          :disabled="requestInFlight || !isAdmin"
          @click="openPoolDialog"
        >
          新建共享池
        </button>
        <details v-if="isAdmin && !hospitalResourceAction" class="asset-row-more">
          <summary class="secondary-button">更多</summary>
          <div class="asset-row-more-actions">
            <button
              v-if="!unifiedAssetRegistration && (showLegacyResources || api.prepareWindowsAssetInventory)"
              class="ghost-button"
              type="button"
              :disabled="requestInFlight || preparingApprovedRegistration"
              @click="openApprovedRegistration"
            >使用已批准的 RDP 连接</button>
            <a
              :href="helpPath('windows-assets')"
              class="ghost-button"
              data-testid="assets-manual-link"
              @click.left.exact.prevent="navigate({ name: 'help', chapterId: 'windows-assets' })"
            >查看操作指南</a>
          </div>
        </details>
      </div>
    </div>

    <section
      v-if="hospitalResourceAction"
      class="panel"
      aria-labelledby="hospital-resource-action-title"
    >
      <div class="panel-heading">
        <div>
          <h2
            id="hospital-resource-action-title"
            ref="resourceActionHeading"
            tabindex="-1"
          >
            {{
              hospitalResourceAction.kind === 'pool'
                ? '配置选中的共享池'
                : hospitalResourceAction.kind === 'instance'
                  ? '处理指定工作空间'
                  : hospitalResourceAction.kind === 'new-pool'
                    ? '为当前医院准备共享池'
                    : '为当前配置登记工作空间'
            }}
          </h2>
          <p class="muted">返回时保留原医院及配置上下文。</p>
        </div>
        <button
          class="secondary-button compact-button"
          type="button"
          :disabled="returningToHospitalLocked"
          @click="returnToHospitalAccess"
        >
          返回医院配置
        </button>
      </div>
      <p v-if="focusedResourceNeedsReadback" role="status">
        {{
          focusedResourceUnavailable
            ? '当前资源无法确认。请刷新列表，或返回医院重新核对。'
            : '正在核对当前资源…'
        }}
      </p>
      <p v-if="focusedPoolCreationPending" role="status">
        共享池创建结果待确认。请刷新列表并选择已核实的共享池来继续。
      </p>
      <div v-if="contextHasPendingRegistration" class="form-actions">
        <span role="status">此配置的虚拟机登记结果待确认。</span>
        <button
          class="secondary-button compact-button"
          type="button"
          :disabled="requestInFlight"
          @click="load(true)"
        >
          核对结果
        </button>
      </div>
    </section>

    <section
      v-if="registrationContext"
      ref="registrationChoices"
      class="panel registration-context-panel"
      data-testid="registration-context-panel"
      aria-labelledby="registration-context-title"
    >
      <div class="panel-heading">
        <div>
          <h2 id="registration-context-title">登记工作空间</h2>
          <p class="muted">
            归属已预填。选择已有受控 RDP 连接，或准备新的 RDP 连接并登记。
          </p>
        </div>
        <button
          class="secondary-button compact-button"
          type="button"
          @click="registrationContext = null"
        >
          清除预填
        </button>
      </div>
      <div class="form-actions">
        <button
          class="primary-button compact-button"
          type="button"
          data-testid="context-new-rdp"
          @click="openContextOnboarding"
        >
          准备新 RDP 连接并登记
        </button>
        <button
          class="secondary-button compact-button"
          type="button"
          data-testid="context-approved-rdp"
          @click="openContextApprovedRegistration"
        >
          使用已批准的 RDP 连接
        </button>
      </div>
    </section>

    <p v-if="noticeMessage && !operationHistory" class="notice" role="status">
      {{ noticeMessage }}
    </p>
    <p v-if="errorMessage && !operationHistory" class="form-error" role="alert">
      {{ errorMessage }}
    </p>
    <p
      v-if="!operationHistory && !hospitalResourceAction && summaryQuerySupport === 'unsupported'"
      class="notice"
      role="status"
      data-testid="resource-summary-query-unsupported"
    >
      可用性筛选和容量排序暂不可用，当前条件尚未应用。
      <template v-if="showingLegacyEnvironmentPage"
        >当前展示原有条件下的列表计数和顺序。</template
      >
      <template v-else-if="environmentFetchedAt !== null"
        >保留上次成功列表，当前条件尚未应用。</template
      >
      <template v-else>当前条件下的列表尚未获取。</template>
      可点击“刷新列表”重新检查支持情况。
    </p>
    <AssetOperationHistory
      v-if="isAdmin && inventoryPage && operationHistory && api.listAssetOperations"
      :key="user.id"
      :api="api"
      :issues="operationHistory.issues"
      :asset="operationHistory.asset"
      @locate="returnToInventory"
      @close="returnToInventory()"
      @changed="load(true)"
    />
    <StatePanel
      v-else-if="state === 'loading'"
      variant="loading"
      title="正在读取工作空间资源"
      message="请稍候。"
    />
    <StatePanel
      v-else-if="state === 'forbidden'"
      variant="forbidden"
      title="无权管理工作空间资源"
      message="资源配置仅对管理员开放。请联系平台管理员开通所需权限。"
    />
    <StatePanel
      v-else-if="state === 'error'"
      variant="error"
      title="工作空间资源读取失败"
      :message="errorMessage"
      action-label="重试"
      @retry="load"
    />
    <template v-else>
      <section
        v-if="!hospitalResourceAction && showLegacyResources"
        class="panel"
        aria-labelledby="resource-checklist-title"
        data-testid="resource-checklist-panel"
      >
        <div class="panel-heading">
          <div>
            <h2 id="resource-checklist-title">环境配置检查</h2>
            <p class="muted">
              检查清单由服务端统一评估；列表刷新只重读平台数据，运行状态须对精确实例执行更新。
            </p>
          </div>
          <span class="source-state"
            >共 {{ displayedEnvironmentTotal }} 个环境</span
          >
        </div>
        <div
          class="resource-filters"
          role="search"
          aria-label="环境筛选"
          data-testid="resource-filters"
        >
          <label class="search-field" for="resource-name-filter">
            <span>环境名称</span>
            <input
              id="resource-name-filter"
              v-model="environmentNameFilter"
              type="search"
              autocomplete="off"
              placeholder="搜索环境名称"
              @keyup.enter="applyEnvironmentFilters"
            />
          </label>
          <label class="filter-field" for="resource-status-filter">
            <span>环境状态</span>
            <select
              id="resource-status-filter"
              v-model="environmentStatusFilter"
            >
              <option value="">全部状态</option>
              <option value="CONFIGURING">配置中</option>
              <option value="ENABLED">已启用</option>
              <option value="MAINTENANCE">维护中</option>
              <option value="DISABLED">已停用</option>
            </select>
          </label>
          <label class="filter-field" for="resource-summary-filter">
            <span>可用性摘要</span>
            <select
              id="resource-summary-filter"
              v-model="environmentSummaryFilter"
              :disabled="summaryQuerySupport === 'unsupported'"
            >
              <option value="">全部摘要</option>
              <option value="AVAILABLE">已确认可用</option>
              <option value="PENDING_UPDATE">待更新</option>
              <option value="CHECK_FAILED">检查失败</option>
              <option value="NOT_RUNNING">确定不可用</option>
              <option value="BUSY_OR_BLOCKED">忙碌或受阻</option>
              <option value="CONFIGURATION_ERROR">配置异常</option>
              <option value="DISABLED">已停用</option>
            </select>
          </label>
          <div class="filter-actions">
            <button
              class="primary-button compact-button"
              type="button"
              @click="applyEnvironmentFilters"
            >
              应用筛选
            </button>
            <button
              class="secondary-button compact-button"
              type="button"
              :disabled="
                !environmentNameFilter &&
                !environmentStatusFilter &&
                !environmentSummaryFilter
              "
              @click="clearEnvironmentFilters"
            >
              清除
            </button>
          </div>
        </div>
        <p
          v-if="confirmedSummaryQuery"
          class="source-state"
          data-testid="resource-summary-query-applied"
        >
          容量排序已应用。
          <template v-if="confirmedSummaryQuery.summary_state">
            摘要筛选已应用：{{
              availabilitySummaryStateLabels[
                confirmedSummaryQuery.summary_state
              ]
            }}。
          </template>
        </p>
        <p
          class="source-state resource-page-summary"
          data-testid="resource-page-summary"
        >
          当前页显示 {{ environmentPageStart }}–{{ environmentPageEnd }}，共
          {{ displayedEnvironmentTotal }} 个结果；第
          {{ environmentPageNumber }} /
          {{ environmentPageCount }} 页。页面获取时间：{{
            formatLocalTime(environmentFetchedAt)
          }}
        </p>
        <StatePanel
          v-if="!displayedEnvironments.length"
          title="暂无远程环境"
          :message="
            appliedEnvironmentName ||
            appliedEnvironmentStatus ||
            confirmedSummaryQuery?.summary_state
              ? '没有符合筛选条件的环境，请调整筛选后重试。'
              : '请先在医院详情中创建远程环境。'
          "
        />
        <div v-else class="resource-checklist-list">
          <article
            v-for="environment in displayedEnvironments"
            :key="environment.id"
            class="resource-checklist-card"
            data-testid="resource-card"
          >
            <div class="card-topline">
              <div>
                <strong>{{ environment.name }}</strong>
                <small class="muted resource-meta">
                  <EnvironmentTypeBadge :type="environment.environment_type" />
                  ·
                  {{
                    environment.workspace_policy === 'POOL'
                      ? '共享池'
                      : '专属环境'
                  }}
                  ·
                  {{
                    environmentStatusLabels[environment.status] ?? '状态待确认'
                  }}
                </small>
              </div>
              <span
                :class="[
                  'status-pill',
                  statusTone(environment.availability_summary?.state ?? environmentStatusCategory(environment)),
                ]"
              >
                {{
                  environment.availability_summary
                    ? availabilitySummaryLabel(environment.availability_summary)
                    : environmentStatusCategoryLabel(environment)
                }}
              </span>
            </div>
            <p
              v-if="environment.requestable === false"
              class="muted resource-availability-hint"
            >
              暂不可申请；
              {{ availabilitySummaryLabel(environment.availability_summary) }}；
              {{ environmentPrimaryReason(environment) }}
            </p>
            <dl class="resource-summary-grid">
              <div>
                <dt>可用性摘要</dt>
                <dd
                  :data-testid="
                    environment.availability_summary
                      ? 'availability-summary'
                      : 'availability-summary-missing'
                  "
                >
                  {{
                    availabilitySummaryDetail(environment.availability_summary)
                  }}
                </dd>
              </div>
              <div>
                <dt>主要原因</dt>
                <dd>{{ environmentPrimaryReason(environment) }}</dd>
              </div>
            </dl>
            <details
              v-if="failedChecks(environment).length"
              class="resource-details"
            >
              <summary>
                失败检查（{{ failedChecks(environment).length }}）
              </summary>
              <ul class="resource-checklist">
                <li
                  v-for="check in failedChecks(environment)"
                  :key="check.key"
                  class="check-fail"
                >
                  <span>!</span>
                  <span>{{ resourceCheckLabel(check.key) }}</span>
                  <small>{{ resourceReasonLabel(check.reason_code) }}</small>
                </li>
              </ul>
            </details>
            <details
              v-if="passedChecks(environment).length"
              class="resource-details"
            >
              <summary>
                已通过检查（{{ passedChecks(environment).length }}）
              </summary>
              <ul class="resource-checklist">
                <li
                  v-for="check in passedChecks(environment)"
                  :key="check.key"
                  class="check-pass"
                >
                  <span>✓</span>
                  <span>{{ resourceCheckLabel(check.key) }}</span>
                  <small>{{ resourceReasonLabel(check.reason_code) }}</small>
                </li>
              </ul>
            </details>
            <details
              v-if="environment.evaluation?.members.length"
              class="resource-details"
            >
              <summary>
                工作空间成员（{{ environment.evaluation.member_count }}）
              </summary>
              <ul class="resource-checklist-members">
                <li
                  v-for="member in environment.evaluation.members"
                  :key="member.instance_id"
                  :class="member.safe ? 'check-pass' : 'check-fail'"
                >
                  <span>{{ member.safe ? '✓' : '!' }}</span>
                  <span>
                    {{ member.workspace_name || '工作空间名称未设置' }}
                    <small class="muted">{{
                      member.safe ? '可用成员' : '已排除成员'
                    }}</small>
                  </span>
                  <small>{{ member.safe ? '可用' : '暂不可用' }}</small>
                </li>
              </ul>
            </details>
            <details class="resource-details resource-diagnostics">
              <summary>管理员诊断详情</summary>
              <p class="muted">诊断码仅供管理员排查，不能替代安全处理入口。</p>
              <ul class="resource-checklist">
                <li
                  v-for="code in environment.evaluation?.reason_codes ?? []"
                  :key="code"
                >
                  <span class="status-code">{{ code }}</span>
                  <span>{{ resourceReasonLabel(code) }}</span>
                </li>
              </ul>
              <ul
                v-if="environment.evaluation?.members.length"
                class="resource-checklist-members"
              >
                <li
                  v-for="member in environment.evaluation.members"
                  :key="'diagnostic-' + member.instance_id"
                >
                  <span class="status-code">{{ member.instance_id }}</span>
                  <span>
                    {{ member.reason_codes.join('、') || 'READY' }} ·
                    {{
                      member.reason_codes.map(resourceReasonLabel).join('、') ||
                      '检查通过'
                    }}
                  </span>
                </li>
              </ul>
            </details>
            <p v-if="!environment.evaluation" class="muted">
              服务端尚未返回配置检查清单。
            </p>
            <div class="resource-card-actions">
              <button
                class="secondary-button compact-button"
                type="button"
                @click="
                  environment.hospital_id &&
                  navigate({ name: 'hospital', id: environment.hospital_id })
                "
              >
                查看医院
              </button>
            </div>
          </article>
        </div>
        <nav
          v-if="environmentPageCount > 1"
          class="pagination"
          aria-label="环境列表分页"
          data-testid="resource-pagination"
        >
          <span>服务端分页，每页 {{ environmentPageSize }} 个</span>
          <div>
            <button
              class="secondary-button compact-button"
              type="button"
              :disabled="environmentOffset === 0 || requestInFlight"
              @click="
                goEnvironmentPage(environmentOffset - environmentPageSize)
              "
            >
              上一页
            </button>
            <button
              class="secondary-button compact-button"
              type="button"
              :disabled="
                environmentOffset >= environmentLastOffset || requestInFlight
              "
              @click="
                goEnvironmentPage(environmentOffset + environmentPageSize)
              "
            >
              下一页
            </button>
          </div>
        </nav>
      </section>

      <section
        v-if="
          showLegacyResources &&
          (!hospitalResourceAction ||
            hospitalResourceAction.kind === 'pool' ||
            focusedPoolCreationPending) &&
          !focusedResourceNeedsReadback
        "
        class="panel"
        aria-labelledby="pool-list-title"
      >
        <div class="panel-heading">
          <div>
            <h2 id="pool-list-title">共享池</h2>
            <p class="muted">
              新池默认停用；只有存在已复核池内实例时才允许启用。
            </p>
          </div>
          <span class="source-state">{{ displayedPools.length }} 个</span>
        </div>
        <StatePanel
          v-if="!displayedPools.length"
          :title="poolsLoaded ? '暂无共享池' : '共享池列表待确认'"
          :message="
            poolsLoaded ? '请先创建一个停用的共享池。' : '请刷新列表后再核对。'
          "
        />
        <div v-else class="table-wrap">
          <table class="data-table responsive-table" role="table">
            <thead>
              <tr>
                <th scope="col">名称</th>
                <th scope="col">状态</th>
                <th scope="col">池内实例</th>
                <th scope="col">可复用实例</th>
                <th scope="col">兼容性</th>
                <th scope="col">操作</th>
              </tr>
            </thead>
            <tbody>
              <tr
                v-for="pool in displayedPools"
                :key="pool.id"
                :data-context-resource-id="
                  hospitalResourceAction?.kind === 'pool' ? pool.id : undefined
                "
                :tabindex="
                  hospitalResourceAction?.kind === 'pool' ? -1 : undefined
                "
              >
                <th scope="row">{{ pool.name }}</th>
                <td data-label="状态">
                  <span
                    :class="[
                      'status-pill',
                      statusTone(pool.enabled ? 'ENABLED' : 'DISABLED'),
                    ]"
                    >{{ pool.enabled ? '启用' : '停用' }}</span
                  >
                </td>
                <td data-label="池内实例" class="table-numeric">{{ pool.member_count }}</td>
                <td data-label="可复用" class="table-numeric">{{ pool.ready_member_count }}</td>
                <td data-label="兼容性">
                  {{ pool.compatibility_configured ? '已配置' : '未配置' }}
                </td>
                <td data-label="操作">
                  <button
                    v-if="focusedPoolCreationPending"
                    class="secondary-button compact-button"
                    type="button"
                    :disabled="requestInFlight || Boolean(errorMessage)"
                    @click="selectPoolFromReadback(pool)"
                  >
                    选用现有共享池
                  </button>
                  <template v-else>
                    <button
                      v-if="
                        !pool.compatibility_configured &&
                        pool.member_count === 0
                      "
                      class="secondary-button compact-button"
                      type="button"
                      :disabled="
                        requestInFlight ||
                        poolSubmitting ||
                        pendingPoolReadbacks.has(pool.id)
                      "
                      @click="openPoolFillDialog(pool)"
                    >
                      补填兼容性
                    </button>
                    <button
                      v-if="pool.compatibility_configured"
                      class="secondary-button compact-button"
                      type="button"
                      :disabled="requestInFlight || instanceSubmitting"
                      @click="openRegistrationChoices({ poolId: pool.id })"
                    >
                      {{ pool.member_count === 0 ? '登记首台 VM' : '登记 VM' }}
                    </button>
                    <button
                      class="secondary-button compact-button"
                      type="button"
                      :disabled="
                        requestInFlight || pendingPoolReadbacks.has(pool.id)
                      "
                      @click="togglePool(pool)"
                    >
                      {{ pool.enabled ? '停用' : '启用' }}
                    </button>
                    <template v-if="pendingPoolReadbacks.has(pool.id)">
                      <span class="muted" role="status">
                        {{
                          pendingPoolReadbacks.get(pool.id)?.kind ===
                          'compatibility'
                            ? '共享池兼容性更新结果待确认'
                            : '共享池状态更新结果待确认'
                        }}
                      </span>
                      <button
                        class="secondary-button compact-button"
                        type="button"
                        :disabled="requestInFlight"
                        @click="load(true)"
                      >
                        核对结果
                      </button>
                    </template>
                  </template>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </section>

      <section
        v-if="
          (!hospitalResourceAction ||
            hospitalResourceAction.kind === 'pool' ||
            hospitalResourceAction.kind === 'instance') &&
          !focusedResourceNeedsReadback
        "
        class="panel"
        aria-labelledby="instance-list-title"
      >
        <div class="panel-heading">
          <div>
            <h2 id="instance-list-title">
              {{
                assetInventoryEnabled && !hospitalResourceAction
                  ? 'Windows 资产'
                  : '工作空间实例'
              }}
            </h2>
            <p class="muted">{{ inventoryPage
              ? '待复用确认的资产暂不可申请。'
              : '池内实例必须完成复用复核后才会再次进入分配候选。' }}</p>
          </div>
          <span class="source-state">{{ displayedInstances.length }} 个{{
            inventoryPage && displayedInstances.length !== instances.length
              ? ` / 共 ${instances.length} 个`
              : ''
          }}</span>
        </div>
        <form
          v-if="inventoryPage && instances.length"
          class="toolbar asset-filters"
          aria-label="资产筛选"
          @submit.prevent
        >
          <div class="control-grid">
            <label class="control-field">
              <span>资产名称或 VM 编号</span>
              <input
                v-model="assetFilters.query"
                type="search"
                data-testid="asset-inventory-search"
                placeholder="例如 VM 112"
              />
            </label>
            <label class="control-field">
              <span>资产状态</span>
              <select
                v-model="assetFilters.status"
                data-testid="asset-inventory-status"
              >
                <option value="">全部状态</option>
                <option
                  v-for="(label, status) in instanceStatusLabels"
                  :key="status"
                  :value="status"
                >
                  {{ label }}
                </option>
              </select>
            </label>
            <label class="control-field">
              <span>分配状态</span>
              <select
                v-model="assetFilters.assignment"
                data-testid="asset-inventory-assignment"
              >
                <option value="">不限</option>
                <option value="assigned">已分配</option>
                <option value="unassigned">未分配</option>
              </select>
            </label>
            <label class="control-field">
              <span>运行与占用</span>
              <select v-model="assetFilters.activity" data-testid="asset-activity-filter">
                <option value="">全部</option>
                <option value="occupied">有租约</option>
                <option value="idle">已释放闲置</option>
                <option value="wakeable">可唤醒</option>
                <option value="shutdown">待自动关机</option>
                <option value="unavailable">已分配但不可申请</option>
                <option value="power">自动启停异常</option>
                <option value="network">资产网络异常</option>
              </select>
            </label>
            <label class="control-field">
              <span>复用状态</span>
              <select
                v-model="assetFilters.reuse"
                data-testid="asset-inventory-reuse"
              >
                <option value="">不限</option>
                <option
                  v-for="(label, status) in reuseLabels"
                  :key="status"
                  :value="status"
                >
                  {{ label }}
                </option>
              </select>
            </label>
          </div>
          <div class="filter-actions asset-filter-actions">
            <button
              class="secondary-button compact-button"
              type="button"
              data-testid="asset-inventory-clear"
              @click="Object.assign(assetFilters, emptyAssetFilters)"
            >
              清除筛选
            </button>
          </div>
        </form>
        <StatePanel
          v-if="!displayedInstances.length"
          :title="
            poolMembersNeedReadback
              ? '池内实例待确认'
              : assetInventoryEnabled && !hospitalResourceAction
                ? instances.length ? '没有符合筛选条件的资产' : '暂无 Windows 资产'
                : '暂无工作空间实例'
          "
          :message="
            poolMembersNeedReadback
              ? '共享池已有成员记录。请刷新列表后核对实例。'
              : assetInventoryEnabled && !hospitalResourceAction
                ? instances.length ? '请调整筛选条件。' : '登记资产后，可在医院远程配置中选择。'
                : '请先创建或绑定一个工作空间资源。'
          "
        />
        <div v-else class="table-wrap">
          <p v-if="poolMembersNeedReadback" class="muted" role="status">
            这里只展示已读回的实例，其他成员暂待确认。
          </p>
          <table class="data-table responsive-table" role="table">
            <thead>
              <tr>
                <th>名称</th>
                <th>{{ inventoryPage ? '关联环境' : '归属' }}</th>
                <th>状态</th>
                <th v-if="inventoryPage">占用与最近使用</th>
                <th>复用状态</th>
                <th>Proxmox</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              <tr
                v-for="instance in displayedInstances"
                :key="instance.id"
                :data-windows-asset-id="inventoryPage ? instance.id : undefined"
                :data-context-resource-id="
                  hospitalResourceAction?.kind === 'instance'
                    ? instance.id
                    : undefined
                "
                :tabindex="
                  inventoryPage || hospitalResourceAction?.kind === 'instance' ? -1 : undefined
                "
              >
                <td data-label="名称">
                  <button
                    v-if="inventoryPage"
                    class="link-button asset-name-link"
                    type="button"
                    data-testid="asset-inventory-detail"
                    aria-haspopup="dialog"
                    @click="openAssetDetail(instance, $event)"
                  >{{ instance.vm_name }}</button>
                  <template v-else>{{ instance.vm_name }}</template>
                  <small v-if="inventoryPage && Number.isInteger(instance.proxmox_vm_id)" class="muted asset-vm-id">
                    VM {{ instance.proxmox_vm_id }}
                  </small>
                </td>
                <td :data-label="inventoryPage ? '关联环境' : '归属'">
                  <template v-if="inventoryPage">
                    <button
                      v-if="instance.linked_environment_ids?.length"
                      class="secondary-button compact-button"
                      type="button"
                      data-testid="asset-linked-environments"
                      :aria-label="`${instance.vm_name}的关联环境，${assetLinkLabel(instance)}`"
                      aria-haspopup="dialog"
                      @click="openAssetDetail(instance, $event)"
                    >{{ assetLinkLabel(instance) }}</button>
                    <template v-else>{{ assetLinkLabel(instance) }}</template>
                  </template>
                  <template v-else>{{ instance.assignment_type === 'POOL'
                    ? poolLabel(instance.pool_id)
                    : environmentLabel(instance.dedicated_environment_id) }}</template>
                </td>
                <td data-label="状态">
                  <template v-if="inventoryPage && hasConnectionUpdate(instance.activity)">
                    <span class="status-pill status-configuring">
                      {{ connectionUpdateLabels[instance.activity.connection_update_status] }}
                    </span>
                    <small class="muted resource-observed-at">
                      {{ connectionUpdateMessage(instance.activity) }}
                    </small>
                  </template>
                  <span
                    v-else
                    :class="['status-pill', statusTone(instance.status)]"
                  >
                    {{
                      inventoryPage && instance.status === 'AVAILABLE' && instance.activity?.unavailable
                        ? '暂不可申请' : instanceStatusLabels[instance.status] ?? '状态待确认'
                    }}
                  </span>
                  <small v-if="inventoryPage && instance.activity?.unavailable && !hasConnectionUpdate(instance.activity)" class="asset-activity-warning">
                    {{ instance.activity.unavailable_reason ? resourceReasonLabel(instance.activity.unavailable_reason) : '暂不可申请' }}
                  </small>
                </td>
                <td v-if="inventoryPage" data-label="占用与最近使用">
                  <template v-if="instance.activity">
                    <template v-if="instance.activity.occupied">
                      <strong>{{ instance.activity.occupant_name || '占用人待确认' }}</strong>
                      <small class="muted resource-observed-at">
                        {{ instance.activity.expected_release_at ? `预计释放 ${formatDate(instance.activity.expected_release_at)}` : '正在释放，时间待确认' }}
                      </small>
                    </template>
                    <template v-else>
                      {{ instance.activity.idle_since ? activityTime(instance.activity, instance.activity.idle_since, false) : '无当前租约' }}
                      <small class="muted resource-observed-at">最近使用 {{ formatDate(instance.activity.last_used_at) }}</small>
                    </template>
                  </template>
                  <span v-else class="muted">占用待确认</span>
                </td>
                <td data-label="复用状态">
                  <span
                    :class="[
                      'status-pill',
                      instance.reuse_status === 'READY'
                        ? 'tone-success'
                        : instance.reuse_status === 'BLOCKED'
                          ? 'audit-failure'
                          : 'status-configuring',
                    ]"
                    >{{
                      isUnassignedAsset(instance) && instance.reuse_status !== 'READY'
                        ? '分配后复核'
                        : reuseLabels[instance.reuse_status]
                    }}</span
                  >
                </td>
                <td data-label="运行观测">
                  <span>{{ inventoryPage ? assetObservationLabel(instance) : proxmoxStatusLabel(instance.proxmox_status) }}</span>
                  <button
                    v-if="inventoryPage && instance.activity?.power_issue"
                    type="button"
                    class="link-button asset-activity-warning"
                    @click="openAssetDetail(instance, $event)"
                  >{{ powerLabel(instance.activity) }} · 查看</button>
                  <small v-else-if="inventoryPage && instance.activity && powerLabel(instance.activity)" class="resource-observed-at">
                    {{ powerLabel(instance.activity) }}
                  </small>
                  <small v-if="!inventoryPage && instance.proxmox_status" class="status-code">{{
                    instance.proxmox_status
                  }}</small>
                  <small class="muted resource-observed-at">
                    PVE观测：{{ formatDate(instance.proxmox_last_synced_at) }}
                  </small>
                  <template v-if="isAdmin && inventoryPage && instance.network">
                    <button
                      type="button"
                      class="link-button resource-observed-at"
                      :class="{ 'asset-activity-warning': networkIssue(instance.network) }"
                      @click="openAssetDetail(instance, $event)"
                    >{{ instance.network.mode === 'AUTO' ? '自动 · ' : '' }}{{ networkLabel(instance.network) }}</button>
                    <small v-if="instance.network.ipv4" class="muted resource-observed-at">{{ addressLabel(instance.network) }}</small>
                  </template>
                </td>
                <td class="actions-cell" data-label="操作">
                  <button
                    v-if="isAdmin && inventoryPage && api.listAssetOperations && hasConnectionUpdate(instance.activity)"
                    class="secondary-button compact-button"
                    type="button"
                    data-testid="check-connection-operation"
                    @click="showAssetOperations(instance)"
                  >查看操作记录</button>
                  <button
                    v-else-if="isAdmin && inventoryPage && api.getAssetConnection"
                    class="secondary-button compact-button"
                    type="button"
                    data-testid="edit-asset-connection"
                    :disabled="requestInFlight || instanceSubmitting || hasConnectionUpdate(instance.activity)"
                    @click="onboardingWizard?.openUpdateWizard(instance)"
                  >编辑连接</button>
                  <button
                    v-if="
                      !hospitalResourceAction &&
                      (!isUnassignedAsset(instance) || (inventoryPage && api.getVmPowerAsset))
                    "
                    class="secondary-button compact-button"
                    type="button"
                    :disabled="requestInFlight || hasConnectionUpdate(instance.activity)"
                    @click="openInstanceDialog(instance, $event)"
                  >
                    {{ inventoryPage && api.getAssetConnection ? '资产设置' : '编辑' }}
                  </button>
                  <details v-if="!inventoryPage && !hospitalResourceAction" class="asset-row-more">
                    <summary class="secondary-button compact-button">更多</summary>
                    <div class="asset-row-more-actions">
                      <button
                        v-if="!isUnassignedAsset(instance)"
                        class="secondary-button compact-button"
                        type="button"
                        :disabled="requestInFlight || instanceSubmitting"
                        @click="bindingDialog = { instance, tab: 'replace' }"
                      >更换已准备目标</button>
                      <button
                        class="secondary-button compact-button"
                        type="button"
                        @click="bindingDialog = { instance, tab: 'history' }"
                      >绑定历史</button>
                    </div>
                  </details>
                  <button
                    class="secondary-button compact-button"
                    type="button"
                    :disabled="
                      requestInFlight || refreshingInstanceId === instance.id
                    "
                    @click="refreshInstance(instance)"
                  >
                    {{
                      refreshingInstanceId === instance.id
                        ? '更新中…'
                        : '更新运行状态'
                    }}
                  </button>
                  <button
                    v-if="
                      !isUnassignedAsset(instance) &&
                      instance.reuse_status !== 'READY'
                    "
                    class="primary-button compact-button"
                    type="button"
                    :disabled="
                      requestInFlight ||
                      instanceSubmitting ||
                      hasConnectionUpdate(instance.activity) ||
                      pendingReuseReadbacks.has(instance.id)
                    "
                    @click="requestReuse(instance)"
                  >
                    {{
                      pendingReuseReadbacks.has(instance.id)
                        ? '复用复核结果待确认'
                        : '复用复核'
                    }}
                  </button>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </section>
    </template>

    <dialog
      v-if="inventoryAssetDetail"
      ref="assetDetailDialog"
      class="modal-card inventory-asset-detail"
      aria-labelledby="asset-detail-title"
      @cancel.prevent="closeAssetDetail()"
    >
      <header class="panel-heading">
        <h2 id="asset-detail-title">{{ inventoryAssetDetail.vm_name }}</h2>
        <button
          class="secondary-button compact-button"
          type="button"
          data-testid="close-asset-detail"
          @click="closeAssetDetail()"
        >关闭</button>
      </header>

      <dl class="asset-detail-summary">
        <div v-if="Number.isInteger(inventoryAssetDetail.proxmox_vm_id)">
          <dt>VM 编号</dt>
          <dd>{{ inventoryAssetDetail.proxmox_vm_id }}</dd>
        </div>
        <div>
          <dt>资产状态</dt>
          <template v-if="hasConnectionUpdate(inventoryAssetDetail.activity)">
            <dd>{{ connectionUpdateLabels[inventoryAssetDetail.activity.connection_update_status] }}</dd>
            <dd class="muted">{{ connectionUpdateMessage(inventoryAssetDetail.activity) }}</dd>
          </template>
          <dd v-else>{{ instanceStatusLabels[inventoryAssetDetail.status] ?? inventoryAssetDetail.status }}</dd>
        </div>
        <div>
          <dt>复用状态</dt>
          <dd>{{ isUnassignedAsset(inventoryAssetDetail) && inventoryAssetDetail.reuse_status !== 'READY'
            ? '分配后复核' : reuseLabels[inventoryAssetDetail.reuse_status] }}</dd>
          <dd v-if="inventoryAssetDetail.reuse_verified_at" class="muted">
            最近复核：{{ formatDate(inventoryAssetDetail.reuse_verified_at) }}
          </dd>
        </div>
        <div>
          <dt>PVE 观测</dt>
          <dd>{{ assetObservationLabel(inventoryAssetDetail) }}</dd>
          <dd class="muted">最近记录：{{ formatDate(inventoryAssetDetail.proxmox_last_synced_at) }}</dd>
        </div>
      </dl>

      <AssetNetworkStatus
        v-if="inventoryAssetDetail.network"
        :key="[user.id, inventoryAssetDetail.id, inventoryAssetDetail.proxmox_node, inventoryAssetDetail.proxmox_vm_id].join(':')"
        :asset-id="inventoryAssetDetail.id"
        :network="inventoryAssetDetail.network"
        :api="api"
        @checked="inventoryAssetDetail.network = $event"
      />
      <section class="asset-linked-environment-panel" aria-labelledby="asset-linked-environments-title">
        <h3 id="asset-linked-environments-title">关联环境</h3>
        <p v-if="!assetDetailEnvironmentIds.length" class="muted">{{ assetLinkLabel(inventoryAssetDetail) }}</p>
        <p v-else-if="assetEnvironmentState === 'loading'" role="status" class="muted">正在核对关联环境…</p>
        <template v-else>
          <ul v-if="assetEnvironmentOptions.length" class="asset-linked-environment-list">
            <li v-for="option in assetEnvironmentOptions" :key="option.id">
              <button
                class="link-button"
                type="button"
                data-testid="asset-linked-environment"
                @click="openLinkedEnvironment(option)"
              >{{ option.hospital_name ? `${option.hospital_name} / ` : '' }}{{ option.name }}</button>
              <span class="muted"> · {{ environmentStatusLabels[option.status] ?? '状态待确认' }}</span>
            </li>
          </ul>
          <div v-if="assetEnvironmentOptions.length < assetDetailEnvironmentIds.length" role="status" class="muted">
            <span>{{ assetEnvironmentState === 'error'
              ? '关联环境读取失败。'
              : assetEnvironmentOptions.length ? '部分关联环境暂未确认。' : '关联环境暂未确认。'
            }}</span>
            <button
              v-if="props.api.listRemoteEnvironmentOptions"
              class="link-button"
              type="button"
              @click="loadAssetEnvironmentLinks"
            >重新核对</button>
          </div>
        </template>
      </section>

      <div class="asset-detail-actions">
        <button
          v-if="api.listAssetOperations"
          class="secondary-button compact-button"
          type="button"
          data-testid="detail-asset-operations"
          @click="showAssetOperations(inventoryAssetDetail)"
        >该资产的操作记录</button>
        <button
          v-if="isAdmin && api.getAssetConnection"
          type="button"
          class="secondary-button compact-button"
          data-testid="edit-detail-connection"
          :disabled="requestInFlight || instanceSubmitting || hasConnectionUpdate(inventoryAssetDetail.activity)"
          @click="openAssetDetailAction('connection')"
        >编辑连接</button>
        <AssetPowerManagement
          v-if="api.getVmPowerAsset"
          :key="user.id + ':' + inventoryAssetDetail.id"
          :api="api"
          :asset-id="inventoryAssetDetail.id"
          :enabled="inventoryAssetDetail.vm_power_enabled"
          :revision="inventoryAssetDetail.vm_power_revision"
          :maintenance="inventoryAssetDetail.status === 'MAINTENANCE'"
          @saved="load(true)"
        />
        <button
          v-if="api.getVmSnapshots"
          type="button"
          class="secondary-button compact-button"
          :disabled="requestInFlight || hasConnectionUpdate(inventoryAssetDetail.activity)"
          @click="openAssetDetailAction('snapshots')"
        >磁盘快照</button>
        <button
          type="button"
          class="secondary-button compact-button"
          @click="openAssetDetailAction('history')"
        >绑定历史</button>
        <button
          v-if="!isUnassignedAsset(inventoryAssetDetail)"
          type="button"
          class="secondary-button compact-button"
          :disabled="requestInFlight || instanceSubmitting || hasConnectionUpdate(inventoryAssetDetail.activity)"
          @click="openAssetDetailAction('replace')"
        >更换已准备目标</button>
      </div>
    </dialog>

    <AssetSnapshotDialog
      v-if="snapshotAsset && isAdmin && inventoryPage"
      :key="user.id + ':' + snapshotAsset.id"
      :api="api"
      :asset-id="snapshotAsset.id"
      :asset-name="snapshotAsset.vm_name"
      :vm-id="snapshotAsset.proxmox_vm_id"
      :user-id="user.id"
      @close="snapshotAsset = null"
    />
    <WorkspaceRebindDialog
      v-if="bindingDialog"
      :api="api"
      :instance="bindingDialog.instance"
      :initial-tab="bindingDialog.tab"
      @close="bindingDialog = null"
      @updated="bindingUpdated"
    />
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
                  ? poolEditing
                    ? '补填共享池兼容性'
                    : '新建共享池'
                  : approvedRegistrationInventory
                    ? '使用已批准的 RDP 连接'
                    : instanceMode === 'edit'
                    ? inventoryPage ? '编辑 Windows 资产' : '编辑工作空间'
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
          <label v-if="!poolEditing" for="pool-name"
            >共享池名称<input
              id="pool-name"
              v-model="poolForm.name"
              required
              maxlength="255"
              :aria-describedby="fieldDescribedBy('pool.name')"
              :aria-invalid="fieldHasError('pool.name') ? 'true' : undefined"
            />
            <p
              v-if="fieldErrors['pool.name']"
              :id="fieldErrorId('pool.name')"
              class="field-error"
              role="alert"
            >
              {{ fieldErrors['pool.name'] }}
            </p></label
          >
          <label for="pool-compatibility"
            >兼容性配置（写入后不回显）<input
              id="pool-compatibility"
              v-model="poolForm.compatibility_key"
              type="password"
              required
              autocomplete="off"
              :aria-describedby="fieldDescribedBy('pool.compatibility_key')"
              :aria-invalid="
                fieldHasError('pool.compatibility_key') ? 'true' : undefined
              "
            />
            <p
              v-if="fieldErrors['pool.compatibility_key']"
              :id="fieldErrorId('pool.compatibility_key')"
              class="field-error"
              role="alert"
            >
              {{ fieldErrors['pool.compatibility_key'] }}
            </p></label
          >
          <p class="muted">
            {{
              poolEditing
                ? '仅可为尚未配置且没有池内成员的旧池补填。保存后可登记首台 VM。'
                : '创建后默认停用，池内实例绑定后兼容性配置不可修改。'
            }}
          </p>
          <p
            v-if="modalError"
            id="resource-modal-error"
            class="form-error"
            role="alert"
          >
            {{ modalError }}
          </p>
          <div class="form-actions">
            <button
              v-if="poolEditing && pendingPoolReadbacks.has(poolEditing.id)"
              class="secondary-button"
              type="button"
              :disabled="poolSubmitting || requestInFlight"
              @click="checkPoolFillReadback"
            >
              核对结果
            </button>
            <button
              class="secondary-button"
              type="button"
              :disabled="poolSubmitting"
              @click="handleCloseModal"
            >
              {{
                focusedPoolCreationPending ? '核对共享池列表' : '取消'
              }}</button
            ><button
              class="primary-button"
              type="submit"
              :disabled="poolSubmitting || writeUnconfirmed"
            >
              {{
                poolSubmitting ? '保存中…' : poolEditing ? '保存配置' : '创建'
              }}
            </button>
          </div>
        </form>
        <form v-else-if="instanceMode" @submit.prevent="submitInstance">
          <section v-if="instanceMode === 'create'" aria-label="受控资源选择">
            <div class="resource-form-grid">
              <label for="registration-vm"
                >来源虚拟机
                <select
                  id="registration-vm"
                  v-model="registrationVmMarker"
                  data-testid="registration-vm"
                  :disabled="instanceFormLocked || registrationLoading"
                  @change="selectRegistrationVm"
                >
                  <option value="">请选择发现的虚拟机</option>
                  <option
                    v-for="vm in registrationVms"
                    :key="vm.selection_marker"
                    :value="vm.selection_marker"
                  >
                    {{ vm.name }} · {{ vm.node }} / {{ vm.vm_id }} ·
                    {{ vm.status }}
                  </option>
                </select>
              </label>
              <label for="registration-rdp"
                >已批准的 RDP 目标
                <select
                  id="registration-rdp"
                  v-model="instanceForm.guacamole_connection_id"
                  data-testid="registration-rdp"
                  :disabled="
                    instanceFormLocked || !registrationRdpOptions.length
                  "
                >
                  <option value="">请选择受控连接</option>
                  <option
                    v-for="option in registrationRdpOptions"
                    :key="option.connection_id"
                    :value="option.connection_id"
                  >
                    {{ option.display_label }} ·
                    {{ option.compatibility_marker }}
                  </option>
                </select>
              </label>
            </div>
            <button
              type="button"
              class="secondary-button"
              :disabled="registrationLoading || instanceFormLocked"
              @click="loadRegistrationVms(0)"
            >
              刷新来源
            </button>
            <button
              v-if="registrationVms.length < registrationVmTotal"
              type="button"
              class="secondary-button"
              :disabled="registrationLoading || instanceFormLocked"
              @click="loadRegistrationVms(registrationVms.length)"
            >
              加载更多虚拟机
            </button>
            <p v-if="registrationLoading" role="status">正在读取来源…</p>
            <div v-if="registrationReadbackPending" class="form-actions">
              <span role="status">当前虚拟机的登记结果待确认。</span>
              <button
                class="secondary-button"
                type="button"
                :disabled="instanceSubmitting || requestInFlight"
                @click="checkRegistrationReadback"
              >
                核对结果
              </button>
            </div>
            <p
              v-else-if="!registrationVms.length && !registrationError"
              class="muted"
            >
              当前 Token 未观察到可登记虚拟机，不代表资源已删除。
            </p>
            <p v-if="registrationError" role="alert">
              {{ registrationError }}
            </p>
            <p class="muted">
              新登记保存为维护状态；保存不代表真实 RDP 连接已验证。
            </p>
          </section>
          <p v-else class="muted">资源身份和归属只读；换绑需后续专用流程。</p>
          <p
            v-if="instanceDetailLoading"
            class="muted"
            data-testid="instance-detail-loading"
            role="status"
          >
            正在读取工作空间实际登记值，表单暂不可编辑。
          </p>
          <label for="instance-vm-name"
            >工作空间名称<input
              id="instance-vm-name"
              v-model="instanceForm.vm_name"
              :readonly="instanceMode === 'create'"
              required
              maxlength="255"
              :disabled="instanceFormLocked"
              :aria-describedby="fieldDescribedBy('instance.vm_name')"
              :aria-invalid="
                fieldHasError('instance.vm_name') ? 'true' : undefined
              "
            />
            <p
              v-if="fieldErrors['instance.vm_name']"
              :id="fieldErrorId('instance.vm_name')"
              class="field-error"
              role="alert"
            >
              {{ fieldErrors['instance.vm_name'] }}
            </p></label
          >
          <AssetPowerPreference
            v-if="api.getVmPowerAsset && (instanceMode === 'create' || (!api.getVmCapacity && typeof selectedInstance?.vm_power_enabled === 'boolean'))"
            v-model="instanceForm.powerEnabled"
            :disabled="instanceFormLocked || !instanceDetailReady"
          />
          <p v-else-if="api.getVmCapacity && instanceMode === 'edit'" class="muted full-width">
            请在「Windows 资产」点击资产名称，展开「电源管理」设置自动启停、常开或手动管理。
          </p>
          <label for="instance-status"
            >状态<select
              id="instance-status"
              v-model="instanceForm.status"
              data-testid="instance-status"
              :disabled="
                instanceFormLocked ||
                instanceMode === 'create' ||
                (instanceMode === 'edit' && !statusCanBeEdited())
              "
              :aria-describedby="fieldDescribedBy('instance.status')"
              :aria-invalid="
                fieldHasError('instance.status') ? 'true' : undefined
              "
            >
              <option
                v-for="status in instanceStatusesForForm"
                :key="status"
                :value="status"
                :disabled="unassignedInventoryAsset && status === 'AVAILABLE'"
              >
                {{ instanceStatusLabels[status] }}
              </option>
            </select>
            <span v-if="unassignedInventoryAsset" class="muted">
              资产尚未分配。请在医院的远程环境中选择该资产，保存并启用后才能申请。
            </span>
            <span
              v-if="instanceMode === 'edit' && !statusCanBeEdited()"
              class="muted"
              >当前仍有活动租约或会话，只能由生命周期流程修改状态。</span
            >
            <p
              v-if="fieldErrors['instance.status']"
              :id="fieldErrorId('instance.status')"
              class="field-error"
              role="alert"
            >
              {{ fieldErrors['instance.status'] }}
            </p></label
          >
          <label v-if="!approvedRegistrationInventory && !(inventoryPage && instanceMode === 'edit')" for="instance-assignment-type"
            >归属类型<select
              id="instance-assignment-type"
              :value="instanceForm.pool_id ? 'POOL' : 'DEDICATED'"
              :disabled="
                instanceFormLocked ||
                instanceMode === 'edit' ||
                Boolean(contextualRegistration)
              "
              :aria-describedby="fieldDescribedBy('instance.assignment_type')"
              :aria-invalid="
                fieldHasError('instance.assignment_type') ? 'true' : undefined
              "
              @change="changeAssignment"
            >
              <option value="POOL">共享池</option>
              <option value="DEDICATED">专属环境</option>
              >
            </select>
            <p
              v-if="fieldErrors['instance.assignment_type']"
              :id="fieldErrorId('instance.assignment_type')"
              class="field-error"
              role="alert"
            >
              {{ fieldErrors['instance.assignment_type'] }}
            </p></label
          >
          <label v-if="instanceForm.pool_id && !approvedRegistrationInventory && !(inventoryPage && instanceMode === 'edit')" for="instance-pool"
            >共享池<select
              id="instance-pool"
              v-model="instanceForm.pool_id"
              required
              :disabled="
                instanceFormLocked ||
                instanceMode === 'edit' ||
                Boolean(contextualRegistration)
              "
              :aria-describedby="fieldDescribedBy('instance.pool_id')"
              :aria-invalid="
                fieldHasError('instance.pool_id') ? 'true' : undefined
              "
            >
              <option value="" disabled>请选择共享池</option>
              <option
                v-for="pool in pools"
                :key="pool.id"
                :value="pool.id"
                :disabled="
                  instanceMode === 'create' && !pool.compatibility_configured
                "
              >
                {{ pool.name
                }}{{
                  !pool.compatibility_configured
                    ? '（待补填）'
                    : !pool.enabled
                      ? '（待启用）'
                      : ''
                }}
              </option>
              >
            </select>
            <p
              v-if="fieldErrors['instance.pool_id']"
              :id="fieldErrorId('instance.pool_id')"
              class="field-error"
              role="alert"
            >
              {{ fieldErrors['instance.pool_id'] }}
            </p></label
          >
          <label v-else-if="!instanceForm.pool_id && !approvedRegistrationInventory && !(inventoryPage && instanceMode === 'edit')" for="instance-environment"
            >专属环境<select
              id="instance-environment"
              v-model="instanceForm.dedicated_environment_id"
              required
              data-testid="instance-environment"
              :disabled="
                instanceFormLocked ||
                instanceMode === 'edit' ||
                Boolean(contextualRegistration) ||
                environmentOptionLoading ||
                environmentOptionLookupLoading
              "
              :aria-describedby="
                fieldDescribedBy('instance.dedicated_environment_id')
              "
              :aria-invalid="
                fieldHasError('instance.dedicated_environment_id')
                  ? 'true'
                  : undefined
              "
            >
              <option value="" disabled>请选择环境</option>
              <option
                v-if="selectedEnvironmentOptionIsMissing()"
                :value="instanceForm.dedicated_environment_id"
              >
                {{ environmentLabel(instanceForm.dedicated_environment_id) }}
              </option>
              <option
                v-for="environment in environmentOptions"
                :key="environment.id"
                :value="environment.id"
              >
                {{ environment.name }}
              </option>
            </select>
            <div
              class="resource-option-toolbar"
              data-testid="environment-option-controls"
            >
              <input
                v-model="environmentOptionName"
                type="search"
                autocomplete="off"
                placeholder="搜索环境选项"
                :disabled="instanceFormLocked"
                data-testid="environment-option-search"
                @keyup.enter="applyEnvironmentOptionSearch"
              />
              <button
                class="secondary-button compact-button"
                type="button"
                :disabled="instanceFormLocked || environmentOptionLoading"
                data-testid="environment-option-search-submit"
                @click="applyEnvironmentOptionSearch"
              >
                搜索
              </button>
            </div>
            <p v-if="environmentOptionLoading" class="muted" role="status">
              正在读取环境选项…
            </p>
            <p
              v-else-if="environmentOptionLookupLoading"
              class="muted"
              role="status"
            >
              正在读取原绑定环境…
            </p>
            <p
              v-if="environmentOptionError"
              class="form-error"
              role="alert"
              data-testid="environment-option-error"
            >
              {{ environmentOptionError }}
              <button
                class="secondary-button compact-button"
                type="button"
                :disabled="instanceFormLocked && !optionAccessBlocked"
                data-testid="retry-environment-options"
                @click="retryEnvironmentOptions"
              >
                重试
              </button>
            </p>
            <button
              v-else-if="
                selectedEnvironmentOptionIsMissing() &&
                instanceForm.dedicated_environment_id
              "
              class="secondary-button compact-button"
              type="button"
              :disabled="instanceFormLocked && !optionAccessBlocked"
              data-testid="retry-environment-options"
              @click="retryEnvironmentOptions"
            >
              重试读取原绑定环境
            </button>
            <nav
              v-if="environmentOptionPageCount > 1"
              class="pagination"
              aria-label="环境选项分页"
              data-testid="environment-option-pagination"
            >
              <span
                >第 {{ environmentOptionPageNumber }} /
                {{ environmentOptionPageCount }} 页</span
              >
              <div>
                <button
                  class="secondary-button compact-button"
                  type="button"
                  :disabled="
                    environmentOptionOffset === 0 || environmentOptionLoading
                  "
                  @click="
                    goEnvironmentOptionPage(
                      environmentOptionOffset - environmentOptionPageSize,
                    )
                  "
                >
                  上一页
                </button>
                <button
                  class="secondary-button compact-button"
                  type="button"
                  :disabled="
                    environmentOptionOffset >= environmentOptionLastOffset ||
                    environmentOptionLoading
                  "
                  @click="
                    goEnvironmentOptionPage(
                      environmentOptionOffset + environmentOptionPageSize,
                    )
                  "
                >
                  下一页
                </button>
              </div>
            </nav>
            <p
              v-if="fieldErrors['instance.dedicated_environment_id']"
              :id="fieldErrorId('instance.dedicated_environment_id')"
              class="field-error"
              role="alert"
            >
              {{ fieldErrors['instance.dedicated_environment_id'] }}
            </p></label
          >
          <label
            v-if="
              instanceMode === 'create' &&
              !approvedRegistrationInventory &&
              instanceForm.pool_id &&
              pools.find((pool) => pool.id === instanceForm.pool_id)
                ?.pool_config_version
            "
            class="checkbox-label full-width"
            for="instance-pool-ready"
          >
            <input
              id="instance-pool-ready"
              v-model="instanceForm.poolReadyConfirmed"
              type="checkbox"
              data-testid="instance-pool-ready"
              :disabled="instanceFormLocked"
            />
            我确认这台 VM 已按共享池的客户端、驱动和清理要求准备好
          </label>
          <p
            v-if="fieldErrors['instance.poolReadyConfirmed']"
            class="field-error"
            role="alert"
          >
            {{ fieldErrors['instance.poolReadyConfirmed'] }}
          </p>
          <section
            v-if="
              instanceMode === 'edit' && selectedInstance && instanceDetailReady
            "
            class="panel instance-readback"
            data-testid="instance-readback"
            aria-labelledby="instance-readback-title"
          >
            <h3 id="instance-readback-title">当前登记值</h3>
            <dl class="instance-readback-grid">
              <div>
                <dt>Proxmox 节点</dt>
                <dd>{{ selectedInstance.proxmox_node }}</dd>
              </div>
              <div>
                <dt>VM ID</dt>
                <dd>{{ selectedInstance.proxmox_vm_id }}</dd>
              </div>
              <div>
                <dt>VM 地址（辅助字段）</dt>
                <dd>{{ selectedInstance.vm_ip || '未登记' }}</dd>
              </div>
              <div>
                <dt>Guacamole 连接标识</dt>
                <dd>
                  {{ selectedInstance.guacamole_connection_id || '未登记' }}
                </dd>
              </div>
              <div v-if="selectedInstance.assignment_type === 'POOL' && !editingInventoryAsset">
                <dt>兼容性标识</dt>
                <dd>
                  {{ selectedInstance.compatibility_key || '未配置' }} ·
                  {{ selectedInstance.compatibility_marker }}
                </dd>
              </div>
            </dl>
            <p class="muted">
              留空保持当前值；VM 地址仅作辅助登记，不作为 RDP 目标。Guacamole
              连接标识只指向受控映射。
            </p>
          </section>
          <label v-if="instanceForm.pool_id && !editingInventoryAsset" for="instance-compatibility"
            >兼容性标识（可选，留空保持不变）<input
              id="instance-compatibility"
              v-model="instanceForm.compatibility_key"
              type="password"
              autocomplete="off"
              :disabled="instanceFormLocked"
              :aria-describedby="fieldDescribedBy('instance.compatibility_key')"
              :aria-invalid="
                fieldHasError('instance.compatibility_key') ? 'true' : undefined
              "
            /><span v-if="instanceMode === 'edit'" class="muted">{{
              configuredHint(
                selectedInstance?.compatibility_configured,
                '兼容性标识',
              )
            }}</span>
            <p
              v-if="fieldErrors['instance.compatibility_key']"
              :id="fieldErrorId('instance.compatibility_key')"
              class="field-error"
              role="alert"
            >
              {{ fieldErrors['instance.compatibility_key'] }}
            </p></label
          >
          <div v-if="instanceMode === 'edit'" class="resource-form-grid">
            <label for="instance-proxmox-node"
              >Proxmox 节点<input
                id="instance-proxmox-node"
                v-model="instanceForm.proxmox_node"
                data-testid="instance-proxmox-node"
                readonly
                :disabled="instanceFormLocked"
                :placeholder="
                  instanceMode === 'edit' &&
                  selectedInstance?.proxmox_configured
                    ? '已配置（脱敏），留空保持不变'
                    : ''
                "
                :aria-describedby="fieldDescribedBy('instance.proxmox_node')"
                :aria-invalid="
                  fieldHasError('instance.proxmox_node') ? 'true' : undefined
                "
              /><span v-if="instanceMode === 'edit'" class="muted">{{
                configuredHint(
                  selectedInstance?.proxmox_configured,
                  'Proxmox 节点',
                )
              }}</span>
              <p
                v-if="fieldErrors['instance.proxmox_node']"
                :id="fieldErrorId('instance.proxmox_node')"
                class="field-error"
                role="alert"
              >
                {{ fieldErrors['instance.proxmox_node'] }}
              </p></label
            ><label for="instance-proxmox-vm-id"
              >VM ID<input
                id="instance-proxmox-vm-id"
                v-model="instanceForm.proxmox_vm_id"
                data-testid="instance-proxmox-vm-id"
                readonly
                :disabled="instanceFormLocked"
                :placeholder="
                  instanceMode === 'edit' &&
                  selectedInstance?.proxmox_configured
                    ? '已配置（脱敏），留空保持不变'
                    : ''
                "
                inputmode="numeric"
                :aria-describedby="fieldDescribedBy('instance.proxmox_vm_id')"
                :aria-invalid="
                  fieldHasError('instance.proxmox_vm_id') ? 'true' : undefined
                "
              /><span v-if="instanceMode === 'edit'" class="muted">{{
                configuredHint(selectedInstance?.proxmox_configured, 'VM ID')
              }}</span>
              <p
                v-if="fieldErrors['instance.proxmox_vm_id']"
                :id="fieldErrorId('instance.proxmox_vm_id')"
                class="field-error"
                role="alert"
              >
                {{ fieldErrors['instance.proxmox_vm_id'] }}
              </p></label
            >
          </div>
          <div v-if="instanceMode === 'edit'" class="resource-form-grid">
            <label for="instance-vm-ip"
              >VM 地址（可选）<input
                id="instance-vm-ip"
                v-model="instanceForm.vm_ip"
                :disabled="instanceFormLocked"
                :placeholder="
                  instanceMode === 'edit' && selectedInstance?.vm_ip_configured
                    ? '已配置（脱敏），留空保持不变'
                    : ''
                "
                :aria-describedby="fieldDescribedBy('instance.vm_ip')"
                :aria-invalid="
                  fieldHasError('instance.vm_ip') ? 'true' : undefined
                "
              /><span v-if="instanceMode === 'edit'" class="muted">{{
                configuredHint(selectedInstance?.vm_ip_configured, 'VM 地址')
              }}</span>
              <p
                v-if="fieldErrors['instance.vm_ip']"
                :id="fieldErrorId('instance.vm_ip')"
                class="field-error"
                role="alert"
              >
                {{ fieldErrors['instance.vm_ip'] }}
              </p></label
            ><label for="instance-guacamole-id"
              >Guacamole 连接标识（可选）<input
                id="instance-guacamole-id"
                v-model="instanceForm.guacamole_connection_id"
                readonly
                :disabled="instanceFormLocked"
                :placeholder="
                  instanceMode === 'edit' &&
                  selectedInstance?.guacamole_configured
                    ? '已配置（脱敏），留空保持不变'
                    : ''
                "
                :aria-describedby="
                  fieldDescribedBy('instance.guacamole_connection_id')
                "
                :aria-invalid="
                  fieldHasError('instance.guacamole_connection_id')
                    ? 'true'
                    : undefined
                "
              /><span v-if="instanceMode === 'edit'" class="muted">{{
                configuredHint(
                  selectedInstance?.guacamole_configured,
                  'Guacamole 连接标识',
                )
              }}</span>
              <p
                v-if="fieldErrors['instance.guacamole_connection_id']"
                :id="fieldErrorId('instance.guacamole_connection_id')"
                class="field-error"
                role="alert"
              >
                {{ fieldErrors['instance.guacamole_connection_id'] }}
              </p></label
            >
          </div>
          <p v-if="approvedRegistrationInventory" class="muted">
            登记后，可在医院远程配置中选择这台资产。
          </p>
          <p v-else-if="showLegacyResources" class="muted">池内实例保存后会进入“待复核”，不会立即参与分配。</p>
          <p
            v-if="modalError"
            id="resource-modal-error"
            class="form-error"
            role="alert"
          >
            {{ modalError }}
          </p>
          <div class="form-actions">
            <button
              v-if="instanceDetailError && !instanceDetailLoading"
              class="secondary-button"
              data-testid="retry-instance-detail"
              type="button"
              :disabled="instanceFormLocked && !instanceDetailError"
              @click="retryInstanceDetail"
            >
              重试读取登记值
            </button>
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
              :disabled="instanceSubmitLocked"
            >
              {{ instanceSubmitting ? '保存中…' : '保存' }}
            </button>
          </div>
        </form>
        <div v-else>
          <p
            v-if="modalError"
            id="resource-modal-error"
            class="form-error"
            role="alert"
          >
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
              :disabled="instanceSubmitting || writeUnconfirmed"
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

<style scoped>
.asset-page-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: flex-end;
  gap: 8px;
  max-width: min(100%, 34rem);
}

.asset-page-actions :deep(.onboarding-entry) {
  display: contents;
}

.asset-page-actions :deep(.onboarding-capability-note) {
  order: 1;
  margin: 0;
  line-height: 1.5;
  text-align: right;
}

.asset-filters {
  display: grid;
  align-items: stretch;
}
.asset-activity-warning {
  display: block;
  margin-top: 4px;
  color: var(--fe-danger, #a3392b);
  overflow-wrap: anywhere;
}

.asset-filter-actions {
  justify-content: flex-end;
}

@media (max-width: 1100px) {
  .asset-page-heading {
    flex-direction: column;
    gap: 12px;
  }

  .asset-page-actions {
    justify-content: flex-start;
  }

  .asset-page-actions :deep(.onboarding-capability-note) {
    text-align: left;
  }
}

.has-hospital-resource-action :deep(.onboarding-entry) {
  display: none;
}
[data-windows-asset-id]:focus {
  outline: 2px solid var(--fe-brand);
  outline-offset: -2px;
}
.asset-vm-id {
  display: block;
}
.inventory-asset-detail {
  max-height: calc(100dvh - 36px);
  overflow-wrap: anywhere;
}
.inventory-asset-detail::backdrop {
  background: rgb(17 40 37 / 38%);
}
.inventory-asset-detail h2 {
  margin: 0;
}
.asset-detail-summary {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 13rem), 1fr));
  gap: 0.875rem 1.25rem;
  margin: 1rem 0;
  padding: 0.875rem;
  border-radius: 0.625rem;
  background: var(--fe-surface-soft);
}
.asset-detail-summary dt {
  font-weight: 600;
}
.asset-detail-summary dd {
  margin: 0.25rem 0 0;
}
.asset-detail-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: start;
  gap: 0.5rem;
  margin-block-start: 1rem;
}
.asset-linked-environment-list {
  margin: 0;
  padding: 0;
  list-style: none;
}
.asset-name-link,
.asset-linked-environment-panel .link-button {
  border: 0;
  background: transparent;
  color: var(--fe-brand);
  text-align: start;
  text-decoration: underline;
  cursor: pointer;
  padding: 0.125rem 0;
  overflow-wrap: anywhere;
}
.asset-row-more {
  display: inline-block;
  vertical-align: middle;
}
.asset-row-more > summary {
  cursor: pointer;
}
.asset-row-more-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 0.25rem;
  margin-block-start: 0.25rem;
}
</style>
