import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { ApiError, type AccessUser, type AccessUserPage, type LocalUser, type PlatformApi } from '@/api/platform'

import AdminUsers from './AdminUsers.vue'

const admin = {
  id: 'admin-redacted',
  name: '脱敏管理员',
  role: 'ADMIN' as const,
  status: 'ACTIVE' as const,
}
const operator = {
  id: 'operator-redacted',
  name: '脱敏运维',
  role: 'OPERATOR' as const,
  status: 'ACTIVE' as const,
}

const users: AccessUser[] = [
  {
    id: 'user-redacted-1',
    username: 'operator-one',
    access_pending: false,
    name: '脱敏运维一',
    role: 'OPERATOR',
    status: 'ACTIVE',
    password_change_required: true,
    failed_attempts: 0,
    locked_until: null,
  },
  {
    id: 'user-redacted-2',
    username: 'locked-user',
    access_pending: false,
    name: '脱敏锁定用户',
    role: 'OPERATOR',
    status: 'ACTIVE',
    password_change_required: false,
    failed_attempts: 5,
    locked_until: '2099-01-01T00:00:00Z',
  },
]

function page(items = users, offset = 0, total = items.length): AccessUserPage {
  return { items, total, offset, limit: 20 }
}

function baseApi(overrides: Partial<PlatformApi> = {}): PlatformApi {
  return {
    getCurrentUser: vi.fn(),
    logout: vi.fn(),
    loginLocal: vi.fn(),
    changePassword: vi.fn(),
    listLocalUsers: vi.fn().mockResolvedValue(users),
    listAccessUsers: vi.fn().mockResolvedValue(page()),
    createLocalUser: vi.fn().mockResolvedValue(users[0]),
    updateLocalUser: vi.fn().mockResolvedValue(users[0]),
    resetLocalUserPassword: vi.fn().mockResolvedValue(users[0]),
    unlockLocalUser: vi.fn().mockResolvedValue(users[1]),
    listHospitals: vi.fn(),
    getHospital: vi.fn(),
    listSyncRuns: vi.fn(),
    listSyncErrors: vi.fn(),
    triggerSync: vi.fn(),
    getProxmoxRefreshStatus: vi.fn(),
    createRemoteEnvironment: vi.fn(),
    updateRemoteEnvironment: vi.fn(),
    listWorkspaceInstances: vi.fn(),
    acquireLease: vi.fn(),
    listMyLeases: vi.fn(),
    renewLease: vi.fn(),
    disconnectLease: vi.fn(),
    releaseLease: vi.fn(),
    launchLease: vi.fn(),
    redeemBrowserLaunch: vi.fn(),
    reconnectBrowserSession: vi.fn(),
    openBrowserHandoff: vi.fn(),
    ...overrides,
  }
}

afterEach(() => {
  vi.restoreAllMocks()
  window.history.replaceState(null, '', '/')
})

describe('AdminUsers', () => {
  it('blocks operators before calling the admin API', async () => {
    const api = baseApi()
    const wrapper = mount(AdminUsers, { props: { api, user: operator } })
    await flushPromises()

    expect(wrapper.text()).toContain('无权查看用户管理')
    expect(wrapper.get('h1').text()).toBe('平台用户管理')
    expect(wrapper.find('.state-panel-forbidden').exists()).toBe(true)
    expect(api.listLocalUsers).not.toHaveBeenCalled()
    expect(api.listAccessUsers).not.toHaveBeenCalled()
    expect(wrapper.text()).not.toContain('创建用户')
  })

  it('loads the list and exposes unlock only for a currently locked user', async () => {
    const wrapper = mount(AdminUsers, {
      props: { api: baseApi(), user: admin },
    })
    await flushPromises()

    expect(wrapper.text()).toContain('operator-one')
    expect(wrapper.text()).toContain('locked-user')
    expect(wrapper.findAll('tbody .table-actions button')).toHaveLength(5)
    expect(wrapper.text()).toContain('未锁定')
    expect(wrapper.text()).toContain('2099')
    expect(wrapper.text()).toContain('用户不可硬删除')
    expect(wrapper.text()).toContain('使用停用保留')
  })

  it('does not interpret an unzoned lock deadline as browser-local time', async () => {
    const api = baseApi({
      listAccessUsers: vi
        .fn()
        .mockResolvedValue(page([
          { ...users[1], locked_until: '2099-01-01T00:00:00' },
        ])),
    })
    const wrapper = mount(AdminUsers, { props: { api, user: admin } })
    await flushPromises()

    expect(wrapper.text()).toContain('时间格式异常')
  })

  it('validates and clears a temporary password after creating a user', async () => {
    const createLocalUser = vi.fn().mockResolvedValue(users[0])
    const api = baseApi({ createLocalUser })
    const wrapper = mount(AdminUsers, { props: { api, user: admin }, attachTo: document.body })
    await flushPromises()

    await wrapper.get('button.primary-button').trigger('click')
    const dialog = wrapper.get('[role="dialog"]')
    await dialog.get('input[autocomplete="off"]').setValue('new-user')
    await dialog.findAll('input[autocomplete="off"]')[1].setValue('新用户')
    await dialog.get('input[type="password"]').setValue('Weak')
    await dialog.get('form').trigger('submit.prevent')
    await flushPromises()
    expect(wrapper.text()).toContain('至少需要 12 位')
    expect(createLocalUser).not.toHaveBeenCalled()
    const password = dialog.get('input[type="password"]')
    expect(password.attributes('aria-invalid')).toBe('true')
    expect(password.attributes('aria-describedby')?.split(' ')).toContain(dialog.get('.field-error').attributes('id'))
    expect(document.activeElement).toBe(password.element)
    expect(
      (dialog.get('input[type="password"]').element as HTMLInputElement).value,
    ).toBe('')

    await dialog.get('input[type="password"]').setValue('Strong-Password-123!')
    await dialog.get('form').trigger('submit.prevent')
    await flushPromises()
    expect(createLocalUser).toHaveBeenCalledWith({
      username: 'new-user',
      name: '新用户',
      password: 'Strong-Password-123!',
      role: 'OPERATOR',
    })
    expect(wrapper.text()).toContain('用户已创建')
    expect(wrapper.find('[role="dialog"]').exists()).toBe(false)
    wrapper.unmount()
  })

  it('uses allowlisted create and edit validation fields without rendering any raw error details', async () => {
    const createLocalUser = vi.fn().mockRejectedValue(new ApiError(422, 'VALIDATION_ERROR', 'internal-error', [
      { loc: ['body', 'name'], msg: 'internal-diagnostic', input: 'protected-input' },
    ]))
    const updateLocalUser = vi.fn().mockRejectedValue(new ApiError(422, 'VALIDATION_ERROR', 'internal-error', {
      field: 'role', message: 'internal-diagnostic', value: 'protected-input',
    }))
    const wrapper = mount(AdminUsers, { props: { api: baseApi({ createLocalUser, updateLocalUser }), user: admin }, attachTo: document.body })
    await flushPromises()
    await wrapper.get('button.primary-button').trigger('click')
    const create = wrapper.get('[role="dialog"]')
    await create.get('[data-user-field="username"]').setValue('new-user')
    await create.get('[data-user-field="name"]').setValue('新用户')
    await create.get('[data-user-field="password"]').setValue('Strong-Password-123!')
    await create.get('form').trigger('submit.prevent')
    await flushPromises()
    const name = create.get('[data-user-field="name"]')
    expect(name.attributes('aria-describedby')).toBe(create.get('.field-error').attributes('id'))
    expect(name.attributes('aria-invalid')).toBe('true')
    expect(document.activeElement).toBe(name.element)
    expect(create.get('.field-error').text()).toBe('请核对显示名后重试。')
    expect(create.get<HTMLInputElement>('[data-user-field="password"]').element.value).toBe('')
    await create.get('button[aria-label="关闭"]').trigger('click')

    await wrapper.get('tbody .table-actions button').trigger('click')
    const edit = wrapper.get('[role="dialog"]')
    await edit.get('form').trigger('submit.prevent')
    await flushPromises()
    const role = edit.get('[data-user-field="role"]')
    expect(role.attributes('aria-describedby')).toBe(edit.get('.field-error').attributes('id'))
    expect(role.attributes('aria-invalid')).toBe('true')
    expect(document.activeElement).toBe(role.element)
    expect(wrapper.text()).not.toMatch(/internal-error|internal-diagnostic|protected-input/)
    wrapper.unmount()
  })

  it('shows last-admin protection returned by the server', async () => {
    const updateLocalUser = vi
      .fn()
      .mockRejectedValue(
        new ApiError(
          409,
          'LAST_ADMIN_PROTECTED',
          'At least one active administrator is required',
        ),
      )
    const api = baseApi({
      listAccessUsers: vi.fn().mockResolvedValue(page([
        {
          ...users[0],
          id: 'admin-redacted-2',
          username: 'admin-two',
          name: '脱敏管理员二',
          role: 'ADMIN',
        },
      ])),
      updateLocalUser,
    })
    const wrapper = mount(AdminUsers, { props: { api, user: admin } })
    await flushPromises()

    await wrapper.get('tbody .table-actions button').trigger('click')
    const role = wrapper.get('[role="dialog"] select')
    await role.setValue('OPERATOR')
    await wrapper.get('[role="dialog"] form').trigger('submit.prevent')
    await wrapper.get('[role="alertdialog"] .primary-button').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('必须保留至少一个启用管理员')
  })

  it('requires reset confirmation and clears the password when the request fails', async () => {
    const resetLocalUserPassword = vi
      .fn()
      .mockRejectedValue(
        new ApiError(422, 'PASSWORD_POLICY_VIOLATION', 'invalid'),
      )
    const api = baseApi({ resetLocalUserPassword })
    const wrapper = mount(AdminUsers, { props: { api, user: admin } })
    await flushPromises()

    await wrapper
      .get('tbody .table-actions button:nth-child(2)')
      .trigger('click')
    const password = wrapper.get('[role="dialog"] input[type="password"]')
    await password.setValue('Strong-Password-123!')
    await wrapper.get('[role="dialog"] form').trigger('submit.prevent')
    await wrapper.get('[role="alertdialog"] .primary-button').trigger('click')
    await flushPromises()
    expect(resetLocalUserPassword).toHaveBeenCalled()
    expect(wrapper.text()).toContain('密码不符合规则')
    expect(password.attributes('aria-invalid')).toBe('true')
    expect(password.attributes('aria-describedby')?.split(' ')).toContain(wrapper.get('.field-error').attributes('id'))
    expect(
      (
        wrapper.get('[role="dialog"] input[type="password"]')
          .element as HTMLInputElement
      ).value,
    ).toBe('')
  })

  it('maps new_password to the reset field and keeps unknown validation fields at form level', async () => {
    const resetLocalUserPassword = vi.fn()
      .mockRejectedValueOnce(new ApiError(422, 'VALIDATION_ERROR', 'raw-error', { field: 'new_password' }))
      .mockRejectedValueOnce(new ApiError(422, 'VALIDATION_ERROR', 'raw-error', { field: 'unsupported-field' }))
    const wrapper = mount(AdminUsers, { props: { api: baseApi({ resetLocalUserPassword }), user: admin } })
    await flushPromises()
    await wrapper.get('tbody .table-actions button:nth-child(2)').trigger('click')
    const dialog = wrapper.get('[role="dialog"]')
    const password = dialog.get<HTMLInputElement>('[data-user-field="password"]')
    const tryReset = async () => {
      await password.setValue('Strong-Password-123!')
      await dialog.get('form').trigger('submit.prevent')
      await wrapper.get('[role="alertdialog"] .primary-button').trigger('click')
      await flushPromises()
    }
    await tryReset()
    expect(dialog.get('.field-error').text()).toBe('请核对密码后重试。')
    expect(password.element.value).toBe('')
    await tryReset()
    expect(password.attributes('aria-invalid')).toBeUndefined()
    expect(dialog.get('.form-error').text()).toContain('请检查后重试')
    expect(dialog.text()).not.toMatch(/raw-error|unsupported-field/)
    wrapper.unmount()
  })

  it('unlocks only after confirmation and reloads the list', async () => {
    const unlockLocalUser = vi.fn().mockResolvedValue(users[1])
    const listAccessUsers = vi.fn().mockResolvedValue(page())
    const api = baseApi({ unlockLocalUser, listAccessUsers })
    const wrapper = mount(AdminUsers, { props: { api, user: admin } })
    await flushPromises()

    const unlock = wrapper.findAll('tbody .table-actions button')[4]
    await unlock.trigger('click')
    await wrapper.get('[role="alertdialog"] .primary-button').trigger('click')
    await flushPromises()
    expect(unlockLocalUser).toHaveBeenCalledWith('user-redacted-2')
    expect(listAccessUsers).toHaveBeenCalledTimes(2)
    expect(wrapper.text()).toContain('用户已解锁')
  })

  it('uses an independent loading state while unlocking a user', async () => {
    let resolveUnlock: (value: LocalUser) => void = () => undefined
    const unlockLocalUser = vi.fn().mockImplementation(
      () =>
        new Promise<LocalUser>((resolve) => {
          resolveUnlock = resolve
        }),
    )
    const wrapper = mount(AdminUsers, {
      props: { api: baseApi({ unlockLocalUser }), user: admin },
    })
    await flushPromises()

    const unlock = wrapper.findAll('tbody .table-actions button')[4]
    await unlock.trigger('click')
    await wrapper.get('[role="alertdialog"] .primary-button').trigger('click')
    await flushPromises()

    expect(unlockLocalUser).toHaveBeenCalledOnce()
    expect(unlock.attributes('disabled')).toBeDefined()
    expect(unlock.text()).toBe('解锁中…')

    resolveUnlock(users[1])
    await flushPromises()
    const refreshedUnlock = wrapper.findAll('tbody .table-actions button')[4]
    expect(refreshedUnlock.attributes('disabled')).toBeUndefined()
    expect(refreshedUnlock.text()).toBe('解锁')
  })

  it('keeps the user dialog open and disables dismissal while submitting', async () => {
    let resolveCreate: (value: LocalUser) => void = () => undefined
    const createLocalUser = vi.fn().mockImplementation(
      () =>
        new Promise<LocalUser>((resolve) => {
          resolveCreate = resolve
        }),
    )
    const wrapper = mount(AdminUsers, {
      props: { api: baseApi({ createLocalUser }), user: admin },
    })
    await flushPromises()
    await wrapper.get('button.primary-button').trigger('click')
    const dialog = wrapper.get('[role="dialog"]')
    await dialog.findAll('input[autocomplete="off"]')[0].setValue('new-user')
    await dialog.findAll('input[autocomplete="off"]')[1].setValue('新用户')
    await dialog.get('input[type="password"]').setValue('Strong-Password-123!')
    await dialog.get('form').trigger('submit.prevent')
    await flushPromises()

    expect(
      dialog.get('button[aria-label="关闭"]').attributes('disabled'),
    ).toBeDefined()
    expect(
      dialog.find('.secondary-button').attributes('disabled'),
    ).toBeDefined()
    expect(wrapper.find('[role="dialog"]').exists()).toBe(true)

    resolveCreate(users[0])
    await flushPromises()
    expect(wrapper.find('[role="dialog"]').exists()).toBe(false)
  })

  it('searches on the server, carries the selected stable identity and restores the originating page', async () => {
    window.history.replaceState(null, '', '/admin/users')
    const local = { ...users[0], name: '同名同事', username: 'local-one' }
    const domain = { ...users[1], name: '同名同事', username: 'domain-one', auth_provider: 'LDAP' as const, access_pending: true }
    const listAccessUsers = vi.fn()
      .mockResolvedValueOnce(page([local, domain]))
      .mockResolvedValueOnce(page([domain], 0, 21))
      .mockResolvedValue(page([domain], 20, 21))
    const api = baseApi({ listAccessUsers })
    const wrapper = mount(AdminUsers, { props: { api, user: admin } })
    await flushPromises()
    expect(wrapper.get('tbody tr:nth-child(1)').text()).not.toContain('等待授权')
    expect(wrapper.get('tbody tr:nth-child(2)').text()).toContain('等待授权')
    await wrapper.get('input[type="search"]').setValue(' 同名 ')
    await wrapper.get('form[role="search"] select').setValue(true)
    await flushPromises()
    expect(listAccessUsers).toHaveBeenLastCalledWith({
      q: '同名', pendingOnly: true, offset: 0, limit: 20,
    }, expect.any(AbortSignal))
    await wrapper.get('nav[aria-label="用户列表分页"] button:last-child').trigger('click')
    await flushPromises()
    expect(listAccessUsers).toHaveBeenLastCalledWith({
      q: '同名', pendingOnly: true, offset: 20, limit: 20,
    }, expect.any(AbortSignal))
    const originalState = window.history.state
    expect(JSON.stringify(originalState)).not.toContain('同名')
    expect(window.location.search).toBe('')
    expect(window.location.search).toBe('')
    const accessLink = wrapper.get('a[aria-label="查看 domain-one 的医院权限"]')
    expect(accessLink.attributes('href')).toContain(`user_id=${domain.id}`)
    await accessLink.trigger('click')
    expect(window.location.pathname).toBe('/admin/access')
    expect(new URLSearchParams(window.location.search).get('user_id')).toBe(domain.id)
    wrapper.unmount()
    window.history.replaceState(originalState, '', '/admin/users')
    const restored = mount(AdminUsers, { props: { api, user: admin } })
    await flushPromises()
    expect((restored.get('input[type="search"]').element as HTMLInputElement).value).toBe('同名')
    expect(listAccessUsers).toHaveBeenLastCalledWith({
      q: '同名', pendingOnly: true, offset: 20, limit: 20,
    }, expect.any(AbortSignal))
    await restored.setProps({ user: { ...admin, id: 'other-admin' } })
    await flushPromises()
    expect(listAccessUsers).toHaveBeenLastCalledWith({
      q: undefined, pendingOnly: undefined, offset: 0, limit: 20,
    }, expect.any(AbortSignal))
    restored.unmount()
  })

  it('retries the same query and drops an outstanding response when administrator access is lost', async () => {
    let finish: (value: AccessUserPage) => void = () => undefined
    const listAccessUsers = vi.fn()
      .mockResolvedValueOnce(page())
      .mockRejectedValueOnce(new Error('unavailable'))
      .mockImplementationOnce(() => new Promise<AccessUserPage>((resolve) => { finish = resolve }))
    const wrapper = mount(AdminUsers, { props: { api: baseApi({ listAccessUsers }), user: admin } })
    await flushPromises()
    await wrapper.get('input[type="search"]').setValue('domain-one')
    await wrapper.get('form[role="search"]').trigger('submit.prevent')
    await flushPromises()
    expect(wrapper.text()).toContain('用户列表加载失败')
    expect(wrapper.get('h1').text()).toBe('平台用户管理')
    expect(wrapper.get('.state-panel-error').attributes('role')).toBe('alert')
    await wrapper.get('.state-panel button').trigger('click')
    expect(wrapper.get('.state-panel-loading').attributes('aria-busy')).toBe('true')
    expect(listAccessUsers.mock.lastCall?.[0]).toEqual(listAccessUsers.mock.calls[1][0])
    await wrapper.setProps({ user: operator })
    expect(listAccessUsers.mock.lastCall?.[1].aborted).toBe(true)
    finish(page())
    await flushPromises()
    expect(wrapper.text()).toContain('无权查看用户管理')
    expect(wrapper.text()).not.toContain('operator-one')
    wrapper.unmount()
  })
})
