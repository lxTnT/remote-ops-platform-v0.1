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
  type EnvironmentType,
  type Hospital,
  type HospitalDetailsResponse,
  type PlatformApi,
  type RemoteEnvironment,
  type RemoteEnvironmentInput,
  type RemoteEnvironmentPatchInput,
  type RemoteEnvironmentStatus,
  type WorkspacePool,
} from '@/api/platform'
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
    pools: WorkspacePool[]
    poolsLoaded?: boolean
    resourceReturn?: HospitalResourceContext
  }>(),
  { poolsLoaded: true, initialHospitalId: undefined, resourceReturn: undefined },
)

const emit = defineEmits<{
  close: []
  changed: []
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
const editing = ref<RemoteEnvironment | null>(null)
const formOpen = ref(false)
const pendingPoolId = ref<string>()
const resumeSharedForm = ref(false)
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
const mayWrite = computed(
  () => hospitalCurrent.value && !saving.value && !pendingSave.value,
)

const environmentTypes: Record<EnvironmentType, string> = {
  PRODUCTION: '生产',
  TEST: '测试',
  DISASTER_RECOVERY: '灾备',
  OTHER: '其他',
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

function errorText(error: unknown, fallback: string): string {
  if (error instanceof ApiError) {
    if (error.code === 'REMOTE_ENVIRONMENT_NOT_READY') {
      return '环境还不能启用，请先完成工作空间资源页中的检查。'
    }
    if (error.code === 'WORKSPACE_POOL_INVALID') {
      return '共享池当前不可用，请先完成共享池和成员配置。'
    }
    if (error.code === 'WORKSPACE_POOL_NOT_READY') {
      return '共享池还没有可复用成员，完成复用复核后再启用。'
    }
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
  const pending = pendingSaves.get(id)
  if (pending) pending.reviewedId = undefined
  const generation = ++loadGeneration
  state.value = 'loading'
  errorMessage.value = ''
  try {
    const detail = await props.api.getHospital(id)
    if (generation !== loadGeneration) return false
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
    return true
  } catch (error) {
    if (generation !== loadGeneration) return false
    state.value = 'error'
    errorMessage.value = errorText(error, '医院远程配置读取失败。')
    return false
  }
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
  await loadHospital(hospital.id)
}

function resetForm(environment?: RemoteEnvironment): void {
  Object.assign(
    form,
    environment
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
      : emptyForm(),
  )
}

function openCreate(event?: MouseEvent): void {
  if (!mayWrite.value) return
  returnFocus = (event?.currentTarget as HTMLElement | null) ?? null
  editing.value = null
  resetForm()
  resumeSharedForm.value = false
  saveError.value = ''
  formOpen.value = true
}

function openEdit(environment: RemoteEnvironment, event?: MouseEvent): void {
  if (!mayWrite.value) return
  returnFocus = (event?.currentTarget as HTMLElement | null) ?? null
  editing.value = environment
  resetForm(environment)
  resumeSharedForm.value = false
  saveError.value = ''
  formOpen.value = true
}

function closeForm(): void {
  if (saving.value) return
  formOpen.value = false
  editing.value = null
  resumeSharedForm.value = false
  saveError.value = ''
  void nextTick(() => {
    returnFocus?.focus()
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
  const keys = Object.keys(submitted) as (keyof EnvironmentForm)[]
  return keys.every(
    (key) => saved[key] !== undefined && saved[key] === submitted[key],
  )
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
    notice.value = '已核对此环境的当前配置，与提交内容一致。'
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

async function saveEnvironment(): Promise<void> {
  if (!selectedHospital.value || !mayWrite.value) return
  if (!form.name.trim()) {
    saveError.value = '请填写远程环境名称。'
    return
  }
  if (form.workspace_policy === 'POOL' && !form.workspace_pool_id) {
    saveError.value = '请选择一个共享池。'
    return
  }
  if (
    form.workspace_policy === 'POOL' &&
    (!props.poolsLoaded || !selectedPool.value?.enabled)
  ) {
    saveError.value = '尚未确认此共享池已启用，请先核对池内资源配置。'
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
  const body = {
    ...form,
    name: form.name.trim(),
    workspace_pool_id:
      form.workspace_policy === 'POOL' ? form.workspace_pool_id : null,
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
      (environmentId && saved.id !== environmentId)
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
    notice.value =
      saved.status === 'ENABLED'
        ? '医院远程访问已启用。'
        : '医院远程访问已保存，当前仍处于配置阶段。'
    void focusContext(saved.id)
    await loadHospital(targetHospitalId)
  } catch (error) {
    if (requestGeneration !== saveGeneration) return
    if (isDefiniteRejection(error)) {
      if (requestedHospitalId.value === targetHospitalId) {
        saveError.value = errorText(error, '远程环境保存失败，请检查后重试。')
      }
    } else {
      pendingSaves.set(targetHospitalId, {
        environmentId,
        submitted: body,
        knownIds,
      })
    }
  } finally {
    if (requestGeneration === saveGeneration) saving.value = false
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
  () => props.initialHospitalId,
  (id) => {
    if (id) void loadHospital(id)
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
          先选择一家已同步医院，再在同一页面配置专属环境或共享池。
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
      title="正在读取医院"
      message="请稍候。"
    />
    <StatePanel
      v-else-if="state === 'error' && !selectedHospital"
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
          message="从新建远程环境开始，保存后再接入工作空间。"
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
              <span class="source-state">{{ environmentTypes[environment.environment_type] }} ·
                {{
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
              <div>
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
              <div>
                <dt>共享池</dt>
                <dd>
                  {{
                    environment.workspace_policy === 'POOL'
                      ? poolLabel(environment.workspace_pool_id)
                      : '专属 VM'
                  }}
                </dd>
              </div>
              <div>
                <dt>VPN 厂商</dt>
                <dd>{{ environment.vpn_vendor || '未配置' }}</dd>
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
            <p
              v-if="hospitalCurrent && resourceBlockers.get(environment.id)"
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
                  hospitalCurrent &&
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
        v-if="pendingPoolId"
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
      <section class="panel" aria-labelledby="pool-help-title">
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
        class="modal-card"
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
        <form class="environment-form" @submit.prevent="saveEnvironment">
          <label for="hospital-environment-name">环境名称<input
            id="hospital-environment-name"
            v-model="form.name"
            required
            maxlength="255"
            :disabled="saving || Boolean(pendingSave)"
          ></label>
          <label for="hospital-environment-type">环境类型<select
            id="hospital-environment-type"
            v-model="form.environment_type"
            :disabled="saving || Boolean(pendingSave)"
          >
            <option
              v-for="(label, value) in environmentTypes"
              :key="value"
              :value="value"
            >
              {{ label }}
            </option>
          </select></label>
          <label for="hospital-vpn-vendor">VPN 厂商<input
            id="hospital-vpn-vendor"
            v-model="form.vpn_vendor"
            maxlength="128"
            :disabled="saving || Boolean(pendingSave)"
          ></label>
          <label for="hospital-vpn-auth-type">认证方式<input
            id="hospital-vpn-auth-type"
            v-model="form.vpn_auth_type"
            maxlength="128"
            :disabled="saving || Boolean(pendingSave)"
          ></label>
          <label for="hospital-workspace-policy">工作空间策略<select
            id="hospital-workspace-policy"
            v-model="form.workspace_policy"
            :disabled="saving || Boolean(pendingSave)"
            @change="changePolicy"
          >
            <option value="DEDICATED">专属 VM</option>
            <option value="POOL">共享池</option>
          </select></label>
          <label
            v-if="form.workspace_policy === 'POOL'"
            for="hospital-workspace-pool"
          >共享池<select
            id="hospital-workspace-pool"
            v-model="form.workspace_pool_id"
            required
            :disabled="saving || Boolean(pendingSave) || !poolsLoaded"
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
            v-if="form.workspace_policy === 'POOL'"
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
          <label class="full-width">使用说明<textarea
            v-model="form.instructions"
            rows="4"
            maxlength="2000"
            :disabled="saving || Boolean(pendingSave)"
          />
          </label>
          <p v-if="saveError" class="form-error" role="alert">
            {{ saveError }}
          </p>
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
          <div class="form-actions">
            <button class="secondary-button" type="button" @click="closeForm">
              取消
            </button><button class="primary-button" type="submit" :disabled="!mayWrite">
              {{ saving ? '保存中…' : '保存配置' }}
            </button>
          </div>
        </form>
      </section>
    </div>
  </section>
</template>
