import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { defineComponent, h, ref } from 'vue'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { useInvitationBadge } from './invitationBadge'

enableAutoUnmount(afterEach)
afterEach(() => {
  vi.restoreAllMocks()
  vi.useRealTimers()
})

function mountBadge(fetchCount: (signal: AbortSignal) => Promise<{ pending_count: number }>) {
  const owner = ref<string | null>('operator-a')
  const wrapper = mount(defineComponent({
    setup() {
      const { count, refresh } = useInvitationBadge(() => owner.value, fetchCount)
      return () => h('button', { onClick: refresh }, count.value ?? '待确认')
    },
  }))
  return { owner, wrapper }
}

describe('invitation count', () => {
  it('clears the previous identity immediately and rejects its already-returning response', async () => {
    vi.spyOn(document, 'hidden', 'get').mockReturnValue(false)
    let oldResult!: (value: { pending_count: number }) => void
    const fetchCount = vi.fn<(signal: AbortSignal) => Promise<{ pending_count: number }>>()
      .mockImplementationOnce(() => new Promise((resolve) => { oldResult = resolve }))
      .mockResolvedValueOnce({ pending_count: 1 })
    const { owner, wrapper } = mountBadge(fetchCount)

    owner.value = 'operator-b'
    await flushPromises()
    expect(fetchCount.mock.calls[0]?.[0].aborted).toBe(true)
    expect(wrapper.text()).toBe('1')
    oldResult({ pending_count: 9 })
    await flushPromises()
    expect(wrapper.text()).toBe('1')

    owner.value = null
    await flushPromises()
    expect(wrapper.text()).toBe('待确认')
  })

  it('pauses hidden polling and makes a fresh read when visible again', async () => {
    vi.useFakeTimers()
    const hidden = vi.spyOn(document, 'hidden', 'get').mockReturnValue(false)
    const fetchCount = vi.fn().mockResolvedValue({ pending_count: 2 })
    const { wrapper } = mountBadge(fetchCount)
    await flushPromises()
    expect(wrapper.text()).toBe('2')
    hidden.mockReturnValue(true)
    document.dispatchEvent(new Event('visibilitychange'))
    await vi.advanceTimersByTimeAsync(45_000)
    expect(fetchCount).toHaveBeenCalledTimes(1)

    hidden.mockReturnValue(false)
    document.dispatchEvent(new Event('visibilitychange'))
    await flushPromises()
    expect(fetchCount).toHaveBeenCalledTimes(2)
    await vi.advanceTimersByTimeAsync(14_999)
    expect(fetchCount).toHaveBeenCalledTimes(2)
    await vi.advanceTimersByTimeAsync(1)
    expect(fetchCount).toHaveBeenCalledTimes(3)
  })

  it('clears an earlier observed count on failure and uses a later confirmed zero', async () => {
    vi.spyOn(document, 'hidden', 'get').mockReturnValue(false)
    const fetchCount = vi.fn()
      .mockResolvedValueOnce({ pending_count: 3 })
      .mockRejectedValueOnce(new Error('unavailable'))
      .mockResolvedValueOnce({ pending_count: 0 })
    const { wrapper } = mountBadge(fetchCount)
    await flushPromises()
    expect(wrapper.text()).toBe('3')
    await wrapper.get('button').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toBe('待确认')
    await wrapper.get('button').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toBe('0')
  })

  it('rereads after an invitation change when an older count is still in flight', async () => {
    vi.spyOn(document, 'hidden', 'get').mockReturnValue(false)
    let oldResult!: (value: { pending_count: number }) => void
    const fetchCount = vi.fn<(signal: AbortSignal) => Promise<{ pending_count: number }>>()
      .mockImplementationOnce(() => new Promise((resolve) => { oldResult = resolve }))
      .mockResolvedValueOnce({ pending_count: 0 })
    const { wrapper } = mountBadge(fetchCount)
    await wrapper.get('button').trigger('click')
    await flushPromises()
    expect(fetchCount.mock.calls[0]?.[0].aborted).toBe(true)
    expect(wrapper.text()).toBe('0')
    oldResult({ pending_count: 1 })
    await flushPromises()
    expect(wrapper.text()).toBe('0')
  })
})
