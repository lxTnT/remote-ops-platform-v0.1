<script setup lang="ts">
/* eslint-disable vue/html-indent, vue/html-closing-bracket-newline, vue/html-self-closing */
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
  type AssetConnection,
  type AssetNetwork,
  type CurrentUser,
  type PlatformApi,
  type RegistrationRdpOption,
  type RegistrationVm,
  type ResourceOnboardingCapabilities,
  type ResourceOnboardingCreateInput,
  type ResourceOnboardingOperation,
  type ResourceOnboardingOperationInput,
  type ResourceOnboardingStatus,
  type ResourceOnboardingUpdateInput,
  type RemoteEnvironmentOption,
  type WorkspaceInstanceAdmin,
  type WorkspacePool,
  getEffectiveResourceOnboardingCertificatePolicy,
} from '@/api/platform'
import { createUuid } from '@/uuid'
import { networkCodeHint, networkHint, verifiedIPv4 } from '@/assetNetwork'
import AssetPowerPreference from './AssetPowerPreference.vue'
import { connectionUpdateLabels, inputNotReceivedMessage } from './connectionUpdate'

const props = defineProps<{
  api: PlatformApi
  user: CurrentUser
  instances: WorkspaceInstanceAdmin[]
  inventoryPoolId?: string
  hideCreateEntry?: boolean
  entryTone?: 'primary' | 'secondary'
}>()

type RegistrationContext = {
  poolId?: string
  dedicatedEnvironmentId?: string
}

type SelectedInventoryAsset = {
  id: string
  proxmox_node: string
  proxmox_vm_id: number
}

const emit = defineEmits<{
  completed: [operation: ResourceOnboardingOperation]
  'connection-changed': []
  'open-operations': [asset: WorkspaceInstanceAdmin]
  'open-existing': [asset: SelectedInventoryAsset]
  'asset-registered': [asset: SelectedInventoryAsset]
}>()

type WizardMode = 'CREATE' | 'CREDENTIAL_UPDATE'
type WizardStep = 'FORM' | 'REVIEW' | 'RESULT'
type CapabilityState = 'LOADING' | 'AVAILABLE' | 'UNAVAILABLE' | 'ERROR'
type AssetResolution =
  | { kind: 'REGISTERED'; assetId: string }
  | { kind: 'USE_APPROVED'; option: RegistrationRdpOption }
  | { kind: 'NEW_CONNECTION' }
  | { kind: 'CHECKING' }
  | { kind: 'BLOCKED'; message: string }
type ApprovedRegistration = {
  vm: RegistrationVm
  connectionId: string
  poolId: string
  powerEnabled?: boolean
  autoAddress: boolean
}

const registrationBlockedMessages: Record<string, string> = {
  APPROVED_RDP_CONNECTION_ALREADY_BOUND:
    '这台虚拟机对应的获准连接已绑定。请在资产列表核对，或刷新来源。',
  APPROVED_RDP_POLICY_INCOMPATIBLE_WITH_INVENTORY:
    '获准连接的策略与 Windows 资产库不兼容。请先核对连接配置。',
  COMPANY_TEST_RDP_CERTIFICATE_EXCEPTION_DISABLED:
    '获准连接所需的证书例外未启用。请先核对站点策略。',
}
const registrationSourceUnavailable =
  '无法确认这台虚拟机的登记状态和连接来源，请刷新来源。'
const approvedResultUnconfirmed =
  '登记结果待确认。请核对原登记结果，避免重复提交。'

const terminalStatuses = new Set<ResourceOnboardingStatus>([
  'COMPLETED',
  'FAILED',
])

const statusLabels: Record<ResourceOnboardingStatus, string> = {
  AWAITING_INPUT: '等待凭据输入',
  QUEUED: '已排队',
  WAITING_FOR_IDLE: '等待当前会话结束',
  APPLYING: '正在应用配置',
  REGISTERING: '配置已应用，正在登记',
  COMPLETED: '已登记为维护',
  FAILED: '接入失败',
  NEEDS_ATTENTION: '效果待确认',
}

const stageLabels: Record<string, string> = {
  AWAITING_INPUT: '等待输入',
  ACCEPTED: '已接收',
  WAITING_FOR_IDLE: '等待空闲',
  PREPARING: '准备中',
  STAGING: '暂存配置',
  APPLYING_CATALOG: '应用连接目录',
  VERIFYING_JAVA: '核对连接加载',
  ACTIVATING: '恢复连接入口',
  REGISTERING: '登记实例',
  REGISTERED: '已登记',
  ENDING_MAINTENANCE: '结束维护状态',
  COMPLETED: '已完成',
  FAILED: '失败',
  NEEDS_ATTENTION: '需确认',
}

const fixedReasonLabels: Record<string, string> = {
  NONE: '无',
  INPUT_REQUIRED: '仍需凭据输入',
  INVALID_INPUT: '输入未通过校验',
  HOST_UNAVAILABLE: '受控接入服务暂不可用',
  HOST_IDENTITY_UNAVAILABLE: '受控接入身份暂不可确认',
  HOST_SOURCE_MISMATCH: '受控来源已变化',
  PEER_FORBIDDEN: '受控接入权限未通过',
  CREDENTIAL_INPUT_CONFLICT: '同一操作键的凭据不一致',
  WORKSPACE_POOL_CONFIGURATION_CHANGED: '共享池配置已变化，请刷新后重新确认',
  WORKSPACE_COMPATIBILITY_INVALID: '资产与所属共享池的配置不一致，请先核对资产归属。',
  TARGET_RESERVATION_CONFLICT: '目标正在被其他操作处理',
  RESOURCE_ONBOARDING_IN_PROGRESS: '目标已有接入操作进行中',
  WORKSPACE_CONFIGURATION_MAINTENANCE: '配置维护正在进行',
  ACTOR_NOT_AUTHORIZED: '当前账号没有接入权限',
  SOURCE_CHANGED: '受控来源已变化',
  CATALOG_OPTION_SOURCE_UNAVAILABLE: '当前无法核实已获准的连接来源，请返回并刷新来源。',
  TARGET_CHANGED: '目标状态已变化',
  WORKSPACE_IN_USE: '资产正在使用中，请在租约释放后重新读取。',
  INSTANCE_POWER_OPERATION: '资产正在执行启停操作，请稍后重新读取。',
  SNAPSHOT_IN_PROGRESS: '资产正在处理快照，请稍后重新读取。',
  WAITING_FOR_IDLE: '等待当前会话结束',
  CONFIG_FAILED: '配置应用失败',
  CONFIG_EFFECT_UNKNOWN: '配置效果暂时无法确认',
  JAVA_LOAD_UNCONFIRMED: '连接加载效果暂时无法确认',
  REGISTRATION_CONFLICT: '实例登记冲突',
  CONFIRMATION_REQUIRED: '需要确认原操作',
  OPERATION_NOT_FOUND: '原操作不存在',
  PROTOCOL_INVALID: '接入请求格式无效',
  FEATURE_DISABLED: '接入能力未启用',
  CERTIFICATE_POLICY_INVALID: '受控证书策略暂不可用',
}

const wizardOpen = ref(false)
const wizardMode = ref<WizardMode>('CREATE')
const wizardStep = ref<WizardStep>('FORM')
const capabilityState = ref<CapabilityState>('LOADING')
const capability = ref<ResourceOnboardingCapabilities | null>(null)
const capabilityMessage = ref('')
const capabilityErrorCode = ref('')
const formError = ref('')
const fieldErrors = reactive<Record<string, string>>({})
const loadingFormOptions = ref(false)
const formOptionsError = ref('')
const submitting = ref(false)
const checkingOperation = ref(false)
const polling = ref(false)
const operation = ref<ResourceOnboardingOperation | null>(null)
const operationError = ref('')
const operationKey = ref<string | null>(null)
const unknownSubmitAvailable = ref(false)
const selectedInstance = ref<WorkspaceInstanceAdmin | null>(null)
const registrationVms = ref<RegistrationVm[]>([])
const nextVmPageOffset = ref<number | null>(null)
const availablePools = ref<WorkspacePool[]>([])
const availableEnvironments = ref<RemoteEnvironmentOption[]>([])
const inventoryRegistration = ref(false)
const inventoryPool = ref<WorkspacePool | null>(null)
const assetResolution = ref<AssetResolution | null>(null)
const pendingApprovedRegistrations = reactive(
  new Map<string, ApprovedRegistration>(),
)
type EditableConnection = Pick<AssetConnection, 'domain'> & {
  revision: string
  hostname: string
  port: number
  username: string
}
const connection = ref<EditableConnection | null>(null)
const connectionBlocked = ref('')
const reportedCompletions = new Set<string>()
const dialog = ref<HTMLElement | null>(null)
let pollTimer: ReturnType<typeof setTimeout> | null = null
let formOptionsRevision = 0
let assetResolutionRevision = 0
let operationRevision = 0

const form = reactive({
  vmMarker: '',
  powerEnabled: true,
  assignmentType: 'POOL' as 'POOL' | 'DEDICATED',
  poolId: '',
  dedicatedEnvironmentId: '',
  hostname: '',
  port: '3389',
  username: '',
  password: '',
  domain: '',
  poolReadyConfirmed: false,
})

const isAdmin = computed(() => props.user.role === 'ADMIN' && props.user.status === 'ACTIVE')
const effectiveCertificatePolicy = computed(() =>
  getEffectiveResourceOnboardingCertificatePolicy(capability.value),
)
const supportsCreate = computed(
  () =>
    capability.value?.available === true &&
    effectiveCertificatePolicy.value !== null &&
    capability.value.modes.includes('CREATE'),
)
const supportsUpdate = computed(
  () =>
    capability.value?.available === true &&
    effectiveCertificatePolicy.value !== null &&
    capability.value.modes.includes('CREDENTIAL_UPDATE'),
)
const capabilityReady = computed(
  () => isAdmin.value && capabilityState.value === 'AVAILABLE',
)
const supportsUnifiedRegistration = computed(() =>
  Boolean(
    props.api.prepareWindowsAssetInventory &&
    props.api.listRegistrationRdpOptions &&
    props.api.createWorkspaceInstance,
  ),
)
const unifiedRegistration = computed(
  () => inventoryRegistration.value && supportsUnifiedRegistration.value,
)
const showCredentialForm = computed(
  () =>
    wizardMode.value === 'CREDENTIAL_UPDATE'
      ? Boolean(connection.value)
      : !unifiedRegistration.value ||
        (assetResolution.value?.kind === 'NEW_CONNECTION' && supportsCreate.value),
)
const selectedVm = computed(() =>
  registrationVms.value.find((vm) => vm.selection_marker === form.vmMarker),
)
const addressMode = ref<AssetNetwork['mode']>('MANUAL')
const preview = ref<AssetNetwork | null>(null)
const checkingAddress = ref(false)
const previewError = ref('')
const modeResult = ref<'saved' | 'unknown' | null>(null)
const networkError = ref('')
const savingMode = ref(false)
const confirmedManualHost = ref('')
let discovery: AbortController | undefined
const editing = computed(() => wizardMode.value === 'CREDENTIAL_UPDATE')
const showAddressChoice = computed(() =>
  Boolean(props.api.discoverAssetNetwork && props.api.updateAssetNetwork &&
    (editing.value
      ? selectedInstance.value?.network && connection.value
      : selectedVm.value && (showCredentialForm.value || assetResolution.value?.kind === 'USE_APPROVED'))))
const autoAddress = computed(() => showAddressChoice.value && addressMode.value === 'AUTO')
const changedMode = computed(() =>
  editing.value && showAddressChoice.value && addressMode.value !== selectedInstance.value?.network?.mode)
const previewAddress = computed(() => verifiedIPv4(preview.value))
// A credential-only update on an automatic asset never replaces its stored
// baseline host, even if the VM is offline or its DHCP address has changed.
const needsAddress = computed(() => autoAddress.value && (!editing.value || changedMode.value))
const addressBlocked = computed(() => needsAddress.value && (!previewAddress.value || checkingAddress.value))
const connectionEdits = computed(() => {
  const current = connection.value
  return Boolean(current && (
    Number(form.port) !== current.port || form.password ||
    editedIdentity(form.username, current.username) !== current.username ||
    editedIdentity(form.domain, current.domain ?? '') !== (current.domain ?? '')
  ))
})
const lockMode = computed(() => editing.value && !changedMode.value && Boolean(
  connectionEdits.value || (connection.value && form.hostname.trim() !== connection.value.hostname),
))
const awaitingMode = computed(() =>
  operation.value && !operationIsTerminal.value && (operation.value.mode === 'CREATE'
    ? autoAddress.value : Boolean(selectedInstance.value?.network &&
      addressMode.value !== selectedInstance.value.network.mode)))
function clearPreview() {
  discovery?.abort()
  discovery = undefined
  preview.value = null
  checkingAddress.value = false
  previewError.value = ''
}
async function discoverAddress() {
  clearPreview()
  if (!isAdmin.value || !autoAddress.value || !props.api.discoverAssetNetwork) return
  const asset = selectedInstance.value
  const vm = selectedVm.value
  const node = asset?.proxmox_node ?? vm?.node
  const id = asset?.proxmox_vm_id ?? vm?.vm_id
  if (!node || !id) return
  const owner = new AbortController()
  discovery = owner
  checkingAddress.value = true
  try {
    const result = await props.api.discoverAssetNetwork(node, id, owner.signal)
    if (owner.signal.aborted) return
    preview.value = result
    if (!previewAddress.value) previewError.value = result.state === 'READY'
      ? '未能核对唯一的管理地址。请重新检测。' : networkHint(result)
  } catch {
    if (!owner.signal.aborted) previewError.value = '无法自动获取地址，请检查虚拟机和 Guest Agent 后重新检测。'
  } finally {
    if (discovery === owner) checkingAddress.value = false
  }
}
watch([autoAddress, selectedVm, selectedInstance], () => {
  if (autoAddress.value && wizardOpen.value && wizardStep.value === 'FORM') void discoverAddress()
  else clearPreview()
}, { flush: 'post' })
watch(addressMode, mode => {
  if (!editing.value || !connection.value) return
  // Auto-managed hosts may no longer own the original static address.
  form.hostname = mode === 'MANUAL' && selectedInstance.value?.network?.mode === 'AUTO'
    ? '' : connection.value.hostname
  clearFormErrors()
}, { flush: 'sync' })

async function setMode(id: string, mode: AssetNetwork['mode'], revision: number) {
  if (!props.api.updateAssetNetwork || !id || !Number.isSafeInteger(revision) || revision < 0)
    throw new Error('Network revision missing')
  const network = await props.api.updateAssetNetwork(id, { mode, revision })
  if (network.mode !== mode || network.revision !== revision + 1 ||
      (mode === 'AUTO' && !verifiedIPv4(network))) throw new Error('Network setting not confirmed')
}

async function confirmManualTarget(asset: WorkspaceInstanceAdmin, isCurrent: () => boolean) {
  const original = confirmedManualHost.value
  if (!original || !validConnectionHost(original)) throw new Error('Manual host required')
  const current = await props.api.getAssetConnection?.(asset.id)
  if (!isCurrent() || current?.instance_id !== asset.id || !current.editable || current.hostname !== original)
    throw new Error('Manual address changed')
}

async function enableAfterRegistration(id: string, vm: RegistrationVm, isCurrent: () => boolean, known?: WorkspaceInstanceAdmin) {
  const asset = known?.network ? known : await props.api.getAdminWorkspaceInstance?.(id)
  if (!isCurrent() || !asset || asset.id !== id || !existingAssetAtVm(asset, vm) ||
      !asset.network || asset.status !== 'MAINTENANCE') throw new Error('Asset changed')
  if (asset.network.mode === 'AUTO' && verifiedIPv4(asset.network)) return
  await setMode(id, 'AUTO', asset.network.revision)
}

const unconfirmedMode = '资产已登记，但自动获取地址尚未确认。请保留维护状态，在「编辑连接」核对地址模式后再分配，无需重复登记。'
function networkErrorHint(error: unknown): string {
  return error instanceof ApiError ? networkCodeHint(error.code) : ''
}

function approvedRegistrationKey(vm: RegistrationVm): string {
  return JSON.stringify([props.user.id, vm.node, vm.vm_id])
}

const pendingApprovedRegistration = computed(() => {
  const vm = selectedVm.value
  return vm && pendingApprovedRegistrations.get(approvedRegistrationKey(vm))
})

watch(
  () => form.vmMarker,
  () => {
    clearPreview()
    modeResult.value = null
    if (!editing.value) addressMode.value = 'AUTO'
    if (!unifiedRegistration.value) return
    clearCredentialFields()
    form.hostname = ''
    form.powerEnabled = true
    form.port = '3389'
    inventoryPool.value = null
    form.poolId = ''
    operationKey.value = null
    clearFormErrors()
    void resolveSelectedAsset()
  },
  { flush: 'sync' },
)
const selectedPool = computed(() =>
  inventoryRegistration.value
    ? inventoryPool.value
    : availablePools.value.find((pool) => pool.id === form.poolId),
)
watch(
  [
    () => form.vmMarker,
    () => form.assignmentType,
    () => form.poolId,
    () => selectedPool.value?.pool_config_version,
  ],
  () => {
    form.poolReadyConfirmed = false
  },
  { flush: 'sync' },
)
const selectedAssignmentLabel = computed(() => {
  if (wizardMode.value === 'CREDENTIAL_UPDATE') return '保持原有分配关系'
  if (
    inventoryRegistration.value ||
    (props.inventoryPoolId &&
      selectedInstance.value?.pool_id === props.inventoryPoolId)
  ) {
    return '未分配'
  }
  return form.assignmentType === 'POOL' ? '共享池' : '专属环境'
})
const currentStatusLabel = computed(() => {
  const current = operation.value
  if (!current) return ''
  return current.mode === 'CREDENTIAL_UPDATE'
    ? connectionUpdateLabels[current.status] : statusLabels[current.status]
})
const currentStageLabel = computed(() => {
  const current = operation.value
  if (!current) return ''
  if (current.mode === 'CREDENTIAL_UPDATE') {
    if (current.stage === 'STAGING') return '准备新配置'
    if (current.stage === 'APPLYING_CATALOG') return '保存连接配置'
    if (current.stage === 'ACTIVATING') return '启用新配置'
    if (current.stage === 'ENDING_MAINTENANCE') return '结束更新'
    if (current.stage === 'REGISTERING') return '核对资产连接'
    if (current.stage === 'REGISTERED') return '已核对资产连接'
  }
  return stageLabels[current.stage] ?? current.stage
})
const connectionNotice = computed(() => {
  const task = operation.value
  if (task?.mode !== 'CREDENTIAL_UPDATE') return ''
  if (task.status === 'COMPLETED')
    return '新配置已生效。平台未验证 Windows 登录，请在下次连接时确认。'
  if (task.status === 'FAILED' && task.reason_code === 'INPUT_NOT_RECEIVED')
    return inputNotReceivedMessage
  if (task.status === 'FAILED')
    return '本次更新未完成。请核对原因，重新读取当前配置后再编辑。'
  if (task.backend_reachable === false)
    return '暂时无法联系配置服务，当前显示上次记录。请核对原操作，勿重复提交。'
  if (task.status === 'NEEDS_ATTENTION')
    return '请先核对原操作。若仍待确认，可继续原任务，无需重新填写密码。'
  if (task.status === 'WAITING_FOR_IDLE')
    return '暂时无法更新这台资产。条件满足后后台会继续，无需重复提交。'
  if (task.status === 'AWAITING_INPUT')
    return '尚未确认连接信息是否已接收。可在「操作记录」中选择「处理等待输入」。'
  return '更新仅针对这台资产，其他资产可正常使用。关闭窗口后可在「操作记录」查看进度。'
})
const connectionConflictLabels: Record<string, string> = {
  SOURCE_CHANGED: '连接配置已被更新。请重新读取后再修改。',
  TARGET_CHANGED: '这台资产的绑定或状态已变化，请重新读取。',
  TARGET_RESERVATION_CONFLICT: '这台资产已有任务进行中，请先查看操作记录。',
  RESOURCE_ONBOARDING_IN_PROGRESS: '这台资产已有任务进行中，请先查看操作记录。',
  CREDENTIAL_INPUT_CONFLICT: '提交内容与原操作不一致，请先核对原操作。',
}
const operationCanConfirm = computed(
  () => operation.value?.status === 'NEEDS_ATTENTION',
)
const operationCanResendCredentials = computed(
  () =>
    operation.value?.status === 'AWAITING_INPUT' &&
    operation.value.credentials_received === false &&
    (wizardMode.value === 'CREDENTIAL_UPDATE' ? Boolean(connection.value) : Boolean(form.password)),
)
const operationIsTerminal = computed(() => {
  const status = operation.value?.status
  return status ? terminalStatuses.has(status) : false
})

function clearCredentialFields(): void {
  form.username = ''
  form.password = ''
  form.domain = ''
  if (wizardMode.value === 'CREDENTIAL_UPDATE') {
    connection.value = null
    form.hostname = ''
    form.port = ''
  }
}

function clearFormErrors(): void {
  formError.value = ''
  formOptionsError.value = ''
  operationError.value = ''
  Object.keys(fieldErrors).forEach((key) => delete fieldErrors[key])
}

function clearPoll(): void {
  if (pollTimer !== null) {
    clearTimeout(pollTimer)
    pollTimer = null
  }
  polling.value = false
}

function showConnectionOperations(): void {
  const asset = selectedInstance.value
  if (!asset || !isAdmin.value || submitting.value) return
  closeWizard()
  emit('open-operations', asset)
}

function closeWizard(): void {
  clearPreview()
  confirmedManualHost.value = ''
  if (wizardMode.value === 'CREDENTIAL_UPDATE' && wizardStep.value === 'RESULT'
    && operation.value?.status !== 'COMPLETED' && isAdmin.value) emit('connection-changed')
  formOptionsRevision += 1
  assetResolutionRevision += 1
  operationRevision += 1
  clearPoll()
  clearCredentialFields()
  wizardOpen.value = false
  wizardStep.value = 'FORM'
  operation.value = null
  operationKey.value = null
  unknownSubmitAvailable.value = false
  selectedInstance.value = null
  checkingOperation.value = false
  connectionBlocked.value = ''
  registrationVms.value = []
  nextVmPageOffset.value = null
  availablePools.value = []
  availableEnvironments.value = []
  inventoryRegistration.value = false
  inventoryPool.value = null
  assetResolution.value = null
  loadingFormOptions.value = false
  clearFormErrors()
}

function resetForm(mode: WizardMode, instance?: WorkspaceInstanceAdmin): void {
  formOptionsRevision += 1
  assetResolutionRevision += 1
  operationRevision += 1
  clearFormErrors()
  clearPoll()
  wizardMode.value = mode
  wizardStep.value = 'FORM'
  operation.value = null
  operationKey.value = null
  unknownSubmitAvailable.value = false
  selectedInstance.value = instance ?? null
  confirmedManualHost.value = ''
  clearPreview()
  modeResult.value = null
  networkError.value = ''
  savingMode.value = false
  addressMode.value = mode === 'CREATE' ? 'AUTO' : instance?.network?.mode ?? 'MANUAL'
  checkingOperation.value = false
  connection.value = null
  connectionBlocked.value = ''
  inventoryRegistration.value = false
  inventoryPool.value = null
  assetResolution.value = null
  form.vmMarker = ''
  form.powerEnabled = true
  form.assignmentType =
    mode === 'CREATE' ? 'POOL' : instance?.pool_id ? 'POOL' : 'DEDICATED'
  form.poolId = instance?.pool_id ?? ''
  form.dedicatedEnvironmentId = instance?.dedicated_environment_id ?? ''
  form.hostname = ''
  form.port = '3389'
  form.username = ''
  form.password = ''
  form.domain = ''
  form.poolReadyConfirmed = false
}

function codeLabel(code: string | null | undefined): string {
  if (!code) return ''
  return fixedReasonLabels[code] ?? '操作未完成'
}

function fixedErrorMessage(
  error: unknown,
  fallback = '接入操作暂时无法完成',
): string {
  if (!(error instanceof ApiError)) {
    return '无法确认接入操作是否已接收，请使用相同操作键重新确认。'
  }
  if (error.status === 401) return '登录状态已失效，请重新登录。'
  if (error.status === 403) {
    if (error.code.toUpperCase().includes('CSRF')) {
      return '请求来源校验失败，请刷新页面后重试。'
    }
    return '当前账号没有接入权限。'
  }
  if (error.status === 404) {
    return '当前暂时无法登记资产。请刷新后重试。'
  }
  if (error.status === 409)
    return codeLabel(error.code) || '目标正在被其他操作处理。'
  if (error.status === 422) return '请核对登记信息后重试。'
  return codeLabel(error.code) || fallback
}

function hasControlCharacters(value: string): boolean {
  return value.includes(String.fromCharCode(0)) || /[\r\n]/.test(value)
}

function setFieldError(field: string, message: string): void {
  fieldErrors[field] = message
}

function validateForm(requireInventory = true): boolean {
  clearFormErrors()
  if (changedMode.value && connectionEdits.value) {
    formError.value = '请先单独保存地址模式，再重新打开「编辑连接」修改账号、密码、域或端口。'
    return false
  }
  if (addressBlocked.value) {
    formError.value = '请先核对自动获取的地址，或明确选择手动指定。'
    return false
  }
  let valid = true
  if (wizardMode.value === 'CREATE') {
    if (
      inventoryRegistration.value &&
      requireInventory &&
      !inventoryPool.value
    ) {
      formError.value = '资产库尚未确认，请刷新来源后再登记。'
      return false
    }
    if (!selectedVm.value) {
      setFieldError('vmMarker', '请选择受控来源中的虚拟机。')
      valid = false
    }
    if (form.assignmentType === 'POOL' && !form.poolId && requireInventory) {
      setFieldError('poolId', '请选择共享池。')
      valid = false
    }
    if (
      !inventoryRegistration.value &&
      form.assignmentType === 'POOL' &&
      selectedPool.value?.pool_config_version &&
      !form.poolReadyConfirmed
    ) {
      setFieldError(
        'poolReadyConfirmed',
        '请确认这台 VM 已按共享池要求准备好。',
      )
      valid = false
    }
    if (form.assignmentType === 'DEDICATED' && !form.dedicatedEnvironmentId) {
      setFieldError('dedicatedEnvironmentId', '请选择专属环境。')
      valid = false
    }
  }
  const hostname = needsAddress.value ? previewAddress.value ?? '' : form.hostname.trim()
  if (
    !hostname ||
    hasControlCharacters(hostname) ||
    hostname.includes('/') ||
    hostname.includes('\\') ||
    (wizardMode.value === 'CREDENTIAL_UPDATE' && (hostname !== connection.value?.hostname || changedMode.value) &&
      !validConnectionHost(hostname))
  ) {
    setFieldError('hostname', '请输入主机地址（IP 或主机名），不要填写 URL、路径或端口。')
    valid = false
  }
  const port = Number(form.port)
  if (!/^\d+$/.test(form.port) || !Number.isInteger(port) || port < 1 || port > 65535) {
    setFieldError('port', '端口必须是 1 到 65535 的整数。')
    valid = false
  }
  if (!form.username.trim() || hasControlCharacters(form.username)) {
    setFieldError('username', '请输入 Windows 用户名。')
    valid = false
  }
  if ((!form.password && wizardMode.value === 'CREATE') || hasControlCharacters(form.password)) {
    setFieldError('password', '请输入有效密码，不能包含换行或 NUL。')
    valid = false
  }
  if (hasControlCharacters(form.domain)) {
    setFieldError('domain', '域信息不能包含换行或 NUL。')
    valid = false
  }
  if (wizardMode.value === 'CREDENTIAL_UPDATE') {
    if (!selectedInstance.value || !connection.value) return false
    if (valid && !changedFields.value.length) {
      formError.value = '请至少修改一项连接配置。'
      return false
    }
  }
  if (!valid) formError.value = '请先修正标记的输入。'
  return valid
}

function validConnectionHost(value: string): boolean {
  if (/^[0-9.]+$/.test(value)) {
    const parts = value.split('.')
    return parts.length === 4 && parts.every((part) =>
      /^(?:0|[1-9]\d{0,2})$/.test(part) && Number(part) <= 255)
  }
  if (!value.includes(':')) {
    return value.length <= 253 && value.split('.').every((label) =>
      /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/i.test(label))
  }
  try {
    return /^[0-9a-f:.]+$/i.test(value) && new URL(`http://[${value}]/`).hostname.startsWith('[')
  } catch {
    return false
  }
}

function editedIdentity(value: string, original: string): string {
  return value === original ? original : value.trim()
}

const changedFields = computed(() => {
  const current = connection.value
  if (!current) return []
  const fields = []
  if (changedMode.value) fields.push('地址获取方式')
  if (!autoAddress.value && form.hostname.trim() !== current.hostname) fields.push('主机地址')
  if (Number(form.port) !== current.port) fields.push('端口')
  if (editedIdentity(form.username, current.username) !== current.username) fields.push('用户名')
  if (editedIdentity(form.domain, current.domain ?? '') !== (current.domain ?? '')) {
    fields.push(form.domain.trim() ? '域' : '清空域')
  }
  if (form.password) fields.push('密码')
  return fields
})

function ensureOperationKey(): string {
  if (!operationKey.value) operationKey.value = createUuid()
  return operationKey.value
}

function createPayload(): ResourceOnboardingCreateInput {
  const vm = selectedVm.value
  if (!vm) throw new Error('missing VM')
  const payload: ResourceOnboardingCreateInput = {
    operation_key: ensureOperationKey(),
    mode: 'CREATE',
    ...(props.api.getVmPowerAsset ? { vm_power_enabled: form.powerEnabled } : {}),
    proxmox_node: vm.node,
    proxmox_vm_id: vm.vm_id,
    pve_selection_marker: vm.selection_marker,
    pool_id: form.assignmentType === 'POOL' ? form.poolId : null,
    dedicated_environment_id:
      form.assignmentType === 'DEDICATED' ? form.dedicatedEnvironmentId : null,
    credentials: {
      hostname: autoAddress.value ? previewAddress.value! : form.hostname.trim(),
      port: Number(form.port),
      username: form.username.trim(),
      password: form.password,
      domain: form.domain.trim() || null,
    },
  }
  if (
    form.assignmentType === 'POOL' &&
    selectedPool.value?.pool_config_version
  ) {
    payload.pool_config_version = selectedPool.value.pool_config_version
  }
  return payload
}

function updatePayload(): ResourceOnboardingUpdateInput {
  const instance = selectedInstance.value
  const current = connection.value
  if (!instance || !current) throw new Error('missing connection')
  const domain = editedIdentity(form.domain, current.domain ?? '')
  const username = editedIdentity(form.username, current.username)
  const credentials: ResourceOnboardingUpdateInput['credentials'] = {
    revision: current.revision,
    username_action: username === current.username ? 'KEEP' : 'SET',
    domain_action: domain === (current.domain ?? '') ? 'KEEP' : domain ? 'SET' : 'CLEAR',
  }
  if (!autoAddress.value && form.hostname.trim() !== current.hostname) credentials.hostname = form.hostname.trim()
  if (Number(form.port) !== current.port) credentials.port = Number(form.port)
  if (credentials.username_action === 'SET') credentials.username = username
  if (credentials.domain_action === 'SET') credentials.domain = domain
  if (form.password) credentials.password = form.password
  return {
    operation_key: ensureOperationKey(),
    mode: 'CREDENTIAL_UPDATE',
    instance_id: instance.id,
    credentials,
  }
}

function currentPayload(): ResourceOnboardingOperationInput {
  return wizardMode.value === 'CREATE' ? createPayload() : updatePayload()
}

function openCreateWizard(): void {
  if (
    (!supportsCreate.value && !supportsUnifiedRegistration.value) ||
    !isAdmin.value
  )
    return
  resetForm('CREATE')
  inventoryRegistration.value = Boolean(props.api.prepareWindowsAssetInventory)
  wizardOpen.value = true
  void loadFormOptions()
  focusDialog()
}

async function openCreateWithContext(
  context: RegistrationContext = {},
): Promise<boolean> {
  if (!supportsCreate.value || !isAdmin.value) return false
  resetForm('CREATE')
  if (context.poolId) {
    form.assignmentType = 'POOL'
    form.poolId = context.poolId
  } else if (context.dedicatedEnvironmentId) {
    form.assignmentType = 'DEDICATED'
    form.poolId = ''
    form.dedicatedEnvironmentId = context.dedicatedEnvironmentId
  }
  wizardOpen.value = true
  await loadFormOptions()
  if (!wizardOpen.value || wizardMode.value !== 'CREATE') return false
  focusDialog()
  return true
}

defineExpose({ openCreateWithContext, openUpdateWizard })

async function openUpdateWizard(instance: WorkspaceInstanceAdmin): Promise<void> {
  if (!isAdmin.value || submitting.value || loadingFormOptions.value) return
  resetForm('CREDENTIAL_UPDATE', instance)
  wizardOpen.value = true
  focusDialog()
  const isCurrent = currentOperationRequest()
  loadingFormOptions.value = true
  try {
    if (!props.api.getAssetConnection) {
      connectionBlocked.value = '连接配置服务暂不可用，请稍后重新读取。'
      return
    }
    const result = await props.api.getAssetConnection(instance.id)
    if (!isCurrent()) return
    if (result.instance_id !== instance.id) throw new Error('Unexpected instance')
    if (!result.editable) {
      connectionBlocked.value = result.occupant_name
        ? `当前占用人：${result.occupant_name}。请在租约释放后重新读取。`
        : connectionConflictLabels[result.reason_code ?? ''] ??
          fixedReasonLabels[result.reason_code ?? ''] ?? '当前无法编辑该连接，请核对资产状态。'
      return
    }
    if (!capabilityReady.value || !supportsUpdate.value) await loadCapabilities()
    if (!isCurrent()) return
    if (!capabilityReady.value || !supportsUpdate.value) {
      connectionBlocked.value = '连接配置服务暂不可用，请稍后重新读取。'
      return
    }
    const { hostname, port, username, domain, revision } = result
    if (result.editable !== true || !revision || !/^[a-f0-9]{64}$/.test(revision) ||
        typeof hostname !== 'string' || !hostname.trim() ||
        typeof username !== 'string' || !username.trim() ||
        typeof port !== 'number' || !Number.isInteger(port) || port < 1 || port > 65535 ||
        (domain !== null && typeof domain !== 'string')) throw new Error('Incomplete connection')
    connection.value = { hostname, port, username, domain, revision }
    Object.assign(form, { hostname, port: String(port), username, domain: domain ?? '' })
  } catch {
    if (isCurrent()) connectionBlocked.value = '连接配置读取失败，请核对当前资产并重新读取。'
  } finally {
    if (isCurrent()) loadingFormOptions.value = false
  }
}

function focusDialog(): void {
  void nextTick(() => {
    dialog.value?.querySelector<HTMLElement>('select, input, button')?.focus()
  })
}

async function loadCapabilities(): Promise<void> {
  if (!isAdmin.value) {
    capabilityState.value = 'UNAVAILABLE'
    capabilityMessage.value = '仅管理员可以使用资源接入向导。'
    return
  }
  const getCapabilities = props.api.getResourceOnboardingCapabilities
  if (!getCapabilities) {
    capabilityState.value = 'UNAVAILABLE'
    capabilityMessage.value = '接入能力尚未加载。'
    return
  }
  capabilityState.value = 'LOADING'
  capabilityMessage.value = ''
  capabilityErrorCode.value = ''
  try {
    const next = await getCapabilities()
    capability.value = next
    if (!next.available) {
      capabilityState.value = 'UNAVAILABLE'
      capabilityErrorCode.value = next.reason_code ?? 'FEATURE_DISABLED'
      capabilityMessage.value =
        fixedReasonLabels[next.reason_code ?? 'FEATURE_DISABLED'] ??
        '接入能力暂不可用。'
    } else if (effectiveCertificatePolicy.value === null) {
      capabilityState.value = 'UNAVAILABLE'
      capabilityErrorCode.value = 'CERTIFICATE_POLICY_INVALID'
      capabilityMessage.value = fixedReasonLabels.CERTIFICATE_POLICY_INVALID
    } else {
      capabilityState.value = 'AVAILABLE'
    }
  } catch (error) {
    capabilityState.value = 'ERROR'
    capabilityMessage.value = fixedErrorMessage(error, '接入能力读取失败')
  }
}

function inventoryPoolIsConfirmed(
  pool: WorkspacePool | undefined,
): pool is WorkspacePool {
  return Boolean(
    pool?.id &&
    pool.enabled === false &&
    pool.pool_config_version &&
    (!props.inventoryPoolId || pool.id === props.inventoryPoolId),
  )
}

async function loadFormOptions(offset = 0): Promise<void> {
  if (wizardMode.value !== 'CREATE') return
  const revision = ++formOptionsRevision
  const inventory = inventoryRegistration.value
  const userId = props.user.id
  const isCurrent = () =>
    revision === formOptionsRevision &&
    wizardOpen.value &&
    isAdmin.value &&
    props.user.id === userId
  loadingFormOptions.value = true
  formOptionsError.value = ''
  if (unifiedRegistration.value && offset === 0) {
    form.vmMarker = ''
    registrationVms.value = []
    nextVmPageOffset.value = null
  }
  const listVms = props.api.listRegistrationVms
  const listPools = props.api.listWorkspacePools
  const listEnvironments = props.api.listRemoteEnvironmentOptions
  try {
    if (!listVms) throw new Error('vm source unavailable')
    if (unifiedRegistration.value) {
      const vmPage = await listVms(offset)
      if (!isCurrent()) return
      if (vmPage.availability !== 'AVAILABLE')
        throw new Error('vm source unavailable')
      const existing = new Set(
        registrationVms.value.map(approvedRegistrationKey),
      )
      registrationVms.value.push(
        ...vmPage.items.filter(
          (vm) => !existing.has(approvedRegistrationKey(vm)),
        ),
      )
      const nextOffset = vmPage.offset + vmPage.limit
      nextVmPageOffset.value =
        nextOffset > offset && nextOffset < vmPage.total ? nextOffset : null
      return
    }
    if (inventory) {
      inventoryPool.value = null
      const [vmPage, preparedPool] = await Promise.all([
        listVms(0),
        props.api.prepareWindowsAssetInventory?.(),
      ])
      if (!isCurrent()) return
      if (
        vmPage.availability !== 'AVAILABLE' ||
        !inventoryPoolIsConfirmed(preparedPool)
      ) {
        throw new Error('asset inventory unavailable')
      }
      registrationVms.value = vmPage.items
      inventoryPool.value = preparedPool
      form.poolId = preparedPool.id
      return
    }
    const [vmPage, poolItems, environmentPage] = await Promise.all([
      listVms(0),
      listPools?.({ limit: 100 }) ?? [],
      listEnvironments?.({ limit: 50 }),
    ])
    if (!isCurrent()) return
    if (vmPage.availability !== 'AVAILABLE') {
      throw new Error('vm source unavailable')
    }
    registrationVms.value = vmPage.items
    availablePools.value = poolItems.filter(
      (pool) =>
        pool.id !== props.inventoryPoolId && pool.compatibility_configured,
    )
    availableEnvironments.value = environmentPage?.items ?? []
    if (form.assignmentType === 'POOL' && !form.poolId) {
      form.poolId = availablePools.value[0]?.id ?? ''
    }
  } catch {
    if (isCurrent()) {
      formOptionsError.value =
        inventory && !unifiedRegistration.value
          ? '无法确认资产库或虚拟机来源，请刷新后重试。'
          : '无法读取受控虚拟机或归属选项，请重试；未观察到不代表资源已删除。'
    }
  } finally {
    if (isCurrent()) loadingFormOptions.value = false
  }
}

function currentAssetSelection(): () => boolean {
  const revision = assetResolutionRevision
  const userId = props.user.id
  return () =>
    revision === assetResolutionRevision &&
    wizardOpen.value &&
    isAdmin.value &&
    props.user.id === userId
}

async function resolveSelectedAsset(): Promise<void> {
  assetResolutionRevision += 1
  const vm = selectedVm.value
  const listOptions = props.api.listRegistrationRdpOptions
  assetResolution.value = null
  if (
    !vm ||
    !isAdmin.value ||
    !listOptions ||
    pendingApprovedRegistration.value
  )
    return
  const isCurrent = currentAssetSelection()
  assetResolution.value = { kind: 'CHECKING' }
  try {
    const options = await listOptions(vm.node, vm.vm_id)
    if (!isCurrent()) return
    if (
      options.asset_resolution === 'REGISTERED' &&
      options.registered_instance_id
    ) {
      assetResolution.value = {
        kind: 'REGISTERED',
        assetId: options.registered_instance_id,
      }
      return
    }
    const available =
      options.availability === 'AVAILABLE' &&
      options.source_version_marker &&
      !options.registered_instance_id
    if (
      available &&
      options.asset_resolution === 'USE_APPROVED' &&
      options.items.length === 1
    ) {
      const option = options.items[0]
      if (
        option.connection_id &&
        option.protocol === 'rdp' &&
        option.source_version_marker === options.source_version_marker
      ) {
        assetResolution.value = { kind: 'USE_APPROVED', option }
        return
      }
    }
    if (
      available &&
      options.asset_resolution === 'NEW_CONNECTION' &&
      options.items.length === 0
    ) {
      assetResolution.value = { kind: 'NEW_CONNECTION' }
      return
    }
    const reason = options.asset_resolution_reason
    assetResolution.value = {
      kind: 'BLOCKED',
      message:
        (reason && registrationBlockedMessages[reason]) ||
        registrationSourceUnavailable,
    }
  } catch {
    if (isCurrent()) {
      assetResolution.value = {
        kind: 'BLOCKED',
        message: registrationSourceUnavailable,
      }
    }
  }
}

function selectedAssetReference(
  id: string,
  vm: RegistrationVm,
): SelectedInventoryAsset {
  return { id, proxmox_node: vm.node, proxmox_vm_id: vm.vm_id }
}

function openExistingAsset(): void {
  const resolution = assetResolution.value
  const vm = selectedVm.value
  if (!isAdmin.value || !vm || resolution?.kind !== 'REGISTERED') return
  closeWizard()
  emit('open-existing', selectedAssetReference(resolution.assetId, vm))
}

function matchingApprovedAsset(
  instance: WorkspaceInstanceAdmin,
  expected: ApprovedRegistration,
): boolean {
  return (
    existingAssetAtVm(instance, expected.vm) &&
    instance.guacamole_connection_id === expected.connectionId &&
    (expected.powerEnabled === undefined || instance.vm_power_enabled === expected.powerEnabled) &&
    instance.assignment_type === 'POOL' &&
    instance.pool_id === expected.poolId &&
    instance.dedicated_environment_id === null
  )
}

function existingAssetAtVm(
  instance: WorkspaceInstanceAdmin,
  vm: RegistrationVm,
): boolean {
  return Boolean(
    instance.id &&
    instance.workspace_instance_id === instance.id &&
    instance.proxmox_node === vm.node &&
    instance.proxmox_vm_id === vm.vm_id,
  )
}

async function finishApprovedRegistration(
  instance: WorkspaceInstanceAdmin,
  expected: ApprovedRegistration,
): Promise<void> {
  const vm = expected.vm
  pendingApprovedRegistrations.delete(approvedRegistrationKey(vm))
  if (expected.autoAddress) {
    const isCurrent = currentAssetSelection()
    try {
      await enableAfterRegistration(instance.id, vm, isCurrent, instance)
    } catch (error) {
      if (!isCurrent()) return
      assetResolution.value = { kind: 'REGISTERED', assetId: instance.id }
      formError.value = unconfirmedMode + networkErrorHint(error)
      emit('connection-changed')
      return
    }
    if (!isCurrent()) return
  }
  closeWizard()
  emit('asset-registered', selectedAssetReference(instance.id, vm))
}

const completedInventoryAssetId = computed(() => {
  const result = operation.value
  const vm = selectedVm.value
  if (
    unifiedRegistration.value &&
    vm &&
    result?.mode === 'CREATE' &&
    result.status === 'COMPLETED' &&
    result.proxmox_node === vm.node &&
    result.proxmox_vm_id === vm.vm_id &&
    result.pool_id === inventoryPool.value?.id
  ) {
    return result.result_instance_id
  }
  return null
})

function openCompletedInventoryAsset(): void {
  const id = completedInventoryAssetId.value
  const vm = selectedVm.value
  if (!id || !vm || !isAdmin.value) return
  closeWizard()
  emit('asset-registered', selectedAssetReference(id, vm))
}

async function confirmApprovedRegistration(
  expected: ApprovedRegistration,
): Promise<void> {
  const listAssets = props.api.listWindowsAssets
  const isCurrent = currentAssetSelection()
  try {
    const response = await listAssets?.()
    if (!isCurrent() || !response) return
    const observed = response.items.filter((instance) =>
      existingAssetAtVm(instance, expected.vm),
    )
    if (observed.length === 1) {
      const existing = observed[0]
      if (
        matchingApprovedAsset(existing, expected) &&
        response.inventory_pool_id === expected.poolId
      ) {
        await finishApprovedRegistration(existing, expected)
      } else {
        pendingApprovedRegistrations.delete(
          approvedRegistrationKey(expected.vm),
        )
        assetResolution.value = { kind: 'REGISTERED', assetId: existing.id }
      }
      return
    }
    if (
      response.items.some(
        (instance) =>
          instance.guacamole_connection_id === expected.connectionId,
      )
    ) {
      assetResolution.value = {
        kind: 'BLOCKED',
        message:
          '核对发现这条已获准的 RDP 连接已被其他资产占用。请在资产列表核对。',
      }
    }
  } catch {
    // Preserve the original identity so the next action remains a readback.
  }
}

async function refreshApprovedRegistration(): Promise<void> {
  const pending = pendingApprovedRegistration.value
  if (!pending || submitting.value || !isAdmin.value) return
  submitting.value = true
  try {
    await confirmApprovedRegistration(pending)
  } finally {
    submitting.value = false
  }
}

async function registerApprovedAsset(): Promise<void> {
  const vm = selectedVm.value
  const resolution = assetResolution.value
  const create = props.api.createWorkspaceInstance
  if (
    !vm ||
    resolution?.kind !== 'USE_APPROVED' ||
    !create ||
    !isAdmin.value ||
    addressBlocked.value ||
    submitting.value ||
    pendingApprovedRegistration.value
  )
    return

  const key = approvedRegistrationKey(vm)
  const isCurrent = currentAssetSelection()
  submitting.value = true
  formError.value = ''
  let expected: ApprovedRegistration | undefined
  try {
    const prepared = await props.api.prepareWindowsAssetInventory?.()
    if (!isCurrent()) return
    if (!inventoryPoolIsConfirmed(prepared)) {
      formError.value = '无法确认资产库，请刷新来源后重试。'
      return
    }
    expected = {
      vm,
      connectionId: resolution.option.connection_id,
      poolId: prepared.id,
      autoAddress: autoAddress.value,
      powerEnabled: props.api.getVmPowerAsset ? form.powerEnabled : undefined,
    }
    const result = await create({
      pve_selection_marker: vm.selection_marker,
      rdp_source_version_marker: resolution.option.source_version_marker,
      pool_id: prepared.id,
      pool_config_version: prepared.pool_config_version,
      proxmox_node: vm.node,
      proxmox_vm_id: vm.vm_id,
      vm_name: vm.name,
      guacamole_connection_id: expected.connectionId,
      status: 'MAINTENANCE',
      ...(expected.powerEnabled !== undefined ? { vm_power_enabled: expected.powerEnabled } : {}),
    })
    if (!result || !matchingApprovedAsset(result, expected))
      throw new Error('unexpected registration response')
    if (isCurrent()) await finishApprovedRegistration(result, expected)
  } catch (error) {
    if (
      expected &&
      (!(error instanceof ApiError) ||
        error.status >= 500 ||
        error.status === 408)
    ) {
      pendingApprovedRegistrations.set(key, expected)
      if (isCurrent()) await confirmApprovedRegistration(expected)
    } else if (isCurrent()) {
      if (expected && error instanceof ApiError && error.status === 409) {
        assetResolution.value = {
          kind: 'BLOCKED',
          message: '虚拟机、连接或资产库状态已变化，请刷新来源。',
        }
      } else {
        formError.value = expected
          ? fixedErrorMessage(error)
          : '无法确认资产库，请刷新来源后重试。'
      }
    }
  } finally {
    submitting.value = false
  }
}

async function advanceToReview(): Promise<void> {
  if (submitting.value) return
  if (unifiedRegistration.value) {
    if (!showCredentialForm.value || !validateForm(false)) return
    if (!inventoryPool.value) {
      const isCurrent = currentAssetSelection()
      submitting.value = true
      try {
        const prepared = await props.api.prepareWindowsAssetInventory?.()
        if (!isCurrent()) return
        if (!inventoryPoolIsConfirmed(prepared))
          throw new Error('asset inventory unavailable')
        inventoryPool.value = prepared
        form.poolId = prepared.id
      } catch {
        if (isCurrent()) formError.value = '无法确认资产库，请刷新来源后重试。'
        return
      } finally {
        submitting.value = false
      }
    }
  }
  if (validateForm()) {
    wizardStep.value = 'REVIEW'
    clearFormErrors()
  }
}

function backToForm(): void {
  if (submitting.value) return
  if (wizardMode.value === 'CREDENTIAL_UPDATE') operationKey.value = null
  wizardStep.value = 'FORM'
  formError.value = ''
}

function isUnknownSubmitError(error: unknown): boolean {
  return (
    !(error instanceof ApiError) || [408, 502, 503, 504].includes(error.status)
  )
}

async function finishNetworkMode(next: ResourceOnboardingOperation) {
  const isCurrent = currentOperationRequest(next.id)
  savingMode.value = true
  try {
    if (next.mode === 'CREATE') {
      const vm = selectedVm.value
      if (!vm || next.operation_key !== operationKey.value ||
          next.proxmox_node !== vm.node || next.proxmox_vm_id !== vm.vm_id ||
          (next.pve_selection_marker != null && next.pve_selection_marker !== vm.selection_marker) ||
          !next.result_instance_id)
        throw new Error('Unexpected registration')
      await enableAfterRegistration(next.result_instance_id, vm, isCurrent)
    } else {
      const asset = selectedInstance.value
      if (!asset?.network || asset.id !== next.instance_id || addressMode.value !== 'MANUAL' ||
          asset.network.mode !== 'AUTO') throw new Error('Asset changed')
      await confirmManualTarget(asset, isCurrent)
      await setMode(asset.id, 'MANUAL', asset.network.revision)
    }
    if (isCurrent()) modeResult.value = 'saved'
  } catch (error) {
    if (isCurrent()) {
      networkError.value = networkErrorHint(error)
      modeResult.value = 'unknown'
    }
  } finally {
    if (isCurrent()) {
      savingMode.value = false
      emit('completed', next)
    }
  }
}

function schedulePoll(next: ResourceOnboardingOperation): void {
  clearPoll()
  if (
    !props.api.getResourceOnboardingOperation ||
    terminalStatuses.has(next.status) ||
    next.status === 'NEEDS_ATTENTION'
  ) {
    if (next.status === 'COMPLETED' && !reportedCompletions.has(next.id)) {
      reportedCompletions.add(next.id)
      if ((next.mode === 'CREATE' && autoAddress.value) ||
          (next.mode === 'CREDENTIAL_UPDATE' && addressMode.value !== selectedInstance.value?.network?.mode &&
           selectedInstance.value?.network && props.api.updateAssetNetwork)) {
        void finishNetworkMode(next)
      } else emit('completed', next)
    }
    return
  }
  polling.value = true
  pollTimer = setTimeout(() => {
    void refreshOperation()
  }, 1500)
}

function currentOperationRequest(id?: string): () => boolean {
  const revision = operationRevision
  const userId = props.user.id
  const api = props.api
  return () =>
    revision === operationRevision &&
    wizardOpen.value &&
    isAdmin.value &&
    api === props.api &&
    props.user.id === userId &&
    (!id || operation.value?.id === id)
}

function checkOperationTarget(result: ResourceOnboardingOperation): void {
  if (wizardMode.value !== 'CREDENTIAL_UPDATE') return
  const instance = selectedInstance.value
  if (!instance || result.mode !== 'CREDENTIAL_UPDATE' ||
      result.instance_id !== instance.id || result.operation_key !== operationKey.value ||
      (result.result_instance_id != null && result.result_instance_id !== instance.id) ||
      (instance.proxmox_node && result.proxmox_node !== instance.proxmox_node) ||
      (instance.proxmox_vm_id != null && result.proxmox_vm_id !== instance.proxmox_vm_id))
    throw new Error('Unexpected connection update')
}

async function findSubmittedUpdate(): Promise<void> {
  const asset = selectedInstance.value
  const list = props.api.listResourceOnboardingOperations
  const key = operationKey.value
  if (!asset || !list || !key || submitting.value || operation.value || !isAdmin.value) return
  const isCurrent = currentOperationRequest()
  submitting.value = true
  try {
    const page = await list({ instanceId: asset.id, offset: 0, limit: 100 })
    if (!isCurrent()) return
    const matches = page.items.filter((item) => item.operation_key === key)
    if (matches.length !== 1) {
      operationError.value = '暂未找到唯一匹配的更新记录，请稍后再核对，勿重复提交。'
      return
    }
    const match = matches[0]
    checkOperationTarget(match)
    if (!match.id) throw new Error('Missing operation')
    operation.value = match
    unknownSubmitAvailable.value = false
    operationError.value = ''
    schedulePoll(match)
  } catch {
    if (isCurrent()) operationError.value = '暂时无法核实这台资产的原操作，请稍后核对。'
  } finally {
    if (isCurrent()) submitting.value = false
  }
}

async function refreshOperation(): Promise<void> {
  const current = operation.value
  const getOperation = props.api.getResourceOnboardingOperation
  if (!current || !getOperation || submitting.value || checkingOperation.value) return
  const isCurrent = currentOperationRequest(current.id)
  checkingOperation.value = true
  try {
    const next = await getOperation(current.id)
    if (!isCurrent()) return
    checkOperationTarget(next)
    if (next.id !== current.id) throw new Error('unexpected operation response')
    operation.value = next
    if (next.credentials_received || terminalStatuses.has(next.status)) clearCredentialFields()
    operationError.value = ''
    schedulePoll(next)
  } catch (error) {
    if (!isCurrent()) return
    polling.value = false
    operationError.value = current.mode === 'CREDENTIAL_UPDATE'
      ? '暂时无法核实更新结果，请核对原操作，勿重复提交。'
      : fixedErrorMessage(error, '操作状态暂时无法确认')
  } finally {
    if (isCurrent()) checkingOperation.value = false
  }
}

async function submitOperation(): Promise<void> {
  if (submitting.value || checkingOperation.value || !isAdmin.value) return
  if (unifiedRegistration.value && !showCredentialForm.value) return
  if (operation.value?.status === 'NEEDS_ATTENTION') {
    await confirmOperation()
    return
  }
  if (operation.value && !operationCanResendCredentials.value) return
  if (!operation.value && !validateForm()) return
  if (changedMode.value && addressMode.value === 'MANUAL') confirmedManualHost.value = form.hostname.trim()
  if (changedMode.value && (addressMode.value === 'AUTO' || changedFields.value.length === 1) &&
      selectedInstance.value?.network) {
    const asset = selectedInstance.value
    const isCurrent = currentOperationRequest()
    submitting.value = true
    try {
      if (addressMode.value === 'MANUAL') await confirmManualTarget(asset, isCurrent)
      await setMode(asset.id, addressMode.value, selectedInstance.value.network.revision)
      if (isCurrent()) {
        closeWizard()
        emit('connection-changed')
      }
    } catch (error) {
      if (!isCurrent()) return
      clearCredentialFields()
      wizardStep.value = 'FORM'
      connectionBlocked.value = networkErrorHint(error) || '地址模式尚未确认。请刷新资产列表，核对原设置后再操作。'
      emit('connection-changed')
    } finally {
      if (isCurrent() || !wizardOpen.value) submitting.value = false
    }
    return
  }
  const createOperation = props.api.createResourceOnboardingOperation
  if (!createOperation) {
    operationError.value = '当前暂时无法登记资产。请刷新后重试。'
    return
  }
  submitting.value = true
  operationError.value = ''
  const currentId = operation.value?.id
  const isCurrent = currentOperationRequest(currentId)
  try {
    const result = await createOperation(currentPayload())
    if (!isCurrent()) return
    checkOperationTarget(result)
    if (currentId && result.id !== currentId)
      throw new Error('unexpected operation response')
    operation.value = result
    unknownSubmitAvailable.value = false
    wizardStep.value = 'RESULT'
    if (result.credentials_received || terminalStatuses.has(result.status)) clearCredentialFields()
    schedulePoll(result)
  } catch (error) {
    if (!isCurrent()) return
    if (wizardMode.value === 'CREDENTIAL_UPDATE' && error instanceof ApiError &&
        [403, 404, 409].includes(error.status) && !currentId) {
      clearCredentialFields()
      wizardStep.value = 'FORM'
      connectionBlocked.value = connectionConflictLabels[error.code] ??
        fixedReasonLabels[error.code] ?? '资产绑定或占用状态已变化，请重新读取。'
      return
    }
    operationError.value = fixedErrorMessage(error)
    if (isUnknownSubmitError(error) || (wizardMode.value === 'CREDENTIAL_UPDATE' &&
      error instanceof ApiError && error.status >= 500)) {
      if (wizardMode.value === 'CREDENTIAL_UPDATE') {
        clearCredentialFields()
        operationError.value = '连接更新结果未知，请核对原操作，勿重复提交。'
      }
      unknownSubmitAvailable.value = true
      wizardStep.value = 'RESULT'
    } else {
      formError.value = operationError.value
    }
  } finally {
    submitting.value = false
  }
}

async function confirmOperation(): Promise<void> {
  const current = operation.value
  const confirm = props.api.confirmResourceOnboardingOperation
  if (!current || !confirm || submitting.value || checkingOperation.value) return
  const isCurrent = currentOperationRequest(current.id)
  submitting.value = true
  operationError.value = ''
  try {
    const next = await confirm(current.id)
    if (!isCurrent()) return
    checkOperationTarget(next)
    if (next.id !== current.id) throw new Error('unexpected operation response')
    operation.value = next
    if (next.credentials_received || terminalStatuses.has(next.status)) clearCredentialFields()
    schedulePoll(next)
  } catch (error) {
    if (!isCurrent()) return
    operationError.value = current.mode === 'CREDENTIAL_UPDATE'
      ? '暂时无法确认原任务是否继续，请先核对原操作。'
      : fixedErrorMessage(error, '原操作暂时无法确认')
  } finally {
    submitting.value = false
  }
}

onMounted(() => {
  void loadCapabilities()
})

onBeforeUnmount(() => {
  formOptionsRevision += 1
  assetResolutionRevision += 1
  operationRevision += 1
  clearPoll()
  clearPreview()
  clearCredentialFields()
})

watch([() => props.user.id, isAdmin, () => props.api], () => {
  if (wizardOpen.value) closeWizard()
  capability.value = null
  void loadCapabilities()
})
</script>

<template>
  <div
    v-if="isAdmin"
    class="onboarding-entry"
    data-testid="resource-onboarding-entry"
  >
    <button
      v-if="!hideCreateEntry"
      :class="entryTone === 'secondary' ? 'secondary-button' : 'primary-button'"
      type="button"
      data-testid="open-resource-onboarding"
      :disabled="
        !supportsUnifiedRegistration && (!capabilityReady || !supportsCreate)
      "
      @click="openCreateWizard"
    >
      {{
        api.prepareWindowsAssetInventory ? '新增 Windows 资产' : '新增 RDP 连接'
      }}
    </button>
    <span
      v-if="capabilityState === 'LOADING'"
      class="onboarding-capability-note"
      role="status"
    >
      正在读取接入能力…
    </span>
    <span
      v-else-if="
        capabilityReady &&
        effectiveCertificatePolicy === 'COMPANY_TEST_VM_EXCEPTION'
      "
      class="onboarding-capability-note"
      data-testid="resource-onboarding-certificate-policy"
      role="status"
    >
      公司测试环境证书例外（保留NLA）已由受控站点策略启用；页面不会提供逐台批准、跳过
      NLA 或修改证书的选项。
    </span>
    <span
      v-else-if="capabilityReady"
      class="onboarding-capability-note"
      data-testid="resource-onboarding-certificate-policy"
      role="status"
    >
      新连接使用严格证书校验；页面不提供跳过证书或 NLA 的选项。
    </span>
    <span
      v-else-if="capabilityState !== 'AVAILABLE' || !supportsCreate"
      class="onboarding-capability-note"
      data-testid="resource-onboarding-unavailable"
      role="status"
    >
      {{ capabilityMessage || '接入能力暂不可用。' }}
      <code v-if="capabilityErrorCode">{{ capabilityErrorCode }}</code>
    </span>
  </div>

  <div
    v-if="wizardOpen"
    class="modal-backdrop"
    role="presentation"
    data-testid="resource-onboarding-backdrop"
  >
    <section
      ref="dialog"
      class="modal-card onboarding-modal"
      role="dialog"
      aria-modal="true"
      aria-labelledby="resource-onboarding-title"
    >
      <div class="panel-heading">
        <div>
          <p class="eyebrow">管理员资源接入</p>
          <h2 id="resource-onboarding-title">
            {{
              wizardMode === 'CREATE'
                ? inventoryRegistration
                  ? '新增 Windows 资产'
                  : '准备新 RDP 连接并登记'
                : '编辑 RDP 连接'
            }}
          </h2>
        </div>
        <button
          class="icon-button"
          type="button"
          aria-label="关闭"
          :disabled="submitting || savingMode"
          @click="closeWizard"
        >
          ×
        </button>
      </div>

      <ol
        v-if="showCredentialForm"
        class="onboarding-progress"
        aria-label="接入向导步骤"
      >
        <li :class="{ active: wizardStep === 'FORM' }">1. {{ wizardMode === 'CREATE' ? '填写业务字段' : '修改连接' }}</li>
        <li :class="{ active: wizardStep === 'REVIEW' }">2. 审阅</li>
        <li :class="{ active: wizardStep === 'RESULT' }">3. 查看操作状态</li>
      </ol>

      <form
        v-if="wizardStep === 'FORM'"
        class="onboarding-form"
        :class="{ 'edit-connection': wizardMode === 'CREDENTIAL_UPDATE' }"
        @submit.prevent="advanceToReview"
      >
        <template v-if="wizardMode === 'CREATE'">
          <label for="onboarding-vm"
            >来源虚拟机
            <select
              id="onboarding-vm"
              v-model="form.vmMarker"
              data-testid="onboarding-vm"
              :disabled="loadingFormOptions || submitting"
            >
              <option value="">请选择受控来源中的虚拟机</option>
              <option
                v-for="vm in registrationVms"
                :key="vm.selection_marker"
                :value="vm.selection_marker"
              >
                {{ vm.name }} · {{ vm.node }} / {{ vm.vm_id }} · {{ vm.status }}
              </option>
            </select>
            <span v-if="fieldErrors.vmMarker" class="field-error">{{
              fieldErrors.vmMarker
            }}</span>
          </label>
          <button
            class="secondary-button compact-button"
            type="button"
            :disabled="loadingFormOptions || submitting"
            data-testid="reload-onboarding-options"
            @click="loadFormOptions()"
          >
            {{ loadingFormOptions ? '读取中…' : '刷新来源' }}
          </button>
          <button
            v-if="unifiedRegistration && nextVmPageOffset !== null"
            class="secondary-button compact-button"
            type="button"
            :disabled="loadingFormOptions || submitting"
            data-testid="load-more-onboarding-vms"
            @click="loadFormOptions(nextVmPageOffset)"
          >
            加载更多虚拟机
          </button>
          <p v-if="formOptionsError" class="form-error" role="alert">
            {{ formOptionsError }}
          </p>

          <template v-if="unifiedRegistration">
            <p
              v-if="
                pendingApprovedRegistration &&
                assetResolution?.kind !== 'BLOCKED'
              "
              class="notice"
              role="status"
            >
              {{ approvedResultUnconfirmed }}
            </p>
            <p
              v-else-if="assetResolution?.kind === 'CHECKING'"
              class="muted"
              role="status"
            >
              正在核对登记状态和 RDP 连接…
            </p>
            <p
              v-else-if="assetResolution?.kind === 'REGISTERED'"
              class="notice"
              role="status"
            >
              这台虚拟机已登记为 Windows 资产。
            </p>
            <p
              v-else-if="assetResolution?.kind === 'USE_APPROVED'"
              class="notice"
              role="status"
              data-testid="onboarding-approved-connection"
            >
              将使用已获准的 RDP 连接「{{
                assetResolution.option.display_label
              }}」，登记为未分配资产。
            </p>
            <p
              v-else-if="assetResolution?.kind === 'BLOCKED'"
              class="form-error"
              role="alert"
            >
              {{ assetResolution.message }}
            </p>
            <p
              v-else-if="
                assetResolution?.kind === 'NEW_CONNECTION' && !supportsCreate
              "
              class="form-error"
              role="status"
            >
              {{
                capabilityState === 'LOADING'
                  ? '正在读取新连接接入能力…'
                  : '这台虚拟机需要配置新连接，接入能力暂不可用。'
              }}
            </p>
          </template>

          <AssetPowerPreference
            v-if="api.getVmPowerAsset && (!unifiedRegistration || assetResolution?.kind === 'USE_APPROVED' || assetResolution?.kind === 'NEW_CONNECTION')"
            v-model="form.powerEnabled"
            :disabled="submitting || !!pendingApprovedRegistration"
          />
          <label v-if="!inventoryRegistration" for="onboarding-assignment"
            >归属类型
            <select
              id="onboarding-assignment"
              v-model="form.assignmentType"
              data-testid="onboarding-assignment"
            >
              <option value="POOL">共享池</option>
              <option value="DEDICATED">专属环境</option>
            </select>
          </label>
          <label
            v-if="!inventoryRegistration && form.assignmentType === 'POOL'"
            for="onboarding-pool"
            >共享池
            <select
              id="onboarding-pool"
              v-model="form.poolId"
              data-testid="onboarding-pool"
            >
              <option value="">请选择共享池</option>
              <option
                v-for="pool in availablePools"
                :key="pool.id"
                :value="pool.id"
              >
                {{ pool.name }}
                {{ pool.enabled ? '' : '（待启用）' }}
              </option>
            </select>
            <span v-if="!availablePools.length" class="muted"
              >当前没有已配置兼容性标识的共享池可供选择。</span
            >
            <span v-if="fieldErrors.poolId" class="field-error">{{
              fieldErrors.poolId
            }}</span>
          </label>
          <label v-else-if="!inventoryRegistration" for="onboarding-environment"
            >专属环境
            <select
              id="onboarding-environment"
              v-model="form.dedicatedEnvironmentId"
              data-testid="onboarding-environment"
            >
              <option value="">请选择专属环境</option>
              <option
                v-for="environment in availableEnvironments"
                :key="environment.id"
                :value="environment.id"
              >
                {{ environment.name }}
              </option>
            </select>
            <span v-if="!availableEnvironments.length" class="muted"
              >当前没有可用的专属环境选项。</span
            >
            <span
              v-if="fieldErrors.dedicatedEnvironmentId"
              class="field-error"
              >{{ fieldErrors.dedicatedEnvironmentId }}</span
            >
          </label>
          <label
            v-if="
              !inventoryRegistration &&
              form.assignmentType === 'POOL' &&
              selectedPool?.pool_config_version
            "
            class="checkbox-label full-width"
            for="onboarding-pool-ready"
          >
            <input
              id="onboarding-pool-ready"
              v-model="form.poolReadyConfirmed"
              data-testid="onboarding-pool-ready"
              type="checkbox"
            />
            我确认这台 VM 已按共享池的客户端、驱动和清理要求准备好
          </label>
          <p
            v-if="fieldErrors.poolReadyConfirmed"
            class="field-error"
            role="alert"
          >
            {{ fieldErrors.poolReadyConfirmed }}
          </p>
        </template>
        <template v-else>
          <p class="notice">
            {{ selectedInstance?.vm_name }} · VM {{ selectedInstance?.proxmox_vm_id }}
          </p>
          <p v-if="loadingFormOptions" role="status">正在核对当前连接和占用状态…</p>
          <p v-else-if="connectionBlocked" class="form-error" role="alert">{{ connectionBlocked }}</p>
          <p v-else class="muted">仅更新平台保存的连接信息，不会修改 Windows 账号。自动启停请在资产设置中调整。</p>
        </template>

          <fieldset v-if="showAddressChoice" class="network-mode full-width" :disabled="submitting || !!pendingApprovedRegistration || lockMode">
            <legend>地址获取方式</legend>
            <div class="network-options">
              <label>
                <input v-model="addressMode" type="radio" name="address-mode" value="AUTO" data-testid="address-auto" />
                自动获取（推荐）
              </label>
              <label>
                <input v-model="addressMode" type="radio" name="address-mode" value="MANUAL" data-testid="address-manual" />
                手动指定
              </label>
            </div>
            <template v-if="autoAddress">
              <div class="network-options">
                <span v-if="checkingAddress" role="status">正在通过 Guest Agent 读取地址…</span>
                <strong v-else-if="previewAddress" role="status">预览 IPv4：{{ previewAddress }}</strong>
                <span v-else class="form-error" role="alert">{{ previewError || '尚未核对地址' }}</span>
                <button
                  type="button"
                  class="secondary-button compact-button"
                  :disabled="checkingAddress"
                  data-testid="discover-address"
                  @click="discoverAddress"
                >
                  重新检测
                </button>
              </div>
              <p v-if="selectedInstance?.network?.subnet" class="muted">允许网段：{{ selectedInstance.network.subnet }}</p>
              <p v-else-if="preview?.subnet" class="muted">预览网段：{{ preview.subnet }}</p>
              <p class="muted">仅预览 Guest Agent 返回的管理地址。保存时才会核对绑定和地址冲突，连接时重新获取，不回退到历史地址。</p>
              <p v-if="!editing" class="muted">登记后会核对并启用自动获取。请保持窗口打开，直至地址模式确认完成。</p>
            </template>
            <p v-else-if="assetResolution?.kind === 'USE_APPROVED'" class="muted">沿用已获准 RDP 连接中的地址。</p>
            <p v-else class="muted">请确认固定地址确实属于这台虚拟机。地址改变后需要手动更新。</p>
            <p v-if="lockMode" class="muted">如需切换地址模式，请先撤销未保存的连接修改。地址模式与凭据需分开保存。</p>
            <p v-if="changedMode" class="muted">请先保存地址模式，再重新打开「编辑连接」修改凭据或端口。</p>
          </fieldset>
          <template v-if="showCredentialForm">
            <label v-if="!autoAddress" for="onboarding-hostname"
              >主机地址
              <input
                id="onboarding-hostname"
                v-model="form.hostname"
                data-testid="onboarding-hostname"
                maxlength="255"
                autocomplete="off"
                placeholder="例如 192.0.2.10"
              />
              <span v-if="fieldErrors.hostname" class="field-error">{{
                fieldErrors.hostname
              }}</span>
            </label>
            <label for="onboarding-port"
              >端口
              <input
                id="onboarding-port"
                v-model="form.port"
                :disabled="changedMode"
                data-testid="onboarding-port"
                inputmode="numeric"
                autocomplete="off"
              />
              <span v-if="fieldErrors.port" class="field-error">{{
                fieldErrors.port
              }}</span>
            </label>
            <label for="onboarding-username"
              >Windows 用户名
              <input
                id="onboarding-username"
                v-model="form.username"
                :disabled="changedMode"
                data-testid="onboarding-username"
                maxlength="255"
                :autocomplete="wizardMode === 'CREATE' ? 'username' : 'off'"
              />
              <span v-if="fieldErrors.username" class="field-error">{{
                fieldErrors.username
              }}</span>
            </label>
            <label for="onboarding-password"
              >{{ wizardMode === 'CREATE' ? 'Windows 密码' : 'Windows 密码（留空沿用原密码）' }}
              <input
                id="onboarding-password"
                v-model="form.password"
                :disabled="changedMode"
                data-testid="onboarding-password"
                type="password"
                autocomplete="new-password"
              />
              <span v-if="fieldErrors.password" class="field-error">{{
                fieldErrors.password
              }}</span>
            </label>
            <label for="onboarding-domain"
              >{{ wizardMode === 'CREATE' ? '域（可选）' : '域（删除原内容可清空）' }}
              <input
                id="onboarding-domain"
                v-model="form.domain"
                :disabled="changedMode"
                data-testid="onboarding-domain"
                maxlength="255"
                autocomplete="off"
              />
              <span v-if="fieldErrors.domain" class="field-error">{{
                fieldErrors.domain
              }}</span>
            </label>
          </template>

        <p v-if="showCredentialForm && wizardMode === 'CREDENTIAL_UPDATE'" class="muted onboarding-security-note">
          仅更新这台资产的连接，无需重启服务。系统不会显示原密码或修改 Windows 账号。请确认新地址仍指向这台资产。
        </p>
        <p v-else-if="showCredentialForm" class="muted onboarding-security-note">
          密码只在本页内存中使用；接受后立即清除，不写入 URL、localStorage 或
          sessionStorage。配置完成不等于 Windows 登录验证。
        </p>
        <p v-if="formError" class="form-error" role="alert">{{ formError }}</p>
        <div class="form-actions">
          <button
            class="secondary-button"
            type="button"
            :disabled="submitting"
            @click="closeWizard"
          >
            取消
          </button>
          <button
            v-if="connectionBlocked && selectedInstance && api.listAssetOperations"
            class="secondary-button"
            type="button"
            @click="showConnectionOperations"
          >
            查看操作记录
          </button>
          <button
            v-if="connectionBlocked && selectedInstance"
            class="primary-button"
            type="button"
            data-testid="reload-asset-connection"
            @click="openUpdateWizard(selectedInstance)"
          >
            重新读取
          </button>
          <button
            v-if="pendingApprovedRegistration"
            class="primary-button"
            type="button"
            data-testid="confirm-approved-registration"
            :disabled="submitting"
            @click="refreshApprovedRegistration"
          >
            核对原登记结果
          </button>
          <button
            v-else-if="assetResolution?.kind === 'REGISTERED'"
            class="primary-button"
            type="button"
            data-testid="onboarding-open-existing"
            @click="openExistingAsset"
          >
            查看现有资产
          </button>
          <button
            v-else-if="assetResolution?.kind === 'USE_APPROVED'"
            class="primary-button"
            type="button"
            data-testid="onboarding-register-approved"
            :disabled="submitting || addressBlocked"
            @click="registerApprovedAsset"
          >
            {{ submitting ? '登记中…' : '登记资产' }}
          </button>
          <button
            v-else-if="showCredentialForm"
            class="primary-button"
            type="submit"
            data-testid="review-onboarding"
            :disabled="
              submitting ||
              addressBlocked ||
              loadingFormOptions ||
              (inventoryRegistration && !unifiedRegistration && !inventoryPool)
            "
          >
            审阅并继续
          </button>
        </div>
      </form>

      <section
        v-else-if="wizardStep === 'REVIEW'"
        class="onboarding-review"
        data-testid="onboarding-review"
      >
        <p v-if="wizardMode === 'CREDENTIAL_UPDATE'" class="muted">
          本次修改：{{ changedFields.join('、') }}。请核对目标资产和更新后的连接信息。
        </p>
        <p v-else class="muted">
          请确认以下业务字段。点击提交后后台只会创建一个受控操作，不能在此页面编辑内部
          CID、目录或命令。
        </p>
        <dl class="data-list">
          <div v-if="wizardMode === 'CREATE'">
            <dt>来源虚拟机</dt>
            <dd>
              {{ selectedVm?.name }} · {{ selectedVm?.node }} /
              {{ selectedVm?.vm_id }}
            </dd>
          </div>
          <div v-else>
            <dt>目标实例</dt>
            <dd>
              {{ selectedInstance?.vm_name }} ·
              {{ selectedInstance?.proxmox_node }} /
              {{ selectedInstance?.proxmox_vm_id }}
            </dd>
          </div>
          <div>
            <dt>归属</dt>
            <dd>{{ selectedAssignmentLabel }}</dd>
          </div>
            <div v-if="wizardMode === 'CREATE' && api.getVmPowerAsset">
              <dt>自动启停</dt>
              <dd>{{ form.powerEnabled ? '开启' : '关闭' }}</dd>
            </div>
            <div v-if="showAddressChoice">
              <dt>地址获取方式</dt>
              <dd>{{ autoAddress ? '自动获取（Guest Agent）' : '手动指定' }}</dd>
            </div>
            <div v-if="!autoAddress || previewAddress">
              <dt>{{ autoAddress ? '预览地址' : '主机地址' }}</dt>
              <dd>{{ autoAddress ? previewAddress : form.hostname.trim() }}</dd>
            </div>
            <div>
              <dt>端口</dt>
              <dd>{{ form.port }}</dd>
            </div>
            <div>
              <dt>用户名</dt>
              <dd>{{ form.username.trim() }}</dd>
            </div>
            <div>
              <dt>域</dt>
              <dd>{{ form.domain.trim() || (connection?.domain ? '明确清空' : '未填写') }}</dd>
            </div>
          <div>
            <dt>密码</dt>
            <dd>{{ form.password ? '已填写（不会显示）' : '沿用原密码' }}</dd>
          </div>
        </dl>
        <p v-if="wizardMode === 'CREDENTIAL_UPDATE'" class="notice">
          更新期间仅这台资产暂停新申请，其他资产的连接和文件传输不受影响。保存后不会自动尝试登录 Windows。
        </p>
        <p v-else class="notice">
          提交后后台会按状态推进；当前会话繁忙时显示等待，不会强制断开或自动试探密码。
        </p>
        <p v-if="changedMode && changedFields.length > 1" class="muted">
          先保存并核对你指定的固定地址，再切换为手动模式。请保持此窗口打开，并核对两项结果。
        </p>
        <p v-if="formError" class="form-error" role="alert">{{ formError }}</p>
        <div class="form-actions">
          <button
            class="secondary-button"
            type="button"
            :disabled="submitting"
            @click="backToForm"
          >
            返回修改
          </button>
          <button
            class="primary-button"
            type="button"
            data-testid="submit-onboarding"
            :disabled="submitting"
            @click="submitOperation"
          >
            {{ submitting ? '提交中…' : '确认并提交一次' }}
          </button>
        </div>
      </section>

      <section v-else class="onboarding-result" data-testid="onboarding-result">
        <div v-if="operation" class="onboarding-operation-status">
          <p class="eyebrow">操作状态</p>
          <h3 role="status">{{ savingMode ? '正在核对地址模式' : modeResult === 'unknown' ? '地址模式待核对' : currentStatusLabel }}</h3>
          <p class="muted">
            阶段：{{ currentStageLabel }}
          </p>
          <p v-if="operation.reason_code !== 'NONE' && !(connectionNotice && ['WAITING_FOR_IDLE', 'INPUT_NOT_RECEIVED', 'INPUT_REQUIRED'].includes(operation.reason_code))" class="notice">
            {{ operation.mode === 'CREDENTIAL_UPDATE'
              ? connectionConflictLabels[operation.reason_code] ?? codeLabel(operation.reason_code)
              : codeLabel(operation.reason_code) }}
            <code>{{ operation.reason_code }}</code>
          </p>
          <dl class="data-list">
            <div v-if="operation.mode === 'CREDENTIAL_UPDATE'">
              <dt>目标资产</dt>
              <dd>{{ selectedInstance?.vm_name }} · VM {{ operation.proxmox_vm_id }}</dd>
            </div>
            <div>
              <dt>操作 ID</dt>
              <dd>{{ operation.id }}</dd>
            </div>
            <div>
              <dt>凭据接收</dt>
              <dd>
                {{
                  operation.credentials_received ? '已接收并清除页面输入'
                    : operation.status === 'FAILED' && operation.reason_code === 'INPUT_NOT_RECEIVED'
                      ? '未收到' : '尚未确认接收'
                }}
              </dd>
            </div>
            <div v-if="operation.mode === 'CREATE' && operation.result_instance_id">
              <dt>登记实例</dt>
              <dd>{{ operation.result_instance_id }}</dd>
            </div>
          </dl>
          <p v-if="savingMode" class="notice" role="status">正在核对并保存地址模式，请保持窗口打开。</p>
          <p v-else-if="modeResult === 'unknown'" class="form-error" role="alert">
            {{ operation.mode === 'CREATE' ? unconfirmedMode : '连接配置已保存，但地址模式尚未确认。请刷新资产列表核对，勿重复提交。' }}
            {{ networkError }}
          </p>
          <p v-else-if="modeResult === 'saved'" class="notice" role="status">已确认地址模式：{{ addressMode === 'AUTO' ? '自动获取' : '手动指定' }}。</p>
          <p v-else-if="connectionNotice" class="notice">{{ connectionNotice }}</p>
          <p v-else-if="operation.status === 'WAITING_FOR_IDLE'" class="notice">
            当前有活动会话，后台会等待空闲后继续；不会强制断开。
          </p>
          <p
            v-else-if="
              inventoryRegistration && operation.status === 'COMPLETED'
            "
            class="notice"
          >
            资产已登记，尚未分配。可在医院远程配置中选择这台资产。
          </p>
          <p
            v-else-if="
              operation.status === 'APPLYING' ||
              operation.status === 'REGISTERING'
            "
            class="notice"
          >
            后台正在处理，页面只读取原操作状态。
          </p>
          <p v-else-if="operation.status === 'NEEDS_ATTENTION'" class="notice">
            效果暂时无法确认。只能确认原操作，页面不会重新发布或盲目显示成功。
          </p>
          <p v-if="awaitingMode" class="notice warning-notice" role="status">
            地址模式将在原任务完成后另行保存。若提前关闭页面，请在「编辑连接」核对地址模式，切勿重复登记。
          </p>
          <p v-if="operationError" class="form-error" role="alert">
            {{ operationError }}
          </p>
          <div class="form-actions">
            <button
              v-if="operation.mode === 'CREDENTIAL_UPDATE' && operation.status === 'AWAITING_INPUT' && api.listAssetOperations"
              class="secondary-button"
              type="button"
              :disabled="submitting || checkingOperation"
              @click="showConnectionOperations"
            >
              查看操作记录
            </button>
            <button
              v-if="completedInventoryAssetId"
              class="primary-button"
              type="button"
              :disabled="savingMode"
              data-testid="view-onboarded-asset"
              @click="openCompletedInventoryAsset"
            >
              查看已登记资产
            </button>
            <button
              v-if="operation.mode === 'CREDENTIAL_UPDATE' && !operationIsTerminal && !polling && api.getResourceOnboardingOperation"
              class="secondary-button"
              type="button"
              data-testid="check-update-operation"
              :disabled="submitting || checkingOperation"
              @click="refreshOperation"
            >
              {{ checkingOperation ? '正在核对…' : '核对原操作' }}
            </button>
            <button
              v-if="operationCanConfirm && api.confirmResourceOnboardingOperation"
              class="primary-button"
              type="button"
              data-testid="confirm-onboarding"
              :disabled="submitting || checkingOperation"
              @click="confirmOperation"
            >
              {{ submitting ? '确认中…' : operation.mode === 'CREDENTIAL_UPDATE' ? '继续原任务' : '确认原操作状态' }}
            </button>
            <button
              v-else-if="operationCanResendCredentials"
              class="primary-button"
              type="button"
              data-testid="resend-onboarding"
              :disabled="submitting || checkingOperation"
              @click="submitOperation"
            >
              {{ submitting ? '重送中…' : '使用相同操作键重送凭据' }}
            </button>
            <button
              v-if="
                operation.mode === 'CREDENTIAL_UPDATE' || operationIsTerminal || operation.status === 'NEEDS_ATTENTION'
              "
              class="secondary-button"
              type="button"
              data-testid="close-onboarding-result"
              :disabled="savingMode"
              @click="closeWizard"
            >
              关闭
            </button>
          </div>
        </div>
        <div v-else class="onboarding-operation-status">
          <p class="form-error" role="alert">
            {{ operationError || '操作尚未返回状态。' }}
          </p>
          <p v-if="unknownSubmitAvailable && wizardMode === 'CREATE'" class="muted">
            网络结果未知时保留原操作键；重试只会重送同一操作，不会创建第二个
            CID。
          </p>
          <div v-if="unknownSubmitAvailable" class="form-actions">
            <button
              v-if="wizardMode === 'CREDENTIAL_UPDATE' && api.listResourceOnboardingOperations"
              class="primary-button"
              type="button"
              data-testid="locate-update-operation"
              :disabled="submitting"
              @click="findSubmittedUpdate"
            >
              {{ submitting ? '正在核对…' : '核对原操作' }}
            </button>
            <button
              v-if="wizardMode === 'CREDENTIAL_UPDATE' && api.listAssetOperations"
              class="secondary-button"
              type="button"
              :disabled="submitting"
              @click="showConnectionOperations"
            >
              查看操作记录
            </button>
            <button
              v-if="wizardMode === 'CREATE'"
              class="primary-button"
              type="button"
              data-testid="retry-onboarding"
              :disabled="submitting"
              @click="submitOperation"
            >
              {{ submitting ? '重试中…' : '使用相同操作键重试' }}
            </button>
            <button
              class="secondary-button"
              type="button"
              :disabled="submitting"
              @click="closeWizard"
            >
              关闭
            </button>
          </div>
        </div>
        <p v-if="!operation && operationError && wizardMode === 'CREATE'" class="muted">
          网络结果未知时请保持当前操作键；不要新建第二个操作。
        </p>
      </section>
    </section>
  </div>
</template>

<style scoped>
.network-mode {
  display: grid;
  gap: 10px;
  min-width: 0;
  margin: 0;
  padding: 12px;
  border: 1px solid var(--fe-border);
  border-radius: 8px;
}
.network-options,
.network-options label {
  display: flex;
  align-items: center;
  gap: 8px 16px;
  flex-wrap: wrap;
}
.network-options label { gap: 6px; cursor: pointer; }
.network-options input { width: 16px; height: 16px; }
.network-mode p { margin: 0; }
.edit-connection > p {
  margin: 0;
  overflow-wrap: anywhere;
}
@media (min-width: 700px) {
  .edit-connection {
    grid-template-columns: minmax(0, 1fr) minmax(0, 1fr);
  }
  .edit-connection > :not(label),
  .edit-connection > label[for='onboarding-domain'] {
    grid-column: 1 / -1;
  }
}
</style>
