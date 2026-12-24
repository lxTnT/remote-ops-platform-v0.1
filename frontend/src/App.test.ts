import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'

import App from './App.vue'
import UserManual from './components/UserManual.vue'

function response(body: unknown, ok = true, status = 200) {
  return { ok, status, json: async () => body }
}

const domainMethods = { local_enabled: true, ldap_enabled: true, ldap_configured: true }
const testUser = { id: 'test-operator', name: '测试运维', role: 'OPERATOR', status: 'ACTIVE' }
const loginForm = '[data-testid="login-form"]'
const providerSwitch = '[data-testid="login-provider-switch"]'
const providerDisclosure = '[data-testid="login-provider-disclosure"]'

async function showLocalLogin(wrapper: VueWrapper) {
  await wrapper.get(providerDisclosure).trigger('click')
  await wrapper.get(providerSwitch).trigger('click')
}

function authFailure(code: string, status = 401) {
  return response({ error: { code, message: 'raw-auth-error' } }, false, status)
}

async function fillLogin(wrapper: VueWrapper, password = 'test-secret') {
  await wrapper.get('input[autocomplete="username"]').setValue('same-user')
  await wrapper.get('input[type="password"]').setValue(password)
}

function loginRequests(calls: [RequestInfo | URL, RequestInit?][]) {
  return calls
    .map(([input]) => String(input))
    .filter((url) => /\/auth\/(ldap|local)\/login$/.test(url))
}

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('App', () => {
  it('opens mobile navigation as a dialog and returns focus when it closes', async () => {
    vi.stubGlobal('matchMedia', vi.fn(() => ({
      matches: true,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    })))
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input)
      if (url.endsWith('/auth/methods')) return response(domainMethods)
      if (url.endsWith('/auth/me')) return response(testUser)
      return response({ pending_count: 0 })
    }))
    window.history.replaceState({}, '', '/help')
    const wrapper = mount(App, {
      attachTo: document.body,
      global: { stubs: { UserManual: true, PortalDashboard: true } },
    })
    try {
      await flushPromises()
      const menu = wrapper.get<HTMLButtonElement>('[aria-controls="mobile-task-navigation"]')
      const drawer = wrapper.get<HTMLDialogElement>('#mobile-task-navigation')
      const close = drawer.get<HTMLButtonElement>('[aria-label="关闭导航菜单"]')
      drawer.element.showModal = () => {
        drawer.element.open = true
        close.element.focus()
      }
      drawer.element.close = () => {
        drawer.element.open = false
        drawer.element.dispatchEvent(new Event('close'))
      }
      expect(drawer.element.open).toBe(false)
      expect(wrapper.get('.mobile-page-title').text()).toBe('使用手册')
      expect(wrapper.get('details.user-menu').find('[data-testid="app-manual-link"]').exists())
        .toBe(true)

      await menu.trigger('click')
      expect(drawer.element.open).toBe(true)
      expect(menu.attributes('aria-expanded')).toBe('true')
      expect(document.activeElement).toBe(close.element)
      await drawer.get('a[href="/dashboard"]').trigger('click')
      expect(window.location.pathname).toBe('/dashboard')
      expect(drawer.element.open).toBe(false)
      expect(menu.attributes('aria-expanded')).toBe('false')
      expect(document.activeElement).toBe(menu.element)
      expect(wrapper.get('.mobile-page-title').text()).toBe('平台概览')
    } finally {
      wrapper.unmount()
      window.history.replaceState({}, '', '/')
    }
  })

  it.each(['ADMIN', 'OPERATOR'] as const)('opens the manual for an active %s', async (role) => {
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input)
      if (url.endsWith('/auth/methods')) return response(domainMethods)
      if (url.endsWith('/auth/me')) return response({ ...testUser, role })
      if (url.endsWith('/collaborations/pending-count')) return response({ pending_count: 0 })
      return response({ items: [], offset: 0, limit: 20, total: 0 })
    }))
    window.history.replaceState({}, '', '/')
    const wrapper = mount(App, { global: { stubs: { UserManual: true } } })
    try {
      await flushPromises()
      const link = wrapper.get('[data-testid="app-manual-link"]')
      expect(link.attributes('href')).toBe('/help')
      expect(wrapper.get('.app-sidebar').classes()).not.toContain('manual-sidebar-static')
      await link.trigger('click')
      expect(window.location.pathname).toBe('/help')
      expect(wrapper.getComponent(UserManual).props('audience')).toBe(role)
      expect(wrapper.get('.app-sidebar').classes()).toContain('manual-sidebar-static')
      expect(link.attributes('aria-current')).toBe('page')
      expect(document.title).toBe('使用手册 · 联影智能远程管理平台')
    } finally {
      wrapper.unmount()
      window.history.replaceState({}, '', '/')
    }
  })

  it('opens the sign-in guide while the hospital grant is pending', async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) =>
      String(input).endsWith('/me/collaborations')
        ? response({ enabled: true, invitations: [], collaborations: [] })
        : String(input).endsWith('/auth/methods')
        ? response(domainMethods)
        : response({ ...testUser, auth_provider: 'LDAP', access_pending: true }),
    )
    vi.stubGlobal('fetch', fetchMock)
    window.history.replaceState({}, '', '/admin/resources')
    const wrapper = mount(App, { global: { stubs: { UserManual: true } } })
    try {
      await flushPromises()
      await wrapper.get('[data-testid="pending-manual-link"]').trigger('click')
      expect(window.location.search).toBe('?chapter=sign-in')
      expect(wrapper.getComponent(UserManual).props()).toEqual({ audience: 'OPERATOR', chapterId: 'sign-in' })
      expect(wrapper.find('[aria-label="任务导航"]').exists()).toBe(false)
      expect(document.title).toBe('使用手册 · 联影智能远程管理平台')

      await wrapper.get('a.brand').trigger('click')
      expect(wrapper.findComponent(UserManual).exists()).toBe(false)
      expect(wrapper.text()).toContain('已登录，等待授权')
      expect(fetchMock.mock.calls.map(([input]) => String(input))).toEqual([
        '/api/v1/auth/methods', '/api/v1/auth/me', '/api/v1/me/collaborations', '/api/v1/me/collaborations',
      ])
    } finally {
      wrapper.unmount()
      window.history.replaceState({}, '', '/')
    }
  })

  it.each([
    { user: null, title: '登录' },
    { user: { ...testUser, password_change_required: true, access_pending: true }, title: '修改密码' },
  ])('keeps the manual behind the $title gate on a direct chapter link', async ({ user, title }) => {
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
      if (String(input).endsWith('/auth/methods')) return response(domainMethods)
      return user ? response(user) : authFailure('AUTHENTICATION_REQUIRED')
    }))
    window.history.replaceState({}, '', '/help?chapter=windows-assets')
    const wrapper = mount(App, { global: { stubs: { UserManual: true } } })
    try {
      await flushPromises()
      expect(wrapper.findComponent(UserManual).exists()).toBe(false)
      expect(wrapper.find('[data-testid="app-manual-link"]').exists()).toBe(false)
      expect(document.title).toBe(`${title} · 联影智能远程管理平台`)
    } finally {
      wrapper.unmount()
      window.history.replaceState({}, '', '/')
    }
  })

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
    expect(wrapper.get('.sidebar-role').text()).toBe('运维人员')
    expect(wrapper.text()).toContain('没有匹配的医院')
    expect(wrapper.text()).not.toContain('同步状态')
    expect(wrapper.find('.app-layout').exists()).toBe(true)
    expect(wrapper.get('.app-layout').classes()).toContain('with-sidebar')
    expect(wrapper.get('main.main-content').classes()).not.toContain(
      'without-sidebar',
    )
    expect(
      wrapper.get('[aria-label="任务导航"]').findAll('.sidebar-link'),
    ).toHaveLength(3)
  })

  it('opens the dashboard from the sidebar without changing the hospital directory route', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) =>
        String(input).endsWith('/auth/me')
          ? response(testUser)
          : response({ items: [], offset: 0, limit: 20, total: 0 }),
      ),
    )
    const wrapper = mount(App)
    try {
      await flushPromises()
      await wrapper.get('[data-route="dashboard"]').trigger('click')
      await flushPromises()
      expect(window.location.pathname).toBe('/dashboard')
      expect(wrapper.get('main h1').text()).toBe('平台概览')
      expect(document.title).toBe('平台概览 · 联影智能远程管理平台')
      expect(wrapper.get('[aria-current="page"]').attributes('data-route')).toBe('dashboard')
      await wrapper.get('[data-route="directory"]').trigger('click')
      await flushPromises()
      expect(window.location.pathname).toBe('/')
      expect(wrapper.get('#directory-title').text()).toBe('医院目录')
    } finally {
      wrapper.unmount()
      window.history.replaceState({}, '', '/')
    }
  })

  it('keeps direct links restricted until a refresh verifies the domain account grant', async () => {
    let accessPending = true
    let authenticated = true
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input)
      if (url.endsWith('/auth/methods')) return response(domainMethods)
      if (url.endsWith('/auth/me')) {
        return authenticated
          ? response({ ...testUser, auth_provider: 'LDAP', access_pending: accessPending })
          : authFailure('AUTHENTICATION_REQUIRED')
      }
      if (url.endsWith('/auth/logout')) {
        authenticated = false
        return response({ logged_out: true })
      }
      if (url.endsWith('/me/collaborations')) {
        return response({ enabled: true, invitations: [], collaborations: [] })
      }
      if (accessPending) return authFailure('ACCESS_PENDING', 403)
      if (url.endsWith('/hospitals/hospital-redacted')) {
        return response({
          id: 'hospital-redacted',
          name: '测试医院',
          enabled: true,
          remote_status: 'UNCONFIGURED',
          source_status: 'ACTIVE',
          external_hospital_id: 'synthetic-hospital',
          remote_environments: [],
        })
      }
      if (url.endsWith('/me/collaborations/pending-count')) return response({ pending_count: 0 })
      return response({ items: [], offset: 0, limit: 20, total: 0 })
    })
    vi.stubGlobal('fetch', fetchMock)
    window.history.replaceState({}, '', '/hospitals/hospital-redacted')
    const wrapper = mount(App)
    const button = (label: string) =>
      wrapper.findAll('button').find((item) => item.text() === label)!
    try {
      await flushPromises()
      expect(wrapper.text()).toContain('测试运维')
      expect(wrapper.text()).toContain('暂未获得医院访问权限，仍可接受同事的协作邀请')
      expect(wrapper.text()).toContain('我的协作')
      expect(wrapper.text()).toContain('暂无待处理邀请')
      expect(wrapper.find('[aria-label="任务导航"]').exists()).toBe(false)
      expect(wrapper.find('.breadcrumb').exists()).toBe(false)
      expect(document.title).toBe('等待授权 · 联影智能远程管理平台')
      expect(fetchMock.mock.calls.map(([input]) => String(input))).toEqual([
        '/api/v1/auth/methods',
        '/api/v1/auth/me',
        '/api/v1/me/collaborations',
      ])

      accessPending = false
      await button('刷新权限').trigger('click')
      await flushPromises()
      expect(wrapper.find('[aria-label="任务导航"]').exists()).toBe(true)
      expect(wrapper.text()).toContain('测试医院')
      expect(fetchMock.mock.calls.map(([input]) => String(input))).toContain(
        '/api/v1/hospitals/hospital-redacted',
      )

      accessPending = true
      await wrapper.get('a.brand').trigger('click')
      await flushPromises()
      expect(wrapper.text()).toContain('暂未获得医院访问权限，仍可接受同事的协作邀请')
      expect(wrapper.text()).not.toContain('测试医院')
      expect(wrapper.find('[aria-label="任务导航"]').exists()).toBe(false)

      await button('退出登录').trigger('click')
      await flushPromises()
      expect(wrapper.get(loginForm).attributes('data-provider')).toBe('LDAP')
      expect(fetchMock.mock.calls.map(([input]) => String(input))).toContain('/api/v1/auth/logout')
    } finally {
      wrapper.unmount()
      window.history.replaceState({}, '', '/')
    }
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
    expect(wrapper.text()).toContain('会话与占用')
    expect(wrapper.get('[data-testid="sidebar-audit"] summary').text()).toBe('审计中心')
    expect(
      wrapper.get('[aria-label="任务导航"]').findAll('.sidebar-group'),
    ).toHaveLength(5)
    expect(wrapper.text()).toContain('用户与权限')
    expect(wrapper.text()).toContain('用户组管理')
    expect(wrapper.text()).toContain('授权管理')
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
    expect(document.title).toBe('登录 · 联影智能远程管理平台')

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
    expect(wrapper.text()).toContain('使用已开通的本地账号登录。')
    expect(wrapper.get('.app-layout').classes()).not.toContain('with-sidebar')
    expect(wrapper.get('main.main-content').classes()).toContain(
      'without-sidebar',
    )
    expect(document.title).toBe('登录 · 联影智能远程管理平台')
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

  it('uses the domain form by default and submits only once while authentication is pending', async () => {
    let authenticated = false
    let respondToLogin!: (result: ReturnType<typeof response>) => void
    const pendingLogin = new Promise<ReturnType<typeof response>>((resolve) => {
      respondToLogin = resolve
    })
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      if (url.endsWith('/auth/methods')) return response(domainMethods)
      if (url.endsWith('/auth/me')) {
        return authenticated ? response(testUser) : authFailure('AUTHENTICATION_REQUIRED')
      }
      if (url.endsWith('/auth/ldap/login')) {
        expect(JSON.parse(String(init?.body))).toEqual({
          username: 'same-user',
          password: 'test-secret',
        })
        return pendingLogin
      }
      return response({ items: [], offset: 0, limit: 20, total: 0 })
    })
    vi.stubGlobal('fetch', fetchMock)
    const wrapper = mount(App)
    await flushPromises()

    expect(wrapper.get(loginForm).attributes('data-provider')).toBe('LDAP')
    expect(wrapper.find(`${loginForm} select`).exists()).toBe(false)
    expect(wrapper.get('input[type="password"]').attributes('autocomplete')).toBe('current-password')
    expect(wrapper.get('h1').text()).toBe('登录远程管理平台')
    expect(wrapper.get(`${loginForm} button[type="submit"]`).text()).toBe('登录')
    expect(wrapper.text()).toContain('联影智能远程管理平台')
    expect(wrapper.text()).not.toContain('受控工作空间入口')
    expect(wrapper.get(providerDisclosure).attributes('aria-expanded')).toBe('false')
    expect(wrapper.find(providerSwitch).exists()).toBe(false)
    await wrapper.get(providerDisclosure).trigger('click')
    expect(wrapper.get(providerDisclosure).attributes('aria-expanded')).toBe('true')
    expect(wrapper.get(providerSwitch).text()).toBe('本地账号登录')
    await fillLogin(wrapper)
    const reveal = wrapper.get('button[aria-controls="login-password"]')
    await reveal.trigger('click')
    await wrapper.get(loginForm).trigger('submit')
    expect(wrapper.get('#login-password').attributes('type')).toBe('password')
    expect(reveal.attributes('disabled')).toBeDefined()
    expect(wrapper.get(providerSwitch).attributes('disabled')).toBeDefined()
    await wrapper.get(providerSwitch).trigger('click')
    await wrapper.get(loginForm).trigger('submit')
    expect(wrapper.get(loginForm).attributes('data-provider')).toBe('LDAP')
    expect(loginRequests(fetchMock.mock.calls)).toEqual(['/api/v1/auth/ldap/login'])

    authenticated = true
    respondToLogin(response({ authenticated: true, user: { ...testUser, auth_provider: 'LDAP' } }))
    await flushPromises()
    expect(wrapper.find('#directory-title').exists()).toBe(true)
    wrapper.unmount()
  })

  it.each(['ldap', 'local'])('submits native %s autofill without input events and clears failed credentials', async (provider) => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      if (String(input).endsWith('/auth/methods')) return response(domainMethods)
      if (init?.method === 'POST') return authFailure('AUTHENTICATION_FAILED')
      return authFailure('AUTHENTICATION_REQUIRED')
    })
    vi.stubGlobal('fetch', fetchMock)
    const wrapper = mount(App)
    await flushPromises()
    if (provider === 'local') await showLocalLogin(wrapper)
    const form = wrapper.get(loginForm)
    const username = form.get<HTMLInputElement>('input[name="username"][autocomplete="username"]')
    const password = form.get<HTMLInputElement>('input[name="password"][autocomplete="current-password"]')
    const toggle = form.get('button[aria-controls="login-password"]')
    expect(form.attributes('method')).toBe('post')
    expect(password.element.type).toBe('password')
    username.element.value = 'example-user'
    password.element.value = 'synthetic value with spaces '
    await toggle.trigger('click')
    expect(toggle.text()).toBe('隐藏密码')
    expect(password.element.type).toBe('text')
    await toggle.trigger('click')
    expect(toggle.text()).toBe('显示密码')
    expect(password.element.type).toBe('password')
    expect(password.element.value).toBe('synthetic value with spaces ')
    expect(loginRequests(fetchMock.mock.calls)).toEqual([])
    await toggle.trigger('click')
    await form.trigger('submit')
    await flushPromises()
    expect(loginRequests(fetchMock.mock.calls)).toEqual([`/api/v1/auth/${provider}/login`])
    const request = fetchMock.mock.calls.find(([, init]) => init?.method === 'POST')
    expect(JSON.parse(String(request?.[1]?.body))).toEqual({
      username: 'example-user',
      password: 'synthetic value with spaces ',
    })
    expect(password.element.value).toBe('')
    expect(password.element.type).toBe('password')
    expect(username.element.value).toBe('example-user')
    expect(form.get('[role="alert"]').text()).toContain('登录失败')
    wrapper.unmount()
  })

  it.each([
    ['AUTHENTICATION_FAILED', 401, '域账号登录失败。请核对 Windows 短账号或完整域登录名，以及域账号密码。'],
    ['DIRECTORY_UNAVAILABLE', 503, '域账号登录暂不可用，请稍后重试或使用本地账号。'],
  ])('keeps the selected provider after %s and allows explicit local login', async (code, status, message) => {
    let authenticated = false
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      if (url.endsWith('/auth/methods')) return response(domainMethods)
      if (url.endsWith('/auth/me')) {
        return authenticated ? response(testUser) : authFailure('AUTHENTICATION_REQUIRED')
      }
      if (url.endsWith('/auth/ldap/login')) return authFailure(code, status)
      if (url.endsWith('/auth/local/login')) {
        expect(JSON.parse(String(init?.body))).toEqual({
          username: 'same-user',
          password: 'local-test-secret',
        })
        authenticated = true
        return response({ authenticated: true, user: testUser })
      }
      return response({ items: [], offset: 0, limit: 20, total: 0 })
    })
    vi.stubGlobal('fetch', fetchMock)
    const wrapper = mount(App)
    await flushPromises()
    await fillLogin(wrapper)
    await wrapper.get(loginForm).trigger('submit')
    await flushPromises()

    expect(wrapper.get(loginForm).attributes('data-provider')).toBe('LDAP')
    expect(wrapper.get(`${loginForm} [role="alert"]`).text()).toBe(message)
    expect(loginRequests(fetchMock.mock.calls)).toEqual(['/api/v1/auth/ldap/login'])
    wrapper.get<HTMLInputElement>('input[type="password"]').element.value = 'unsent-password'
    await wrapper.get('button[aria-controls="login-password"]').trigger('click')
    await showLocalLogin(wrapper)
    expect(wrapper.get(loginForm).attributes('data-provider')).toBe('LOCAL')
    expect(wrapper.get(providerSwitch).text()).toBe('返回域账号登录')
    expect(wrapper.find(`${loginForm} [role="alert"]`).exists()).toBe(false)
    expect(wrapper.get<HTMLInputElement>('input[type="password"]').element.value).toBe('')
    expect(wrapper.get('input[type="password"]').attributes('autocomplete')).toBe('current-password')
    await wrapper.get('input[type="password"]').setValue('unsent-local-password')
    await wrapper.get(providerSwitch).trigger('click')
    expect(wrapper.get(loginForm).attributes('data-provider')).toBe('LDAP')
    expect(wrapper.get<HTMLInputElement>('input[type="password"]').element.value).toBe('')
    expect(wrapper.get(providerDisclosure).attributes('aria-expanded')).toBe('false')
    await showLocalLogin(wrapper)
    await fillLogin(wrapper, 'local-test-secret')
    await wrapper.get(loginForm).trigger('submit')
    await flushPromises()

    expect(loginRequests(fetchMock.mock.calls)).toEqual([
      '/api/v1/auth/ldap/login',
      '/api/v1/auth/local/login',
    ])
    expect(wrapper.find('#directory-title').exists()).toBe(true)
    wrapper.unmount()
  })

  it.each([
    ['disabled', { ...domainMethods, ldap_enabled: false }],
    ['unconfigured', { ...domainMethods, ldap_configured: false }],
    ['methods request fails', null],
  ])('opens the local form directly when LDAP is %s', async (_scenario, methods) => {
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input)
      if (url.endsWith('/auth/methods')) {
        if (!methods) throw new Error('methods unavailable')
        return response(methods)
      }
      return authFailure('AUTHENTICATION_REQUIRED')
    }))
    const wrapper = mount(App)
    await flushPromises()
    expect(wrapper.get(loginForm).attributes('data-provider')).toBe('LOCAL')
    expect(wrapper.find(providerSwitch).exists()).toBe(false)
    wrapper.unmount()
  })

  it.each(['logout', 'expiry'])('returns to the default domain form after %s of a local session', async (reason) => {
    let authenticated = false
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input)
      if (url.endsWith('/auth/methods')) return response(domainMethods)
      if (url.endsWith('/auth/me')) {
        return authenticated ? response(testUser) : authFailure('AUTHENTICATION_REQUIRED')
      }
      if (url.endsWith('/auth/local/login')) {
        authenticated = true
        return response({ authenticated: true, user: testUser })
      }
      if (url.endsWith('/auth/logout')) {
        authenticated = false
        return response({ logged_out: true })
      }
      if (!authenticated) return authFailure('AUTHENTICATION_REQUIRED')
      return response({ items: [], offset: 0, limit: 20, total: 0 })
    })
    vi.stubGlobal('fetch', fetchMock)
    const wrapper = mount(App)
    await flushPromises()
    await showLocalLogin(wrapper)
    await fillLogin(wrapper)
    await wrapper.get(loginForm).trigger('submit')
    await flushPromises()

    if (reason === 'logout') {
      const logout = wrapper.findAll('button').find((button) => button.text() === '退出登录')
      expect(logout).toBeDefined()
      await logout?.trigger('click')
    } else {
      authenticated = false
      await wrapper.get('[data-testid="refresh-directory"]').trigger('click')
    }
    await flushPromises()

    expect(wrapper.get(loginForm).attributes('data-provider')).toBe('LDAP')
    expect(wrapper.get(providerDisclosure).attributes('aria-expanded')).toBe('false')
    expect(wrapper.get<HTMLInputElement>('input[type="password"]').element.value).toBe('')
    expect(loginRequests(fetchMock.mock.calls)).toEqual(['/api/v1/auth/local/login'])
    wrapper.unmount()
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
    expect(document.title).toBe('修改密码 · 联影智能远程管理平台')
  })

  it('keeps mismatched first passwords local and sends only the confirmed new password', async () => {
    const changeRequests: RequestInit[] = []
    const fetchMock = vi.fn(async (url: string, request?: RequestInit) => {
      if (String(url).includes('/api/v1/hospitals')) return response({ items: [], total: 0, limit: 20, offset: 0 })
      if (String(url).includes('pending-count')) return response({ count: 0 })
      if (String(url).endsWith('/change-password')) {
        changeRequests.push(request ?? {})
        return response({ changed: true })
      }
      return response({ ...testUser, password_change_required: changeRequests.length === 0 })
    })
    vi.stubGlobal('fetch', fetchMock)
    const wrapper = mount(App)
    await flushPromises()
    const fields = wrapper.findAll('input[type="password"]')
    expect(fields).toHaveLength(3)
    await fields[0]!.setValue('FixtureOld1!')
    await fields[1]!.setValue('FixtureNew1!')
    await fields[2]!.setValue('FixtureDifferent1!')
    await wrapper.get('form.environment-form').trigger('submit')
    expect(changeRequests).toHaveLength(0)
    expect(wrapper.get('[role="alert"]').text()).toContain('两次输入的新密码一致')
    await wrapper.get('button[aria-pressed="false"]').trigger('click')
    expect(wrapper.findAll('input[type="text"]')).toHaveLength(3)
    await fields[2]!.setValue('FixtureNew1!')
    await wrapper.get('form.environment-form').trigger('submit')
    await flushPromises()
    expect(changeRequests).toHaveLength(1)
    expect(JSON.parse(String(changeRequests[0]!.body))).toEqual({
      current_password: 'FixtureOld1!', new_password: 'FixtureNew1!',
    })
    wrapper.unmount()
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
    expect(wrapper.text()).toContain('使用已开通的本地账号登录。')
    expect(sessionStorage.getItem('remote-ops-active-lease-id')).toBeNull()
  })
})
