import { effectScope, ref } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { WorkspaceLease, WorkspaceLeasePage } from '@/api/platform'
import { useLeaseExpiryWatch } from './leaseExpiryWatch'

const start = new Date('2026-12-07T11:00:00Z').getTime()
const minute = 60_000

function lease(minutes: number, overrides: Partial<WorkspaceLease> = {}) {
  return {
    id: 'lease-demo', user_id: 'viewer', status: 'IN_USE', hospital_access_revoked: false,
    expected_end_at: new Date(Date.now() + minutes * minute).toISOString(), ...overrides,
  } as WorkspaceLease
}

function page(items: WorkspaceLease[]): WorkspaceLeasePage {
  const time = new Date(Date.now()).toISOString()
  return { items, offset: 0, limit: 50, total: items.length, freshness: {
    server_time: time, last_successful_refresh_at: time, data_updated_at: time,
  } }
}

describe('global lease expiry watch', () => {
  const scopes: ReturnType<typeof effectScope>[] = []
  beforeEach(() => {
    vi.useFakeTimers()
    vi.setSystemTime(start)
  })
  afterEach(() => {
    scopes.splice(0).forEach((scope) => scope.stop())
    vi.useRealTimers()
  })

  function watchWith(read: (signal: AbortSignal) => Promise<WorkspaceLeasePage>) {
    const owner = ref<string | null>('viewer')
    const scope = effectScope()
    scopes.push(scope)
    return { owner, view: scope.run(() => useLeaseExpiryWatch(() => owner.value, read))! }
  }

  it('filters unrelated and revoked rows and starts warning as the next deadline enters 15 minutes', async () => {
    const leased = lease(16)
    const read = vi.fn().mockImplementation(async () => page([
      leased, lease(5, { user_id: 'other', id: 'other-lease' }),
      lease(5, { hospital_access_revoked: true, id: 'revoked' }),
    ]))
    const { view } = watchWith(read)
    await vi.advanceTimersByTimeAsync(0)
    expect(view.count.value).toBe(1)
    expect(view.expiring.value).toEqual([])
    await vi.advanceTimersByTimeAsync(minute)
    expect(view.expiring.value[0]?.lease.id).toBe(leased.id)
    expect(read).toHaveBeenCalledTimes(2)
  })

  it('dismisses the current deadline only, and loses the banner when a read fails', async () => {
    const first = lease(5)
    const renewed = lease(12)
    const read = vi.fn().mockResolvedValueOnce(page([first])).mockResolvedValueOnce(page([renewed]))
      .mockRejectedValueOnce(new Error('read failed'))
    const { view } = watchWith(read)
    await vi.advanceTimersByTimeAsync(0)
    expect(view.expiring.value).toHaveLength(1)
    view.dismiss(first)
    expect(view.expiring.value).toEqual([])
    view.refresh()
    await vi.advanceTimersByTimeAsync(0)
    expect(view.expiring.value[0]?.lease.expected_end_at).toBe(renewed.expected_end_at)
    view.refresh()
    await vi.advanceTimersByTimeAsync(0)
    expect(view.count.value).toBeNull()
    expect(view.expiring.value).toEqual([])
  })

  it('clears notices when the viewer changes and ignores a late read from the old viewer', async () => {
    let finish!: (result: WorkspaceLeasePage) => void
    const read = vi.fn<(signal: AbortSignal) => Promise<WorkspaceLeasePage>>()
      .mockImplementationOnce(() => new Promise((resolve) => { finish = resolve }))
      .mockResolvedValueOnce(page([]))
    const { owner, view } = watchWith(read)
    owner.value = 'new-viewer'
    expect(read.mock.calls[0]?.[0].aborted).toBe(true)
    finish(page([lease(2)]))
    await vi.advanceTimersByTimeAsync(0)
    expect(view.count.value).toBe(0)
    expect(view.expiring.value).toEqual([])
  })
})
