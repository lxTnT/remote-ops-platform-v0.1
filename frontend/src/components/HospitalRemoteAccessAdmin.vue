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

const props = defineProps<{
  api: PlatformApi
  initialHospitalId?: string
  pools: WorkspacePool[]
}>()

const emit = defineEmits<{
  close: []
  changed: []
  'add-vm': [{ environmentId?: string; poolId?: string }]
  'create-pool': []
}>()

const hospitals = ref<Hospital[]>([])
const selectedHospital = ref<HospitalDetailsResponse | null>(null)
const query = ref('')
const state = ref<'idle' | 'loading' | 'ready' | 'error'>('idle')
const errorMessage = ref('')
const hospitalError = ref('')
const saving = ref(false)
const saveError = ref('')
const notice = ref('')
const editing = ref<RemoteEnvironment | null>(null)
const formOpen = ref(false)
const poolSnapshot = ref<WorkspacePool[]>([])
let loadGeneration = 0
let hospitalSearchGeneration = 0
let saveGeneration = 0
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
const pools = computed(() =>
  poolSnapshot.value.length ? poolSnapshot.value : props.pools,
)
const enabledPools = computed(() => pools.value.filter((pool) => pool.enabled))
const isEditing = computed(() => editing.value !== null)
const selectedPool = computed(
  () => pools.value.find((pool) => pool.id === form.workspace_pool_id) ?? null,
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
const readinessLabels: Record<string, string> = {
  READY: '服务端检查通过，实际 RDP 仍待确认',
  AVAILABLE: '服务端确认可申请，实际 RDP 仍待确认',
  UNAVAILABLE: '当前不可申请，实际 RDP 未确认',
  CONFIGURATION_ERROR: '配置检查未通过，实际 RDP 未确认',
  DISABLED: '环境已停用，实际 RDP 未确认',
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

function setSelectedHospital(detail: HospitalDetailsResponse): void {
  if (saving.value) return
  selectedHospital.value = detail
  notice.value = ''
  saveError.value = ''
  formOpen.value = false
  editing.value = null
}

async function loadHospital(id: string): Promise<void> {
  if (saving.value) return
  const generation = ++loadGeneration
  state.value = 'loading'
  errorMessage.value = ''
  try {
    const detail = await props.api.getHospital(id)
    if (generation !== loadGeneration) return
    setSelectedHospital(detail)
    state.value = 'ready'
  } catch (error) {
    if (generation !== loadGeneration) return
    state.value = 'error'
    errorMessage.value = errorText(error, '医院远程配置读取失败。')
  }
}

async function searchHospitals(): Promise<void> {
  const generation = ++hospitalSearchGeneration
  hospitalError.value = ''
  state.value = 'loading'
  try {
    const result = await props.api.listHospitals({
      q: query.value.trim() || undefined,
      enabled: true,
      offset: 0,
      limit: 20,
    })
    if (generation !== hospitalSearchGeneration) return
    hospitals.value = result.items
    state.value = selectedHospital.value ? 'ready' : 'idle'
  } catch (error) {
    hospitalError.value = errorText(error, '医院搜索失败，请稍后重试。')
    state.value = selectedHospital.value ? 'ready' : 'error'
  }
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
  returnFocus = (event?.currentTarget as HTMLElement | null) ?? null
  editing.value = null
  resetForm()
  saveError.value = ''
  formOpen.value = true
}

function openEdit(environment: RemoteEnvironment, event?: MouseEvent): void {
  returnFocus = (event?.currentTarget as HTMLElement | null) ?? null
  editing.value = environment
  resetForm(environment)
  saveError.value = ''
  formOpen.value = true
}

function closeForm(): void {
  if (saving.value) return
  formOpen.value = false
  editing.value = null
  saveError.value = ''
  void nextTick(() => {
    returnFocus?.focus()
    returnFocus = null
  })
}

function changePolicy(): void {
  if (form.workspace_policy === 'DEDICATED') form.workspace_pool_id = null
}

async function saveEnvironment(): Promise<void> {
  if (!selectedHospital.value) return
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
    selectedPool.value &&
    !selectedPool.value.enabled
  ) {
    saveError.value = '当前共享池尚未启用，请先完成池内资源配置。'
    return
  }
  saving.value = true
  const targetHospitalId = selectedHospital.value.id
  const requestGeneration = ++saveGeneration
  saveError.value = ''
  try {
    const body = {
      ...form,
      name: form.name.trim(),
      workspace_pool_id:
        form.workspace_policy === 'POOL' ? form.workspace_pool_id : null,
    }
    const saved = editing.value
      ? await props.api.updateRemoteEnvironment(
          editing.value.id,
          body as RemoteEnvironmentPatchInput,
        )
      : await props.api.createRemoteEnvironment({
          ...body,
          hospital_id: selectedHospital.value.id,
        } as RemoteEnvironmentInput)
    if (
      requestGeneration !== saveGeneration ||
      selectedHospital.value?.id !== targetHospitalId
    ) {
      return
    }
    selectedHospital.value = {
      ...selectedHospital.value,
      remote_environments: editing.value
        ? environments.value.map((item) =>
            item.id === saved.id ? saved : item,
          )
        : [...environments.value, saved],
    }
    try {
      const refreshed = await props.api.getHospital(targetHospitalId)
      if (
        requestGeneration === saveGeneration &&
        selectedHospital.value?.id === targetHospitalId
      ) {
        const refreshedEnvironments = refreshed.remote_environments ?? []
        selectedHospital.value = {
          ...refreshed,
          remote_environments: refreshedEnvironments.some(
            (item) => item.id === saved.id,
          )
            ? refreshedEnvironments
            : [...refreshedEnvironments, saved],
        }
      }
    } catch {
      // Keep the confirmed save result visible if the follow-up read is unavailable.
    }
    formOpen.value = false
    editing.value = null
    notice.value =
      saved.status === 'ENABLED'
        ? '医院远程访问已启用。'
        : '医院远程访问已保存，当前仍处于配置阶段。'
    emit('changed')
  } catch (error) {
    saveError.value = errorText(error, '远程环境保存失败，请检查后重试。')
  } finally {
    saving.value = false
  }
}

function addVm(environment: RemoteEnvironment): void {
  emit('add-vm', {
    environmentId: environment.id,
    poolId:
      environment.workspace_policy === 'POOL'
        ? (environment.workspace_pool_id ?? undefined)
        : undefined,
  })
}

function poolLabel(id: string | null | undefined): string {
  if (!id) return '未绑定共享池'
  return pools.value.find((pool) => pool.id === id)?.name ?? '共享池待刷新'
}

function hospitalStatusLabel(status: string): string {
  return hospitalStatuses[status] ?? '状态待确认'
}

function readinessLabel(environment: RemoteEnvironment): string {
  if (environment.status === 'CONFIGURING') {
    return '配置中，尚未开放申请，实际 RDP 未确认'
  }
  if (environment.status === 'MAINTENANCE') {
    return '维护中，暂不可申请，实际 RDP 未确认'
  }
  if (environment.status === 'DISABLED') {
    return '已停用，实际 RDP 未确认'
  }
  return (
    readinessLabels[environment.computed_state ?? ''] ??
    '就绪状态待确认，实际 RDP 未确认'
  )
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
        ?.querySelector<HTMLElement>('input, select, textarea, button')
        ?.focus(),
    )
  }
})

watch(
  () => props.pools,
  (next) => {
    if (next.length) poolSnapshot.value = next
  },
  { immediate: true },
)

onMounted(() => {
  if (!props.initialHospitalId) void searchHospitals()
})

onBeforeUnmount(() => {
  saveGeneration += 1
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
        <button class="primary-button" type="submit">搜索</button>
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
      @retry="searchHospitals"
    />

    <template v-if="selectedHospital">
      <section class="panel" aria-labelledby="selected-hospital-title">
        <div class="panel-heading">
          <div>
            <p class="eyebrow">当前医院</p>
            <h2 id="selected-hospital-title">{{ selectedHospital.name }}</h2>
            <p class="muted">
              医院状态：{{
                hospitalStatusLabel(selectedHospital.remote_status)
              }}
              · 已有环境 {{ environments.length }} 个
            </p>
          </div>
          <button class="primary-button" type="button" @click="openCreate">
            新建远程环境
          </button>
        </div>
        <p v-if="notice" class="notice" role="status">{{ notice }}</p>
        <StatePanel
          v-if="!environments.length"
          title="暂无远程环境"
          message="从新建远程环境开始，保存后再接入工作空间。"
        />
        <div v-else class="environment-list">
          <article
            v-for="environment in environments"
            :key="environment.id"
            class="environment-card"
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
            <p v-if="environment.status !== 'ENABLED'" class="muted">
              保存完成但尚未开放申请。完成资源准备和服务端检查后再启用。
            </p>
            <div class="form-actions">
              <button
                class="secondary-button compact-button"
                type="button"
                @click="openEdit(environment, $event)"
              >
                编辑配置
              </button>
              <button
                class="primary-button compact-button"
                type="button"
                @click="addVm(environment)"
              >
                为此环境添加 VM
              </button>
            </div>
          </article>
        </div>
      </section>

      <section class="panel" aria-labelledby="pool-help-title">
        <div class="panel-heading">
          <div>
            <h2 id="pool-help-title">共享池</h2>
            <p class="muted">
              共享环境只能绑定已启用的共享池。没有合适的池时先创建池，再回到资源页登记首台
              VM。
            </p>
          </div>
          <button
            class="secondary-button"
            type="button"
            @click="emit('create-pool')"
          >
            新建共享池
          </button>
        </div>
        <p v-if="!enabledPools.length" class="muted">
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
          ></label>
          <label for="hospital-environment-type">环境类型<select
            id="hospital-environment-type"
            v-model="form.environment_type"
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
          ></label>
          <label for="hospital-vpn-auth-type">认证方式<input
            id="hospital-vpn-auth-type"
            v-model="form.vpn_auth_type"
            maxlength="128"
          ></label>
          <label for="hospital-workspace-policy">工作空间策略<select
            id="hospital-workspace-policy"
            v-model="form.workspace_policy"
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
          >
            <option value="" disabled>请选择已启用共享池</option>
            <option
              v-for="pool in enabledPools"
              :key="pool.id"
              :value="pool.id"
            >
              {{ pool.name }}
            </option></select><span v-if="!enabledPools.length" class="muted">当前没有可用池，请先完成共享池配置。</span></label>
          <label for="hospital-environment-status">状态<select id="hospital-environment-status" v-model="form.status">
            <option value="CONFIGURING">配置中</option>
            <option value="ENABLED">已启用</option>
            <option value="MAINTENANCE">维护中</option>
            <option value="DISABLED">停用</option>
          </select></label>
          <fieldset class="full-width transfer-policy-fieldset">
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
          />
          </label>
          <p v-if="saveError" class="form-error" role="alert">
            {{ saveError }}
          </p>
          <div class="form-actions">
            <button class="secondary-button" type="button" @click="closeForm">
              取消
            </button><button class="primary-button" type="submit" :disabled="saving">
              {{ saving ? '保存中…' : '保存配置' }}
            </button>
          </div>
        </form>
      </section>
    </div>
  </section>
</template>
