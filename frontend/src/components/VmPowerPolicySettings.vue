<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue'
import type { SettingsApi, VmPowerPolicy } from '@/api/settings'
import { safeErrorMessage } from '@/api/platform'

const props = defineProps<{ api: SettingsApi }>()
const emit = defineEmits<{ loaded: [idleMinutes: number] }>()
const owner = new AbortController()
const policy = ref<VmPowerPolicy | null>(null)
const minutes = ref<number | string>('')
const busy = ref(false)
const error = ref('')
const notice = ref('')

async function run(save: boolean) {
  if (busy.value) return
  const next = Number(minutes.value)
  if (save && (!Number.isInteger(next) || next < 5 || next > 1440)) {
    error.value = '请输入 5 至 1440 之间的整数分钟数。'
    return
  }
  busy.value = true
  error.value = notice.value = ''
  try {
    const result =
      save && policy.value
        ? await props.api.updateVmPowerPolicy?.(
            { idle_minutes: next, revision: policy.value.revision },
            owner.signal,
          )
        : await props.api.getVmPowerPolicy?.(owner.signal)
    if (owner.signal.aborted) return
    if (!result) throw new Error('Policy unavailable')
    policy.value = result
    emit('loaded', result.idle_minutes)
    minutes.value = result.idle_minutes
    if (save) notice.value = '空闲等待时间已保存。'
  } catch (cause) {
    if (!owner.signal.aborted)
      error.value = safeErrorMessage(cause, '读取或保存空闲等待时间失败。')
  } finally {
    if (!owner.signal.aborted) busy.value = false
  }
}
onMounted(() => run(false))
onBeforeUnmount(() => owner.abort())
</script>

<template>
  <section class="panel" aria-label="VM 自动启停">
    <div class="panel-heading">
      <h2>VM 自动启停</h2>
      <button
        class="secondary-button"
        type="button"
        :disabled="busy"
        @click="run(false)"
      >
        重新载入
      </button>
    </div>
    <p>常规等待时间从租约释放并清理完成后开始计时。不能短于节点的资源紧张关机时间。可在 Windows 资产详情逐台调整电源模式。</p>
    <form class="filter-actions" @submit.prevent="run(true)">
      <label class="control-field">
        <span>空闲后关机等待时间（分钟）</span>
        <input
          v-model="minutes"
          type="number"
          min="5"
          max="1440"
          step="1"
          required
          :disabled="!policy || busy"
        >
      </label>
      <button class="primary-button" :disabled="!policy || busy">
        保存等待时间
      </button>
    </form>
    <p v-if="error" class="form-error" role="alert">{{ error }}</p>
    <p v-if="notice" role="status">{{ notice }}</p>
  </section>
</template>
