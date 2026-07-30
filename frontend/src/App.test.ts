import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'

import App from './App.vue'

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('App', () => {
  it('shows API health and version', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue({
        ok: true,
        json: async () => ({
          status: 'ok',
          service: 'remote-ops-api',
          version: '0.1.0',
          timestamp: '2026-07-30T00:00:00Z',
        }),
      }),
    )

    const wrapper = mount(App)
    await flushPromises()

    expect(wrapper.text()).toContain('医院远程运维接入平台')
    expect(wrapper.text()).toContain('正常')
    expect(wrapper.text()).toContain('API v0.1.0')
  })

  it('shows an unavailable state when API request fails', async () => {
    vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new Error('offline')))

    const wrapper = mount(App)
    await flushPromises()

    expect(wrapper.text()).toContain('不可达')
  })
})
