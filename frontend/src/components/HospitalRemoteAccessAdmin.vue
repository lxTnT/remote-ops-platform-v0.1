<script setup lang="ts">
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
  safeErrorMessage,
  type Hospital,
  type HospitalDetailsResponse,
  type PlatformApi,
  type RemoteEnvironment,
  type RemoteEnvironmentInput,
  type RemoteEnvironmentPatchInput,
  type RemoteEnvironmentStatus,
  type WorkspaceInstanceAdmin,
  type WorkspaceInstanceStatus,
  type WorkspacePool,
  type WorkspaceReuseStatus,
} from '@/api/platform'
import { environmentTypeLabels } from '@/environmentType'
import EnvironmentTypeBadge from './EnvironmentTypeBadge.vue'
import StatePanel from './StatePanel.vue'
import {
  environmentBlocker,
  pendingPoolBlocker,
  registrationLabel,
  type HospitalResourceAction,
  type HospitalResourceContext,
} from './hospitalResourceActions'

const props = withDefaults(
  defineProps<{
    api: PlatformApi
    initialHospitalId?: string
    initialEnvironmentId?: string
    pools: WorkspacePool[]
    poolsLoaded?: boolean
    resourceReturn?: HospitalResourceContext
  }>(),
  { poolsLoaded: true, initialHospitalId: undefined, initialEnvironmentId: undefined, resourceReturn: undefined },
)

const emit = defineEmits<{
  close: []
  changed: []
  'inspect-asset': [assetId: string]
  'resource-action': [HospitalResourceAction]
}>()

const hospitals = ref<Hospital[]>([])
const selectedHospital = ref<HospitalDetailsResponse | null>(null)
const requestedHospitalId = ref<string>()
const query = ref('')
const state = ref<'idle' | 'loading' | 'ready' | 'error'>('idle')
const searching = ref(false)
const errorMessage = ref('')
const hospitalError = ref('')
const saving = ref(false)
const saveError = ref('')
const notice = ref('')
const targetNotice = ref('')
const requestedTarget = ref<{ hospitalId: string; environmentId?: string }>()
let deferredTarget = false
const editing = ref<RemoteEnvironment | null>(null)
const formOpen = ref(false)
const pendingPoolId = ref<string>()
const resumeSharedForm = ref(false)
const selectedAssetIds = ref<string[]>([])
const confirmAssetCleanup = ref(false)
const assetInventory = ref<
  Awaited<ReturnType<NonNullable<PlatformApi['listWindowsAssets']>>>
>()
const assetsLoading = ref(false)
const assetsError = ref('')
const assetSearch = ref('')
const invalidField = ref<'name' | 'assets' | 'pool'>()
let assetLoadGeneration = 0
const acknowledgedSave = ref<RemoteEnvironment>()
interface PendingSave {
  environmentId?: string
  submitted: EnvironmentForm
  knownIds?: string[]
  reviewedId?: string
}
const pendingSaves = reactive(new Map<string, PendingSave>())
let loadGeneration = 0
let hospitalSearchGeneration = 0
let saveGeneration = 0
const hospitalPanel = ref<HTMLElement | null>(null)
const pendingPoolPanel = ref<HTMLElement | null>(null)
const formDialog = ref<HTMLElement | null>(null)
let returnFocus: HTMLElement | null = null

type EnvironmentForm = Omit<RemoteEnvironmentInput, 'hospital_id'>

const emptyForm = (): EnvironmentForm => ({
  name: '',
  environment_type: 'PRODUCTION',
  access_vpn_entry: null,
  access_bastion_url: null,
  bastion_name: null,
  vpn_vendor: null,
  vpn_auth_type: null,
  workspace_policy: 'DEDICATED',
  workspace_pool_id: null,
  status: 'CONFIGURING',
  instructions: null,
  file_upload_enabled: true,
  file_download_enabled: false,
})

const form = reactive<EnvironmentForm>(emptyForm())
const environments = computed(
  () => selectedHospital.value?.remote_environments ?? [],
)
const hospitalCurrent = computed(
  () =>
    state.value === 'ready' &&
    selectedHospital.value?.id === requestedHospitalId.value,
)
const environmentsKnown = computed(
  () =>
    hospitalCurrent.value &&
    Array.isArray(selectedHospital.value?.remote_environments),
)
const pendingSave = computed(() =>
  selectedHospital.value
    ? pendingSaves.get(selectedHospital.value.id)
    : undefined,
)
const reviewedCandidate = computed(() => {
  const hospital = selectedHospital.value
  const pending = pendingSave.value
  if (!hospitalCurrent.value || !hospital || !pending?.reviewedId) return
  return matchingNewEnvironmentId(hospital, pending) === pending.reviewedId
    ? pending.reviewedId
    : undefined
})
const enabledPools = computed(() => props.pools.filter((pool) => pool.enabled))
const assetsEnabled = computed(() => Boolean(props.api.listWindowsAssets))
const currentAssetIds = computed(() => editing.value?.asset_ids ??
  assetInventory.value?.items.filter(belongsToEditingEnvironment).map((asset) => asset.id) ?? [],
)
const selectableAssets = computed(() => assetInventory.value?.items ?? [])
const visibleAssets = computed(() => {
  const selected = new Set(selectedAssetIds.value)
  const term = assetSearch.value.trim().toLowerCase()
  const vmId = /^(?:vm\s*)?(\d+)$/.exec(term)?.[1]
  const selectedAssets: WorkspaceInstanceAdmin[] = []
  const otherAssets: WorkspaceInstanceAdmin[] = []
  for (const asset of selectableAssets.value) {
    if (selected.has(asset.id)) {
      selectedAssets.push(asset)
    } else if (!term || asset.vm_name.toLowerCase().includes(term) ||
      (vmId !== undefined && asset.proxmox_vm_id === Number(vmId))) {
      otherAssets.push(asset)
    }
  }
  return { items: [...selectedAssets, ...otherAssets], otherCount: otherAssets.length }
})
const selectedAssetsNeedCleanup = computed(() => selectableAssets.value.some((asset) =>
  selectedAssetIds.value.includes(asset.id) && asset.reuse_status === 'CLEANUP_REQUIRED',
))
const isEditing = computed(() => editing.value !== null)
const selectedPool = computed(() =>
  props.pools.find((pool) => pool.id === form.workspace_pool_id),
)
const pendingPool = computed(() =>
  props.pools.find((pool) => pool.id === pendingPoolId.value),
)
const pendingPoolStatus = computed(() =>
  pendingPoolBlocker(pendingPool.value, props.poolsLoaded),
)
const resourceBlockers = computed(
  () =>
    new Map(
      environments.value.map((environment) => [
        environment.id,
        environmentBlocker(
          environment,
          props.pools.find((pool) => pool.id === environment.workspace_pool_id),
          props.poolsLoaded,
        ),
      ]),
    ),
)
const assetIssues = computed(() => new Map(
  environments.value.map((environment) => [environment.id, assetEnvironmentIssues(environment)]),
))
const mayWrite = computed(
  () => hospitalCurrent.value && !saving.value && !pendingSave.value,
)
const assetStatusLabels: Record<WorkspaceInstanceStatus, string> = {
  PROVISIONING: '准备中',
  AVAILABLE: '可用',
  LEASED: '已分配租约',
  IN_USE: '使用中',
  DISCONNECTED: '连接已断开',
  RELEASING: '释放中',
  MAINTENANCE: '维护中',
  OFFLINE: '离线',
  ERROR: '异常',
}
const reuseLabels: Record<WorkspaceReuseStatus, string> = {
  READY: '已复核',
  CLEANUP_REQUIRED: '待复用确认',
  BLOCKED: '暂不可复用，请核对资产',
}

const statuses: Record<RemoteEnvironmentStatus, string> = {
  CONFIGURING: '配置中',
  ENABLED: '已启用',
  MAINTENANCE: '维护中',
  DISABLED: '停用',
}
const hospitalStatuses: Record<string, string> = {
  UNCONFIGURED: '未配置',
  CONFIGURING: '配置中',
  ENABLED: '已接入',
  PAUSED: '已暂停',
}
const errorMessages: Record<string, string> = {
  INVALID_VPN_ENTRY: 'VPN 入口请填写主机、主机和端口或 HTTP(S) 地址，不要包含账号、密码、查询参数或片段。',
  INVALID_BASTION_URL: '堡垒机地址须以 http:// 或 https:// 开头，不要包含账号、密码、查询参数或片段。',
  REMOTE_ENVIRONMENT_CONFLICT:
    '远程环境保存发生冲突。请检查该医院是否已有同名环境。如有重名，请编辑已有环境或换一个名称。',
  REMOTE_ENVIRONMENT_NOT_READY: '环境还不能启用，请检查所选资产的运行状态和复用条件。',
  CATALOG_OPTION_SOURCE_UNAVAILABLE:
    '所选资产的受控连接来源不可用，或授权范围不适用于此环境。请核对资产的登记来源和获准用途后再保存。',
  WORKSPACE_CONFIGURATION_MAINTENANCE: '远程配置正在维护。请在维护结束后重新保存。',
  RESOURCE_ONBOARDING_IN_PROGRESS: '所选资产正在办理接入。请等接入操作完成后再保存。',
  WORKSPACE_POOL_INVALID: '共享池当前不可用，请先完成共享池和成员配置。',
  WORKSPACE_POOL_NOT_READY: '共享池还没有可复用成员，完成复用复核后再启用。',
  WORKSPACE_IN_USE: '相关资产仍有活动会话。请在会话结束后再调整分配。',
  WINDOWS_ASSET_ASSIGNMENT_CONFLICT: '资产配置已变化，请重新读取资产清单后保存。',
  WINDOWS_ASSET_SELECTION_INVALID: '资产选择不完整或已变化，请核对后重新选择。',
  WORKSPACE_COMPATIBILITY_INVALID: '所选资产的兼容性配置不一致，请检查资产或调整选择。',
}

function errorText(error: unknown, fallback: string): string {
  if (error instanceof ApiError && Object.hasOwn(errorMessages, error.code)) {
    return errorMessages[error.code]
  }
  return safeErrorMessage(error, fallback)
}

async function loadHospital(
  id: string,
  { review = false }: { review?: boolean } = {},
): Promise<boolean> {
  if (requestedHospitalId.value !== id) {
    notice.value = ''
    saveError.value = ''
    formOpen.value = false
    editing.value = null
    pendingPoolId.value = undefined
    resumeSharedForm.value = false
    acknowledgedSave.value = undefined
    returnFocus = null
  }
  requestedHospitalId.value = id
  const api = props.api
  const pending = pendingSaves.get(id)
  if (pending) pending.reviewedId = undefined
  const generation = ++loadGeneration
  state.value = 'loading'
  errorMessage.value = ''
  try {
    const detail = await api.getHospital(id)
    if (generation !== loadGeneration || api !== props.api) return false
    if (detail?.id !== id) throw new Error('医院身份未读回')
    if (
      acknowledgedSave.value?.hospital_id === id &&
      !detail.remote_environments?.some(
        (item) => item.id === acknowledgedSave.value?.id,
      )
    ) {
      throw new Error('已保存的记录尚未读回')
    }
    acknowledgedSave.value = undefined
    selectedHospital.value = detail
    state.value = 'ready'
    if (review) reviewReadback(detail)
    openRequestedTarget(detail)
    return true
  } catch (error) {
    if (generation !== loadGeneration || api !== props.api) return false
    state.value = 'error'
    errorMessage.value = errorText(error, '医院远程配置读取失败。')
    return false
  }
}

function openRequestedTarget(detail: HospitalDetailsResponse): void {
  const target = requestedTarget.value
  if (!target || target.hospitalId !== detail.id || saving.value) return
  if (!target.environmentId) {
    requestedTarget.value = undefined
    return
  }
  if (pendingSaves.has(detail.id)) {
    targetNotice.value = '请先核对该医院上一笔保存的结果，再打开指定环境。'
    return
  }
  const listedEnvironments = detail.remote_environments
  const matches = Array.isArray(listedEnvironments)
    ? listedEnvironments.filter((environment) => environment?.id === target.environmentId)
    : []
  const match = matches[0]
  if (!match || matches.length !== 1 || !mayWrite.value ||
    (match.hospital_id !== undefined && match.hospital_id !== detail.id)) {
    targetNotice.value = '未能核对指定环境，请重新读取医院配置，或在此列表中选择要编辑的环境。'
    return
  }
  openEdit(match)
}

function loadRequestedTarget(): void {
  const target = requestedTarget.value
  if (!target) return
  if (saving.value) {
    deferredTarget = true
    return
  }
  deferredTarget = false
  if (formOpen.value && target.hospitalId === requestedHospitalId.value && !pendingSave.value) {
    closeForm()
  }
  void loadHospital(target.hospitalId, { review: pendingSaves.has(target.hospitalId) })
}

async function searchHospitals(): Promise<void> {
  const generation = ++hospitalSearchGeneration
  hospitalError.value = ''
  searching.value = true
  try {
    const result = await props.api.listHospitals({
      q: query.value.trim() || undefined,
      enabled: true,
      offset: 0,
      limit: 20,
    })
    if (generation !== hospitalSearchGeneration) return
    hospitals.value = result.items
  } catch (error) {
    if (generation === hospitalSearchGeneration) {
      hospitalError.value = errorText(error, '医院搜索失败，请稍后重试。')
    }
  } finally {
    if (generation === hospitalSearchGeneration) searching.value = false
  }
}

function retryHospital(): void {
  if (!requestedHospitalId.value || saving.value) return
  void loadHospital(requestedHospitalId.value, {
    review: Boolean(pendingSave.value),
  })
}

async function chooseHospital(hospital: Hospital): Promise<void> {
  if (saving.value) return
  requestedTarget.value = undefined
  targetNotice.value = ''
  await loadHospital(hospital.id)
}

function resetForm(environment?: RemoteEnvironment): void {
  Object.assign(
    form,
    environment
      ? {
          name: environment.name,
          environment_type: environment.environment_type,
          access_vpn_entry: environment.access_vpn_entry ?? null,
          access_bastion_url: environment.access_bastion_url ?? null,
          bastion_name: environment.bastion_name ?? null,
          vpn_vendor: environment.vpn_vendor,
          vpn_auth_type: environment.vpn_auth_type,
          workspace_policy: environment.workspace_policy,
          workspace_pool_id: environment.workspace_pool_id ?? null,
          status: environment.status,
          instructions: environment.instructions,
          file_upload_enabled: environment.file_upload_enabled ?? false,
          file_download_enabled: environment.file_download_enabled ?? false,
        }
      : emptyForm(),
  )
  selectedAssetIds.value = []
  confirmAssetCleanup.value = false
  assetInventory.value = undefined
  assetsError.value = ''
  assetSearch.value = ''
  invalidField.value = undefined
}

function belongsToEditingEnvironment(asset: WorkspaceInstanceAdmin): boolean {
  const environment = editing.value
  if (!environment) return false
  if (Array.isArray(environment.asset_ids)) return environment.asset_ids.includes(asset.id)
  if (environment.asset_list_enabled) return false
  return environment.workspace_policy === 'DEDICATED'
    ? asset.dedicated_environment_id === environment.id
    : Boolean(
        environment.workspace_pool_id && asset.pool_id === environment.workspace_pool_id,
      )
}

async function loadWindowsAssets(): Promise<void> {
  const api = props.api
  if (!api.listWindowsAssets) return
  const environment = editing.value
  const generation = ++assetLoadGeneration
  assetInventory.value = undefined
  assetsLoading.value = true
  assetsError.value = ''
  try {
    const inventory = await api.listWindowsAssets()
    if (generation !== assetLoadGeneration) return
    if (
      typeof inventory?.inventory_pool_id !== 'string' ||
      !inventory.inventory_pool_id ||
      !Array.isArray(inventory.items) ||
      inventory.items.some((asset) =>
        typeof asset?.id !== 'string' || !asset.id ||
        typeof asset.vm_name !== 'string' ||
        (asset.pool_id !== null && typeof asset.pool_id !== 'string') ||
        (asset.dedicated_environment_id !== null && typeof asset.dedicated_environment_id !== 'string'),
      ) ||
      new Set(inventory.items.map((asset) => asset.id)).size !== inventory.items.length ||
      (environment?.asset_list_enabled && !Array.isArray(environment.asset_ids)) ||
      (environment?.asset_ids != null && (
        !Array.isArray(environment.asset_ids) ||
        !sameAssetIds(environment.asset_ids, [...new Set(environment.asset_ids)]) ||
        environment.asset_ids.some((id) => !inventory.items.some((asset) => asset.id === id))
      ))
    ) throw new Error('资产清单不完整')
    assetInventory.value = inventory
    selectedAssetIds.value = [...currentAssetIds.value]
  } catch (error) {
    if (generation === assetLoadGeneration) {
      assetsError.value = errorText(error, 'Windows 资产清单读取失败。')
    }
  } finally {
    if (generation === assetLoadGeneration) assetsLoading.value = false
  }
}

function openCreate(event?: MouseEvent): void {
  if (!mayWrite.value) return
  requestedTarget.value = undefined
  targetNotice.value = ''
  returnFocus = (event?.currentTarget as HTMLElement | null) ?? null
  editing.value = null
  resetForm()
  resumeSharedForm.value = false
  saveError.value = ''
  formOpen.value = true
}

function openEdit(environment: RemoteEnvironment, event?: MouseEvent): void {
  if (!mayWrite.value) return
  if (environment.hospital_id !== undefined && environment.hospital_id !== selectedHospital.value?.id) return
  requestedTarget.value = undefined
  targetNotice.value = ''
  returnFocus = (event?.currentTarget as HTMLElement | null) ?? null
  editing.value = environment
  resetForm(environment)
  resumeSharedForm.value = false
  saveError.value = ''
  formOpen.value = true
}

function closeForm(): void {
  if (saving.value) return
  const environmentId = editing.value?.id
  formOpen.value = false
  editing.value = null
  resumeSharedForm.value = false
  saveError.value = ''
  void nextTick(() => {
    if (returnFocus) returnFocus.focus()
    else if (environmentId && !formOpen.value) void focusContext(environmentId)
    returnFocus = null
  })
}

function changePolicy(): void {
  if (form.workspace_policy === 'DEDICATED') form.workspace_pool_id = null
}

function matchesConfiguration(
  saved: RemoteEnvironment,
  submitted: EnvironmentForm,
): boolean {
  const assetIds = submitted.asset_ids
  const keys = Object.keys(submitted) as (keyof EnvironmentForm)[]
  if (
    !keys.every((key) => {
      if (key === 'asset_ids' || key === 'confirm_asset_cleanup') return true
      if (assetIds !== undefined) {
        if (key === 'workspace_policy' || key === 'workspace_pool_id') return true
        if (key === 'status' && submitted.status === 'ENABLED' && saved.status === 'CONFIGURING') return true
      }
      return saved[key] !== undefined && saved[key] === submitted[key]
    })
  ) return false
  return assetIds === undefined || Boolean(
    saved.asset_list_enabled === true &&
    Array.isArray(saved.asset_ids) && sameAssetIds(assetIds, saved.asset_ids),
  )
}

function sameAssetIds(expected: string[], received: string[]): boolean {
  const unique = new Set(received)
  return unique.size === received.length && expected.length === received.length &&
    new Set(expected).size === expected.length && expected.every((id) => unique.has(id))
}

function matchingNewEnvironmentId(
  detail: HospitalDetailsResponse,
  pending: PendingSave,
): string | undefined {
  const { knownIds, submitted } = pending
  const items = detail.remote_environments
  if (pending.environmentId || !knownIds || !Array.isArray(items)) return
  const ids = items.map((item) => item?.id)
  if (
    ids.some((id) => typeof id !== 'string' || !id) ||
    new Set(ids).size !== items.length
  ) {
    return
  }
  const matches = items.filter(
    (item) =>
      item.hospital_id === detail.id &&
      !knownIds.includes(item.id) &&
      matchesConfiguration(item, submitted),
  )
  return matches.length === 1 ? matches[0]?.id : undefined
}

function reviewReadback(detail: HospitalDetailsResponse): void {
  const pending = pendingSaves.get(detail.id)
  const items = detail.remote_environments
  if (!pending || !Array.isArray(items)) return
  if (pending.environmentId) {
    const saved = items.find((item) => item.id === pending.environmentId)
    if (!saved || !matchesConfiguration(saved, pending.submitted)) return
    pendingSaves.delete(detail.id)
    closeForm()
    notice.value = pending.submitted.status === 'ENABLED' && saved.status === 'CONFIGURING'
      ? enableHoldMessage(saved)
      : '已核对此环境的当前配置，与提交内容一致。'
    return
  }
  pending.reviewedId = matchingNewEnvironmentId(detail, pending)
}

async function useReviewedRecord(): Promise<void> {
  const hospitalId = selectedHospital.value?.id
  const pending = pendingSave.value
  const reviewedId = reviewedCandidate.value
  if (saving.value || !hospitalId || !pending || !reviewedId) return
  const expectedGeneration = loadGeneration + 1
  const refreshed = await loadHospital(hospitalId)
  const detail = selectedHospital.value
  if (
    !refreshed ||
    loadGeneration !== expectedGeneration ||
    !hospitalCurrent.value ||
    detail?.id !== hospitalId ||
    pendingSaves.get(hospitalId) !== pending ||
    matchingNewEnvironmentId(detail, pending) !== reviewedId
  ) {
    return
  }
  pendingSaves.delete(hospitalId)
  requestedTarget.value = undefined
  targetNotice.value = ''
  closeForm()
  notice.value = '已使用读回的环境记录继续。原保存请求的结果仍待确认。'
  void focusContext(reviewedId)
  emit('changed')
}

function isDefiniteRejection(error: unknown): boolean {
  return (
    error instanceof ApiError &&
    error.code !== 'HTTP_ERROR' &&
    [400, 401, 403, 404, 409, 422].includes(error.status)
  )
}

interface AssetEnvironmentIssue {
  message: string
  assetId?: string
}

const assetBlockers: Record<string, string> = {
  INSTANCE_PROXMOX_STALE: '运行状态已过期，请刷新资产状态。',
  INSTANCE_PROXMOX_ERROR: '运行状态读取失败，请刷新资产状态。',
  INSTANCE_PROXMOX_NOT_RUNNING: 'VM 当前未运行，请核对资产状态。',
  INSTANCE_PROXMOX_CONFIGURATION_INCOMPLETE: 'VM 运行配置不完整，请核对资产。',
  INSTANCE_GUACAMOLE_MAPPING_INCOMPLETE: 'RDP 连接映射不完整，请核对资产登记。',
  CATALOG_OPTION_SOURCE_UNAVAILABLE: '受控连接来源待核对，请检查资产获准用途。',
  INSTANCE_ACTIVE_FACTS: '资产仍有活动租约或会话，请等待会话结束。',
  INSTANCE_REUSE_NOT_READY: '资产待复用确认，请检查清理结果并复核。',
  INSTANCE_SNAPSHOT_OPERATION: '资产有待完成的快照操作，暂时无法申请。',
  INSTANCE_OFFLINE: '资产处于离线状态，请检查后刷新。',
  INSTANCE_NOT_AVAILABLE: '资产当前不可分配，请核对状态。',
}

const environmentSetupBlockers: Record<string, string> = {
  WINDOWS_ASSET_CONFIGURATION_CHANGED: '环境或资产配置已变化，请重新读取后核对配置。',
  WINDOWS_ASSET_CLEANUP_REQUIRED: '资产待复用确认，请核对清理结果后再启用。',
  VM_EXTERNAL_STATUS_UNSAFE: '资产运行状态待确认，请在资产库刷新状态。',
  WORKSPACE_ASSIGNMENT_INVALID: '资产归属配置待核对，请检查环境中选择的资产。',
  HOSPITAL_NOT_AVAILABLE: '医院主数据不可用，请先核对医院同步状态。',
}

function assetEnvironmentIssues(environment: RemoteEnvironment): AssetEnvironmentIssue[] {
  const assetIds = environment.asset_ids
  if (!Array.isArray(assetIds) || environment.requestable === true) return []
  if (environment.activation_error_code === 'WINDOWS_ASSET_NONE_SELECTED' || !assetIds.length) {
    return [{ message: '尚未选择 Windows 资产。请编辑配置并选择至少一台资产。' }]
  }

  const evaluation = environment.evaluation
  const members = evaluation?.members
  const issues: AssetEnvironmentIssue[] = []
  if (Array.isArray(members) && evaluation?.member_count === members.length) {
    const linked = new Set(assetIds)
    const memberIds = members.map((member) => member?.instance_id)
    if (memberIds.length === linked.size && new Set(memberIds).size === linked.size &&
      memberIds.every((id) => typeof id === 'string' && linked.has(id))) {
      for (const member of members) {
        if (member.safe !== false || !Array.isArray(member.reason_codes)) continue
        const labels = [...new Set(member.reason_codes)]
          .filter((reason) => typeof reason === 'string' && Object.hasOwn(assetBlockers, reason))
          .map((reason) => assetBlockers[reason])
        if (!labels.length) continue
        const name = typeof member.workspace_name === 'string' && member.workspace_name.trim()
          ? member.workspace_name
          : '已选资产'
        issues.push({ message: `${name} · ${labels.join(' ')}`, assetId: member.instance_id })
      }
    }
  }
  const codes = [
    environment.activation_error_code,
    ...(Array.isArray(evaluation?.reason_codes) ? evaluation.reason_codes : []),
    ...(Array.isArray(evaluation?.checks)
      ? evaluation.checks.filter((check) => check?.passed === false).map((check) => check.reason_code)
      : []),
  ]
  const code = codes.find((reason) => typeof reason === 'string' &&
    Object.hasOwn(environmentSetupBlockers, reason))
  if (!issues.length && code) issues.push({ message: environmentSetupBlockers[code] })
  if (!issues.length && environment.status === 'CONFIGURING' && codes.includes('ENVIRONMENT_NOT_ENABLED')) {
    issues.push({ message: '环境尚未启用，请编辑配置并核对可申请条件。' })
  }
  return issues
}

function inspectAsset(assetId: string): void {
  if (mayWrite.value && !formOpen.value) emit('inspect-asset', assetId)
}

function focusInvalidField(field: NonNullable<typeof invalidField.value>): void {
  invalidField.value = field
  const selectors = {
    name: '#hospital-environment-name',
    assets: '#hospital-asset-selector',
    pool: '#hospital-workspace-pool',
  }
  void nextTick(() => {
    if (formOpen.value && invalidField.value === field) {
      formDialog.value?.querySelector<HTMLElement>(selectors[field])?.focus()
    }
  })
}

function focusRejection(error: ApiError): void {
  switch (error.code) {
    case 'INVALID_VPN_ENTRY':
    case 'INVALID_BASTION_URL':
      void nextTick(() => formDialog.value?.querySelector<HTMLInputElement>(
        error.code === 'INVALID_VPN_ENTRY' ? '#hospital-vpn-entry' : '#hospital-bastion-url',
      )?.focus())
      break
    case 'WINDOWS_ASSET_ASSIGNMENT_CONFLICT':
    case 'WINDOWS_ASSET_SELECTION_INVALID':
    case 'CATALOG_OPTION_SOURCE_UNAVAILABLE':
    case 'RESOURCE_ONBOARDING_IN_PROGRESS':
    case 'REMOTE_ENVIRONMENT_NOT_READY':
    case 'WORKSPACE_IN_USE':
    case 'WORKSPACE_COMPATIBILITY_INVALID':
      if (assetsEnabled.value) focusInvalidField('assets')
      break
    case 'WORKSPACE_POOL_INVALID':
    case 'WORKSPACE_POOL_NOT_READY':
      if (!assetsEnabled.value && form.workspace_policy === 'POOL') focusInvalidField('pool')
      break
  }
}

function enableHoldMessage(environment: RemoteEnvironment): string {
  const code = environment.activation_error_code
  const reasons = environment.evaluation?.members.flatMap((member) => member.reason_codes) ?? []
  if (code === 'WINDOWS_ASSET_NONE_SELECTED') {
    return '配置已保存，尚未启用。请先选择至少一台 Windows 资产。'
  }
  if (code === 'WINDOWS_ASSET_CONFIGURATION_CHANGED') {
    return '配置已保存，尚未启用。环境或资产配置已变化，请核对最新配置。'
  }
  if (code === 'WINDOWS_ASSET_CLEANUP_REQUIRED' || reasons.includes('INSTANCE_REUSE_NOT_READY')) {
    return '配置已保存，尚未启用。请确认所选资产已完成所需清理，再启用环境。'
  }
  if (code === 'VM_EXTERNAL_STATUS_UNSAFE' || reasons.some((reason) => reason.startsWith('INSTANCE_PROXMOX_'))) {
    return '配置已保存，尚未启用。所选资产的运行状态暂不可用或待确认。'
  }
  if (environment.availability_message) {
    return `配置已保存，尚未启用。${environment.availability_message}`
  }
  return '配置已保存，尚未启用。请检查所选资产的运行状态和复用条件。'
}

async function saveEnvironment(enable = false): Promise<void> {
  if (!selectedHospital.value || !mayWrite.value) return
  invalidField.value = undefined
  if (!form.name.trim()) {
    saveError.value = '请填写远程环境名称。'
    focusInvalidField('name')
    return
  }
  let assetIds: string[] | undefined
  if (assetsEnabled.value) {
    const inventory = assetInventory.value
    if (!inventory) {
      saveError.value = '请先读取 Windows 资产清单。'
      focusInvalidField('assets')
      return
    }
    const selected = [...selectedAssetIds.value].sort()
    const availableIds = new Set(selectableAssets.value.map((asset) => asset.id))
    if (selected.some((id) => !availableIds.has(id))) {
      saveError.value = '部分资产已不可选，请重新读取后选择。'
      focusInvalidField('assets')
      return
    }
    assetIds = selected
  }
  const policy = assetIds === undefined ? form.workspace_policy : 'DEDICATED'
  const pool = policy === 'POOL' ? form.workspace_pool_id : null
  if (policy === 'POOL' && !pool) {
    saveError.value = '请选择一个共享池。'
    focusInvalidField('pool')
    return
  }
  if (
    policy === 'POOL' && (!props.poolsLoaded || !selectedPool.value?.enabled)
  ) {
    saveError.value = '尚未确认此共享池已启用，请先核对池内资源配置。'
    focusInvalidField('pool')
    return
  }
  saving.value = true
  const targetHospitalId = selectedHospital.value.id
  const requestGeneration = ++saveGeneration
  const environmentId = editing.value?.id
  const knownIds =
    !environmentId && environmentsKnown.value
      ? environments.value.map((item) => item.id)
      : undefined
  const body: EnvironmentForm = {
    ...form,
    name: form.name.trim(),
    workspace_policy: policy,
    workspace_pool_id: pool,
    status: enable ? 'ENABLED' : form.status,
    ...(assetIds === undefined ? {} : { asset_ids: assetIds }),
    ...(assetIds?.length && (enable || form.status === 'ENABLED') &&
      confirmAssetCleanup.value && selectedAssetsNeedCleanup.value
      ? { confirm_asset_cleanup: true }
      : {}),
  }
  for (const key of ['access_vpn_entry', 'access_bastion_url', 'bastion_name'] as const) {
    const value = form[key]?.trim() || null
    // Unchanged fields must not overwrite edits made since this dialog opened.
    if (value === (editing.value?.[key] ?? null)) delete body[key]
    else body[key] = value
  }
  saveError.value = ''
  try {
    const saved = environmentId
      ? await props.api.updateRemoteEnvironment(
          environmentId,
          body as RemoteEnvironmentPatchInput,
        )
      : await props.api.createRemoteEnvironment({
          ...body,
          hospital_id: targetHospitalId,
        } as RemoteEnvironmentInput)
    if (
      typeof saved?.id !== 'string' ||
      !saved.id ||
      typeof saved.name !== 'string' ||
      saved.hospital_id !== targetHospitalId ||
      !Object.hasOwn(statuses, saved.status) ||
      (environmentId && saved.id !== environmentId) ||
      (assetIds !== undefined && !matchesConfiguration(saved, body))
    ) {
      throw new Error('保存结果未能读回')
    }
    if (requestGeneration !== saveGeneration) return
    emit('changed')
    if (
      selectedHospital.value?.id !== targetHospitalId ||
      requestedHospitalId.value !== targetHospitalId
    ) {
      return
    }
    selectedHospital.value = {
      ...selectedHospital.value,
      remote_environments: environments.value.some(
        (item) => item.id === saved.id,
      )
        ? environments.value.map((item) =>
            item.id === saved.id ? saved : item,
          )
        : [...environments.value, saved],
    }
    acknowledgedSave.value = saved
    formOpen.value = false
    editing.value = null
    if (saved.status === 'ENABLED') {
      notice.value = '医院远程访问已启用。'
    } else if (saved.status === 'CONFIGURING' && body.status === 'ENABLED') {
      notice.value = enableHoldMessage(saved)
    } else {
      notice.value = '医院远程访问已保存，当前仍处于配置阶段。'
    }
    void focusContext(saved.id)
    await loadHospital(targetHospitalId)
  } catch (error) {
    if (requestGeneration !== saveGeneration) return
    if (isDefiniteRejection(error)) {
      if (requestedHospitalId.value === targetHospitalId) {
        saveError.value = errorText(error, '远程环境保存失败，请检查后重试。')
        if (error instanceof ApiError) focusRejection(error)
      }
    } else {
      pendingSaves.set(targetHospitalId, {
        environmentId,
        submitted: body,
        knownIds,
      })
    }
  } finally {
    if (requestGeneration === saveGeneration) {
      saving.value = false
      if (deferredTarget) loadRequestedTarget()
    }
  }
}

function openResourceAction(
  kind: HospitalResourceAction['kind'],
  environmentId?: string,
  poolId?: string,
  instanceId?: string,
): void {
  if (!mayWrite.value || !selectedHospital.value) return
  emit('resource-action', {
    kind,
    hospitalId: selectedHospital.value.id,
    environmentId,
    poolId,
    instanceId,
  })
}

function openEnvironmentAction(environment: RemoteEnvironment): void {
  const action = resourceBlockers.value.get(environment.id)?.action
  if (!action) return
  openResourceAction(
    action.kind,
    environment.id,
    environment.workspace_pool_id ?? undefined,
    action.instanceId,
  )
}

function newPoolInForm(): void {
  if (!mayWrite.value) return
  resumeSharedForm.value = true
  formOpen.value = false
  openResourceAction('new-pool', editing.value?.id)
}

function openPendingPoolAction(): void {
  const action = pendingPoolStatus.value.action
  if (action && pendingPoolId.value)
    openResourceAction(action.kind, undefined, pendingPoolId.value)
}

function continueWithPool(): void {
  if (
    !pendingPoolId.value ||
    !pendingPool.value?.enabled ||
    !props.poolsLoaded ||
    !mayWrite.value
  )
    return
  if (!resumeSharedForm.value) {
    editing.value = null
    resetForm()
    returnFocus = hospitalPanel.value
  }
  form.workspace_policy = 'POOL'
  form.workspace_pool_id = pendingPoolId.value
  pendingPoolId.value = undefined
  resumeSharedForm.value = false
  formOpen.value = true
}

async function focusContext(
  environmentId?: string,
  poolId?: string,
): Promise<void> {
  await nextTick()
  const panel = hospitalPanel.value
  if (!panel) return
  const row = environmentId
    ? [...panel.querySelectorAll<HTMLElement>('[data-environment-id]')].find(
        (item) => item.dataset.environmentId === environmentId,
      )
    : undefined
  const target = row ?? (poolId ? pendingPoolPanel.value : null) ?? panel
  target.focus()
}

async function returnToHospital(
  context: HospitalResourceContext,
): Promise<void> {
  if (
    requestedHospitalId.value &&
    requestedHospitalId.value !== context.hospitalId
  )
    return
  const before = loadGeneration
  await loadHospital(context.hospitalId)
  if (
    loadGeneration !== before + 1 ||
    requestedHospitalId.value !== context.hospitalId
  )
    return
  if (context.poolId && (resumeSharedForm.value || !context.environmentId)) {
    pendingPoolId.value = context.poolId
  } else if (!context.poolId && resumeSharedForm.value) {
    resumeSharedForm.value = false
    formOpen.value = true
    return
  }
  if (
    resumeSharedForm.value &&
    pendingPool.value?.enabled &&
    props.poolsLoaded &&
    mayWrite.value
  ) {
    continueWithPool()
    return
  }
  await focusContext(context.environmentId, pendingPoolId.value)
}

function poolLabel(id: string | null | undefined): string {
  if (!id) return '未绑定共享池'
  return props.pools.find((pool) => pool.id === id)?.name ?? '共享池待刷新'
}

function environmentAssetCount(environment: RemoteEnvironment): string {
  const total = environment.asset_ids?.length ?? environment.evaluation?.member_count
  return total === undefined ? '配置数量待确认' : `${total} 台`
}

function hospitalStatusLabel(status: string): string {
  return hospitalStatuses[status] ?? '状态待确认'
}

function readinessLabel(environment: RemoteEnvironment): string {
  if (!hospitalCurrent.value) return '申请状态待刷新'
  if (environment.status === 'ENABLED') {
    if (environment.requestable === true) return '服务端确认可申请'
    if (environment.requestable === false) return '当前不可申请'
    return '申请状态待确认'
  }
  if (environment.status === 'CONFIGURING') {
    return '尚未开放申请'
  }
  if (environment.status === 'MAINTENANCE') {
    return '暂不可申请'
  }
  return '已停用申请'
}

watch(
  () => [props.initialHospitalId, props.initialEnvironmentId, props.api] as const,
  ([hospitalId, environmentId]) => {
    requestedTarget.value = hospitalId ? { hospitalId, environmentId } : undefined
    targetNotice.value = ''
    deferredTarget = false
    loadRequestedTarget()
  },
  { immediate: true },
)

watch(formOpen, (open) => {
  if (open) {
    void nextTick(() =>
      formDialog.value
        ?.querySelector<HTMLElement>('#hospital-environment-name')
        ?.focus(),
    )
  }
})

watch(
  () => [formOpen.value, props.api] as const,
  ([open]) => {
    if (open && assetsEnabled.value) {
      void loadWindowsAssets()
    } else {
      assetLoadGeneration += 1
      assetsLoading.value = false
    }
  },
)

watch(selectedAssetIds, () => { confirmAssetCleanup.value = false }, { flush: 'sync' })

watch(
  () => props.resourceReturn,
  (context) => {
    if (context) void returnToHospital(context)
  },
)

onMounted(() => {
  if (!props.initialHospitalId) void searchHospitals()
})

onBeforeUnmount(() => {
  saveGeneration += 1
  loadGeneration += 1
  hospitalSearchGeneration += 1
  assetLoadGeneration += 1
  returnFocus = null
})
</script>

<template>
  <section
    class="content-section"
    aria-labelledby="hospital-remote-access-title"
  >
    <div class="section-heading">
      <div>
        <p class="eyebrow">管理员集中配置</p>
        <h1 id="hospital-remote-access-title">配置医院远程访问</h1>
        <p class="muted">
          {{ assetsEnabled
            ? '选择已同步的医院，在各远程环境中分配已登记的 Windows 资产。'
            : '先选择一家已同步医院，再在同一页面配置专属环境或共享池。' }}
        </p>
      </div>
      <button
        class="secondary-button"
        type="button"
        :disabled="saving"
        @click="emit('close')"
      >
        返回资源页
      </button>
    </div>

    <section class="panel" aria-labelledby="hospital-selection-title">
      <div class="panel-heading">
        <div>
          <h2 id="hospital-selection-title">选择医院</h2>
          <p class="muted">医院主数据来自飞书同步结果。</p>
        </div>
      </div>
      <form class="toolbar" @submit.prevent="searchHospitals">
        <label class="search-field">
          <span>医院名称或标识</span>
          <input
            v-model="query"
            type="search"
            autocomplete="off"
            placeholder="搜索已同步医院"
          >
        </label>
        <button class="primary-button" type="submit" :disabled="searching">
          {{ searching ? '搜索中…' : '搜索' }}
        </button>
      </form>
      <p v-if="hospitalError" class="form-error" role="alert">
        {{ hospitalError }}
      </p>
      <div
        v-if="hospitals.length"
        class="hospital-picker"
        role="listbox"
        aria-label="医院搜索结果"
      >
        <button
          v-for="item in hospitals"
          :key="item.id"
          class="secondary-button compact-button"
          type="button"
          :aria-selected="selectedHospital?.id === item.id"
          :disabled="saving"
          @click="chooseHospital(item)"
        >
          {{ item.name }} · {{ item.external_hospital_id }}
        </button>
      </div>
    </section>

    <StatePanel
      v-if="state === 'loading' && !selectedHospital"
      variant="loading"
      title="正在读取医院"
      message="请稍候。"
    />
    <StatePanel
      v-else-if="state === 'error' && !selectedHospital"
      variant="error"
      title="医院读取失败"
      :message="errorMessage"
      action-label="重试"
      @retry="retryHospital"
    />

    <template v-if="selectedHospital">
      <section
        ref="hospitalPanel"
        class="panel"
        aria-labelledby="selected-hospital-title"
        tabindex="-1"
      >
        <div class="panel-heading">
          <div>
            <p class="eyebrow">当前医院</p>
            <h2 id="selected-hospital-title">{{ selectedHospital.name }}</h2>
            <p class="muted">
              医院状态：{{
                hospitalStatusLabel(selectedHospital.remote_status)
              }}
              <template v-if="environmentsKnown">
                · 已有环境 {{ environments.length }} 个
              </template>
            </p>
          </div>
          <button
            class="primary-button"
            type="button"
            :disabled="!mayWrite"
            @click="openCreate"
          >
            新建远程环境
          </button>
        </div>
        <p v-if="notice" class="notice" role="status">{{ notice }}</p>
        <div v-if="targetNotice" data-testid="environment-target-unconfirmed" class="form-actions">
          <p class="muted" role="status">{{ targetNotice }}</p>
          <button
            v-if="!pendingSave"
            class="secondary-button"
            type="button"
            :disabled="state === 'loading' || saving"
            @click="retryHospital"
          >
            重新读取指定环境
          </button>
        </div>
        <p v-if="state === 'loading'" class="muted" role="status">
          正在读取所选医院。页面保留上次确认的配置。
        </p>
        <div v-if="state === 'error'" class="form-actions">
          <p class="form-error" role="alert">
            配置读回失败。页面保留上次确认的配置。{{ errorMessage }}
          </p>
          <button class="secondary-button" type="button" @click="retryHospital">
            重新读取
          </button>
        </div>
        <div v-if="pendingSave && !formOpen" class="form-actions">
          <p class="form-error" role="alert">
            保存结果待确认。请核对当前记录。
          </p>
          <button
            class="secondary-button"
            type="button"
            :disabled="state === 'loading'"
            @click="retryHospital"
          >
            核对保存结果
          </button>
          <button
            v-if="reviewedCandidate"
            class="secondary-button"
            type="button"
            @click="useReviewedRecord"
          >
            使用此记录继续
          </button>
        </div>
        <StatePanel
          v-if="environmentsKnown && !environments.length"
          title="暂无远程环境"
          :message="assetsEnabled
            ? '新建远程环境时可直接选择已登记的 Windows 资产。'
            : '从新建远程环境开始，保存后再接入工作空间。'"
        />
        <p v-else-if="hospitalCurrent && !environmentsKnown" class="muted">
          远程环境清单待确认。
        </p>
        <div v-if="environments.length" class="environment-list">
          <article
            v-for="environment in environments"
            :key="environment.id"
            class="environment-card"
            :data-environment-id="environment.id"
            tabindex="-1"
          >
            <div class="card-topline">
              <span class="status-pill">{{
                statuses[environment.status]
              }}</span>
              <EnvironmentTypeBadge :type="environment.environment_type" />
              <span v-if="!assetsEnabled" class="source-state">{{
                environment.workspace_policy === 'POOL'
                  ? '共享池'
                  : '专属环境'
              }}</span>
            </div>
            <h3>{{ environment.name }}</h3>
            <p class="source-state" data-testid="environment-readiness">
              {{ readinessLabel(environment) }}
            </p>
            <dl class="compact-details">
              <div v-if="assetsEnabled">
                <dt>已配置 Windows 资产</dt>
                <dd>{{ environmentAssetCount(environment) }}</dd>
              </div>
              <div v-else>
                <dt>VM 登记</dt>
                <dd>
                  {{
                    hospitalCurrent ? registrationLabel(environment) : '待刷新'
                  }}
                </dd>
              </div>
              <div>
                <dt>实际 RDP</dt>
                <dd>待确认</dd>
              </div>
              <div v-if="!assetsEnabled">
                <dt>共享池</dt>
                <dd>
                  {{
                    environment.workspace_policy === 'POOL'
                      ? poolLabel(environment.workspace_pool_id)
                      : '专属 VM'
                  }}
                </dd>
              </div>
              <div v-if="environment.vpn_vendor?.trim()">
                <dt>VPN 厂商</dt>
                <dd>{{ environment.vpn_vendor }}</dd>
              </div>
              <div>
                <dt>文件中转</dt>
                <dd>
                  {{
                    environment.file_upload_enabled ? '允许上传' : '未允许上传'
                  }}{{ environment.file_download_enabled ? '，允许下载' : '' }}
                </dd>
              </div>
            </dl>
            <ul
              v-if="assetsEnabled && hospitalCurrent && assetIssues.get(environment.id)?.length"
              class="environment-asset-issues"
              data-testid="environment-blocker"
            >
              <li v-for="issue in assetIssues.get(environment.id)" :key="issue.assetId ?? issue.message">
                <span>{{ issue.message }}</span>
                <button
                  v-if="issue.assetId"
                  class="secondary-button compact-button"
                  type="button"
                  data-testid="inspect-environment-asset"
                  :disabled="!mayWrite || formOpen"
                  @click="inspectAsset(issue.assetId)"
                >
                  查看资产
                </button>
              </li>
            </ul>
            <p
              v-else-if="assetsEnabled && hospitalCurrent && environment.availability_message"
              class="muted"
              data-testid="environment-blocker"
            >
              {{ environment.availability_message }}
            </p>
            <p
              v-else-if="!assetsEnabled && hospitalCurrent && resourceBlockers.get(environment.id)"
              class="muted"
              data-testid="environment-blocker"
            >
              {{ resourceBlockers.get(environment.id)?.message }}
            </p>
            <div class="form-actions">
              <button
                class="secondary-button compact-button"
                type="button"
                :disabled="!mayWrite"
                @click="openEdit(environment, $event)"
              >
                编辑配置
              </button>
              <button
                v-if="
                  !assetsEnabled && hospitalCurrent &&
                    resourceBlockers.get(environment.id)?.action
                "
                class="primary-button compact-button"
                type="button"
                :disabled="!mayWrite"
                @click="openEnvironmentAction(environment)"
              >
                {{ resourceBlockers.get(environment.id)?.actionLabel }}
              </button>
            </div>
          </article>
        </div>
      </section>

      <section
        v-if="!assetsEnabled && pendingPoolId"
        ref="pendingPoolPanel"
        class="panel"
        aria-labelledby="pending-pool-title"
        data-pending-pool
        tabindex="-1"
      >
        <div class="panel-heading">
          <div>
            <h2 id="pending-pool-title">配置中的共享池</h2>
            <p v-if="pendingPool">{{ pendingPool.name }}</p>
            <p class="muted">{{ pendingPoolStatus.message }}</p>
          </div>
          <div class="form-actions">
            <button
              v-if="pendingPoolStatus.action"
              class="secondary-button"
              type="button"
              :disabled="!mayWrite"
              @click="openPendingPoolAction"
            >
              {{ pendingPoolStatus.actionLabel }}
            </button>
            <button
              v-if="poolsLoaded && pendingPool?.enabled"
              class="primary-button"
              type="button"
              :disabled="!mayWrite"
              @click="continueWithPool"
            >
              使用此共享池继续配置
            </button>
          </div>
        </div>
      </section>
      <section v-if="!assetsEnabled" class="panel" aria-labelledby="pool-help-title">
        <div class="panel-heading">
          <div>
            <h2 id="pool-help-title">共享池</h2>
            <p class="muted">
              共享环境只能绑定已启用的共享池。创建新池后可以继续登记首台 VM。
            </p>
          </div>
          <button
            class="secondary-button"
            type="button"
            :disabled="!mayWrite"
            @click="openResourceAction('new-pool')"
          >
            新建共享池
          </button>
        </div>
        <p v-if="!poolsLoaded" class="muted">共享池清单待确认。</p>
        <p v-else-if="!enabledPools.length" class="muted">
          当前没有已启用共享池。新池需要完成兼容性配置和首台成员复核后才能启用。
        </p>
        <p v-else class="muted">
          可用共享池：{{ enabledPools.map((pool) => pool.name).join('、') }}
        </p>
      </section>
    </template>

    <div v-if="formOpen" class="modal-backdrop" role="presentation">
      <section
        ref="formDialog"
        class="modal-card hospital-environment-dialog"
        role="dialog"
        aria-modal="true"
        aria-labelledby="hospital-environment-form-title"
      >
        <div class="panel-heading">
          <div>
            <p class="eyebrow">
              {{ isEditing ? '编辑远程访问' : '新建远程访问' }}
            </p>
            <h2 id="hospital-environment-form-title">
              {{ isEditing ? '编辑远程环境' : '新建远程环境' }}
            </h2>
          </div>
          <button
            class="icon-button"
            type="button"
            aria-label="关闭"
            @click="closeForm"
          >
            ×
          </button>
        </div>
        <form class="hospital-environment-form" @submit.prevent="saveEnvironment()">
          <div class="environment-form hospital-environment-fields">
            <label for="hospital-environment-name">环境名称<input
              id="hospital-environment-name"
              v-model="form.name"
              required
              maxlength="255"
              :disabled="saving || Boolean(pendingSave)"
              :aria-invalid="invalidField === 'name' || undefined"
              :aria-describedby="invalidField === 'name' ? 'hospital-environment-error' : undefined"
              @input="invalidField = undefined"
            ></label>
            <label for="hospital-environment-type">环境类型<select
              id="hospital-environment-type"
              v-model="form.environment_type"
              :disabled="saving || Boolean(pendingSave)"
            >
              <option
                v-for="(label, value) in environmentTypeLabels"
                :key="value"
                :value="value"
              >
                {{ label }}
              </option>
            </select></label>
            <fieldset
              v-if="assetsEnabled"
              id="hospital-asset-selector"
              class="full-width transfer-policy-fieldset"
              tabindex="-1"
              :aria-invalid="invalidField === 'assets' || undefined"
              :aria-describedby="invalidField === 'assets' ? 'hospital-asset-hint hospital-environment-error' : 'hospital-asset-hint'"
              :disabled="saving || Boolean(pendingSave)"
            >
              <legend>Windows 资产</legend>
              <p id="hospital-asset-hint" class="muted">
                选择能访问此环境的 Windows 资产。申请时平台从本环境可申请的资产中分配一台。
              </p>
              <p v-if="assetsLoading" class="muted" role="status">正在读取资产清单。</p>
              <div v-else-if="assetsError" class="form-actions">
                <p class="form-error" role="alert">{{ assetsError }}</p>
                <button type="button" class="secondary-button" @click="loadWindowsAssets">
                  重新读取资产
                </button>
              </div>
              <p v-else-if="!selectableAssets.length" class="muted">
                暂无可选资产。可先保存环境，再返回资源页登记 Windows 资产。
              </p>
              <label v-else for="hospital-asset-search" class="asset-search">搜索资产<input
                id="hospital-asset-search"
                v-model="assetSearch"
                type="search"
                data-testid="hospital-asset-search"
                placeholder="输入资产名称或 VM 编号"
              ></label>
              <p v-if="assetSearch.trim() && !visibleAssets.otherCount && selectableAssets.length" class="muted" role="status">
                {{ selectedAssetIds.length ? '没有匹配的未选资产。已选资产继续显示。' : '没有匹配的资产。' }}
              </p>
              <label
                v-for="asset in visibleAssets.items"
                :key="asset.id"
                class="windows-asset-option"
                data-testid="hospital-asset-option"
                :data-asset-id="asset.id"
              >
                <input v-model="selectedAssetIds" type="checkbox" :value="asset.id">
                <span>{{ asset.vm_name }}</span>
                <span v-if="Number.isInteger(asset.proxmox_vm_id)" class="muted">VM {{ asset.proxmox_vm_id }}</span>
                <span class="muted">{{ assetStatusLabels[asset.status] ?? '状态待确认' }}</span>
                <span class="muted">{{ reuseLabels[asset.reuse_status] ?? '复用状态待确认' }}</span>
              </label>
              <p v-if="currentAssetIds.length && !selectedAssetIds.length" class="muted">
                保存空清单会解除此环境的资产关联。
              </p>
              <label v-if="selectedAssetsNeedCleanup" class="checkbox-label">
                <input v-model="confirmAssetCleanup" type="checkbox" data-testid="confirm-asset-cleanup">
                我已确认所选待复用资产完成所需清理，可以使用
              </label>
            </fieldset>
            <label v-if="!assetsEnabled" for="hospital-workspace-policy">工作空间策略<select
              id="hospital-workspace-policy"
              v-model="form.workspace_policy"
              :disabled="saving || Boolean(pendingSave)"
              @change="changePolicy"
            >
              <option value="DEDICATED">专属 VM</option>
              <option value="POOL">共享池</option>
            </select></label>
            <label
              v-if="!assetsEnabled && form.workspace_policy === 'POOL'"
              for="hospital-workspace-pool"
            >共享池<select
              id="hospital-workspace-pool"
              v-model="form.workspace_pool_id"
              required
              :disabled="saving || Boolean(pendingSave) || !poolsLoaded"
              :aria-invalid="invalidField === 'pool' || undefined"
              :aria-describedby="invalidField === 'pool' ? 'hospital-environment-error' : undefined"
              @change="invalidField = undefined"
            >
              <option value="" disabled>请选择已启用共享池</option>
              <option
                v-for="pool in enabledPools"
                :key="pool.id"
                :value="pool.id"
              >
                {{ pool.name }}
              </option></select><span v-if="!poolsLoaded" class="muted">共享池清单待确认。</span><span v-else-if="!enabledPools.length" class="muted">当前没有已启用的共享池。</span></label>
            <div
              v-if="!assetsEnabled && form.workspace_policy === 'POOL'"
              class="form-actions full-width"
            >
              <button
                class="secondary-button"
                type="button"
                :disabled="!mayWrite"
                @click="newPoolInForm"
              >
                新建共享池
              </button>
            </div>
            <label for="hospital-environment-status">状态<select
              id="hospital-environment-status"
              v-model="form.status"
              :disabled="saving || Boolean(pendingSave)"
            >
              <option value="CONFIGURING">配置中</option>
              <option value="ENABLED">已启用</option>
              <option value="MAINTENANCE">维护中</option>
              <option value="DISABLED">停用</option>
            </select></label>
            <fieldset
              class="full-width transfer-policy-fieldset"
              :disabled="saving || Boolean(pendingSave)"
            >
              <legend>文件中转策略</legend>
              <label class="checkbox-label"><input
                v-model="form.file_upload_enabled"
                type="checkbox"
              >允许上传</label><label class="checkbox-label"><input
                v-model="form.file_download_enabled"
                type="checkbox"
              >允许下载</label>
            </fieldset>
            <fieldset
              class="full-width access-fields"
              :disabled="saving || Boolean(pendingSave)"
            >
              <legend>医院接入信息（选填）</legend>
              <p class="muted">已授权的运维人员可查看并复制地址。请填写固定入口，不要填写账号、密码、验证码或临时登录链接。</p>
              <div class="access-grid">
                <label>VPN 厂商<input id="hospital-vpn-vendor" v-model="form.vpn_vendor" maxlength="128"></label>
                <label>VPN 认证方式<input id="hospital-vpn-auth-type" v-model="form.vpn_auth_type" maxlength="128" placeholder="例如：短信验证"></label>
                <label class="wide">VPN 入口<input id="hospital-vpn-entry" v-model="form.access_vpn_entry" maxlength="512" placeholder="主机、主机:端口或 HTTP(S) 地址" autocomplete="off" spellcheck="false"></label>
                <label>堡垒机名称<input id="hospital-bastion-name" v-model="form.bastion_name" maxlength="128"></label>
                <label>堡垒机地址<input id="hospital-bastion-url" v-model="form.access_bastion_url" maxlength="2048" placeholder="https://…" autocomplete="off" spellcheck="false"></label>
                <label class="wide">接入操作说明<textarea v-model="form.instructions" rows="4" maxlength="2000" placeholder="例如：先连接 VPN，再打开堡垒机完成认证。" /></label>
              </div>
            </fieldset>
            <div v-if="pendingSave" class="full-width form-actions">
              <p class="form-error" role="alert">
                保存结果待确认。请核对当前记录，避免重复提交。
              </p>
              <button
                class="secondary-button"
                type="button"
                :disabled="state === 'loading'"
                @click="retryHospital"
              >
                核对保存结果
              </button>
              <button
                v-if="reviewedCandidate"
                class="secondary-button"
                type="button"
                @click="useReviewedRecord"
              >
                使用此记录继续
              </button>
            </div>
          </div>
          <div class="hospital-environment-actions" data-testid="hospital-environment-actions">
            <p v-if="saveError" id="hospital-environment-error" class="form-error" role="alert">
              {{ saveError }}
            </p>
            <div class="form-actions">
              <button class="secondary-button" type="button" data-testid="hospital-environment-cancel" @click="closeForm">
                取消
              </button>
              <button
                :class="assetsEnabled ? 'secondary-button' : 'primary-button'"
                type="submit"
                :disabled="!mayWrite || (assetsEnabled && !assetInventory)"
              >
                {{ saving ? '保存中…' : '保存配置' }}
              </button>
              <button
                v-if="assetsEnabled"
                class="primary-button"
                type="button"
                data-testid="hospital-environment-enable"
                :disabled="!mayWrite || !assetInventory || !selectedAssetIds.length"
                @click="saveEnvironment(true)"
              >
                保存并启用
              </button>
            </div>
          </div>
        </form>
      </section>
    </div>
  </section>
</template>

<style scoped>
.access-fields {
  min-width: 0;
  margin: 0;
  border: 1px solid var(--fe-border);
  border-radius: 10px;
  padding: 12px 14px;
}
.access-fields legend { font-weight: 600; padding: 0 4px; }
.access-fields p { margin: 0 0 12px; }
.access-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 215px), 1fr)); gap: 12px; }
.access-grid .wide { grid-column: 1 / -1; }
.access-grid label, .access-grid input, .access-grid textarea { min-width: 0; width: 100%; }

.hospital-environment-dialog {
  display: flex;
  flex-direction: column;
  max-height: calc(100dvh - 36px);
  overflow: hidden;
}

.hospital-environment-dialog > .panel-heading,
.hospital-environment-actions {
  flex-shrink: 0;
}

.hospital-environment-form {
  display: flex;
  flex-direction: column;
  min-height: 0;
}

.hospital-environment-fields {
  min-height: 0;
  overflow: auto;
  overscroll-behavior: contain;
  padding: 4px 4px 8px;
}

.hospital-environment-actions {
  border-top: 1px solid var(--fe-border);
  padding-top: 10px;
  margin-top: 8px;
}

.hospital-environment-actions .form-error {
  margin: 0 0 8px;
}

.environment-asset-issues {
  margin: 0;
  padding-inline-start: 20px;
}

.environment-asset-issues > li {
  margin-block: 6px;
}

.environment-asset-issues button {
  margin-inline-start: 8px;
  vertical-align: middle;
}

.asset-search {
  margin-block: 8px;
}

.environment-form .windows-asset-option {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  padding: 5px 0;
}

.windows-asset-option input {
  width: auto;
  margin: 0;
}
</style>
