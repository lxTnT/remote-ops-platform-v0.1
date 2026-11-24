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
        return Promise.resolve(
          response({ items: [], offset: 0, limit: 20, total: 0 }),
        )
      }),
    )

    const wrapper = mount(App)
    await flushPromises()

    expect(wrapper.text()).toContain('医院目录')
    expect(wrapper.text()).toContain('运维人员视图')
    expect(wrapper.text()).toContain('没有匹配的医院')
    expect(wrapper.text()).not.toContain('同步状态')
    expect(wrapper.find('.app-layout').exists()).toBe(true)
    expect(wrapper.get('.app-layout').classes()).toContain('with-sidebar')
    expect(wrapper.get('main.main-content').classes()).not.toContain(
      'without-sidebar',
    )
    expect(
      wrapper.get('[aria-label="任务导航"]').findAll('.sidebar-link'),
    ).toHaveLength(2)
  })

  it('reads only the invitation count outside sessions and enters the invitation area from the badge', async () => {
    const hidden = vi.spyOn(document, 'hidden', 'get').mockReturnValue(false)
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input)
      if (url.includes('/auth/me')) {
        return response({ id: 'operator-redacted', name: '脱敏运维', role: 'OPERATOR', status: 'ACTIVE' })
      }
      if (url.endsWith('/me/collaborations/pending-count')) return response({ pending_count: 1 })
      if (url.endsWith('/me/collaborations')) {
        return response({ enabled: true, invitations: [], collaborations: [] })
      }
      return response({ items: [], offset: 0, limit: 20, total: 0 })
    })
    vi.stubGlobal('fetch', fetchMock)
    window.history.replaceState({}, '', '/')
    const wrapper = mount(App, { attachTo: document.body })
    try {
      await flushPromises()
      expect(wrapper.get('[data-testid="collaboration-invite-badge"]').text()).toBe('1')
      expect(fetchMock.mock.calls.map(([input]) => String(input))).not.toContain('/api/v1/me/collaborations')

      await wrapper.get('[data-route="sessions"]').trigger('click')
      await flushPromises()
      expect(window.location.search).toBe('?section=invitations')
      expect(document.activeElement).toBe(wrapper.get('#collaboration-invitations-title').element)
      expect(fetchMock.mock.calls.map(([input]) => String(input))).toContain('/api/v1/me/collaborations')
    } finally {
      wrapper.unmount()
      window.history.replaceState({}, '', '/')
      hidden.mockRestore()
    }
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
        return Promise.resolve(
          response({ items: [], offset: 0, limit: 20, total: 0 }),
        )
      }),
    )

    const wrapper = mount(App)
    await flushPromises()

    expect(wrapper.text()).toContain('同步状态')
    expect(wrapper.text()).toContain('工作空间看板')
    expect(wrapper.text()).toContain('审计查询')
    expect(
      wrapper.get('[aria-label="任务导航"]').findAll('.sidebar-group'),
    ).toHaveLength(3)
    expect(wrapper.text()).not.toContain('password')
    expect(wrapper.text()).not.toContain('token')
  })

  it('distinguishes disabled and forbidden authenticated sessions', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(
        response(
          {
            error: {
              code: 'AUTH_USER_DISABLED',
              message: 'Authentication failed',
            },
          },
          false,
          403,
        ),
      ),
    )

    const disabled = mount(App)
    await flushPromises()
    expect(disabled.text()).toContain('账号已被禁用')
    expect(disabled.text()).not.toContain('登录态读取失败')
    expect(disabled.get('.app-layout').classes()).not.toContain('with-sidebar')
    expect(document.title).toBe('登录 · 医院远程运维')

    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(
        response(
          {
            error: {
              code: 'FORBIDDEN',
              message: 'Administrator permission required',
            },
          },
          false,
          403,
        ),
      ),
    )
    const forbidden = mount(App)
    await flushPromises()
    expect(forbidden.text()).toContain('当前账号无访问权限')
    expect(forbidden.get('.app-layout').classes()).not.toContain('with-sidebar')
  })

  it('shows local login and submits credentials instead of redirecting to Feishu', async () => {
    const fetchMock = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      if (url.includes('/auth/me')) {
        return Promise.resolve(
          response(
            {
              error: {
                code: 'AUTHENTICATION_REQUIRED',
                message: 'Authentication required',
              },
            },
            false,
            401,
          ),
        )
      }
      if (url.includes('/auth/local/login')) {
        expect(init?.body).toContain('admin')
        return Promise.resolve(
          response({
            authenticated: true,
            user: {
              id: 'admin-redacted',
              name: '脱敏管理员',
              role: 'ADMIN',
              status: 'ACTIVE',
              password_change_required: false,
            },
          }),
        )
      }
      return Promise.resolve(
        response({ items: [], offset: 0, limit: 20, total: 0 }),
      )
    })
    vi.stubGlobal('fetch', fetchMock)

    const wrapper = mount(App)
    await flushPromises()
    expect(wrapper.text()).toContain('本地账号登录')
    expect(wrapper.get('.app-layout').classes()).not.toContain('with-sidebar')
    expect(wrapper.get('main.main-content').classes()).toContain(
      'without-sidebar',
    )
    expect(document.title).toBe('登录 · 医院远程运维')
    expect(
      wrapper.get('input[autocomplete="username"]').attributes(),
    ).toMatchObject({
      type: 'text',
      placeholder: '请输入用户名',
    })
    await wrapper.get('input[autocomplete="username"]').setValue('admin')
    await wrapper
      .get('input[autocomplete="current-password"]')
      .setValue('Admin-Password-123!')
    await wrapper.get('form').trigger('submit.prevent')
    await flushPromises()
    expect(fetchMock).toHaveBeenCalledWith(
      expect.stringContaining('/api/v1/auth/local/login'),
      expect.objectContaining({ method: 'POST' }),
    )
  })

  it('keeps the first-password-change screen in the full-width authentication layout', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(
        response({
          id: 'operator-redacted',
          name: '脱敏运维',
          role: 'OPERATOR',
          status: 'ACTIVE',
          password_change_required: true,
        }),
      ),
    )

    const wrapper = mount(App)
    await flushPromises()

    expect(wrapper.text()).toContain('请先修改密码')
    expect(wrapper.get('.app-layout').classes()).not.toContain('with-sidebar')
    expect(wrapper.get('main.main-content').classes()).toContain(
      'without-sidebar',
    )
    expect(document.title).toBe('修改密码 · 医院远程运维')
  })

  it('calls logout and returns to the local login page', async () => {
    sessionStorage.setItem('remote-ops-active-lease-id', 'lease-user-a')
    const fetchMock = vi.fn((input: RequestInfo | URL) => {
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
      if (url.includes('/auth/logout')) {
        return Promise.resolve(response({ logged_out: true }))
      }
      return Promise.resolve(
        response({ items: [], offset: 0, limit: 20, total: 0 }),
      )
    })
    vi.stubGlobal('fetch', fetchMock)
    const wrapper = mount(App)
    await flushPromises()

    await wrapper
      .findAll('button')
      .find((button) => button.text() === '退出登录')
      ?.trigger('click')
    await flushPromises()

    expect(fetchMock).toHaveBeenCalledWith(
      expect.stringContaining('/api/v1/auth/logout'),
      expect.objectContaining({ method: 'POST' }),
    )
    expect(wrapper.text()).toContain('本地账号登录')
    expect(sessionStorage.getItem('remote-ops-active-lease-id')).toBeNull()
  })
})
