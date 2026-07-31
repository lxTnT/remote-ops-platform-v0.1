import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'

import App from './App.vue'

function response(body: unknown, ok = true, status = 200) {
  return { ok, status, json: async () => body }
}

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('App', () => {
  it('loads the current user and renders operator directory', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn((input: RequestInfo | URL) => {
        const url = String(input)
        if (url.includes('/auth/me')) {
          return Promise.resolve(
            response({
              id: 'user-redacted',
              name: '脱敏运维',
              role: 'OPERATOR',
              status: 'ACTIVE',
            }),
          )
        }
        return Promise.resolve(response([]))
      }),
    )

    const wrapper = mount(App)
    await flushPromises()

    expect(wrapper.text()).toContain('医院目录')
    expect(wrapper.text()).toContain('运维人员视图')
    expect(wrapper.text()).toContain('没有匹配的医院')
    expect(wrapper.text()).not.toContain('同步状态')
  })

  it('shows administrator navigation without exposing secret fields', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn((input: RequestInfo | URL) => {
        const url = String(input)
        if (url.includes('/auth/me')) {
          return Promise.resolve(
            response({
              id: 'admin-redacted',
              name: '脱敏管理员',
              role: 'ADMIN',
              status: 'ACTIVE',
            }),
          )
        }
        return Promise.resolve(response([]))
      }),
    )

    const wrapper = mount(App)
    await flushPromises()

    expect(wrapper.text()).toContain('同步状态')
    expect(wrapper.text()).not.toContain('password')
    expect(wrapper.text()).not.toContain('token')
  })

  it('distinguishes disabled and forbidden authenticated sessions', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(
        response(
          { error: { code: 'AUTH_USER_DISABLED', message: 'Authentication failed' } },
          false,
          403,
        ),
      ),
    )

    const disabled = mount(App)
    await flushPromises()
    expect(disabled.text()).toContain('账号已被禁用')
    expect(disabled.text()).not.toContain('登录态读取失败')

    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(
        response(
          { error: { code: 'FORBIDDEN', message: 'Administrator permission required' } },
          false,
          403,
        ),
      ),
    )
    const forbidden = mount(App)
    await flushPromises()
    expect(forbidden.text()).toContain('当前账号无访问权限')
  })
})
