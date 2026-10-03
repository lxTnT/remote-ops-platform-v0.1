import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { ApiError, type LocalUser, type PlatformApi } from '@/api/platform'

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

const users: LocalUser[] = [
  {
    id: 'user-redacted-1',
    username: 'operator-one',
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
    name: '脱敏锁定用户',
    role: 'OPERATOR',
    status: 'ACTIVE',
    password_change_required: false,
    failed_attempts: 5,
    locked_until: '2099-01-01T00:00:00Z',
  },
]

function baseApi(overrides: Partial<PlatformApi> = {}): PlatformApi {
  return {
    getCurrentUser: vi.fn(),
    logout: vi.fn(),
    loginLocal: vi.fn(),
    changePassword: vi.fn(),
    listLocalUsers: vi.fn().mockResolvedValue(users),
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

afterEach(() => vi.restoreAllMocks())

describe('AdminUsers', () => {
  it('blocks operators before calling the admin API', async () => {
    const api = baseApi()
    const wrapper = mount(AdminUsers, { props: { api, user: operator } })
    await flushPromises()

    expect(wrapper.text()).toContain('无权查看用户管理')
    expect(api.listLocalUsers).not.toHaveBeenCalled()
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
      listLocalUsers: vi
        .fn()
        .mockResolvedValue([
          { ...users[1], locked_until: '2099-01-01T00:00:00' },
        ]),
    })
    const wrapper = mount(AdminUsers, { props: { api, user: admin } })
    await flushPromises()

    expect(wrapper.text()).toContain('时间格式异常')
  })

  it('validates and clears a temporary password after creating a user', async () => {
    const createLocalUser = vi.fn().mockResolvedValue(users[0])
    const listLocalUsers = vi.fn().mockResolvedValue(users)
    const api = baseApi({ createLocalUser, listLocalUsers })
    const wrapper = mount(AdminUsers, { props: { api, user: admin } })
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
      listLocalUsers: vi.fn().mockResolvedValue([
        {
          ...users[0],
          id: 'admin-redacted-2',
          username: 'admin-two',
          name: '脱敏管理员二',
          role: 'ADMIN',
        },
      ]),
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
    expect(
      (
        wrapper.get('[role="dialog"] input[type="password"]')
          .element as HTMLInputElement
      ).value,
    ).toBe('')
  })

  it('unlocks only after confirmation and reloads the list', async () => {
    const unlockLocalUser = vi.fn().mockResolvedValue(users[1])
    const listLocalUsers = vi.fn().mockResolvedValue(users)
    const api = baseApi({ unlockLocalUser, listLocalUsers })
    const wrapper = mount(AdminUsers, { props: { api, user: admin } })
    await flushPromises()

    const unlock = wrapper.findAll('tbody .table-actions button')[4]
    await unlock.trigger('click')
    await wrapper.get('[role="alertdialog"] .primary-button').trigger('click')
    await flushPromises()
    expect(unlockLocalUser).toHaveBeenCalledWith('user-redacted-2')
    expect(listLocalUsers).toHaveBeenCalledTimes(2)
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
})
