import { afterEach, describe, expect, it, vi } from 'vitest'

import { createBoundedPolling } from './freshnessPolling'

describe('createBoundedPolling', () => {
  afterEach(() => {
    vi.useRealTimers()
    Object.defineProperty(document, 'hidden', {
      configurable: true,
      value: false,
    })
  })

  it('polls only while visible and uses the active-state interval', async () => {
    vi.useFakeTimers()
    const refresh = vi.fn().mockResolvedValue(true)
    let active = true
    const polling = createBoundedPolling({
      isActive: () => active,
      intervalMs: () => 5000,
      refresh,
    })

    polling.start()
    await vi.advanceTimersByTimeAsync(4999)
    expect(refresh).not.toHaveBeenCalled()
    await vi.advanceTimersByTimeAsync(1)
    expect(refresh).toHaveBeenCalledTimes(1)

    Object.defineProperty(document, 'hidden', {
      configurable: true,
      value: true,
    })
    document.dispatchEvent(new Event('visibilitychange'))
    await vi.advanceTimersByTimeAsync(15_000)
    expect(refresh).toHaveBeenCalledTimes(1)

    active = false
    Object.defineProperty(document, 'hidden', {
      configurable: true,
      value: false,
    })
    document.dispatchEvent(new Event('visibilitychange'))
    await vi.advanceTimersByTimeAsync(15_000)
    expect(refresh).toHaveBeenCalledTimes(1)
    polling.stop()
  })

  it('opens after three failures, keeps stale state, and recovers on manual success', async () => {
    vi.useFakeTimers()
    const refresh = vi
      .fn<() => Promise<boolean>>()
      .mockResolvedValueOnce(false)
      .mockResolvedValueOnce(false)
      .mockResolvedValueOnce(false)
      .mockResolvedValue(true)
    const polling = createBoundedPolling({
      isActive: () => true,
      intervalMs: () => 5000,
      refresh,
    })
    polling.start()

    await vi.advanceTimersByTimeAsync(5000)
    await vi.advanceTimersByTimeAsync(5000)
    await vi.advanceTimersByTimeAsync(5000)
    expect(refresh).toHaveBeenCalledTimes(3)
    expect(polling.circuitOpen.value).toBe(true)
    expect(polling.stale.value).toBe(true)

    await polling.refreshManually()
    expect(refresh).toHaveBeenCalledTimes(4)
    expect(polling.circuitOpen.value).toBe(false)
    expect(polling.stale.value).toBe(false)
    polling.stop()
  })

  it('reschedules after an automatic tick is gated by page activity', async () => {
    vi.useFakeTimers()
    const refresh = vi.fn().mockResolvedValue(true)
    let active = true
    const polling = createBoundedPolling({
      isActive: () => active,
      intervalMs: () => 5000,
      refresh,
    })
    polling.start()

    active = false
    await vi.advanceTimersByTimeAsync(5000)
    expect(refresh).not.toHaveBeenCalled()

    active = true
    polling.reschedule()
    await vi.advanceTimersByTimeAsync(5000)
    expect(refresh).toHaveBeenCalledOnce()
    polling.stop()
  })
})
