<script setup lang="ts">
import { onBeforeUnmount, ref, watch } from 'vue'
import type { SettingsApi, VmPowerAsset } from '@/api/settings'
import { safeErrorMessage } from '@/api/platform'
import { formatApiDateTime } from '@/dateTime'

const props = defineProps<{ api: SettingsApi; assetId: string; name: string }>()
const detail = ref<HTMLDetailsElement | null>(null)
const state = ref<VmPowerAsset | null>(null)
const busy = ref(false)
const message = ref('')
let request: AbortController | undefined
const labels: Record<VmPowerAsset['phase'], string> = {
  ONLINE: '正常运行',
  IDLE: '等待空闲关机',
  STOPPING: '正在正常关机',
  PARKED: '已关机，可按需启动',
  STARTING: '正在启动 Windows',
  READY: '桌面服务已就绪',
  REVIEW: '需要管理员核查',
}
function close() {
  request?.abort()
  state.value = null
  message.value = ''
  busy.value = false
  if (detail.value) detail.value.open = false
}
async function update(change = false) {
  if (!detail.value?.open || busy.value) return
  const shown = state.value
  if (change && !shown) return
  if (
    change &&
    !shown?.enabled &&
    !window.confirm(
      `确认由平台管理「${props.name}」的电源？请确认这台 VM 仅供平台调度，关机不会中断其他登录或常驻任务。`,
    )
  )
    return
  const owner = new AbortController()
  request?.abort()
  request = owner
  busy.value = true
  message.value = ''
  try {
    const result =
      change && shown
        ? await props.api.updateVmPowerAsset?.(
            props.assetId,
            { enabled: !shown.enabled, revision: shown.revision },
            owner.signal,
          )
        : await props.api.getVmPowerAsset?.(props.assetId, owner.signal)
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
watch(() => [props.assetId, props.api], close)
onBeforeUnmount(() => request?.abort())
</script>
<template>
  <details ref="detail" class="asset-power" @toggle="toggled">
    <summary class="secondary-button compact-button">电源托管</summary>
    <p v-if="state" role="status">
      {{ state.enabled ? labels[state.phase] : '未启用托管' }}
      <span v-if="state.idle_due_at">
        · 预计关机 {{ formatApiDateTime(state.idle_due_at) }}</span
      >
    </p>
    <p v-if="state && !state.worker_available" class="muted">
      电源执行服务尚未就绪。
    </p>
    <p v-else-if="state && !state.target_allowed" class="muted">
      此资产未列入执行服务的托管范围。
    </p>
    <p v-if="message" role="alert" class="form-error">{{ message }}</p>
    <button
      type="button"
      class="secondary-button compact-button"
      :disabled="busy"
      @click="update()"
    >
      刷新托管状态
    </button>
    <button
      v-if="state"
      type="button"
      class="secondary-button compact-button"
      :disabled="
        busy ||
        (!state.enabled && (!state.worker_available || !state.target_allowed))
      "
      @click="update(true)"
    >
      {{ state.enabled ? '停用托管' : '启用托管' }}
    </button>
  </details>
</template>
