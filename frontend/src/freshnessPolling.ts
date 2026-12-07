import { ref } from 'vue'

export type PollRefreshSource = 'auto' | 'manual' | 'visible'

export interface BoundedPollingOptions {
  isActive: () => boolean
  intervalMs: () => number
  /** Return null when a refresh is superseded and has no result to count. */
  refresh: (source: PollRefreshSource) => Promise<boolean | null>
  document?: Document
}

/**
 * A visibility-aware, bounded polling controller.
 *
 * It owns timing and the three-failure circuit only.  The page owns its
 * current data, filters, dialogs and action messages, so a refresh cannot
 * reset those UI concerns.
 */
export function createBoundedPolling(options: BoundedPollingOptions) {
  const stale = ref(false)
  const circuitOpen = ref(false)
  const failureCount = ref(0)
  let timer: ReturnType<typeof setTimeout> | null = null
  let inFlight = false
  let started = false
  const ownerDocument =
    options.document ?? (typeof document === 'undefined' ? null : document)

  function clearTimer(): void {
    if (timer !== null) clearTimeout(timer)
    timer = null
  }

  function shouldSchedule(): boolean {
    return Boolean(
      started &&
      ownerDocument &&
      !ownerDocument.hidden &&
      options.isActive() &&
      !circuitOpen.value,
    )
  }

  function schedule(delay = options.intervalMs()): void {
    clearTimer()
    if (!shouldSchedule()) return
    timer = setTimeout(
      () => {
        timer = null
        void run('auto')
      },
      Math.max(0, delay),
    )
  }

  async function run(source: PollRefreshSource): Promise<boolean> {
    if (!started || inFlight) return false
    if (source === 'auto' && (!shouldSchedule() || circuitOpen.value)) {
      // A timer may fire while the owning page is holding a request/action
      // gate. The gate owner calls reschedule() after it clears that gate;
      // keep this branch side-effect free so a gated tick is not counted as
      // a failed refresh.
      schedule()
      return false
    }
    if (source === 'visible' && (!ownerDocument || ownerDocument.hidden)) {
      return false
    }
    inFlight = true
    clearTimer()
    let success = false
    try {
      const result = await options.refresh(source)
      success = result === true
      if (success) {
        markFresh()
      } else if (result === false) {
        failureCount.value += 1
        stale.value = true
        circuitOpen.value = failureCount.value >= 3
      }
    } catch {
      failureCount.value += 1
      stale.value = true
      circuitOpen.value = failureCount.value >= 3
    } finally {
      inFlight = false
      schedule()
    }
    return success
  }

  function markFresh(): void {
    failureCount.value = 0
    circuitOpen.value = false
    stale.value = false
    schedule()
  }

  function handleVisibilityChange(): void {
    if (
      !ownerDocument ||
      ownerDocument.hidden ||
      !started ||
      !options.isActive()
    ) {
      clearTimer()
      return
    }
    // Visibility is an explicit recovery signal.  Keep the last data marked
    // stale until this immediate read succeeds, but reopen the bounded loop.
    failureCount.value = 0
    circuitOpen.value = false
    void run('visible')
  }

  function start(): void {
    if (started) return
    started = true
    ownerDocument?.addEventListener('visibilitychange', handleVisibilityChange)
    schedule()
  }

  function stop(): void {
    started = false
    clearTimer()
    ownerDocument?.removeEventListener(
      'visibilitychange',
      handleVisibilityChange,
    )
  }

  // Actions commonly hold a page-level request gate while they perform the
  // read-back.  If markFresh() runs before that gate is cleared, the initial
  // schedule is intentionally suppressed.  Callers can explicitly reschedule
  // after closing their gate without resetting circuit state.
  function reschedule(): void {
    schedule()
  }

  return {
    stale,
    circuitOpen,
    failureCount,
    markFresh,
    reschedule,
    start,
    stop,
    refreshManually: () => run('manual'),
  }
}
