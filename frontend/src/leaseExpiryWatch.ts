import { computed, ref, shallowRef, watch } from 'vue'
import type { WorkspaceLease, WorkspaceLeasePage } from '@/api/platform'
import { createBoundedPolling } from '@/freshnessPolling'
import { leaseRemaining } from '@/leaseRemaining'

const activeStatuses = new Set(['LEASED', 'IN_USE', 'DISCONNECTED'])

export function useLeaseExpiryWatch(
  ownerId: () => string | null,
  readCurrent: (signal: AbortSignal) => Promise<WorkspaceLeasePage>,
) {
  const page = shallowRef<WorkspaceLeasePage | null>(null)
  const receivedAt = ref<number | null>(null)
  const now = ref(Date.now())
  const dismissed = ref(new Set<string>())
  let refresh: (() => void) | undefined

  function key(lease: WorkspaceLease) {
    return `${lease.id}:${lease.expected_end_at}`
  }

  const active = computed(() => page.value?.items.filter((lease) =>
    lease && typeof lease.id === 'string' && lease.user_id === ownerId() && activeStatuses.has(lease.status) &&
    lease.hospital_access_revoked !== true,
  ) ?? [])
  const count = computed(() => page.value ? active.value.length : null)
  const expiring = computed(() => active.value.flatMap((lease) => {
    if (!lease.expected_end_at || dismissed.value.has(key(lease))) return []
    const remaining = leaseRemaining(lease.expected_end_at, page.value?.freshness ?? null, receivedAt.value, now.value)
    return remaining?.expiringSoon ? [{ lease, ...remaining }] : []
  }).sort((left, right) => left.remainingMs - right.remainingMs))

  watch(ownerId, (owner, _, onCleanup) => {
    page.value = null
    receivedAt.value = null
    dismissed.value = new Set()
    refresh = undefined
    if (!owner) return

    let current = true
    let requests = 0
    let controller: AbortController | undefined
    const isCurrent = () => current && ownerId() === owner
    const updateClock = () => { now.value = Date.now() }
    const timer = window.setInterval(updateClock, 15_000)

    function readAllowed() {
      return isCurrent() && !document.hidden
    }

    async function read(): Promise<boolean | null> {
      if (!readAllowed()) return null
      const revision = ++requests
      controller?.abort()
      controller = new AbortController()
      const acceptsResponse = () => isCurrent() && revision === requests
      try {
        const result = await readCurrent(controller.signal)
        if (!acceptsResponse()) return null
        if (!Array.isArray(result?.items)) throw new Error('Invalid lease page')
        updateClock()
        receivedAt.value = now.value
        page.value = result
        const activeKeys = new Set(active.value.map(key))
        dismissed.value = new Set([...dismissed.value].filter((id) => activeKeys.has(id)))
        return true
      } catch {
        if (!acceptsResponse()) return null
        page.value = null
        receivedAt.value = null
        return false
      } finally {
        if (revision === requests) controller = undefined
      }
    }

    const polling = createBoundedPolling({ isActive: isCurrent, intervalMs: () => 60_000, refresh: read })
    refresh = () => {
      if (!isCurrent()) return
      page.value = null
      if (!readAllowed()) return
      if (!controller) void polling.refreshManually()
      else void read().then((success) => { if (success && isCurrent()) polling.markFresh() })
    }
    polling.start()
    if (readAllowed()) void polling.refreshManually()

    onCleanup(() => {
      current = false
      controller?.abort()
      polling.stop()
      window.clearInterval(timer)
    })
  }, { immediate: true, flush: 'sync' })

  return { count, expiring, dismiss: (lease: WorkspaceLease) => dismissed.value.add(key(lease)), refresh: () => refresh?.() }
}
