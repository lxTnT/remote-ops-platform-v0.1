import { ref, watch } from 'vue'

import { createBoundedPolling } from '@/freshnessPolling'

export function useInvitationBadge(
  operatorId: () => string | null,
  fetchCount: (signal: AbortSignal) => Promise<{ pending_count: number }>,
) {
  const count = ref<number | null>(null)
  let refresh: (() => void) | undefined

  watch(operatorId, (ownerId, _, onCleanup) => {
    count.value = null
    refresh = undefined
    if (!ownerId) return

    let active = true
    let request: AbortController | undefined
    const isCurrent = () => active && operatorId() === ownerId
    const visible = () => !document.hidden

    async function read(): Promise<boolean> {
      if (!isCurrent() || !visible()) return true
      request?.abort()
      const controller = new AbortController()
      request = controller
      const acceptsResponse = () =>
        isCurrent() && request === controller && !controller.signal.aborted

      try {
        const result = await fetchCount(controller.signal)
        if (!acceptsResponse()) return true
        const pending = result?.pending_count
        if (typeof pending !== 'number' || !Number.isSafeInteger(pending) || pending < 0) {
          count.value = null
          return false
        }
        count.value = pending
        return true
      } catch {
        if (!acceptsResponse()) return true
        count.value = null
        return false
      } finally {
        if (request === controller) request = undefined
      }
    }

    const polling = createBoundedPolling({
      isActive: isCurrent,
      intervalMs: () => 15_000,
      refresh: read,
    })

    // A confirmed invitation change supersedes a read that has not returned.
    refresh = () => {
      if (!isCurrent()) return
      count.value = null
      if (!visible()) {
        request?.abort()
        return
      }
      if (request) {
        void read().then((success) => {
          if (success && isCurrent()) polling.markFresh()
        })
      } else {
        void polling.refreshManually()
      }
    }

    polling.start()
    if (visible()) void polling.refreshManually()
    onCleanup(() => {
      active = false
      request?.abort()
      polling.stop()
    })
  }, { immediate: true, flush: 'sync' })

  return { count, refresh: () => refresh?.() }
}
