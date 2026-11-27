import { mount, flushPromises } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'
import App from './App.vue'

function response(body: unknown, status = 200) {
  return { ok: status < 400, status, json: async () => body }
}
afterEach(() => {
  vi.unstubAllGlobals()
})

describe('explicit directory login', () => {
  it('sends exactly one LDAP bind request and never falls back with the same password', async () => {
    const calls: Array<{ url: string; body?: string }> = []
    const fetch = vi.fn(
      async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input)
        calls.push({ url, body: init?.body as string | undefined })
        if (url.endsWith('/auth/methods'))
          return response({
            local_enabled: true,
            ldap_enabled: true,
            ldap_configured: true,
          })
        if (url.endsWith('/auth/me'))
          return response(
            {
              error: {
                code: 'AUTHENTICATION_REQUIRED',
                message: 'Authentication required',
              },
            },
            401,
          )
        if (url.endsWith('/auth/ldap/login'))
          return response(
            {
              error: {
                code: 'AUTHENTICATION_FAILED',
                message: 'Authentication failed',
              },
            },
            401,
          )
        return response({ items: [] })
      },
    )
    vi.stubGlobal('fetch', fetch)
    const wrapper = mount(App)
    await flushPromises()
    expect(wrapper.get('[data-testid="login-provider-disclosure"]').text()).toBe('其他登录方式')
    expect(wrapper.find('[data-testid="login-provider-switch"]').exists()).toBe(false)
    expect(wrapper.get('[data-testid="login-form"]').attributes('data-provider')).toBe('LDAP')
    await wrapper.get('input[type="text"]').setValue('Alice')
    await wrapper
      .get('input[type="password"]')
      .setValue(' synthetic secret with spaces ')
    const form = wrapper.get('[data-testid="login-form"]')
    await Promise.all([form.trigger('submit'), form.trigger('submit')])
    await flushPromises()
    const directoryCalls = calls.filter((c) =>
      c.url.endsWith('/auth/ldap/login'),
    )
    expect(directoryCalls).toHaveLength(1)
    expect(JSON.parse(directoryCalls[0]!.body!)).toEqual({
      username: 'Alice',
      password: ' synthetic secret with spaces ',
    })
    expect(calls.some((c) => c.url.endsWith('/auth/local/login'))).toBe(false)
    expect(
      (wrapper.get('input[type="password"]').element as HTMLInputElement).value,
    ).toBe('')
    expect(wrapper.text()).toContain('域账号登录')
    wrapper.unmount()
  })

  it('retains local maintenance when the directory is enabled but unconfigured', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        if (String(input).endsWith('/auth/methods'))
          return response({
            local_enabled: true,
            ldap_enabled: true,
            ldap_configured: false,
          })
        return response(
          {
            error: {
              code: 'AUTHENTICATION_REQUIRED',
              message: 'Authentication required',
            },
          },
          401,
        )
      }),
    )
    const wrapper = mount(App)
    await flushPromises()
    expect(wrapper.text()).toContain('本地账号登录')
    const form = wrapper.get('[data-testid="login-form"]')
    expect(form.attributes('data-provider')).toBe('LOCAL')
    expect(form.get('button[type="submit"]').attributes('disabled')).toBeUndefined()
    expect(wrapper.find('[data-testid="login-provider-switch"]').exists()).toBe(false)
    wrapper.unmount()
  })
})
