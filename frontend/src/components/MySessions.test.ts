import { flushPromises, mount } from '@vue/test-utils'
import { durationFixture } from './settingsTestFixture'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import {
  ApiError,
  platformApi,
  type CollaborationApi,
  type CollaborationOperation,
  type CollaborationSession,
  type PlatformApi,
  type WorkspaceLease,
  type WorkspaceLeasePage,
} from '@/api/platform'

import MySessions from './MySessions.vue'
import { clearWorkspaceState } from '@/workspaceFlow'
import { desktopTabFixture, mockDesktopTab } from '@/desktopTabTestFixture'

const operator = {
  id: 'operator-redacted',
  name: '脱敏运维',
  role: 'OPERATOR' as const,
  status: 'ACTIVE' as const,
}

const activeLease: WorkspaceLease = {
  id: 'lease-redacted-1',
  workspace_instance_id: 'workspace-redacted-1',
  remote_environment_id: 'environment-redacted-1',
  user_id: operator.id,
  status: 'DISCONNECTED',
  reason: '处理脱敏报修',
  ticket_no: 'ticket-redacted-1',
  started_at: '2026-08-11T01:00:00Z',
  expected_end_at: '2026-08-11T05:00:00Z',
  last_activity_at: null,
  released_at: null,
  release_reason: null,
  version: 1,
  hospital_name: '脱敏医院',
  environment_name: '脱敏生产环境',
  workspace_name: '脱敏工作空间',
}

function apiWith(overrides: Partial<PlatformApi> = {}): PlatformApi {
  return {
    getCurrentUser: vi.fn(),
    getWorkspaceDurationPolicy: vi.fn().mockResolvedValue(durationFixture()),
    logout: vi.fn(),
    loginLocal: vi.fn(),
    changePassword: vi.fn(),
    listHospitals: vi.fn(),
    getHospital: vi.fn(),
    listSyncRuns: vi.fn(),
    listSyncErrors: vi.fn(),
    triggerSync: vi.fn(),
    getProxmoxRefreshStatus: vi.fn(),
    listLocalUsers: vi.fn(),
    createLocalUser: vi.fn(),
    updateLocalUser: vi.fn(),
    resetLocalUserPassword: vi.fn(),
    unlockLocalUser: vi.fn(),
    createRemoteEnvironment: vi.fn(),
    updateRemoteEnvironment: vi.fn(),
    listWorkspaceInstances: vi.fn(),
    acquireLease: vi.fn(),
    listMyLeases: vi.fn().mockResolvedValue({
      items: [activeLease],
      offset: 0,
      limit: 20,
      total: 1,
    }),
    renewLease: vi.fn().mockResolvedValue({
      ...activeLease,
      expected_end_at: '2026-08-11T09:00:00Z',
    }),
    disconnectLease: vi.fn().mockResolvedValue({
      ...activeLease,
      status: 'DISCONNECTED',
    }),
    releaseLease: vi
      .fn()
      .mockResolvedValue({ ...activeLease, status: 'RELEASED' }),
    launchLease: vi.fn().mockResolvedValue({
      lease_id: activeLease.id,
      workspace_instance_id: activeLease.workspace_instance_id,
      launch_reference: 'opaque-launch-redacted',
      status: 'PENDING',
      expires_at: '2026-08-11T05:00:00Z',
    }),
    redeemBrowserLaunch: vi.fn().mockResolvedValue(undefined),
    reconnectBrowserSession: vi.fn().mockResolvedValue(undefined),
    openBrowserHandoff: vi.fn(),
    ...overrides,
  }
}

beforeEach(mockDesktopTab)
afterEach(() => {
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
  vi.useRealTimers()
  sessionStorage.clear()
  clearWorkspaceState()
  window.history.replaceState({}, '', '/')
})

describe('MySessions', () => {
  it('lets the owner cancel a queued application and refreshes without submitting a second one', async () => {
    const empty = { items: [], total: 0, offset: 0, limit: 20, wake_requests: [] }
    const list = vi.fn().mockResolvedValueOnce({ ...empty, wake_requests: [{
      request_id: 'wake-one', environment_name: '演示医院环境', state: 'STARTING', stage: 'QUEUED',
      ahead: 2, reason: 'COUNT', deadline_at: '2026-08-11T01:00:00Z', cancellable: true,
    }] }).mockResolvedValue(empty)
    const cancel = vi.fn().mockResolvedValue({ cancelled: true })
    const api = apiWith({ listMyLeases: list, cancelWakeRequest: cancel })
    const wrapper = mount(MySessions, { props: { api, user: operator } })
    await flushPromises()
    expect(wrapper.text()).toContain('当前运行数量已达上限')
    expect(wrapper.text()).toContain('前方还有 2 个申请')
    expect(wrapper.text()).toContain('排队截止')
    await wrapper.get('.wake-status button').trigger('click')
    await flushPromises()
    expect(cancel).toHaveBeenCalledWith('wake-one', expect.any(AbortSignal))
    expect(wrapper.text()).toContain('已取消本次工作空间申请')
    expect(wrapper.find('.wake-status').exists()).toBe(false)
    expect(api.acquireLease).not.toHaveBeenCalled()
    wrapper.unmount()
  })
  it('shows a pending application after navigation and replaces it with the ready lease', async () => {
    const list = vi.fn().mockResolvedValueOnce({
      items: [], total: 0, offset: 0, limit: 20,
      wake_requests: [{ request_id: 'wake-one', environment_name: '演示医院环境', state: 'STARTING' }],
    }).mockResolvedValue({ items: [{ ...activeLease, status: 'LEASED' }], total: 1, offset: 0, limit: 20, wake_requests: [] })
    const wrapper = mount(MySessions, { props: { api: apiWith({ listMyLeases: list }), user: operator } })
    await flushPromises()
    expect(wrapper.text()).toContain('正在启动 Windows')
    expect(wrapper.text()).not.toContain('暂无当前会话')
    await wrapper.get('button[aria-label="刷新"]').trigger('click')
    await flushPromises()
    expect(wrapper.text()).not.toContain('正在启动 Windows')
    expect(wrapper.text()).toContain('进入工作空间')
    wrapper.unmount()
  })
  it('keeps cleanup available when a current lease loses hospital access', async () => {
    const revokedLease: WorkspaceLease = {
      ...activeLease,
      workspace_instance_id: null,
      remote_environment_id: null,
      hospital_access_revoked: true,
      hospital_name: null,
      environment_name: null,
      workspace_name: null,
      reason: null,
      ticket_no: null,
    }
    const api = apiWith({
      listMyLeases: vi.fn().mockResolvedValue({
        items: [revokedLease],
        total: 1,
        offset: 0,
        limit: 20,
      }),
    })
    const wrapper = mount(MySessions, { props: { api, user: operator } })
    await flushPromises()

    expect(wrapper.text()).toContain('医院访问授权已失效。')
    const actions = wrapper.findAll('button').map((button) => button.text())
    expect(actions).toContain('释放工作空间')
    expect(actions).not.toContain('重连')
    expect(actions).not.toContain('续用 4 小时')
    expect(wrapper.text()).not.toContain('已断开（可重连）')
    await wrapper.findAll('button').find((button) => button.text() === '释放工作空间')!.trigger('click')
    const confirmation = wrapper.get('[data-testid="release-dialog"]')
    expect(confirmation.get('.confirmation-target-name').text()).toBe('医院访问授权已失效的租约')
    expect(confirmation.get('.primary-button.danger-button').text()).toBe('确认释放工作空间')
    expect(api.releaseLease).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  const ownerSession: CollaborationSession = {
    id: 'collaboration-1',
    lease_id: activeLease.id,
    role: 'owner',
    state: 'active',
    epoch: 3,
    writer: null,
    input_mode: 'shared',
    owner_display_name: operator.name,
    guest_display_name: '研发甲',
    capabilities: { connect: true, transfer: false, reclaim: false, leave: false, end: true },
  }

  function collaborationApi(overrides: Partial<CollaborationApi> = {}): CollaborationApi {
    return {
      status: vi.fn().mockResolvedValue({ enabled: true, invitations: [], collaborations: [] }),
      pairingCode: vi.fn(),
      searchRecipients: vi.fn(),
      confirmRecipient: vi.fn(),
      invite: vi.fn(),
      inviteRecipient: vi.fn(),
      accept: vi.fn(),
      decline: vi.fn(),
      connect: vi.fn(),
      leave: vi.fn(),
      end: vi.fn(),
      ...overrides,
    }
  }

  it('accepts a scoped invitation and opens and leaves its desktop without hospital or lease access', async () => {
    const guestSession: CollaborationSession = {
      ...ownerSession,
      role: 'guest',
      capabilities: { ...ownerSession.capabilities, leave: true, end: false },
    }
    const invitation = {
      id: guestSession.id, lease_id: guestSession.lease_id, owner_display_name: '示例运维',
      hospital_name: '示例医院', environment_name: '示例环境', expires_at: '2026-12-23T02:00:00Z',
    }
    const operation = { operation_id: 'guest-operation', collaboration: guestSession }
    let invited = true
    let joined = false
    const collaboration = collaborationApi({
      status: vi.fn(async () => ({
        enabled: true, invitations: invited ? [invitation] : [], collaborations: joined ? [guestSession] : [],
      })),
      accept: vi.fn(async () => {
        invited = false
        joined = true
        return operation
      }),
      connect: vi.fn().mockResolvedValue({ ...operation, handoff_path: '/guacamole/' }),
      leave: vi.fn(async () => {
        joined = false
        return operation
      }),
    })
    const tab = desktopTabFixture()
    vi.stubGlobal('open', vi.fn(() => tab))
    const api = apiWith({ collaboration })
    const wrapper = mount(MySessions, { props: { api, user: { ...operator, access_pending: true } } })
    const button = (label: string) => wrapper.findAll('button').find((item) => item.text() === label)!
    try {
      await flushPromises()
      expect(wrapper.text()).toContain('示例医院 · 示例环境')
      expect(wrapper.text()).toContain('仅限本次协作')
      expect(wrapper.text()).not.toMatch(/生成配对码|历史记录|申请工作空间|发起协作|我的会话/)
      await button('接受并进入').trigger('click')
      await flushPromises()
      expect(collaboration.accept).toHaveBeenCalledWith(invitation.id, expect.any(String))
      expect(collaboration.connect).toHaveBeenCalledOnce()
      expect(collaboration.connect).toHaveBeenCalledWith(guestSession.id, guestSession.epoch, expect.any(String))
      expect(tab.location.replace).toHaveBeenCalledWith('/guacamole/')
      expect(tab.sessionStorage.setItem).toHaveBeenCalledWith(
        'remote-ops-desktop-context', expect.stringContaining(guestSession.id),
      )
      await button('退出协作').trigger('click')
      await flushPromises()
      expect(collaboration.leave).toHaveBeenCalledWith(guestSession.id, expect.any(String))
      expect(wrapper.text()).toContain('临时权限已收回')
      expect(wrapper.text()).not.toMatch(/打开协作桌面|示例医院/)
      for (const request of [api.listMyLeases, api.getWorkspaceDurationPolicy, api.acquireLease, api.getHospital, api.listHospitals, api.launchLease]) {
        expect(request).not.toHaveBeenCalled()
      }
    } finally {
      wrapper.unmount()
    }
  })

  it('waits for the accepted invitation and handles a blocked desktop without a second accept', async () => {
    const guest: CollaborationSession = {
      ...ownerSession, role: 'guest', presence: 'owner',
      capabilities: { ...ownerSession.capabilities, end: false, leave: true },
    }
    const invitation = {
      id: guest.id, lease_id: guest.lease_id, owner_display_name: guest.owner_display_name,
      expires_at: '2026-12-23T02:00:00Z',
    }
    const preparing = { ...guest, state: 'preparing' }
    const api = collaborationApi({
      status: vi.fn()
        .mockResolvedValueOnce({ enabled: true, invitations: [invitation], collaborations: [] })
        .mockResolvedValueOnce({ enabled: true, invitations: [], collaborations: [preparing] })
        .mockResolvedValue({ enabled: true, invitations: [], collaborations: [guest] }),
      accept: vi.fn().mockResolvedValue({ operation_id: 'first', collaboration: preparing }),
      connect: vi.fn().mockResolvedValue({ operation_id: 'second', collaboration: guest, handoff_path: '/guacamole/' }),
    })
    const tab = desktopTabFixture()
    vi.stubGlobal('open', vi.fn().mockReturnValueOnce(null).mockReturnValue(tab))
    const wrapper = mount(MySessions, {
      props: { api: apiWith({ collaboration: api }), user: { ...operator, access_pending: true } },
    })
    const button = (text: string) => wrapper.findAll('button').find(item => item.text() === text)!
    try {
      await flushPromises()
      await button('接受并进入').trigger('click')
      await flushPromises()
      expect(api.connect).not.toHaveBeenCalled()
      await button('刷新协作状态').trigger('click')
      await flushPromises()
      expect(wrapper.text()).toContain('在本页打开')
      await button('重试打开新标签页').trigger('click')
      await flushPromises()
      expect(api.accept).toHaveBeenCalledOnce()
      expect(api.connect).toHaveBeenCalledOnce()
      expect(tab.location.replace).toHaveBeenCalledWith('/guacamole/')
    } finally {
      wrapper.unmount()
    }
  })

  it('declines only the selected invitation and retries an uncertain response with the same key', async () => {
    const invitation = {
      id: 'pending-invite', lease_id: activeLease.id, owner_display_name: '示例运维',
      expires_at: '2026-12-23T02:00:00Z',
    }
    let invitations = [invitation, { ...invitation, id: 'other-invite', owner_display_name: '另一个同事' }]
    const decline = vi.fn().mockRejectedValueOnce(new Error('offline')).mockImplementation(async () => {
      invitations = invitations.slice(1)
      return { declined: true }
    })
    const collaboration = collaborationApi({
      status: vi.fn(async () => ({ enabled: true, invitations, collaborations: [] })),
      decline,
    })
    const wrapper = mount(MySessions, { props: { api: apiWith({ collaboration }), user: operator } })
    try {
      await flushPromises()
      for (let attempt = 0; attempt < 2; attempt++) {
        await wrapper.findAll('button').find((item) => item.text() === '拒绝')!.trigger('click')
        await flushPromises()
      }
      expect(decline).toHaveBeenCalledTimes(2)
      expect(decline.mock.calls[0]).toEqual([invitation.id, expect.any(String)])
      expect(decline.mock.calls[1]).toEqual(decline.mock.calls[0])
      expect(wrapper.text()).not.toContain('示例运维')
      expect(wrapper.text()).toContain('另一个同事')
      expect(collaboration.accept).not.toHaveBeenCalled()
      expect(collaboration.connect).not.toHaveBeenCalled()
    } finally {
      wrapper.unmount()
    }
  })

  it('names the collaboration target and returns focus on Escape without ending the session', async () => {
    const end = vi.fn()
    const api = apiWith({
      collaboration: collaborationApi({
        status: vi.fn().mockResolvedValue({ enabled: true, invitations: [], collaborations: [ownerSession] }),
        end,
      }),
    })
    const wrapper = mount(MySessions, { props: { api, user: operator }, attachTo: document.body })
    await flushPromises()

    const trigger = wrapper.findAll('button').find((button) => button.text() === '结束协作')!
    ;(trigger.element as HTMLElement).focus()
    await trigger.trigger('click')
    const confirmation = wrapper.get('[data-testid="end-collaboration-dialog"]')
    expect(confirmation.attributes('role')).toBe('alertdialog')
    expect(confirmation.text()).toContain('确认结束协作')
    expect(confirmation.get('.confirmation-target-name').text()).toContain(activeLease.environment_name)
    expect(confirmation.get('.primary-button.danger-button').text()).toBe('结束协作并释放')
    expect(document.activeElement).toBe(confirmation.get('button').element)
    expect(end).not.toHaveBeenCalled()

    await confirmation.trigger('keydown', { key: 'Escape' })
    await flushPromises()
    expect(wrapper.find('[data-testid="end-collaboration-dialog"]').exists()).toBe(false)
    expect(document.activeElement).toBe(trigger.element)
    expect(end).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('focuses linked invitations again after visiting history and emits confirmed invitation changes', async () => {
    const invitations = [{
      id: 'invitation-redacted', lease_id: activeLease.id, owner_display_name: '脱敏同事',
      expires_at: '2026-08-11T02:03:00Z',
    }]
    let settleOverview!: (value: { enabled: boolean; invitations: []; collaborations: [] }) => void
    const status = vi.fn()
      .mockResolvedValueOnce({ enabled: true, invitations, collaborations: [] })
      .mockImplementationOnce(() => new Promise((resolve) => { settleOverview = resolve }))
    const api = apiWith({
      collaboration: collaborationApi({
        status,
        accept: vi.fn(async (): Promise<CollaborationOperation> => {
          return { operation_id: 'accept-redacted', collaboration: { ...ownerSession, id: 'invitation-redacted', role: 'guest' } }
        }),
      }),
    })
    const wrapper = mount(MySessions, {
      attachTo: document.body,
      props: { api, user: operator, initialSection: 'invitations', sectionNavigationId: 1 },
    })
    await flushPromises()
    const heading = () => wrapper.get('#collaboration-invitations-title').element
    expect(document.activeElement).toBe(heading())
    expect(wrapper.emitted('invitationsChanged')).toHaveLength(1)

    await wrapper.get('[data-testid="scope-history"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="collaboration-invitations"]').exists()).toBe(false)
    await wrapper.setProps({ sectionNavigationId: 2 })
    await flushPromises()
    expect(wrapper.get('[data-testid="scope-current"]').attributes('aria-selected')).toBe('true')
    expect(document.activeElement).toBe(heading())

    const panel = wrapper.get('[data-testid="collaboration-invitations"]')
    const accept = panel.findAll('button').find((button) => button.text() === '接受并进入')
    expect(accept).toBeDefined()
    await accept!.trigger('click')
    await flushPromises()
    expect(wrapper.emitted('invitationsChanged')).toHaveLength(2)
    expect(panel.text()).not.toContain('接受并进入')
    settleOverview({ enabled: true, invitations: [], collaborations: [] })
    await flushPromises()
    expect(panel.text()).toContain('暂无待处理邀请')
    expect(wrapper.emitted('invitationsChanged')).toHaveLength(2)
    await wrapper.setProps({ initialSection: 'history', sectionNavigationId: 3 })
    expect(wrapper.get('[data-testid="scope-history"]').attributes('aria-selected')).toBe('true')
    wrapper.unmount()
  })

  it('sends a named invitation to the selected account and shows its expiry', async () => {
    const pending = {
      ...ownerSession,
      state: 'invited',
      invitation_expires_at: '2026-08-11T02:03:00Z',
    }
    const searchRecipients = vi.fn().mockResolvedValue({
      recipients: [
        { user_id: 'op-one', display_name: '研发甲', account_hint: 'rd.a' },
        { user_id: 'op-two', display_name: '研发甲', account_hint: 'rd.b' },
      ],
    })
    let collaborations: CollaborationSession[] = []
    const inviteRecipient = vi.fn().mockImplementation(async () => {
      collaborations = [pending]
      return { operation_id: 'invite-op', collaboration: pending }
    })
    const api = apiWith({
      listMyLeases: vi.fn().mockResolvedValue({
        items: [{ ...activeLease, status: 'IN_USE', collaboration_available: true }],
        offset: 0,
        limit: 20,
        total: 1,
      }),
      collaboration: collaborationApi({
        status: vi.fn(async () => ({ enabled: true, invitations: [], collaborations })),
        searchRecipients,
        inviteRecipient,
      }),
    })
    const wrapper = mount(MySessions, { props: { api, user: operator } })
    await flushPromises()
    await wrapper.findAll('button').find((button) => button.text() === '发起协作')!.trigger('click')
    const query = wrapper.get('input[type="search"]')
    await query.setValue('研')
    await wrapper.get('form').trigger('submit')
    expect(searchRecipients).not.toHaveBeenCalled()
    await query.setValue('研发')
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(searchRecipients).toHaveBeenCalledWith(activeLease.id, '研发')
    expect(wrapper.text()).toContain('rd.a')
    expect(inviteRecipient).not.toHaveBeenCalled()
    await wrapper.get('button[aria-label="邀请 研发甲（rd.b）"]').trigger('click')
    await flushPromises()
    expect(inviteRecipient).toHaveBeenCalledWith(activeLease.id, 'op-two', expect.any(String))
    expect(wrapper.text()).toContain('等待对方接受邀请')
    expect(wrapper.text()).toContain('有效至')
    wrapper.unmount()
  })

  it('reuses the key for an unresolved send and uses a fresh key for a new invitation', async () => {
    const pending = { ...ownerSession, state: 'invited' }
    let collaborations: CollaborationSession[] = []
    const lostReply = new ApiError(503, 'UNAVAILABLE', 'Result unavailable')
    const inviteRecipient = vi.fn()
      .mockRejectedValueOnce(lostReply)
      .mockImplementationOnce(async () => {
        collaborations = [pending]
        throw lostReply
      })
      .mockResolvedValue({ operation_id: 'new-op', collaboration: pending })
    const api = apiWith({
      listMyLeases: vi.fn().mockResolvedValue({
        items: [{ ...activeLease, status: 'IN_USE', collaboration_available: true }],
        offset: 0,
        limit: 20,
        total: 1,
      }),
      collaboration: collaborationApi({
        status: vi.fn(async () => ({ enabled: true, invitations: [], collaborations })),
        searchRecipients: vi.fn().mockResolvedValue({
          recipients: [{ user_id: 'op-one', display_name: '研发甲', account_hint: 'rd.a' }],
        }),
        inviteRecipient,
      }),
    })
    const wrapper = mount(MySessions, { props: { api, user: operator } })
    await flushPromises()
    const button = (name: string) => wrapper.findAll('button').find((item) => item.text() === name)!
    async function search() {
      await button('发起协作').trigger('click')
      await wrapper.get('input[type="search"]').setValue('研发')
      await wrapper.get('form').trigger('submit')
      await flushPromises()
    }

    await search()
    await button('邀请').trigger('click')
    await flushPromises()
    await button('邀请').trigger('click')
    await flushPromises()
    const initialKey = inviteRecipient.mock.calls[0][2]
    expect(inviteRecipient.mock.calls[1][2]).toBe(initialKey)
    expect(wrapper.text()).toContain('等待对方接受邀请')

    collaborations = []
    await button('刷新协作状态').trigger('click')
    await flushPromises()
    await search()
    await button('邀请').trigger('click')
    await flushPromises()
    expect(inviteRecipient.mock.calls[2][2]).not.toBe(initialKey)
    wrapper.unmount()
  })

  it('requires the owner to confirm the displayed recipient before sending an invitation', async () => {
    const invite = vi.fn().mockResolvedValue({
      operation_id: 'invite-op',
      collaboration: { ...ownerSession, state: 'invited' },
    })
    const confirmRecipient = vi.fn().mockResolvedValue({
      display_name: '研发甲',
      confirmation_id: 'verified-recipient',
      expires_at: '2026-08-11T02:00:00Z',
    })
    const api = apiWith({
      listMyLeases: vi.fn().mockResolvedValue({
        items: [{ ...activeLease, status: 'IN_USE', collaboration_available: true }],
        offset: 0,
        limit: 20,
        total: 1,
      }),
      collaboration: collaborationApi({ invite, confirmRecipient }),
    })
    const wrapper = mount(MySessions, { props: { api, user: operator } })
    await flushPromises()

    const button = (name: string) => wrapper.findAll('button').find((item) => item.text() === name)!
    await button('发起协作').trigger('click')
    await button('使用配对码').trigger('click')
    const input = wrapper.get('input[autocomplete="off"]')
    await input.setValue('abcd-efgh')
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(confirmRecipient).toHaveBeenCalledWith(activeLease.id, 'abcd-efgh')
    expect(wrapper.text()).toContain('研发甲')
    expect(invite).not.toHaveBeenCalled()

    await input.setValue('abcd-xyz0')
    expect(button('确认邀请')).toBeUndefined()
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    await button('确认邀请').trigger('click')
    await flushPromises()
    expect(invite).toHaveBeenCalledWith(activeLease.id, 'verified-recipient', expect.any(String))
    wrapper.unmount()
  })

  it('ignores a successful desktop handoff response after the signed-in identity changes', async () => {
    let deliver!: (result: CollaborationOperation) => void
    const connect = vi.fn(() => new Promise<CollaborationOperation>((resolve) => { deliver = resolve }))
    const api = apiWith({
      collaboration: collaborationApi({
        status: vi.fn().mockResolvedValue({
          enabled: true,
          invitations: [],
          collaborations: [ownerSession],
        }),
        connect,
      }),
    })
    const pendingTab = desktopTabFixture()
    const open = vi.fn().mockReturnValue(pendingTab)
    vi.stubGlobal('open', open)
    const wrapper = mount(MySessions, { props: { api, user: operator } })
    await flushPromises()
    expect(wrapper.text()).toContain('可共同操作')
    expect(wrapper.text()).not.toContain('移交控制')
    expect(wrapper.text()).not.toContain('收回控制')
    await wrapper.findAll('button').find((button) => button.text() === '打开协作桌面')!.trigger('click')
    expect(connect).toHaveBeenCalledWith(ownerSession.id, ownerSession.epoch, expect.any(String))
    await wrapper.setProps({ user: { ...operator, id: 'different-user' } })
    deliver({ operation_id: 'connect-op', collaboration: ownerSession, handoff_path: '/guacamole/' })
    await flushPromises()
    expect(open).toHaveBeenCalledOnce()
    expect(pendingTab.opener).toBeNull()
    expect(pendingTab.close).toHaveBeenCalledOnce()
    expect(pendingTab.location.replace).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('keeps the owner on the portal until they select opening the existing lease in this page', async () => {
    const assign = vi.fn()
    const open = vi.fn().mockReturnValue(null)
    vi.stubGlobal('open', open)
    vi.stubGlobal('location', { ...window.location, assign })
    const api = apiWith({ openBrowserHandoff: vi.fn(platformApi.openBrowserHandoff) })
    const wrapper = mount(MySessions, { props: { api, user: operator } })
    await flushPromises()
    const button = (name: string) => wrapper.findAll('button').find((item) => item.text() === name)!
    await button('重连').trigger('click')
    expect(assign).not.toHaveBeenCalled()
    expect(api.launchLease).not.toHaveBeenCalled()
    expect(api.redeemBrowserLaunch).not.toHaveBeenCalled()

    await button('在本页打开').trigger('click')
    await flushPromises()
    expect(open).toHaveBeenCalledOnce()
    expect(api.acquireLease).not.toHaveBeenCalled()
    expect(api.launchLease).toHaveBeenCalledOnce()
    expect(api.redeemBrowserLaunch).toHaveBeenCalledOnce()
    expect(assign).toHaveBeenCalledExactlyOnceWith('/v1/browser/handoff')
    wrapper.unmount()
  })

  it('retried closed-tab launch reuses the original key until the app confirms expiry', async () => {
    const result = {
      lease_id: activeLease.id, workspace_instance_id: activeLease.workspace_instance_id,
      launch_reference: 'synthetic-launch-reference', status: 'PENDING', expires_at: '2026-08-11T05:00:00Z',
    }
    let completeLaunch!: (value: typeof result) => void
    const launch = vi.fn()
      .mockImplementationOnce(() => new Promise((resolve) => { completeLaunch = resolve }))
      .mockRejectedValueOnce(new ApiError(409, 'GUACAMOLE_LAUNCH_EXPIRED', 'Expired launch'))
      .mockResolvedValueOnce(result)
    const tab = desktopTabFixture()
    vi.stubGlobal('open', vi.fn(() => desktopTabFixture()).mockReturnValueOnce(tab))
    const api = apiWith({ launchLease: launch })
    const wrapper = mount(MySessions, { props: { api, user: operator } })
    await flushPromises()
    const button = (name: string) => wrapper.findAll('button').find((item) => item.text() === name)!
    await button('重连').trigger('click')
    expect(launch).toHaveBeenCalledOnce()
    tab.closed = true
    completeLaunch(result)
    await flushPromises()
    expect(api.redeemBrowserLaunch).not.toHaveBeenCalled()

    await button('重试连接').trigger('click')
    await flushPromises()
    expect(launch).toHaveBeenCalledTimes(2)
    expect(launch.mock.calls[1]?.[1]).toBe(launch.mock.calls[0]?.[1])
    expect(api.redeemBrowserLaunch).not.toHaveBeenCalled()

    await button('重试连接').trigger('click')
    await flushPromises()
    expect(launch).toHaveBeenCalledTimes(3)
    expect(launch.mock.calls[2]?.[1]).not.toBe(launch.mock.calls[1]?.[1])
    expect(api.acquireLease).not.toHaveBeenCalled()
    expect(api.redeemBrowserLaunch).toHaveBeenCalledOnce()
    wrapper.unmount()
  })

  it('removes ordinary popup fallback when the same lease becomes an active collaboration', async () => {
    vi.stubGlobal('open', vi.fn().mockReturnValue(null))
    const status = vi.fn()
      .mockResolvedValueOnce({ enabled: true, invitations: [], collaborations: [] })
      .mockResolvedValue({ enabled: true, invitations: [], collaborations: [ownerSession] })
    const api = apiWith({ collaboration: collaborationApi({ status }) })
    const wrapper = mount(MySessions, { props: { api, user: operator } })
    await flushPromises()
    const button = (name: string) => wrapper.findAll('button').find((item) => item.text() === name)
    await button('重连')!.trigger('click')
    expect(button('在本页打开')).toBeDefined()

    await button('刷新协作状态')!.trigger('click')
    await flushPromises()
    expect(button('在本页打开')).toBeUndefined()
    expect(button('重试打开新标签页')).toBeUndefined()
    expect(button('打开协作桌面')).toBeDefined()
    expect(api.launchLease).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('defers collaboration connect on blocked popup and hands off only on the explicit retry', async () => {
    const tab = desktopTabFixture()
    const open = vi.fn().mockReturnValueOnce(null).mockReturnValueOnce(tab)
    vi.stubGlobal('open', open)
    const connect = vi.fn().mockResolvedValue({
      operation_id: 'connect-op', collaboration: ownerSession, handoff_path: '/guacamole/',
    })
    const api = apiWith({
      collaboration: collaborationApi({
        status: vi.fn().mockResolvedValue({ enabled: true, invitations: [], collaborations: [ownerSession] }),
        connect,
      }),
    })
    const wrapper = mount(MySessions, { props: { api, user: operator } })
    await flushPromises()
    const button = (name: string) => wrapper.findAll('button').find((item) => item.text() === name)!
    await button('打开协作桌面').trigger('click')
    expect(connect).not.toHaveBeenCalled()
    expect(wrapper.text()).toContain('在本页打开')

    await button('重试打开新标签页').trigger('click')
    await flushPromises()
    expect(connect).toHaveBeenCalledExactlyOnceWith(ownerSession.id, ownerSession.epoch, expect.any(String))
    expect(open.mock.invocationCallOrder[1]).toBeLessThan(connect.mock.invocationCallOrder[0]!)
    expect(tab.opener).toBeNull()
    expect(tab.location.replace).toHaveBeenCalledExactlyOnceWith('/guacamole/')
    expect(tab.close).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it.each([
    ['connect', 'LEASED', '进入工作空间', '进入远程桌面', 'launchLease'],
    ['reconnect', 'DISCONNECTED', '重连', '重连远程桌面', 'launchLease'],
    ['disconnect', 'IN_USE', '断开连接', '断开远程桌面', 'disconnectLease'],
    ['release', 'DISCONNECTED', '释放工作空间', '释放工作空间', 'releaseLease'],
  ] as const)(
    'binds a %s failure and clipboard payload to the exact clicked owned lease',
    async (action, status, buttonName, reportAction, endpoint) => {
      const first = { ...activeLease, id: '1045cdaf-adc2-4b16-8943-de75330e08a1' }
      const target = {
        ...activeLease,
        id: '652f2767-392b-4b24-8458-9454bc3f1d2d',
        status,
      }
      const writeText = vi.fn().mockResolvedValue(undefined)
      vi.stubGlobal('navigator', { clipboard: { writeText } })
      const knownRejection = action !== 'release'
      const failure = new ApiError(
        knownRejection ? 403 : 503,
        knownRejection ? 'LEASE_FORBIDDEN' : 'UNRECOGNIZED_RAW_VALUE',
        'untrusted detail',
        { token: 'fake-token' },
      )
      const deny = vi.fn().mockRejectedValue(failure)
      const api = apiWith({
        listMyLeases: vi.fn().mockResolvedValue({
          items: [first, target],
          offset: 0,
          limit: 20,
          total: 2,
        }),
        [endpoint]: deny,
      })
      const wrapper = mount(MySessions, { props: { api, user: operator } })
      await flushPromises()

      const card = wrapper.get(`[data-lease-id="${target.id}"]`)
      await card
        .findAll('button')
        .find((button) => button.text() === buttonName)!
        .trigger('click')
      if (action === 'disconnect') {
        const confirmation = wrapper.get('[data-testid="disconnect-dialog"]')
        expect(confirmation.get('.confirmation-target-name').text()).toContain(target.environment_name)
        expect(confirmation.get('[data-testid="confirm-disconnect"]').classes()).toContain('primary-button')
        await wrapper.get('[data-testid="confirm-disconnect"]').trigger('click')
      } else if (action === 'release') {
        await wrapper.get('[data-testid="release-dialog"] .danger-button').trigger('click')
      }
      await flushPromises()

      expect(deny).toHaveBeenCalledOnce()
      expect(deny.mock.calls[0]?.[0]).toBe(target.id)
      const reference = wrapper.get('[data-testid="lease-support-reference"]')
      expect(reference.get('input').element.value).toBe(target.id)
      expect(reference.text()).not.toContain(first.id)
      expect(wrapper.text()).not.toContain('untrusted detail')
      const diagnostic = card.find('details.support-diagnostics')
      expect(diagnostic.exists()).toBe(knownRejection)
      if (knownRejection) {
        expect(diagnostic.attributes('open')).toBeUndefined()
        expect(diagnostic.text()).toContain('LEASE_FORBIDDEN')
      }
      await reference.get('button').trigger('click')
      expect(writeText.mock.calls).toEqual([[target.id]])

      const callsBeforeCopy = vi.mocked(api.listMyLeases).mock.calls.length
      await wrapper.get('[data-testid="copy-workspace-report"]').trigger('click')
      expect(deny).toHaveBeenCalledOnce()
      expect(api.listMyLeases).toHaveBeenCalledTimes(callsBeforeCopy)
      const report = writeText.mock.calls[1]?.[0] as string
      expect(report.split('\n')).toEqual([
        `操作阶段：${reportAction}`,
        expect.stringMatching(
          /^时间（UTC）：\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$/,
        ),
        `处理状态：${knownRejection ? '请求已拒绝' : '操作结果待确认'}`,
        ...(knownRejection ? ['错误码：LEASE_FORBIDDEN'] : []),
        `租约编号：${target.id}`,
      ])

      await wrapper.findAll('[role="alert"] button').find((button) => button.text() === '关闭')!.trigger('click')
      expect(wrapper.find('[data-testid="lease-support-reference"]').exists()).toBe(false)
      expect(wrapper.find('[data-testid="copy-workspace-report"]').exists()).toBe(false)
      wrapper.unmount()
    },
  )

  it('selects the reference for manual copying if clipboard permission is denied', async () => {
    const target = { ...activeLease, id: '1045cdaf-adc2-4b16-8943-de75330e08a1' }
    const writeText = vi.fn().mockRejectedValue(new Error('permission denied'))
    vi.stubGlobal('navigator', { clipboard: { writeText } })
    const api = apiWith({
      listMyLeases: vi.fn().mockResolvedValue({ items: [target], offset: 0, limit: 20, total: 1 }),
      launchLease: vi.fn().mockRejectedValue(new Error('handoff failed')),
    })
    const wrapper = mount(MySessions, { props: { api, user: operator }, attachTo: document.body })
    await flushPromises()
    await wrapper.get('.session-actions .primary-button').trigger('click')
    await flushPromises()
    const reference = wrapper.get('[data-testid="lease-support-reference"]')
    await reference.get('button').trigger('click')
    await flushPromises()

    const input = reference.get('input').element
    expect(document.activeElement).toBe(input)
    expect(input.value.slice(input.selectionStart!, input.selectionEnd!)).toBe(target.id)
    expect(reference.text()).toContain('请手动复制选中的租约编号')
    wrapper.unmount()
  })

  it.each(['owner', 'scope'] as const)(
    'drops a late operation failure after changing %s',
    async (changed) => {
      const target = { ...activeLease, id: '1045cdaf-adc2-4b16-8943-de75330e08a1' }
      let rejectEnter: ((error: Error) => void) | undefined
      const launchLease = vi.fn().mockReturnValue(
        new Promise((_, reject) => { rejectEnter = reject }),
      )
      const api = apiWith({
        listMyLeases: vi.fn()
          .mockResolvedValueOnce({ items: [target], offset: 0, limit: 20, total: 1 })
          .mockResolvedValue({ items: [], offset: 0, limit: 20, total: 0 }),
        launchLease,
      })
      const wrapper = mount(MySessions, { props: { api, user: operator } })
      await flushPromises()
      await wrapper.get('.session-actions .primary-button').trigger('click')
      expect(launchLease).toHaveBeenCalledOnce()
      if (changed === 'owner') {
        await wrapper.setProps({ user: { ...operator, id: 'another-user' } })
      } else {
        await wrapper.findAll('[role="tab"]').find((tab) => tab.text() === '历史记录')!.trigger('click')
      }
      await flushPromises()
      rejectEnter?.(new Error('late failure'))
      await flushPromises()

      expect(wrapper.find('[data-testid="lease-support-reference"]').exists()).toBe(false)
      expect(wrapper.find('[data-testid="copy-workspace-report"]').exists()).toBe(false)
      expect(wrapper.text()).not.toContain('远程工作空间操作失败')
      wrapper.unmount()
    },
  )

  it('keeps duration calculations stable for valid UTC RFC3339 values', async () => {
    const api = apiWith({
      listMyLeases: vi.fn().mockResolvedValue({
        items: [
          {
            ...activeLease,
            status: 'RELEASED',
            started_at: '2026-01-15T12:00:00Z',
            released_at: '2026-01-15T13:30:00+00:00',
          },
        ],
        offset: 0,
        limit: 20,
        total: 1,
      }),
    })
    const wrapper = mount(MySessions, { props: { api, user: operator } })
    await flushPromises()

    expect(wrapper.text()).toContain('1 小时 30 分钟')
  })

  it('shows a contract error instead of treating an unzoned API time as local', async () => {
    const api = apiWith({
      listMyLeases: vi.fn().mockResolvedValue({
        items: [{ ...activeLease, started_at: '2026-08-11T01:00:00' }],
        offset: 0,
        limit: 20,
        total: 1,
      }),
    })
    const wrapper = mount(MySessions, { props: { api, user: operator } })
    await flushPromises()

    expect(wrapper.text()).toContain('时间格式异常')
  })

  it('uses the service timestamp for remaining time and highlights a lease within 15 minutes', async () => {
    vi.useFakeTimers()
    vi.setSystemTime(new Date('2026-08-09T04:44:58Z'))
    const listMyLeases = vi.fn().mockResolvedValue({
      items: [activeLease],
      offset: 0,
      limit: 20,
      total: 1,
      freshness: {
        server_time: '2026-08-11T04:44:58Z',
        last_successful_refresh_at: '2026-08-11T04:44:58Z',
        data_updated_at: '2026-08-11T04:44:58Z',
      },
    })
    const wrapper = mount(MySessions, {
      props: { api: apiWith({ listMyLeases }), user: operator },
    })
    await flushPromises()

    expect(wrapper.get('[data-testid="lease-remaining"]').text()).toBe('剩余 15 分钟')
    expect(wrapper.text()).toContain('3 小时 44 分钟')
    expect(wrapper.text()).not.toContain('即将到期')

    await vi.advanceTimersByTimeAsync(2_000)
    const renewal = wrapper.get('.lease-renewal')
    expect(renewal.classes()).toContain('lease-renewal-warning')
    expect(renewal.get('button').text()).toBe('续用 4 小时')
    expect(wrapper.get('.status-pill.tone-warning').text()).toBe('即将到期')
    expect(listMyLeases).toHaveBeenCalledOnce()
    wrapper.unmount()
  })

  it('keeps an unknown status visible without exposing lifecycle actions', async () => {
    const unknownLease = {
      ...activeLease,
      status: 'UNKNOWN' as const,
      released_at: '2026-08-11T05:00:00Z',
    }
    const wrapper = mount(MySessions, {
      props: {
        api: apiWith({
          listMyLeases: vi.fn().mockResolvedValue({
            items: [unknownLease],
            offset: 0,
            limit: 20,
            total: 1,
          }),
        }),
        user: operator,
      },
    })
    await flushPromises()

    expect(wrapper.text()).toContain('状态待确认')
    expect(wrapper.text()).not.toContain('UNKNOWN')
    expect(wrapper.get('.status-pill').classes()).toContain('tone-warning')
    expect(wrapper.find('.session-actions').findAll('button')).toHaveLength(0)
    expect(wrapper.get('[data-testid="unknown-lease-hint"]').text()).toContain(
      '请联系管理员',
    )
    expect(wrapper.text()).not.toContain('到期自动断开')
  })

  it('reconnects a disconnected lease through the fixed Gateway endpoint', async () => {
    const handoff = { closed: false, close: vi.fn() } as unknown as Window
    const api = apiWith({
      openBrowserHandoff: vi.fn().mockReturnValue(handoff),
    })
    const wrapper = mount(MySessions, { props: { api, user: operator } })
    await flushPromises()

    await wrapper.get('button.primary-button').trigger('click')
    await flushPromises()

    expect(api.reconnectBrowserSession).not.toHaveBeenCalled()
    expect(api.openBrowserHandoff).toHaveBeenCalledOnce()
    expect(api.launchLease).toHaveBeenCalledOnce()
    expect(api.redeemBrowserLaunch).toHaveBeenCalledOnce()
    expect(wrapper.text()).toContain(
      '请切换标签页使用远程桌面，在此页管理断开与释放。',
    )
    expect(
      wrapper
        .findAll('button')
        .some((button) => button.text() === '返回工作空间'),
    ).toBe(false)
    expect(handoff.close).not.toHaveBeenCalled()
  })

  it('disconnects an in-use lease without releasing it', async () => {
    const inUseLease = { ...activeLease, status: 'IN_USE' as const }
    const disconnectLease = vi.fn().mockResolvedValue({
      ...inUseLease,
      status: 'DISCONNECTED' as const,
    })
    const listMyLeases = vi
      .fn()
      .mockResolvedValueOnce({
        items: [inUseLease],
        offset: 0,
        limit: 20,
        total: 1,
      })
      .mockResolvedValue({
        items: [{ ...inUseLease, status: 'DISCONNECTED' as const }],
        offset: 0,
        limit: 20,
        total: 1,
      })
    const api = apiWith({ listMyLeases, disconnectLease })
    const wrapper = mount(MySessions, { props: { api, user: operator } })
    await flushPromises()

    const disconnect = wrapper
      .findAll('button')
      .find((button) => button.text() === '断开连接')
    expect(disconnect).toBeDefined()
    expect(disconnect?.classes()).not.toContain('danger-button')
    await disconnect!.trigger('click')
    await wrapper
      .get('[data-testid="confirm-disconnect"]')
      .trigger('click')
    await flushPromises()
    expect(disconnectLease).toHaveBeenCalledWith(
      inUseLease.id,
      expect.objectContaining({ idempotency_key: expect.any(String) }),
    )
    expect(api.releaseLease).not.toHaveBeenCalled()
    expect(listMyLeases).toHaveBeenCalledTimes(2)
    expect(wrapper.text()).toContain('已断开（可重连）')
  })

  it('does not show ordinary release while a lease is in use', async () => {
    const inUseLease = { ...activeLease, status: 'IN_USE' as const }
    const wrapper = mount(MySessions, {
      props: {
        api: apiWith({
          listMyLeases: vi.fn().mockResolvedValue({
            items: [inUseLease],
            offset: 0,
            limit: 20,
            total: 1,
          }),
        }),
        user: operator,
      },
    })
    await flushPromises()

    expect(
      wrapper.findAll('button').some((button) => button.text() === '释放工作空间'),
    ).toBe(false)
    expect(wrapper.text()).toContain('断开连接')
  })

  it('reuses the disconnect idempotency key after a transient failure', async () => {
    const inUseLease = { ...activeLease, status: 'IN_USE' as const }
    const disconnectLease = vi
      .fn()
      .mockRejectedValueOnce(new Error('transient disconnect detail'))
      .mockResolvedValueOnce({
        ...inUseLease,
        status: 'DISCONNECTED' as const,
      })
    const api = apiWith({
      listMyLeases: vi.fn().mockResolvedValue({
        items: [inUseLease],
        offset: 0,
        limit: 20,
        total: 1,
      }),
      disconnectLease,
    })
    const wrapper = mount(MySessions, { props: { api, user: operator } })
    await flushPromises()

    const disconnect = () =>
      wrapper.findAll('button').find((button) => button.text() === '断开连接')!
    await disconnect().trigger('click')
    await wrapper
      .get('[data-testid="confirm-disconnect"]')
      .trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('远程工作空间操作失败')

    await disconnect().trigger('click')
    await wrapper
      .get('[data-testid="confirm-disconnect"]')
      .trigger('click')
    await flushPromises()
    expect(disconnectLease).toHaveBeenCalledTimes(2)
    expect(api.listMyLeases).toHaveBeenCalledTimes(3)
    expect(disconnectLease.mock.calls[0]?.[1]).toEqual(
      disconnectLease.mock.calls[1]?.[1],
    )
  })

  it('keeps a server-provided disconnect request disabled until its witness arrives', async () => {
    const disconnecting = {
      ...activeLease,
      status: 'IN_USE' as const,
      disconnect_requested_at: '2026-08-11T04:00:00Z',
    }
    const wrapper = mount(MySessions, {
      props: {
        api: apiWith({
          listMyLeases: vi.fn().mockResolvedValue({
            items: [disconnecting],
            offset: 0,
            limit: 20,
            total: 1,
          }),
        }),
        user: operator,
      },
    })
    await flushPromises()

    expect(wrapper.text()).toContain('使用中')
    const disconnectingButton = wrapper
      .findAll('button')
      .find((button) => button.text() === '断开中…')
    expect(disconnectingButton?.attributes('disabled')).toBeDefined()
    expect(
      wrapper
        .findAll('button')
        .some((button) => button.text() === '续用 4 小时'),
    ).toBe(false)
    expect(
      wrapper
        .findAll('button')
        .some((button) => ['进入工作空间', '重连'].includes(button.text())),
    ).toBe(false)
  })

  it('labels a failed handoff release as automatic cleanup instead of disconnecting', async () => {
    const releasing = {
      ...activeLease,
      status: 'RELEASING' as const,
      disconnect_requested_at: null,
    }
    const wrapper = mount(MySessions, {
      props: {
        api: apiWith({
          listMyLeases: vi.fn().mockResolvedValue({
            items: [releasing],
            offset: 0,
            limit: 20,
            total: 1,
          }),
        }),
        user: operator,
      },
    })
    await flushPromises()

    expect(wrapper.text()).toContain('释放中（自动清理）')
    expect(
      wrapper.get('[data-testid="release-recovery-hint"]').text(),
    ).toContain('联系管理员处理')
    expect(wrapper.text()).not.toContain('断开中…')
    expect(
      wrapper
        .findAll('button')
        .some((button) =>
          ['进入工作空间', '重连', '续用 4 小时', '释放工作空间'].includes(
            button.text(),
          ),
        ),
    ).toBe(false)
  })

  it('reuses the reconnect attempt id when a failed connection is retried', async () => {
    const inUseLease = {
      ...activeLease,
      id: '1045cdaf-adc2-4b16-8943-de75330e08a1',
      status: 'IN_USE' as const,
    }
    const writeText = vi.fn().mockResolvedValue(undefined)
    vi.stubGlobal('navigator', { clipboard: { writeText } })
    const reconnectBrowserSession = vi
      .fn()
      .mockRejectedValueOnce(new Error('transient network detail'))
      .mockResolvedValueOnce(undefined)
    const api = apiWith({
      listMyLeases: vi.fn().mockResolvedValue({
        items: [inUseLease],
        offset: 0,
        limit: 20,
        total: 1,
      }),
      reconnectBrowserSession,
    })
    const wrapper = mount(MySessions, { props: { api, user: operator } })
    await flushPromises()

    const enterButton = wrapper.get('button.primary-button')
    await enterButton.trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('重试连接')
    expect(
      wrapper.get('[data-testid="lease-support-reference"] input').element,
    ).toHaveProperty('value', inUseLease.id)
    await wrapper.get('[data-testid="copy-workspace-report"]').trigger('click')
    const [report] = writeText.mock.calls[0] as [string]
    expect(report).toContain('操作阶段：重连远程桌面')
    expect(report).toContain(`租约编号：${inUseLease.id}`)
    expect(report).not.toContain(reconnectBrowserSession.mock.calls[0][0])
    expect(reconnectBrowserSession).toHaveBeenCalledOnce()
    await enterButton.trigger('click')
    await flushPromises()

    expect(reconnectBrowserSession).toHaveBeenCalledTimes(2)
    expect(reconnectBrowserSession.mock.calls[0]?.[0]).toBe(
      reconnectBrowserSession.mock.calls[1]?.[0],
    )
    expect(wrapper.find('[data-testid="lease-support-reference"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="copy-workspace-report"]').exists()).toBe(false)
    expect(wrapper.text()).not.toContain('transient network detail')
  })

  it('reuses the launch idempotency key when launch is retried', async () => {
    const launchLease = vi
      .fn()
      .mockRejectedValueOnce(new Error('transient launch detail'))
      .mockResolvedValueOnce({
        lease_id: activeLease.id,
        workspace_instance_id: activeLease.workspace_instance_id,
        launch_reference: 'opaque-launch-redacted',
        status: 'CONNECTED',
        expires_at: '2026-08-11T05:00:00Z',
      })
    const leased = { ...activeLease, status: 'LEASED' as const }
    const api = apiWith({
      listMyLeases: vi.fn().mockResolvedValue({
        items: [leased],
        offset: 0,
        limit: 20,
        total: 1,
      }),
      launchLease,
      redeemBrowserLaunch: vi.fn().mockResolvedValue(undefined),
    })
    const wrapper = mount(MySessions, { props: { api, user: operator } })
    await flushPromises()

    const enterButton = wrapper.get('button.primary-button')
    await enterButton.trigger('click')
    await flushPromises()
    await enterButton.trigger('click')
    await flushPromises()

    expect(launchLease).toHaveBeenCalledTimes(2)
    expect(launchLease.mock.calls[0]?.[1]).toBe(launchLease.mock.calls[1]?.[1])
    expect(api.redeemBrowserLaunch).toHaveBeenCalledOnce()
    expect(api.openBrowserHandoff).toHaveBeenCalledOnce()
  })

  it('requires a second confirmation before releasing a lease', async () => {
    const api = apiWith()
    const wrapper = mount(MySessions, { props: { api, user: operator } })
    await flushPromises()

    const releaseButton = wrapper
      .findAll('button')
      .find((button) => button.text() === '释放工作空间')
    expect(releaseButton).toBeDefined()
    await releaseButton!.trigger('click')

    expect(wrapper.find('[role="alertdialog"]').exists()).toBe(true)
    expect(api.releaseLease).not.toHaveBeenCalled()
    expect(wrapper.emitted('leasesChanged')).toBeUndefined()
    await wrapper.get('[role="alertdialog"] .secondary-button').trigger('click')
    expect(wrapper.find('[role="alertdialog"]').exists()).toBe(false)

    await releaseButton!.trigger('click')
    await wrapper.get('[data-testid="release-dialog"] .primary-button.danger-button').trigger('click')
    await flushPromises()
    expect(api.releaseLease).toHaveBeenCalledExactlyOnceWith(activeLease.id)
    expect(wrapper.emitted('leasesChanged')).toHaveLength(1)
    wrapper.unmount()
  })

  it('updates an open confirmation target if a pending refresh revokes hospital access', async () => {
    let completeRefresh!: (page: WorkspaceLeasePage) => void
    const refreshPage = new Promise<WorkspaceLeasePage>((resolve) => { completeRefresh = resolve })
    const page = { items: [activeLease], offset: 0, limit: 20, total: 1 }
    const api = apiWith({ listMyLeases: vi.fn().mockResolvedValueOnce(page).mockReturnValueOnce(refreshPage) })
    const wrapper = mount(MySessions, { props: { api, user: operator } })
    await flushPromises()

    const refreshButton = wrapper.findAll('button').find(
      (button) => button.attributes('aria-label') === '刷新' || button.text() === '刷新状态',
    )!
    await refreshButton.trigger('click')
    await wrapper.findAll('button').find((button) => button.text() === '释放工作空间')!.trigger('click')
    const confirmation = wrapper.get('[data-testid="release-dialog"]')
    expect(confirmation.get('.confirmation-target-name').text()).toContain(activeLease.hospital_name)

    completeRefresh({
      ...page,
      items: [{ ...activeLease, hospital_access_revoked: true, hospital_name: null, environment_name: null, workspace_name: null }],
    })
    await flushPromises()

    expect(confirmation.get('.confirmation-target-name').text()).toBe('医院访问授权已失效的租约')
    expect(confirmation.text()).not.toContain(activeLease.hospital_name)
    expect(api.releaseLease).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('loads the next page using the server page metadata', async () => {
    const secondLease = {
      ...activeLease,
      id: 'lease-redacted-2',
      hospital_name: '第二页医院',
    }
    const listMyLeases = vi
      .fn()
      .mockResolvedValueOnce({
        items: [activeLease],
        offset: 0,
        limit: 20,
        total: 21,
      })
      .mockResolvedValueOnce({
        items: [secondLease],
        offset: 20,
        limit: 20,
        total: 21,
      })
    const api = apiWith({ listMyLeases })
    const wrapper = mount(MySessions, { props: { api, user: operator } })
    await flushPromises()

    expect(wrapper.text()).toContain('共 21 条')
    await wrapper.get('button[aria-label="下一页"]').trigger('click')
    await flushPromises()

    expect(listMyLeases).toHaveBeenNthCalledWith(2, 20, 20, 'current')
    expect(wrapper.text()).toContain('第二页医院')
  })

  it('keeps the current session list visible during a refresh', async () => {
    let resolveRefresh: (value: WorkspaceLeasePage) => void = () => undefined
    const refreshPage = new Promise<WorkspaceLeasePage>((resolve) => {
      resolveRefresh = resolve
    })
    const listMyLeases = vi
      .fn()
      .mockResolvedValueOnce({
        items: [activeLease],
        offset: 0,
        limit: 20,
        total: 1,
      })
      .mockReturnValueOnce(refreshPage)
    const wrapper = mount(MySessions, {
      props: { api: apiWith({ listMyLeases }), user: operator },
    })
    await flushPromises()

    await wrapper.get('button[aria-label="刷新"]').trigger('click')
    expect(wrapper.text()).toContain('脱敏医院')
    expect(
      wrapper
        .findAll('button')
        .find((button) => button.text() === '刷新中…')
        ?.attributes('disabled'),
    ).toBeDefined()

    resolveRefresh({
      items: [activeLease],
      offset: 0,
      limit: 20,
      total: 1,
    })
    await flushPromises()
    expect(wrapper.get('button[aria-label="刷新"]').text()).toBe('刷新')
  })

  it('requests current and history scopes from the server and labels actual end time', async () => {
    const historicalLease = {
      ...activeLease,
      id: 'lease-redacted-history',
      status: 'RELEASED' as const,
      released_at: '2026-08-11T06:00:00Z',
    }
    const listMyLeases = vi
      .fn()
      .mockResolvedValueOnce({
        items: [activeLease],
        offset: 0,
        limit: 20,
        total: 1,
      })
      .mockResolvedValueOnce({
        items: [historicalLease],
        offset: 0,
        limit: 20,
        total: 1,
      })
    const wrapper = mount(MySessions, {
      props: { api: apiWith({ listMyLeases }), user: operator },
    })
    await flushPromises()

    await wrapper.get('[data-testid="scope-history"]').trigger('click')
    await flushPromises()

    expect(listMyLeases).toHaveBeenNthCalledWith(1, 0, 20, 'current')
    expect(listMyLeases).toHaveBeenNthCalledWith(2, 0, 20, 'history')
    expect(wrapper.find('[data-testid="history-table"]').exists()).toBe(true)
    expect(wrapper.text()).toContain('实际结束')
    expect(wrapper.get('[data-testid="history-table"] time').text()).toMatch(/^2026-08-11 \d{2}:\d{2}$/)
    expect(wrapper.text()).not.toContain('到期自动断开')
  })

  it('shows only personal history facts and restores focus when details close', async () => {
    const historicalLease: WorkspaceLease = {
      ...activeLease,
      status: 'RELEASED',
      released_at: '2026-08-11T02:45:00Z',
      release_reason: 'user_release',
      hospital_id: 'redacted-hospital',
      binding_history_state: 'RECORDED',
    }
    const listMyLeases = vi.fn().mockResolvedValue({
      items: [
        historicalLease,
        { ...historicalLease, id: 'forced', status: 'FORCE_RELEASED', release_reason: '自由文本不应回显' },
        { ...historicalLease, id: 'expired', status: 'EXPIRED' },
        { ...historicalLease, id: 'missing', released_at: null, release_reason: null, binding_history_state: 'UNKNOWN', hospital_id: null },
        { ...historicalLease, id: 'revoked', hospital_access_revoked: true, hospital_name: '旧授权医院' },
        { ...historicalLease, id: 'foreign', user_id: 'another-user', hospital_name: '他人医院' },
      ],
      offset: 0,
      limit: 20,
      total: 6,
    })
    const wrapper = mount(MySessions, {
      attachTo: document.body,
      props: { api: apiWith({ listMyLeases }), user: operator, initialSection: 'history' },
    })
    await flushPromises()

    const rows = wrapper.findAll('[data-testid="history-table"] tbody tr')
    expect(rows).toHaveLength(5)
    expect(rows[0]?.text()).toContain('1 小时 45 分钟')
    expect(rows[0]?.text()).toContain('主动释放')
    expect(rows[1]?.text()).toContain('管理员释放')
    expect(rows[2]?.text()).toContain('租约到期')
    expect(rows[3]?.text()).toContain('结束方式未记录')
    expect(rows[3]?.text()).not.toContain('再次申请')
    expect(rows[4]?.text()).toContain('访问授权已失效')
    expect(rows[4]?.text()).not.toContain('再次申请')
    expect(wrapper.text()).not.toMatch(/自由文本不应回显|他人医院|旧授权医院/)

    const detail = rows[0]!.get('button')
    await detail.trigger('click')
    const dialog = wrapper.get('dialog[aria-labelledby="history-detail-title"]')
    expect(dialog.text()).toContain('原工作空间已记录历史绑定')
    expect(dialog.text()).toContain(`当前业务名称${historicalLease.workspace_name}`)
    expect(dialog.text()).toContain('租约开始')
    await dialog.get('button').trigger('click')
    expect(wrapper.find('dialog').exists()).toBe(false)
    expect(document.activeElement).toBe(detail.element)

    await rows[3]!.get('button').trigger('click')
    expect(wrapper.get('dialog').text()).toContain('原工作空间未记录')
    expect(wrapper.get('dialog').text()).not.toContain('再次申请')
    await wrapper.get('dialog').trigger('cancel')
    await rows[4]!.get('button').trigger('click')
    expect(wrapper.get('dialog').text()).not.toMatch(/旧授权医院|脱敏工作空间|主动释放|再次申请/)
    wrapper.unmount()
  })

  it('navigates to the existing request flow and restores the applied history page', async () => {
    window.history.replaceState({}, '', '/sessions?section=history')
    const historicalLease: WorkspaceLease = {
      ...activeLease,
      status: 'RELEASED',
      released_at: '2026-08-11T02:45:00Z',
      hospital_id: 'redacted-hospital',
    }
    const listMyLeases = vi.fn().mockImplementation((offset: number) => Promise.resolve({
      items: [historicalLease], offset, limit: 20, total: 21,
    }))
    const api = apiWith({ listMyLeases })
    const props = { api, user: operator, initialSection: 'history' as const }
    const wrapper = mount(MySessions, { props })
    await flushPromises()

    await wrapper.get('[data-testid="history-status-filter"]').setValue('RELEASED')
    await wrapper.get('[data-testid="history-from-filter"]').setValue('2026-08-11')
    await wrapper.get('[data-testid="history-filters"]').trigger('submit')
    await flushPromises()
    await wrapper.get('[data-testid="history-status-filter"]').setValue('EXPIRED')
    await wrapper.get('button[aria-label="下一页"]').trigger('click')
    await flushPromises()
    const applied = {
      status: 'RELEASED',
      ended_at_from: new Date('2026-08-11T00:00:00').toISOString(),
    }
    expect(listMyLeases).toHaveBeenLastCalledWith(20, 20, 'history', applied)

    const saveHistory = vi.spyOn(window.history, 'replaceState')
    await wrapper.get('[data-testid="history-table"] tbody tr button:last-child').trigger('click')
    expect(api.acquireLease).not.toHaveBeenCalled()
    expect(window.location.pathname).toBe('/hospitals/redacted-hospital')
    expect(window.location.search).toBe('?environment_id=environment-redacted-1')
    const [savedState, , savedUrl] = saveHistory.mock.calls[0]!
    expect(savedState.personalHistory).toEqual({
      owner: operator.id,
      offset: 20,
      filters: applied,
      localDates: { from: '2026-08-11', to: '' },
    })
    wrapper.unmount()

    window.history.replaceState(savedState, '', savedUrl)
    const restored = mount(MySessions, { props })
    await flushPromises()
    expect(listMyLeases).toHaveBeenLastCalledWith(20, 20, 'history', applied)
    expect(restored.get('[data-testid="history-status-filter"]').element).toHaveProperty('value', 'RELEASED')
    expect(restored.get('[data-testid="history-from-filter"]').element).toHaveProperty('value', '2026-08-11')
    expect(restored.get('nav[aria-label="分页"]').text()).toContain('第 2 / 2 页')
    restored.unmount()
  })

  it('sends a local-day history range as UTC instants, then clears it from page one', async () => {
    const historicalLease = {
      ...activeLease,
      id: 'lease-redacted-filtered-history',
      status: 'RELEASED' as const,
      released_at: '2026-08-11T06:00:00Z',
    }
    const listMyLeases = vi
      .fn()
      .mockResolvedValueOnce({
        items: [activeLease],
        offset: 0,
        limit: 20,
        total: 1,
      })
      .mockResolvedValueOnce({
        items: [historicalLease],
        offset: 20,
        limit: 20,
        total: 21,
      })
      .mockResolvedValueOnce({
        items: [historicalLease],
        offset: 0,
        limit: 20,
        total: 1,
      })
      .mockResolvedValueOnce({
        items: [historicalLease],
        offset: 0,
        limit: 20,
        total: 1,
      })
    const wrapper = mount(MySessions, {
      props: { api: apiWith({ listMyLeases }), user: operator },
    })
    await flushPromises()

    await wrapper.get('[data-testid="scope-history"]').trigger('click')
    await flushPromises()
    expect(
      wrapper.get('[data-testid="history-from-filter"]').attributes(),
    ).toMatchObject({ min: '1000-01-01', max: '9999-12-31' })
    expect(
      wrapper.get('[data-testid="history-to-filter"]').attributes(),
    ).toMatchObject({ min: '1000-01-01', max: '9999-12-31' })
    expect(wrapper.text()).toContain('按本地结束日期查询')
    await wrapper
      .get('[data-testid="history-status-filter"]')
      .setValue('RELEASED')
    await wrapper
      .get('[data-testid="history-from-filter"]')
      .setValue('2026-08-01')
    await wrapper
      .get('[data-testid="history-to-filter"]')
      .setValue('2026-08-31')
    await wrapper.get('[data-testid="history-filters"]').trigger('submit')
    await flushPromises()

    expect(listMyLeases).toHaveBeenNthCalledWith(3, 0, 20, 'history', {
      status: 'RELEASED',
      ended_at_from: new Date('2026-08-01T00:00:00').toISOString(),
      ended_at_before: new Date('2026-09-01T00:00:00').toISOString(),
    })
    expect(wrapper.text()).toContain('共 1 条')

    await wrapper.get('[data-testid="history-clear-filters"]').trigger('click')
    await flushPromises()
    expect(listMyLeases).toHaveBeenNthCalledWith(4, 0, 20, 'history')
    expect(
      wrapper.get('[data-testid="history-status-filter"]').element,
    ).toHaveProperty('value', '')
    expect(
      wrapper.get('[data-testid="history-from-filter"]').element,
    ).toHaveProperty('value', '')
    expect(
      wrapper.get('[data-testid="history-to-filter"]').element,
    ).toHaveProperty('value', '')
  })

  it('restores UTC calendar filters saved by an older client', async () => {
    window.history.replaceState({
      personalHistory: { owner: operator.id, offset: 20, filters: { ended_to: '2026-08-31' } },
    }, '', '/sessions?section=history')
    try {
      const listMyLeases = vi.fn().mockResolvedValue({ items: [], offset: 20, limit: 20, total: 0 })
      const wrapper = mount(MySessions, {
        props: { api: apiWith({ listMyLeases }), user: operator, initialSection: 'history' },
      })
      await flushPromises()
      expect(listMyLeases).toHaveBeenLastCalledWith(20, 20, 'history', { ended_to: '2026-08-31' })
      expect(wrapper.text()).toContain('已恢复旧的 UTC 日期筛选')
      await wrapper.get('[data-testid="history-filters"]').trigger('submit')
      await flushPromises()
      expect(listMyLeases).toHaveBeenLastCalledWith(0, 20, 'history', {
        ended_at_before: new Date('2026-09-01T00:00:00').toISOString(),
      })
      wrapper.unmount()
    } finally {
      window.history.replaceState({}, '', '/sessions')
    }
  })

  it('rejects an inverted history date range before requesting and shows empty results', async () => {
    const listMyLeases = vi
      .fn()
      .mockResolvedValueOnce({
        items: [activeLease],
        offset: 0,
        limit: 20,
        total: 1,
      })
      .mockResolvedValueOnce({ items: [], offset: 0, limit: 20, total: 0 })
    const wrapper = mount(MySessions, {
      props: { api: apiWith({ listMyLeases }), user: operator },
    })
    await flushPromises()

    await wrapper.get('[data-testid="scope-history"]').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('暂无历史记录')

    await wrapper
      .get('[data-testid="history-from-filter"]')
      .setValue('2026-08-31')
    await wrapper
      .get('[data-testid="history-to-filter"]')
      .setValue('2026-08-01')
    await wrapper.get('[data-testid="history-filters"]').trigger('submit')
    await flushPromises()

    expect(listMyLeases).toHaveBeenCalledTimes(2)
    expect(
      wrapper.get('[data-testid="history-filter-error"]').text(),
    ).toContain('起始日期不能晚于结束日期')
    expect(
      wrapper
        .get('[data-testid="history-clear-filters"]')
        .attributes('disabled'),
    ).toBeUndefined()
  })

  it('keeps a cleared history filter from being overwritten by an older response', async () => {
    let resolveFiltered: ((value: WorkspaceLeasePage) => void) | undefined
    const filteredPage = new Promise<WorkspaceLeasePage>((resolve) => {
      resolveFiltered = resolve
    })
    const clearedLease = {
      ...activeLease,
      id: 'lease-redacted-cleared-filter',
      hospital_name: '清空筛选后的医院',
      status: 'RELEASED' as const,
      released_at: '2026-08-11T06:00:00Z',
    }
    const listMyLeases = vi
      .fn()
      .mockResolvedValueOnce({
        items: [activeLease],
        offset: 0,
        limit: 20,
        total: 1,
      })
      .mockResolvedValueOnce({
        items: [clearedLease],
        offset: 0,
        limit: 20,
        total: 1,
      })
      .mockReturnValueOnce(filteredPage)
      .mockResolvedValueOnce({
        items: [clearedLease],
        offset: 0,
        limit: 20,
        total: 1,
      })
    const wrapper = mount(MySessions, {
      props: { api: apiWith({ listMyLeases }), user: operator },
    })
    await flushPromises()
    await wrapper.get('[data-testid="scope-history"]').trigger('click')
    await flushPromises()
    await wrapper
      .get('[data-testid="history-status-filter"]')
      .setValue('RELEASED')
    await wrapper.get('[data-testid="history-filters"]').trigger('submit')
    await wrapper.get('[data-testid="history-clear-filters"]').trigger('click')
    await flushPromises()

    resolveFiltered?.({
      items: [
        {
          ...clearedLease,
          id: 'lease-redacted-stale-filter',
          hospital_name: '过期筛选医院',
        },
      ],
      offset: 0,
      limit: 20,
      total: 1,
    })
    await flushPromises()

    expect(wrapper.text()).toContain('清空筛选后的医院')
    expect(wrapper.text()).not.toContain('过期筛选医院')
    expect(listMyLeases).toHaveBeenNthCalledWith(3, 0, 20, 'history', {
      status: 'RELEASED',
    })
    expect(listMyLeases).toHaveBeenNthCalledWith(4, 0, 20, 'history')
  })

  it('lets the newest scope request win when tabs are switched quickly', async () => {
    let resolveHistory: ((value: WorkspaceLeasePage) => void) | undefined
    let resolveCurrent: ((value: WorkspaceLeasePage) => void) | undefined
    const historyPage = new Promise<WorkspaceLeasePage>((resolve) => {
      resolveHistory = resolve
    })
    const currentPage = new Promise<WorkspaceLeasePage>((resolve) => {
      resolveCurrent = resolve
    })
    const listMyLeases = vi
      .fn()
      .mockResolvedValueOnce({
        items: [activeLease],
        offset: 0,
        limit: 20,
        total: 1,
      })
      .mockReturnValueOnce(historyPage)
      .mockReturnValueOnce(currentPage)
    const wrapper = mount(MySessions, {
      props: { api: apiWith({ listMyLeases }), user: operator },
    })
    await flushPromises()

    await wrapper.get('[data-testid="scope-history"]').trigger('click')
    await wrapper.get('[data-testid="scope-current"]').trigger('click')
    resolveHistory?.({
      items: [
        {
          ...activeLease,
          id: 'lease-redacted-stale-history',
          hospital_name: '历史医院',
          status: 'RELEASED',
          released_at: '2026-08-11T06:00:00Z',
        },
      ],
      offset: 0,
      limit: 20,
      total: 1,
    })
    await flushPromises()
    expect(wrapper.text()).not.toContain('历史医院')

    resolveCurrent?.({
      items: [activeLease],
      offset: 0,
      limit: 20,
      total: 1,
    })
    await flushPromises()
    expect(wrapper.text()).toContain('脱敏医院')
    expect(listMyLeases).toHaveBeenNthCalledWith(2, 0, 20, 'history')
    expect(listMyLeases).toHaveBeenNthCalledWith(3, 0, 20, 'current')
  })

  it('automatically refreshes lifecycle state and updates stale disconnect notice', async () => {
    vi.useFakeTimers()
    Object.defineProperty(document, 'hidden', {
      configurable: true,
      value: false,
    })
    const disconnecting = {
      ...activeLease,
      status: 'IN_USE' as const,
      disconnect_requested_at: '2026-08-11T04:00:00Z',
    }
    const disconnected = {
      ...activeLease,
      status: 'DISCONNECTED' as const,
      disconnect_requested_at: null,
    }
    const listMyLeases = vi
      .fn()
      .mockResolvedValueOnce({
        items: [disconnecting],
        offset: 0,
        limit: 20,
        total: 1,
      })
      .mockResolvedValueOnce({
        items: [disconnected],
        offset: 0,
        limit: 20,
        total: 1,
      })
    const wrapper = mount(MySessions, {
      props: { api: apiWith({ listMyLeases }), user: operator },
    })
    await flushPromises()

    await vi.advanceTimersByTimeAsync(15_000)
    await flushPromises()

    expect(listMyLeases).toHaveBeenCalledTimes(2)
    expect(wrapper.text()).toContain('远程桌面已断开，租约仍保留，可按需重连。')
    wrapper.unmount()
  })

  it('ignores an automatic refresh failure that finishes after a disconnect read-back', async () => {
    vi.useFakeTimers()
    Object.defineProperty(document, 'hidden', {
      configurable: true,
      value: false,
    })
    const inUseLease = { ...activeLease, status: 'IN_USE' as const }
    const disconnected = { ...inUseLease, status: 'DISCONNECTED' as const }
    let rejectAuto: ((reason?: unknown) => void) | undefined
    let resolveReadback: ((value: WorkspaceLeasePage) => void) | undefined
    const autoRefresh = new Promise<WorkspaceLeasePage>((_resolve, reject) => {
      rejectAuto = reject
    })
    const actionReadback = new Promise<WorkspaceLeasePage>((resolve) => {
      resolveReadback = resolve
    })
    const listMyLeases = vi
      .fn()
      .mockResolvedValueOnce({
        items: [inUseLease],
        offset: 0,
        limit: 20,
        total: 1,
      })
      .mockReturnValueOnce(autoRefresh)
      .mockReturnValueOnce(actionReadback)
    const disconnectLease = vi.fn().mockResolvedValue(disconnected)
    const wrapper = mount(MySessions, {
      props: {
        api: apiWith({ listMyLeases, disconnectLease }),
        user: operator,
      },
    })
    await flushPromises()

    await vi.advanceTimersByTimeAsync(15_000)
    expect(listMyLeases).toHaveBeenCalledTimes(2)

    await wrapper
      .findAll('button')
      .find((button) => button.text() === '断开连接')!
      .trigger('click')
    await wrapper
      .get('[data-testid="confirm-disconnect"]')
      .trigger('click')
    await flushPromises()
    expect(listMyLeases).toHaveBeenCalledTimes(3)
    expect(wrapper.text()).not.toContain('连接中…')

    resolveReadback?.({
      items: [disconnected],
      offset: 0,
      limit: 20,
      total: 1,
    })
    await flushPromises()
    rejectAuto?.(new Error('stale automatic refresh failure'))
    await flushPromises()

    expect(wrapper.text()).toContain('已断开（可重连）')
    expect(wrapper.text()).not.toContain('远程工作空间操作失败')
    wrapper.unmount()
  })

  it('prevents duplicate session pagination requests while loading', async () => {
    const secondLease = {
      ...activeLease,
      id: 'lease-redacted-2',
      hospital_name: '第二页医院',
    }
    let resolvePage: (value: WorkspaceLeasePage) => void = () => undefined
    const pendingPage = new Promise<WorkspaceLeasePage>((resolve) => {
      resolvePage = resolve
    })
    const listMyLeases = vi
      .fn()
      .mockResolvedValueOnce({
        items: [activeLease],
        offset: 0,
        limit: 20,
        total: 21,
      })
      .mockReturnValueOnce(pendingPage)
    const wrapper = mount(MySessions, {
      props: { api: apiWith({ listMyLeases }), user: operator },
    })
    await flushPromises()

    const next = wrapper.get('button[aria-label="下一页"]')
    await next.trigger('click')
    await flushPromises()
    await next.trigger('click')

    expect(listMyLeases).toHaveBeenCalledTimes(2)
    expect(next.attributes('disabled')).toBeDefined()

    resolvePage({
      items: [secondLease],
      offset: 20,
      limit: 20,
      total: 21,
    })
    await flushPromises()
    expect(wrapper.text()).toContain('第二页医院')
  })

  it('focuses only the exact current lease without starting the connection', async () => {
    const requested = { ...activeLease, id: 'exact-lease-redacted' }
    const listMyLeases = vi.fn().mockResolvedValue({
      items: [activeLease, requested],
      offset: 0,
      limit: 20,
      total: 2,
    })
    const api = apiWith({ listMyLeases })
    const wrapper = mount(MySessions, {
      attachTo: document.body,
      props: { api, user: operator, initialLeaseId: requested.id },
    })
    await flushPromises()
    expect(listMyLeases).toHaveBeenCalledExactlyOnceWith(0, 20, 'current')
    expect(document.activeElement).toBe(
      wrapper.get('[data-lease-id="exact-lease-redacted"]').element,
    )
    expect(
      wrapper.get('[data-lease-id="lease-redacted-1"]').classes(),
    ).not.toContain('highlighted')
    expect(api.launchLease).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('rejects an old owner response and never focuses a foreign lease', async () => {
    let resolveOld!: (page: WorkspaceLeasePage) => void
    const firstPage = new Promise<WorkspaceLeasePage>((resolve) => {
      resolveOld = resolve
    })
    const returnedPage = {
      items: [activeLease],
      offset: 0,
      limit: 20,
      total: 1,
    }
    const api = apiWith({
      listMyLeases: vi
        .fn()
        .mockReturnValueOnce(firstPage)
        .mockResolvedValueOnce(returnedPage),
    })
    const wrapper = mount(MySessions, {
      attachTo: document.body,
      props: { api, user: operator, initialLeaseId: activeLease.id },
    })
    await wrapper.setProps({ user: { ...operator, id: 'new-owner-redacted' } })
    resolveOld(returnedPage)
    await flushPromises()
    expect(wrapper.text()).toContain('未在当前会话中读到该租约')
    expect(wrapper.text()).not.toContain(activeLease.hospital_name)
    expect(wrapper.find('[data-lease-id]').exists()).toBe(false)
    expect(api.launchLease).not.toHaveBeenCalled()
    wrapper.unmount()
  })
})
