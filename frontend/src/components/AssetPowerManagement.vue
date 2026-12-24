<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import type { SettingsApi, VmPowerAsset, VmPowerMode } from '@/api/settings'
import { safeErrorMessage } from '@/api/platform'
import { formatApiDateTime } from '@/dateTime'

const props = defineProps<{ api: SettingsApi; assetId: string; enabled?: boolean; revision?: number; maintenance?: boolean }>()
const emit = defineEmits<{ saved: [] }>()
const detail = ref<HTMLDetailsElement | null>(null)
const state = ref<VmPowerAsset | null>(null)
const mode = ref<VmPowerMode>('MANUAL')
const confirmed = ref(false)
const needsReadback = ref(false)
const enrollmentNotice = ref('')
const busy = ref(false)
const message = ref('')
let request: AbortController | undefined
const labels: Record<VmPowerAsset['phase'], string> = {
  ONLINE: '等待下次租约释放',
  IDLE: '等待空闲关机',
  STOPPING: '正在正常关机',
  PARKED: '已关机，可按需启动',
  STARTING: '正在启动 Windows',
  READY: '桌面服务已就绪',
  REVIEW: '需要管理员核查',
  DORMANT: '已纳管，等待按需启动',
}
const statusLabels: Record<VmPowerAsset['effective_status'], string> = {
  ACTIVE: '已生效',
  DISABLED: '已关闭',
  PENDING: '等待生效',
  REVIEW: '待核查',
}
const reasonLabels: Record<NonNullable<VmPowerAsset['effective_reason']>, string> = {
  WORKER_OR_TARGET_UNAVAILABLE: '请核对电源服务状态及此 VM 的 PVE 授权。',
  TARGET_BINDING_CHANGED: '资产绑定已变化，等待重新核对 VM 身份。',
  DEDICATED_SCOPE_REQUIRED: '当前需要一台仅由单个已启用环境独占的资产。',
  AWAITING_WORKER: '等待电源服务确认此资产的托管条件。',
  POWER_REVIEW_REQUIRED: '请核查平台记录的电源任务及 VM 实际状态。',
  ASSET_MAINTENANCE: '资产处于维护中，暂不允许自动启停。',
}
const modeLabels: Record<VmPowerMode, string> = {
  AUTO: '自动启停',
  ALWAYS_ON: '常开',
  MANUAL: '手动管理',
}
const powerErrors = new Map([
  ['POWER_SCOPE_CHANGED', '请核对 VM 身份、绑定关系和授权。'],
  ['POWER_PARK_PROVENANCE_LOST', '关机记录无法核实，请核对外部电源操作和托管范围。'],
  ['POWER_TASK_HISTORY_UNCONFIRMED', 'PVE 任务记录暂时无法核实。'],
  ['POWER_EXTERNAL_TASK_ACTIVE', '该资产有未完成的 PVE 操作。'],
  ['POWER_CAPACITY_INSUFFICIENT', '当前节点容量不足，请查看仪表盘。'],
  ['POWER_CAPACITY_UNKNOWN', '暂时无法获取节点容量。'],
  ['POWER_TASK_FAILED', 'PVE 电源任务执行失败，请核对原任务。'],
  ['POWER_SUBMISSION_UNKNOWN', '电源任务提交结果未知，请先核对原任务。'],
  ['POWER_RDP_NOT_READY', '虚拟机已启动，远程桌面尚未就绪。'],
  ['POWER_TARGET_BUSY', '请等待在途任务或租约结束。'],
  ['POWER_VM_LOCKED', '虚拟机正被锁定或不允许托管。'],
])
const restriction = computed(() => {
  const current = state.value
  if (mode.value === 'MANUAL' || !current) return ''
  if (props.maintenance || current.effective_reason === 'ASSET_MAINTENANCE') return reasonLabels.ASSET_MAINTENANCE
  if (current.effective_reason === 'DEDICATED_SCOPE_REQUIRED') return reasonLabels.DEDICATED_SCOPE_REQUIRED
  if (!current.worker_available || !current.target_allowed) return reasonLabels.WORKER_OR_TARGET_UNAVAILABLE
  if (!['ONLINE', 'IDLE', 'DORMANT', 'PARKED'].includes(current.phase)) return '请先核查或等待原电源任务结束。'
  return ''
})
const canSave = computed(() => !busy.value && !!state.value && !needsReadback.value && !restriction.value &&
  (mode.value === 'MANUAL' ? state.value.enabled : confirmed.value))
function applyView(result: VmPowerAsset) {
  state.value = result
  mode.value = result.mode ?? (result.enabled ? 'AUTO' : 'MANUAL')
  confirmed.value = false
  needsReadback.value = false
}
function close() {
  request?.abort()
  state.value = null
  message.value = ''
  enrollmentNotice.value = ''
  confirmed.value = false
  busy.value = false
  if (detail.value) detail.value.open = false
}
async function update() {
  if (!detail.value?.open || busy.value) return
  const owner = new AbortController()
  request?.abort()
  request = owner
  busy.value = true
  message.value = ''
  try {
    const result = await props.api.getVmPowerAsset?.(props.assetId, owner.signal)
    if (owner.signal.aborted) return
    if (!result) throw new Error('Asset unavailable')
    applyView(result)
  } catch (cause) {
    if (!owner.signal.aborted) needsReadback.value = true
    if (!owner.signal.aborted)
      message.value = safeErrorMessage(cause, '电源托管状态暂时无法核对。')
  } finally {
    if (!owner.signal.aborted) busy.value = false
  }
}
async function saveMode() {
  if (!state.value || !props.api.updateVmPowerAsset || !canSave.value) return
  const owner = new AbortController()
  request?.abort()
  request = owner
  busy.value = true
  message.value = ''
  enrollmentNotice.value = ''
  try {
    const result = await props.api.updateVmPowerAsset(props.assetId, {
      enabled: mode.value !== 'MANUAL',
      revision: state.value.revision,
      mode: mode.value,
      exclusive: mode.value === 'AUTO' && confirmed.value,
      confirm_enrollment: mode.value !== 'MANUAL' && confirmed.value,
    }, owner.signal)
    if (owner.signal.aborted) return
    applyView(result)
    enrollmentNotice.value = `已保存：${modeLabels[mode.value]}。`
    emit('saved')
  } catch (cause) {
    if (owner.signal.aborted) return
    needsReadback.value = true
    message.value = safeErrorMessage(cause, '电源管理模式保存失败，请刷新后重试。')
  } finally {
    if (!owner.signal.aborted) busy.value = false
  }
}
function toggled() {
  if (!detail.value?.open) close()
  else if (!state.value) void update()
}
watch([() => props.assetId, () => props.api], close, { flush: 'sync' })
watch([() => props.enabled, () => props.revision, () => props.maintenance], () => {
  if (!state.value || state.value.revision !== props.revision || props.maintenance) close()
})
watch(mode, () => { confirmed.value = false; enrollmentNotice.value = '' }, { flush: 'sync' })
onBeforeUnmount(() => request?.abort())
</script>
<template>
  <details ref="detail" class="asset-power" @toggle="toggled">
    <summary class="secondary-button compact-button">
      电源管理 · 自动启停与纳管{{ (state?.enabled ?? enabled) === undefined ? '' : (state?.enabled ?? enabled) ? ' · 开启' : ' · 关闭' }}
    </summary>
    <p v-if="busy" role="status">正在读取生效状态…</p>
    <p v-if="state" role="status">
      {{ statusLabels[state.effective_status] }}
      <span v-if="state.mode"> · {{ modeLabels[state.mode] }}</span>
      <span v-if="state.effective_status === 'ACTIVE'">
        · {{ state.mode === 'ALWAYS_ON' && state.phase === 'ONLINE' ? '不自动关机' : labels[state.phase] }}
      </span>
      <span v-else-if="state.effective_status === 'DISABLED' && state.phase === 'PARKED'">
        · 已停机，需要时请手动开机
      </span>
      <span v-else-if="state.phase === 'STOPPING' || state.phase === 'STARTING'"> · {{ labels[state.phase] }}</span>
      <span v-if="state.effective_status === 'ACTIVE' && state.idle_due_at">
        · 预计关机 {{ formatApiDateTime(state.idle_due_at) }}</span>
    </p>
    <p v-if="state?.effective_reason" class="muted">
      {{ reasonLabels[state.effective_reason] ?? '请核对资产的电源托管条件。' }}
    </p>
    <p v-if="state?.last_error" class="form-error">{{ powerErrors.get(state.last_error) ?? '电源任务结果待核对，请查看操作记录。' }}</p>
    <div v-if="state && api.updateVmPowerAsset && state.mode" class="power-mode-editor">
      <p class="muted">{{ state.enrolled ? '已纳管' : '未确认纳管' }} · 宿主机重启后，不会批量开机。维护期间禁止自动启停。</p>
      <label class="control-field">
        电源管理模式
        <select v-model="mode" :disabled="busy">
          <option value="AUTO">自动启停</option>
          <option value="ALWAYS_ON">常开（按需开机，不自动关机）</option>
          <option value="MANUAL">手动管理</option>
        </select>
      </label>
      <p v-if="restriction && (state.effective_reason == null || reasonLabels[state.effective_reason] !== restriction)" class="muted">{{ restriction }}</p>
      <label v-if="mode !== 'MANUAL' && !restriction" class="checkbox-label">
        <input v-model="confirmed" type="checkbox" :disabled="busy || needsReadback">
        {{ mode === 'AUTO'
          ? '确认仅供平台独占、无外部使用或常驻任务。允许申请时开机、释放后空闲关机。'
          : '确认允许申请时按需开机。平台不主动关闭此虚拟机。' }}
      </label>
      <p v-if="mode === 'MANUAL'" class="muted">平台不执行开关机操作，运行时仍计入节点容量。</p>
      <button class="primary-button compact-button" type="button" :disabled="!canSave" @click="saveMode">
        {{ mode !== 'MANUAL' && !state.enrolled ? '确认首次纳管' : '保存电源模式' }}
      </button>
    </div>
    <p v-if="enrollmentNotice" role="status">{{ enrollmentNotice }}</p>
    <p v-if="message" role="alert" class="form-error">{{ message }}</p>
    <button
      type="button"
      class="secondary-button compact-button"
      :disabled="busy"
      @click="update()"
    >
      刷新状态
    </button>
  </details>
</template>

<style scoped>
.asset-power[open] { flex-basis: 100%; min-width: 0; }
.asset-power p { margin: 8px 0; }
.power-mode-editor { display: grid; gap: 10px; margin-bottom: 10px; }
.power-mode-editor .control-field { width: 100%; }
.power-mode-editor button { justify-self: start; }
.power-mode-editor .checkbox-label { display: flex; align-items: start; gap: 8px; }
</style>
