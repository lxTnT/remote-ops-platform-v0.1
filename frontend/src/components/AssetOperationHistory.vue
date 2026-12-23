<script setup lang="ts">
import { onBeforeUnmount, ref, watch } from 'vue'
import type {
  AssetOperation, AssetOperationPage, AssetOperationStatus, PlatformApi,
} from '@/api/platform'
import { formatApiDateTime } from '@/dateTime'
import AccessPagination from './AccessPagination.vue'
import DangerConfirmDialog from './DangerConfirmDialog.vue'
import { connectionUpdateLabels, inputNotReceivedMessage } from './connectionUpdate'

const props = defineProps<{
  api: PlatformApi
  issues: boolean
  asset?: { id: string; vm_name: string }
}>()
const emit = defineEmits<{ locate: [id: string]; close: []; changed: [] }>()
const kinds = { CREATE: '新增连接并登记', CREDENTIAL_UPDATE: '编辑连接', IMPORT: '登记已有连接', REBIND: '更换绑定' }
const labels: Record<AssetOperationStatus, string> = {
  ISSUES: '待确认及近 24 小时失败',
  AWAITING_INPUT: '等待输入',
  QUEUED: '排队中',
  WAITING_FOR_IDLE: '等待空闲',
  APPLYING: '应用中',
  REGISTERING: '登记或核对中',
  COMPLETED: '已完成',
  FAILED: '失败',
  NEEDS_ATTENTION: '待确认',
}
const reasons: Record<string, string> = {
  INPUT_REQUIRED: '需要在原操作中补充输入',
  INVALID_INPUT: '输入未通过校验',
  HOST_UNAVAILABLE: '接入服务暂不可用',
  HOST_IDENTITY_UNAVAILABLE: '接入服务身份未确认',
  HOST_SOURCE_MISMATCH: '接入来源不匹配',
  PEER_FORBIDDEN: '接入权限不足',
  CREDENTIAL_INPUT_CONFLICT: '同一操作的输入不一致',
  TARGET_RESERVATION_CONFLICT: '目标被其他任务占用',
  RESOURCE_ONBOARDING_IN_PROGRESS: '已有接入任务进行中',
  WORKSPACE_CONFIGURATION_MAINTENANCE: '配置维护中',
  ACTOR_NOT_AUTHORIZED: '操作者无权限',
  SOURCE_CHANGED: '配置来源已变化',
  TARGET_CHANGED: '目标已变化',
  WAITING_FOR_IDLE: '等待当前会话结束',
  CONFIG_FAILED: '配置应用失败',
  CONFIG_EFFECT_UNKNOWN: '配置生效情况待核对',
  JAVA_LOAD_UNCONFIRMED: '连接加载待核对',
  REGISTRATION_CONFLICT: '资产登记冲突',
  CONFIRMATION_REQUIRED: '需要核对原操作',
  OPERATION_NOT_FOUND: '未找到原操作',
  PROTOCOL_INVALID: '接入请求格式无效',
  FEATURE_DISABLED: '接入功能未启用',
}
function statusLabel(kind: AssetOperation['kind'], status: AssetOperation['status']) {
  return kind === 'CREDENTIAL_UPDATE' ? connectionUpdateLabels[status] : labels[status]
}
function awaitingConnectionInput(item: AssetOperation) {
  return item.kind === 'CREDENTIAL_UPDATE' && item.status === 'AWAITING_INPUT'
}
function canConfirm(item: AssetOperation) {
  return item.vm_id != null && (awaitingConnectionInput(item)
    ? !!props.api.resolveResourceOnboardingInput
    : item.status === 'NEEDS_ATTENTION' && !!props.api.confirmResourceOnboardingOperation)
}
function reasonLabel(item: AssetOperation) {
  if (awaitingConnectionInput(item) && item.reason_code === 'INPUT_REQUIRED')
    return '尚未确认配置服务是否已收到连接信息。'
  if (item.kind === 'CREDENTIAL_UPDATE' && item.status === 'FAILED' && item.reason_code === 'INPUT_NOT_RECEIVED')
    return inputNotReceivedMessage
  return reasons[item.reason_code ?? ''] || '原因待核实'
}
const status = ref<AssetOperationStatus | ''>('')
const page = ref<AssetOperationPage>()
const loading = ref(false)
const checking = ref('')
const confirmResume = ref<InstanceType<typeof DangerConfirmDialog> | null>(null)
const error = ref('')
const message = ref('')
let generation = 0

async function load(offset = 0, notice = '') {
  const request = ++generation
  loading.value = true
  error.value = ''
  message.value = notice
  const list = props.api.listAssetOperations
  try {
    if (!list) throw new Error()
    const result = await list({
      instanceId: props.asset?.id,
      status: status.value || undefined,
      offset,
      limit: 20,
    })
    if (request !== generation) return
    if (offset && offset >= result.total) {
      await load(Math.max(0, Math.floor((result.total - 1) / 20) * 20), notice)
      return
    }
    page.value = result
  } catch {
    if (request === generation) {
      page.value = undefined
      error.value = '操作记录暂时无法读取，请稍后刷新。'
    }
  } finally {
    if (request === generation) loading.value = false
  }
}

async function check(item: AssetOperation, resume = false) {
  if (checking.value || loading.value || !page.value?.items.includes(item)) return
  const read = !resume ? props.api.getResourceOnboardingOperation
    : awaitingConnectionInput(item) ? props.api.resolveResourceOnboardingInput
      : props.api.confirmResourceOnboardingOperation
  if (!read || !['CREATE', 'CREDENTIAL_UPDATE'].includes(item.kind)) return
  const request = generation
  if (resume) {
    if (!canConfirm(item)) return
    const awaitingInput = awaitingConnectionInput(item)
    const approved = await confirmResume.value?.confirm({
      title: awaitingInput ? '核实连接更新是否已受理' : '继续原连接任务',
      target: `VM ${item.vm_id} · ${kinds[item.kind]} · ${formatApiDateTime(item.occurred_at)}`,
      message: awaitingInput
        ? '仅当配置服务确认未收到连接信息时，才会结束本次更新并释放这台资产的预留，之后需要重新编辑连接。若已收到，只核对原任务，不会重复提交凭据。'
        : item.kind === 'CREDENTIAL_UPDATE'
          ? '后台将核对这台资产的原任务，条件满足后继续未完成的更新。不会重新提交凭据。'
          : '后台将核对原任务。条件满足时会继续应用尚未完成的配置，可能需要等待会话空闲。',
      confirmLabel: awaitingInput ? '核实并处理' : '确认继续',
      tone: 'default',
    })
    if (!approved || request !== generation || !page.value?.items.includes(item)) return
  }
  checking.value = item.id
  error.value = ''
  message.value = ''
  try {
    const result = await read(item.id)
    if (request !== generation) return
    if (result.id !== item.id || result.mode !== item.kind || result.proxmox_vm_id !== item.vm_id ||
        (item.instance_id && (result.instance_id ?? result.result_instance_id) !== item.instance_id)) {
      throw new Error()
    }
    const notice = result.backend_reachable === false
      ? '接入服务不可达，仅显示已保存的任务状态。'
      : result.mode === 'CREDENTIAL_UPDATE' && result.status === 'FAILED' && result.reason_code === 'INPUT_NOT_RECEIVED'
        ? inputNotReceivedMessage
        : `原操作当前状态为「${statusLabel(item.kind, result.status)}」。`
    emit('changed')
    checking.value = ''
    await load(page.value.offset, notice)
    const current = page.value?.items.find((record) => record.id === item.id && record.kind === item.kind)
    if (request + 1 === generation && current && current.status !== result.status) {
      message.value = '任务状态再次发生变化，请以最新记录为准。'
    }
  } catch {
    if (request === generation) error.value = '原操作状态暂时无法核实，请刷新记录。'
  } finally {
    if (request === generation) checking.value = ''
  }
}

watch([() => props.api, () => props.issues, () => props.asset?.id], () => {
  page.value = undefined
  checking.value = ''
  status.value = props.issues ? 'ISSUES' : ''
  void load()
}, { immediate: true })
onBeforeUnmount(() => { generation++ })
</script>

<template>
  <section class="panel" aria-labelledby="asset-history-title">
    <DangerConfirmDialog ref="confirmResume" />
    <div class="panel-heading">
      <h2 id="asset-history-title">{{ asset?.vm_name || 'Windows 资产' }} · 操作记录</h2>
      <button class="secondary-button compact-button" type="button" @click="emit('close')">返回资产列表</button>
    </div>
    <div class="toolbar">
      <label class="filter-field">
        <span>操作状态</span>
        <select v-model="status" data-testid="operation-status" :disabled="!!checking" @change="load()">
          <option value="">全部状态</option>
          <option v-for="(label, code) in labels" :key="code" :value="code">{{ label }}</option>
        </select>
      </label>
      <button class="secondary-button compact-button" type="button" :disabled="loading || !!checking" @click="load(page?.offset)">
        刷新记录
      </button>
    </div>
    <p class="muted">显示操作当时的 VM。重新核对仅检查原任务，不会重新提交连接凭据。</p>
    <p v-if="error" class="form-error" role="alert">{{ error }}</p>
    <p v-if="message" role="status" class="notice">{{ message }}</p>
    <p v-if="loading" role="status">正在读取操作记录…</p>
    <template v-else-if="page">
      <div v-if="page.items.length" class="table-wrap">
        <table class="data-table responsive-table" role="table">
          <thead>
            <tr><th>时间</th><th>操作</th><th>当时资产</th><th>操作者</th><th>状态与原因</th><th>处理</th></tr>
          </thead>
          <tbody>
            <tr v-for="item in page.items" :key="item.kind + item.id">
              <td data-label="时间">{{ formatApiDateTime(item.occurred_at) }}</td>
              <td data-label="操作">
                {{ kinds[item.kind] }}
                <details><summary>记录编号</summary><code>{{ item.id }}</code></details>
              </td>
              <td data-label="当时资产">
                <template v-if="item.kind === 'REBIND'">
                  {{ item.previous_vm_id == null ? '原目标未记录' : `VM ${item.previous_vm_id}` }} →
                </template>
                {{ item.vm_id == null ? '未记录' : `VM ${item.vm_id}` }}
              </td>
              <td data-label="操作者">{{ item.actor_name || '未记录' }}</td>
              <td data-label="状态与原因">
                <strong>{{ statusLabel(item.kind, item.status) }}</strong>
                <small v-if="item.reason_code && item.reason_code !== 'NONE'" class="muted">
                  {{ reasonLabel(item) }}
                </small>
              </td>
              <td data-label="处理" class="actions-cell">
                <button
                  v-if="item.kind === 'CREATE' || item.kind === 'CREDENTIAL_UPDATE'"
                  class="secondary-button compact-button"
                  type="button"
                  :disabled="!!checking"
                  @click="check(item)"
                >
                  {{ checking === item.id ? '正在核对…' : '核对原操作' }}
                </button>
                <button
                  v-if="canConfirm(item)"
                  class="secondary-button compact-button"
                  type="button"
                  :disabled="!!checking"
                  @click="check(item, true)"
                >
                  {{ awaitingConnectionInput(item) ? '处理等待输入' : '继续原任务' }}
                </button>
                <button
                  v-if="item.instance_id"
                  class="link-button"
                  type="button"
                  @click="emit('locate', item.instance_id)"
                >
                  查看当前资产
                </button>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <p v-else class="muted">暂无符合条件的操作记录。</p>
      <AccessPagination
        label="操作记录分页"
        :offset="page.offset"
        :limit="page.limit"
        :total="page.total"
        :disabled="!!checking"
        @update:offset="load"
      />
    </template>
  </section>
</template>

<style scoped>
.toolbar, .panel-heading { flex-wrap: wrap; gap: 12px; }
small { display: block; margin-top: 4px; }
summary { cursor: pointer; color: var(--fe-text-secondary); font-size: 0.8rem; }
code { overflow-wrap: anywhere; user-select: all; white-space: normal; }
</style>
