import { computed, ref, shallowRef, watch } from 'vue'
import type { PlatformApi } from '@/api/platform'
import type { WorkspaceDurationPolicy } from '@/api/settings'

export function durationLabel(minutes: number): string {
  return minutes % 60 === 0 ? `${minutes / 60} 小时` : `${minutes} 分钟`
}

export function useWorkspaceDuration(
  api: () => PlatformApi,
  owner: () => string | false,
) {
  const policy = shallowRef<WorkspaceDurationPolicy | null>(null)
  const error = ref('')
  const version = ref(0)
  const reload = () => version.value++
  watch(
    [api, owner, version],
    async ([client, identity], _, cleanup) => {
      const request = new AbortController()
      cleanup(() => request.abort())
      policy.value = null
      error.value = ''
      if (!identity) return
      try {
        if (!client.getWorkspaceDurationPolicy) throw new Error()
        const result = await client.getWorkspaceDurationPolicy(request.signal)
        if (!request.signal.aborted) policy.value = result
      } catch {
        if (!request.signal.aborted) error.value = '时长策略读取失败。'
      }
    },
    { immediate: true, flush: 'sync' },
  )
  const options = computed(() =>
    (policy.value?.options_minutes ?? []).map((minutes) => ({
      minutes,
      label:
        durationLabel(minutes) +
        (minutes === policy.value?.default_request_minutes ? '（默认）' : ''),
    })),
  )
  return { policy, error, reload, options }
}
