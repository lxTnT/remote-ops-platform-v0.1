<script setup lang="ts">
import { onBeforeUnmount, ref, watch } from 'vue'
import type { SettingsApi, VmPowerAsset } from '@/api/settings'
import { safeErrorMessage } from '@/api/platform'
import { formatApiDateTime } from '@/dateTime'

const props = defineProps<{ api: SettingsApi; assetId: string; enabled?: boolean; revision?: number }>()
const detail = ref<HTMLDetailsElement | null>(null)
const state = ref<VmPowerAsset | null>(null)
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
}
function close() {
  request?.abort()
  state.value = null
  message.value = ''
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
    state.value = result
  } catch (cause) {
    if (!owner.signal.aborted)
      message.value = safeErrorMessage(cause, '电源托管状态暂时无法核对。')
  } finally {
    if (!owner.signal.aborted) busy.value = false
  }
}
function toggled() {
  if (detail.value?.open) void update()
  else close()
}
watch(() => [props.assetId, props.api, props.enabled, props.revision], close)
onBeforeUnmount(() => request?.abort())
</script>
<template>
  <details ref="detail" class="asset-power" @toggle="toggled">
    <summary class="secondary-button compact-button">
      自动启停{{ enabled === undefined ? '' : enabled ? ' · 开启' : ' · 关闭' }}
    </summary>
    <p v-if="busy" role="status">正在读取生效状态…</p>
    <p v-if="state" role="status">
      {{ statusLabels[state.effective_status] }}
      <span v-if="state.effective_status === 'ACTIVE'"> · {{ labels[state.phase] }}</span>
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
