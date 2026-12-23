import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import type { AdminPlatformApi, AdminWorkspaceLeasePage } from '@/api/admin'
import { ApiError } from '@/api/platform'
import type { FileTransferSettings, HospitalPage, LocalUser, PlatformApi } from '@/api/platform'
import { formatApiDateTime } from '@/dateTime'

import AdminDashboard from './AdminDashboard.vue'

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

const summary = {
  workspace_total: 1,
  available_count: 0,
  occupied_count: 1,
  maintenance_count: 0,
  offline_count: 0,
  error_count: 0,
  abnormal_count: 0,
  snapshot_stale_count: 0,
  active_lease_count: 1,
}
const lease = {
  lease_id: 'lease-redacted',
  workspace_instance_id: 'workspace-redacted',
  remote_environment_id: 'environment-redacted',
  hospital_id: 'hospital-redacted',
  user_id: 'operator-redacted',
  user_name: '脱敏运维',
  hospital_name: '脱敏医院',
  remote_environment_name: '脱敏环境',
  vm_name: '脱敏工作空间',
  status: 'IN_USE' as const,
  started_at: '2026-08-11T00:00:00Z',
  expected_end_at: '2026-08-11T04:00:00Z',
  last_activity_at: '2026-08-11T00:10:00Z',
  released_at: null,
  occupied_seconds: 60,
  current_occupancy: true,
  consistency: 'CONSISTENT' as const,
  proxmox: {
    state: 'FRESH' as const,
    status: 'RUNNING',
    last_synced_at: '2026-08-11T00:10:00',
    last_error_at: null,
    error_code: null,
  },
}
const oldLeaseId = 'aaaaaaaa-1111-2222-3333-444444444444'
const currentLeaseId = 'bbbbbbbb-1111-2222-3333-444444444444'
const readOnlyRecovery = {
  lease_status: 'RELEASING' as const,
  release_delivery_status: 'FAILED' as const,
  blocker_reason: 'REVOKE_DEAD_LETTER' as const,
  required_count: 1,
  succeeded_count: 0,
  pending_count: 0,
  failed_count: 1,
  rearmed_count: 0,
  idempotent_replay: false,
}

type DashboardApi = AdminPlatformApi &
  Pick<PlatformApi, 'listHospitals' | 'listLocalUsers'>

function apiWith(overrides: Partial<DashboardApi> = {}): DashboardApi {
  return {
    getAdminWorkspaceSummary: vi.fn().mockResolvedValue(summary),
    listAdminWorkspaceLeases: vi.fn().mockResolvedValue({
      items: [lease],
      offset: 0,
      limit: 100,
      total: 1,
    }),
    listAdminAuditLogs: vi.fn(),
    forceReleaseLease: vi.fn().mockResolvedValue({}),
    listHospitals: vi.fn().mockResolvedValue({
      items: [
        {
          id: 'hospital-redacted',
          external_hospital_id: 'external-redacted',
          feishu_record_id: null,
          name: '脱敏医院',
          source_status: 'ACTIVE',
          enabled: true,
          remote_status: 'ENABLED',
          source_updated_at: null,
          last_synced_at: null,
        },
      ],
      offset: 0,
      limit: 100,
      total: 1,
    } satisfies HospitalPage),
    listLocalUsers: vi.fn().mockResolvedValue([
      {
        id: 'operator-redacted',
        username: 'operator-redacted',
        name: '脱敏运维',
        role: 'OPERATOR',
        status: 'ACTIVE',
        password_change_required: false,
        failed_attempts: 0,
        locked_until: null,
      } satisfies LocalUser,
    ]),
    ...overrides,
  }
}

describe('AdminDashboard', () => {
  beforeEach(() => {
    window.history.replaceState({}, '', '/admin/workspaces')
  })

  it('confirms the exact guest and preserves the owner lease when revoking collaboration', async () => {
    const guest = { collaboration_id: 'invitation-a', display_name: '受邀研发' }
    const removeCollaborationGuest = vi.fn().mockResolvedValue({ removed: true })
    const api = apiWith({
      listAdminWorkspaceLeases: vi.fn()
        .mockResolvedValueOnce({ items: [{ ...lease, collaboration_guest: guest }], total: 1, offset: 0, limit: 20 })
        .mockResolvedValue({ items: [lease], total: 1, offset: 0, limit: 20 }),
      removeCollaborationGuest,
    })
    const prototype = HTMLDialogElement.prototype
    const show = Object.getOwnPropertyDescriptor(prototype, 'showModal')
    const close = Object.getOwnPropertyDescriptor(prototype, 'close')
    Object.defineProperties(prototype, {
      showModal: { configurable: true, value(this: HTMLDialogElement) { this.open = true } },
      close: { configurable: true, value(this: HTMLDialogElement) { this.open = false } },
    })
    const wrapper = mount(AdminDashboard, { props: { api, user: admin } })
    try {
      await flushPromises()
      const selector = '[data-testid="remove-collaboration-guest"]'
      expect(wrapper.text()).toContain('临时协作 · 受邀研发')
      await wrapper.get(selector).trigger('click')
      await flushPromises()
      expect(wrapper.get('dialog').text()).toContain('「脱敏运维」的租约将保留')
      await wrapper.get('dialog .secondary-button').trigger('click')
      expect(removeCollaborationGuest).not.toHaveBeenCalled()
      await wrapper.get(selector).trigger('click')
      await flushPromises()
      await wrapper.get('dialog .primary-button').trigger('click')
      await flushPromises()
      expect(removeCollaborationGuest).toHaveBeenCalledExactlyOnceWith(lease.lease_id, guest.collaboration_id)
      expect(api.forceReleaseLease).not.toHaveBeenCalled()
      expect(wrapper.find(selector).exists()).toBe(false)
      expect(wrapper.text()).toContain('已撤销本次协作权限')
    } finally {
      wrapper.unmount()
      if (show) Object.defineProperty(prototype, 'showModal', show)
      else Reflect.deleteProperty(prototype, 'showModal')
      if (close) Object.defineProperty(prototype, 'close', close)
      else Reflect.deleteProperty(prototype, 'close')
    }
  })

  it('loads the link’s exact lease and read-only release diagnosis without retaining a superseded result', async () => {
    let finishOldRecovery!: (value: typeof readOnlyRecovery) => void
    const listAdminWorkspaceLeases = vi.fn().mockImplementation(({ lease_id: id }) =>
      Promise.resolve({
        items: id ? [{ ...lease, lease_id: id, status: 'RELEASING' }] : [{ ...lease, lease_id: currentLeaseId }],
        offset: 0,
        limit: id ? 1 : 20,
        total: 1,
      }),
    )
    const getReleaseRecovery = vi.fn()
      .mockImplementationOnce(() => new Promise((resolve) => { finishOldRecovery = resolve }))
      .mockResolvedValueOnce({
        ...readOnlyRecovery,
        release_delivery_status: 'WAITING_FOR_DISCONNECT',
        blocker_reason: 'ACTIVE_SESSION',
        failed_count: 0,
      })
    const forceReleaseLease = vi.fn()
    const retryReleaseRecovery = vi.fn()
    const wrapper = mount(AdminDashboard, {
      attachTo: document.body,
      props: {
        api: apiWith({ listAdminWorkspaceLeases, getReleaseRecovery, forceReleaseLease, retryReleaseRecovery }),
        user: admin,
        initialLeaseId: oldLeaseId,
      },
    })
    await flushPromises()
    expect(document.activeElement).toBe(wrapper.get('#lease-lookup-title').element)
    expect(getReleaseRecovery).toHaveBeenCalledExactlyOnceWith(oldLeaseId)

    await wrapper.setProps({ initialLeaseId: currentLeaseId })
    await flushPromises()
    finishOldRecovery(readOnlyRecovery)
    await flushPromises()

    expect(listAdminWorkspaceLeases).toHaveBeenCalledWith({
      lease_id: currentLeaseId, current_only: false, offset: 0, limit: 1,
    })
    expect(getReleaseRecovery.mock.calls).toEqual([[oldLeaseId], [currentLeaseId]])
    const result = wrapper.get('[data-testid="lease-lookup-result"]')
    expect(result.text()).toContain(currentLeaseId)
    expect(result.text()).not.toContain(oldLeaseId)
    expect(result.text()).not.toContain('当前占用列表未显示此租约')
    expect(wrapper.get('[data-testid="located-lease-feedback"]').text()).toBe('已定位此租约')
    expect(result.get('[data-testid="lease-lookup-diagnosis-result"]').text())
      .toContain('等待远程桌面断开')
    expect(result.text()).not.toContain('撤销失败')
    expect(forceReleaseLease).not.toHaveBeenCalled()
    expect(retryReleaseRecovery).not.toHaveBeenCalled()

    await wrapper.setProps({ initialLeaseId: undefined })
    expect(wrapper.find('[data-testid="lease-lookup-result"]').exists()).toBe(false)
    wrapper.unmount()
  })

  it('focuses the existing transfer settings when opening the transfer link', async () => {
    const updateFileTransferSettings = vi.fn()
    const getFileTransferSettings = vi.fn().mockResolvedValue({
      kill_switch_enabled: true,
      state_version: 1,
      state_available: true,
      updated_by: null,
      updated_by_name: '系统',
      updated_at: null,
      active_transfer_count: 0,
    })
    const wrapper = mount(AdminDashboard, {
      attachTo: document.body,
      props: {
        api: apiWith({ getFileTransferSettings, updateFileTransferSettings }),
        user: admin,
        showTransferSettings: true,
      },
    })
    await flushPromises()

    const panel = wrapper.get('[data-testid="file-transfer-settings"]')
    expect(panel.text()).toContain('已停止传输')
    expect(document.activeElement).toBe(panel.get('h2').element)
    expect(updateFileTransferSettings).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('locates an old lease independently of the current list and offers read-only diagnostics and exact auditing', async () => {
    const historical = {
      ...lease,
      lease_id: oldLeaseId,
      status: 'RELEASED' as const,
      current_occupancy: false,
      released_at: '2026-08-12T00:00:00Z',
    }
    const current = { ...lease, lease_id: currentLeaseId }
    const listAdminWorkspaceLeases = vi
      .fn()
      .mockResolvedValueOnce({ items: [current], offset: 0, limit: 20, total: 1 })
      .mockResolvedValueOnce({ items: [historical], offset: 0, limit: 1, total: 1 })
    const getReleaseRecovery = vi.fn().mockResolvedValue(readOnlyRecovery)
    const retryReleaseRecovery = vi.fn()
    const wrapper = mount(AdminDashboard, {
      props: {
        api: apiWith({
          listAdminWorkspaceLeases,
          getReleaseRecovery,
          retryReleaseRecovery,
        }),
        user: admin,
      },
    })
    await flushPromises()
    await wrapper
      .get('[data-testid="lease-lookup-input"]')
      .setValue(`  ${oldLeaseId.toUpperCase()}  `)
    await wrapper.get('[data-testid="lease-lookup-form"]').trigger('submit')
    await flushPromises()

    expect(listAdminWorkspaceLeases.mock.calls).toEqual([
      [{ current_only: true, offset: 0, limit: 20 }],
      [{ lease_id: oldLeaseId, current_only: false, offset: 0, limit: 1 }],
    ])
    const result = wrapper.get('[data-testid="lease-lookup-result"]')
    expect(result.text()).toContain(oldLeaseId)
    expect(result.text()).toContain('已释放')
    expect(result.text()).not.toContain(currentLeaseId)
    expect(result.text()).toContain('当前占用列表未显示此租约')
    expect(wrapper.find('[data-testid="located-lease-feedback"]').exists()).toBe(false)

    await result.get('[data-testid="lease-lookup-diagnosis"]').trigger('click')
    await flushPromises()
    expect(getReleaseRecovery).toHaveBeenCalledExactlyOnceWith(oldLeaseId)
    expect(result.get('[data-testid="lease-lookup-diagnosis-result"]').text()).toContain(
      '撤销失败',
    )
    expect(result.find('[data-testid="release-recovery-retry"]').exists()).toBe(false)
    expect(retryReleaseRecovery).not.toHaveBeenCalled()

    await result.get('[data-testid="lease-lookup-audit"]').trigger('click')
    expect(window.location.pathname).toBe('/admin/audit')
    expect(Object.fromEntries(new URLSearchParams(window.location.search))).toEqual({
      object_type: 'WORKSPACE_LEASE',
      object_id: oldLeaseId,
    })
    expect(wrapper.find('[data-testid="lease-lookup-result"]').exists()).toBe(false)
    expect(listAdminWorkspaceLeases).toHaveBeenCalledTimes(2)
    wrapper.unmount()
  })

  it('fails closed on invalid, missing, mismatched, denied and failed exact queries', async () => {
    const listAdminWorkspaceLeases = vi
      .fn()
      .mockResolvedValueOnce({ items: [lease], offset: 0, limit: 20, total: 1 })
      .mockResolvedValueOnce({ items: [], offset: 0, limit: 1, total: 0 })
      .mockResolvedValueOnce({
        items: [{ ...lease, lease_id: currentLeaseId }],
        offset: 0,
        limit: 1,
        total: 1,
      })
      .mockRejectedValueOnce(new ApiError(403, 'FORBIDDEN', 'private backend text'))
      .mockRejectedValueOnce(new Error('private backend text'))
    const wrapper = mount(AdminDashboard, {
      props: { api: apiWith({ listAdminWorkspaceLeases }), user: admin },
    })
    await flushPromises()
    const form = wrapper.get('[data-testid="lease-lookup-form"]')
    const input = form.get('input')
    await form.trigger('submit')
    await input.setValue('not-an-id')
    await form.trigger('submit')
    expect(wrapper.text()).toContain('请输入有效的租约 UUID。')
    expect(listAdminWorkspaceLeases).toHaveBeenCalledTimes(1)

    await input.setValue(oldLeaseId)
    for (const message of [
      '未找到该租约。',
      '查询结果与租约编号不一致，请重新查询。',
      '当前账号无权执行此操作。',
      '租约查询失败，请重试。',
    ]) {
      await form.trigger('submit')
      await flushPromises()
      expect(wrapper.text()).toContain(message)
      expect(wrapper.text()).not.toContain('private backend text')
      expect(wrapper.find('[data-testid="lease-lookup-result"]').exists()).toBe(false)
    }
    expect(listAdminWorkspaceLeases.mock.calls.slice(1)).toEqual(
      Array.from({ length: 4 }, () => [
        { lease_id: oldLeaseId, current_only: false, offset: 0, limit: 1 },
      ]),
    )
    wrapper.unmount()
  })

  it('drops delayed exact results and recovery data after editing the ID or changing administrator', async () => {
    let finishOldLookup!: (page: AdminWorkspaceLeasePage) => void
    let finishRecovery!: (recovery: typeof readOnlyRecovery) => void
    const listAdminWorkspaceLeases = vi
      .fn()
      .mockResolvedValueOnce({ items: [lease], offset: 0, limit: 20, total: 1 })
      .mockReturnValueOnce(new Promise((resolve) => (finishOldLookup = resolve)))
      .mockResolvedValueOnce({
        items: [{ ...lease, lease_id: currentLeaseId }],
        offset: 0,
        limit: 1,
        total: 1,
      })
    const getReleaseRecovery = vi
      .fn()
      .mockReturnValueOnce(new Promise((resolve) => (finishRecovery = resolve)))
    const wrapper = mount(AdminDashboard, {
      props: { api: apiWith({ listAdminWorkspaceLeases, getReleaseRecovery }), user: admin },
    })
    await flushPromises()
    const input = wrapper.get('[data-testid="lease-lookup-input"]')
    const form = wrapper.get('[data-testid="lease-lookup-form"]')
    await input.setValue(oldLeaseId)
    await form.trigger('submit')
    await input.setValue(currentLeaseId)
    await form.trigger('submit')
    await flushPromises()
    finishOldLookup({
      items: [{ ...lease, lease_id: oldLeaseId }],
      offset: 0,
      limit: 1,
      total: 1,
    })
    await flushPromises()

    const result = wrapper.get('[data-testid="lease-lookup-result"]')
    expect(result.text()).toContain(currentLeaseId)
    expect(result.text()).not.toContain(oldLeaseId)
    await result.get('[data-testid="lease-lookup-diagnosis"]').trigger('click')
    expect(getReleaseRecovery).toHaveBeenCalledExactlyOnceWith(currentLeaseId)
    await wrapper.setProps({ user: { ...admin, id: 'another-admin' } })
    finishRecovery(readOnlyRecovery)
    await flushPromises()
    expect(wrapper.find('[data-testid="lease-lookup-result"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="lease-lookup-diagnosis-result"]').exists()).toBe(false)
    wrapper.unmount()
  })

  it('renders administrator lease filters for hospital, user, and date range', async () => {
    const wrapper = mount(AdminDashboard, {
      props: { api: apiWith(), user: admin },
    })
    await flushPromises()

    expect(
      wrapper.get('[data-testid="dashboard-filter-form"]').element,
    ).toBeDefined()
    expect(
      wrapper.get('[data-testid="dashboard-hospital-filter"]').element,
    ).toBeDefined()
    expect(
      wrapper.get('[data-testid="dashboard-user-filter"]').element,
    ).toBeDefined()
    expect(
      wrapper.get('[data-testid="dashboard-started-from"]').element,
    ).toBeDefined()
    expect(
      wrapper.get('[data-testid="dashboard-started-to"]').element,
    ).toBeDefined()
  })

  it('shows the redacted last editor for the file-transfer kill switch', async () => {
    const api = apiWith({
      getFileTransferSettings: vi.fn().mockResolvedValue({
        kill_switch_enabled: false,
        state_version: 7,
        state_available: true,
        updated_by: 'admin-redacted',
        updated_by_name: '脱敏管理员',
        updated_at: '2026-09-01T00:00:00Z',
        active_transfer_count: 0,
        freshness: {
          state: 'FRESH',
          last_successful_refresh_at: '2026-09-01T00:00:00Z',
          age_seconds: 0,
          max_age_seconds: 900,
        },
      }),
    })
    const wrapper = mount(AdminDashboard, { props: { api, user: admin } })
    await flushPromises()

    const panel = wrapper.get('[data-testid="file-transfer-settings"]')
    expect(panel.text()).toContain('最后修改：脱敏管理员')
    expect(panel.text()).toContain('2026年9月1日')
  })

  it('discards an old administrator transfer-settings write after the view owner changes', async () => {
    const state: FileTransferSettings = {
      kill_switch_enabled: true,
      state_version: 7,
      state_available: true,
      updated_by: admin.id,
      updated_by_name: '原视图管理员',
      updated_at: '2026-09-01T00:00:00Z',
      active_transfer_count: 0,
      freshness: {
        server_time: '2026-09-01T00:00:00Z',
        data_updated_at: '2026-09-01T00:00:00Z',
        last_successful_refresh_at: '2026-09-01T00:00:00Z',
      },
    }
    let finishOldWrite!: (settings: FileTransferSettings) => void
    const oldWrite = vi.fn(() => new Promise<FileTransferSettings>((resolve) => { finishOldWrite = resolve }))
    const api = apiWith({ getFileTransferSettings: vi.fn().mockResolvedValue(state), updateFileTransferSettings: oldWrite })
    const wrapper = mount(AdminDashboard, { props: { api, user: admin, showTransferSettings: true } })
    await flushPromises()
    const panel = wrapper.get('[data-testid="file-transfer-settings"]')
    const suspendButton = panel.findAll('button').find((button) => button.text() === '关闭紧急开关')!
    await suspendButton.trigger('click')
    expect(oldWrite).toHaveBeenCalledWith({ kill_switch_enabled: false })

    const current = { ...state, state_version: 9, updated_by: 'admin-next', updated_by_name: '当前视图管理员' }
    await wrapper.setProps({
      api: apiWith({ getFileTransferSettings: vi.fn().mockResolvedValue(current) }),
      user: { ...admin, id: 'admin-next' },
    })
    await flushPromises()
    finishOldWrite({ ...state, state_version: 8, kill_switch_enabled: false })
    await flushPromises()
    expect(panel.text()).toContain('当前视图管理员')
    expect(panel.text()).not.toContain('原视图管理员')
    expect(panel.text()).toContain('已停止传输')
    wrapper.unmount()
  })

  it('requires a fresh transfer-settings confirmation if the view starts rereading it', async () => {
    const state: FileTransferSettings = {
      kill_switch_enabled: false,
      state_version: 1,
      state_available: true,
      updated_by: admin.id,
      updated_by_name: admin.name,
      updated_at: null,
      active_transfer_count: 0,
      freshness: {
        server_time: '2026-09-01T00:00:00Z',
        data_updated_at: null,
        last_successful_refresh_at: '2026-09-01T00:00:00Z',
      },
    }
    let finishRead!: (settings: FileTransferSettings) => void
    const getFileTransferSettings = vi.fn().mockResolvedValueOnce(state).mockImplementationOnce(
      () => new Promise<FileTransferSettings>((resolve) => { finishRead = resolve }),
    )
    const updateFileTransferSettings = vi.fn().mockResolvedValue({ ...state, kill_switch_enabled: true })
    let finishConfirm!: (accepted: boolean) => void
    const confirm = vi.fn(() => new Promise<boolean>((resolve) => { finishConfirm = resolve }))
    const api = apiWith({ getFileTransferSettings, updateFileTransferSettings })
    const wrapper = mount(AdminDashboard, {
      props: { api, user: admin },
      global: { stubs: { DangerConfirmDialog: { template: '<span />', methods: { confirm, cancel: vi.fn() } } } },
    })
    await flushPromises()
    await wrapper.get('[aria-controls="dashboard-transfer-settings"]').trigger('click')
    const panel = wrapper.get('[data-testid="file-transfer-settings"]')
    await panel.findAll('button').find((button) => button.text() === '开启紧急开关')!.trigger('click')
    expect(confirm).toHaveBeenCalledTimes(1)

    await wrapper.setProps({ showTransferSettings: true })
    expect(getFileTransferSettings).toHaveBeenCalledTimes(2)
    finishConfirm(true)
    await flushPromises()
    expect(updateFileTransferSettings).not.toHaveBeenCalled()
    expect(panel.text()).toContain('请核对后重新确认')
    finishRead(state)
    await flushPromises()
    wrapper.unmount()
  })

  it('sends readable filter selections as controlled query parameters and resets pagination', async () => {
    const listAdminWorkspaceLeases = vi
      .fn()
      .mockResolvedValue({ items: [lease], offset: 0, limit: 20, total: 1 })
    const api = apiWith({ listAdminWorkspaceLeases })
    const wrapper = mount(AdminDashboard, { props: { api, user: admin } })
    await flushPromises()

    await wrapper
      .get('[data-testid="dashboard-hospital-filter"]')
      .setValue('hospital-redacted')
    await wrapper
      .get('[data-testid="dashboard-user-filter"]')
      .setValue('operator-redacted')
    await wrapper
      .get('[data-testid="dashboard-started-from"]')
      .setValue('2026-08-11T08:00')
    await wrapper
      .get('[data-testid="dashboard-started-to"]')
      .setValue('2026-08-11T12:00')
    await wrapper.get('[data-testid="dashboard-filter-form"]').trigger('submit')
    await flushPromises()

    expect(listAdminWorkspaceLeases).toHaveBeenLastCalledWith({
      current_only: true,
      hospital_id: 'hospital-redacted',
      user_id: 'operator-redacted',
      started_from: '2026-08-11T00:00:00.000Z',
      started_to: '2026-08-11T04:00:00.000Z',
      offset: 0,
      limit: 20,
    })
    expect(window.location.search).toContain('hospital_id=hospital-redacted')
    expect(window.location.search).toContain('user_id=operator-redacted')
    expect(window.location.search).not.toContain('offset')
  })

  it('rejects an inverted date range without requesting the lease page', async () => {
    const listAdminWorkspaceLeases = vi
      .fn()
      .mockResolvedValue({ items: [lease], offset: 0, limit: 20, total: 1 })
    const api = apiWith({ listAdminWorkspaceLeases })
    const wrapper = mount(AdminDashboard, { props: { api, user: admin } })
    await flushPromises()
    const initialCalls = listAdminWorkspaceLeases.mock.calls.length

    await wrapper
      .get('[data-testid="dashboard-started-from"]')
      .setValue('2026-08-11T12:00')
    await wrapper
      .get('[data-testid="dashboard-started-to"]')
      .setValue('2026-08-11T08:00')
    await wrapper.get('[data-testid="dashboard-filter-form"]').trigger('submit')

    expect(wrapper.text()).toContain('结束时间不能早于开始时间')
    expect(listAdminWorkspaceLeases).toHaveBeenCalledTimes(initialCalls)
  })

  it('restores filters and due-time sort from URL and carries them to the next page', async () => {
    window.history.replaceState(
      {},
      '',
      '/admin/workspaces?hospital_id=hospital-redacted&user_id=operator-redacted&sort=due_asc&offset=0',
    )
    const listAdminWorkspaceLeases = vi
      .fn()
      .mockResolvedValueOnce({
        items: [lease],
        offset: 0,
        limit: 20,
        total: 21,
      })
      .mockResolvedValueOnce({
        items: [{ ...lease, lease_id: 'lease-page-2' }],
        offset: 20,
        limit: 20,
        total: 21,
      })
    const api = apiWith({ listAdminWorkspaceLeases })
    const wrapper = mount(AdminDashboard, { props: { api, user: admin } })
    await flushPromises()

    expect(
      (
        wrapper.get('[data-testid="dashboard-hospital-filter"]')
          .element as HTMLSelectElement
      ).value,
    ).toBe('hospital-redacted')
    expect(
      (
        wrapper.get('[data-testid="dashboard-user-filter"]')
          .element as HTMLSelectElement
      ).value,
    ).toBe('operator-redacted')
    expect(wrapper.get('[data-testid="dashboard-sort"]').element).toHaveProperty('value', 'due_asc')
    await wrapper.get('[data-testid="dashboard-sort"]').setValue('due_desc')
    await wrapper
      .findAll('button')
      .find((button) => button.text() === '下一页')!
      .trigger('click')
    await flushPromises()

    expect(window.location.search).toContain('hospital_id=hospital-redacted')
    expect(window.location.search).toContain('user_id=operator-redacted')
    expect(window.location.search).toContain('offset=20')
    expect(window.location.search).toContain('sort=due_asc')
    expect(listAdminWorkspaceLeases).toHaveBeenLastCalledWith({
      current_only: true,
      hospital_id: 'hospital-redacted',
      user_id: 'operator-redacted',
      sort: 'due_asc',
      offset: 20,
      limit: 20,
    })
  })

  it('drops URL filter IDs that are not controlled options before querying', async () => {
    window.history.replaceState(
      {},
      '',
      '/admin/workspaces?hospital_id=not-an-option&user_id=not-an-option',
    )
    const listAdminWorkspaceLeases = vi
      .fn()
      .mockResolvedValue({ items: [lease], offset: 0, limit: 20, total: 1 })
    const api = apiWith({ listAdminWorkspaceLeases })
    const wrapper = mount(AdminDashboard, { props: { api, user: admin } })
    await flushPromises()

    expect(listAdminWorkspaceLeases).toHaveBeenLastCalledWith({
      current_only: true,
      offset: 0,
      limit: 20,
    })
    expect(window.location.search).toBe('')
    expect(
      (
        wrapper.get('[data-testid="dashboard-hospital-filter"]')
          .element as HTMLSelectElement
      ).value,
    ).toBe('')
  })

  it('revalidates filter IDs after a popstate URL change', async () => {
    const listAdminWorkspaceLeases = vi
      .fn()
      .mockResolvedValue({ items: [lease], offset: 0, limit: 20, total: 1 })
    const api = apiWith({ listAdminWorkspaceLeases })
    const wrapper = mount(AdminDashboard, { props: { api, user: admin } })
    await flushPromises()
    listAdminWorkspaceLeases.mockClear()

    window.history.pushState(
      {},
      '',
      '/admin/workspaces?hospital_id=not-an-option&user_id=not-an-option',
    )
    window.dispatchEvent(new PopStateEvent('popstate'))
    await flushPromises()

    expect(listAdminWorkspaceLeases).toHaveBeenCalledWith({
      current_only: true,
      offset: 0,
      limit: 20,
    })
    expect(window.location.search).toBe('')
    wrapper.unmount()
  })

  it('clears an inverted date range from a popstate URL before querying', async () => {
    const listAdminWorkspaceLeases = vi
      .fn()
      .mockResolvedValue({ items: [lease], offset: 0, limit: 20, total: 1 })
    const api = apiWith({ listAdminWorkspaceLeases })
    const wrapper = mount(AdminDashboard, { props: { api, user: admin } })
    await flushPromises()
    listAdminWorkspaceLeases.mockClear()

    window.history.pushState(
      {},
      '',
      '/admin/workspaces?started_from=2026-08-11T12%3A00&started_to=2026-08-11T08%3A00',
    )
    window.dispatchEvent(new PopStateEvent('popstate'))
    await flushPromises()

    expect(listAdminWorkspaceLeases).toHaveBeenCalledWith({
      current_only: true,
      offset: 0,
      limit: 20,
    })
    expect(window.location.search).toBe('')
    expect(wrapper.text()).toContain('URL 日期范围无效，已清除时间筛选')
    wrapper.unmount()
  })

  it('clears a one-sided invalid date from a popstate URL before querying', async () => {
    const listAdminWorkspaceLeases = vi
      .fn()
      .mockResolvedValue({ items: [lease], offset: 0, limit: 20, total: 1 })
    const api = apiWith({ listAdminWorkspaceLeases })
    const wrapper = mount(AdminDashboard, { props: { api, user: admin } })
    await flushPromises()
    listAdminWorkspaceLeases.mockClear()

    window.history.pushState(
      {},
      '',
      '/admin/workspaces?started_from=not-a-date',
    )
    window.dispatchEvent(new PopStateEvent('popstate'))
    await flushPromises()

    expect(listAdminWorkspaceLeases).toHaveBeenCalledWith({
      current_only: true,
      offset: 0,
      limit: 20,
    })
    expect(window.location.search).toBe('')
    expect(wrapper.text()).toContain('URL 时间筛选格式无效')
    wrapper.unmount()
  })

  it('clears dashboard filters and returns to the first unfiltered page', async () => {
    const listAdminWorkspaceLeases = vi
      .fn()
      .mockResolvedValue({ items: [lease], offset: 0, limit: 20, total: 1 })
    const api = apiWith({ listAdminWorkspaceLeases })
    const wrapper = mount(AdminDashboard, { props: { api, user: admin } })
    await flushPromises()

    await wrapper
      .get('[data-testid="dashboard-hospital-filter"]')
      .setValue('hospital-redacted')
    await wrapper
      .get('[data-testid="dashboard-user-filter"]')
      .setValue('operator-redacted')
    await wrapper.get('[data-testid="dashboard-filter-form"]').trigger('submit')
    await flushPromises()
    await wrapper
      .findAll('button')
      .find((button) => button.text() === '清空')!
      .trigger('click')
    await flushPromises()

    expect(window.location.search).toBe('')
    expect(listAdminWorkspaceLeases).toHaveBeenLastCalledWith({
      current_only: true,
      offset: 0,
      limit: 20,
    })
  })

  it('loads summary and current leases for an administrator', async () => {
    const api = apiWith()
    const wrapper = mount(AdminDashboard, { props: { api, user: admin } })
    await flushPromises()
    expect(wrapper.text()).toContain('会话与占用')
    expect(wrapper.text()).toContain('脱敏医院')
    expect(wrapper.text()).toContain('时间格式异常')
    expect(wrapper.text()).toContain('开始时间')
    expect(wrapper.text()).toContain('预计结束')
    expect(wrapper.text()).toContain('最后活动')
    expect(wrapper.text()).toContain('使用中')
    expect(wrapper.find('.status-code').text()).toBe('IN_USE')
    expect(api.listAdminWorkspaceLeases).toHaveBeenCalledWith({
      current_only: true,
      offset: 0,
      limit: 20,
    })
  })

  it('shows the summary before the active list and opens the release section', async () => {
    const api = apiWith({
      listAdminWorkspaceLeases: vi.fn().mockResolvedValue({
        items: [
          { ...lease, status: 'DISCONNECTED' },
          { ...lease, lease_id: 'releasing-ref', status: 'RELEASING' },
        ],
        offset: 0,
        limit: 20,
        total: 2,
      }),
    })
    const wrapper = mount(AdminDashboard, { props: { api, user: admin } })
    await flushPromises()
    const active = wrapper.get('[aria-labelledby="active-lease-title"]')
    expect(active.text()).toContain('已断开，仍占用')
    expect(active.text()).toContain('释放中')
    expect(active.text()).toContain('预计结束')
    expect(wrapper.text().indexOf('工作空间总数')).toBeLessThan(wrapper.text().indexOf('当前占用'))
    await active.get('[data-testid="dashboard-release-issues"]').trigger('click')
    expect(window.location.pathname + window.location.search).toBe('/admin/ops-health?section=release')
    wrapper.unmount()
  })

  it('uses server pagination for current leases instead of a hidden fixed page', async () => {
    const secondLease = { ...lease, lease_id: 'lease-redacted-2' }
    const listAdminWorkspaceLeases = vi
      .fn()
      .mockResolvedValueOnce({
        items: [lease],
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
    const api = apiWith({ listAdminWorkspaceLeases })
    const wrapper = mount(AdminDashboard, { props: { api, user: admin } })
    await flushPromises()
    expect(wrapper.text()).toContain('共 21 条')
    const next = wrapper
      .findAll('button')
      .find((button) => button.text() === '下一页')
    expect(next).toBeDefined()
    await next!.trigger('click')
    await flushPromises()
    expect(listAdminWorkspaceLeases).toHaveBeenLastCalledWith({
      current_only: true,
      offset: 20,
      limit: 20,
    })
    expect(wrapper.findAll('tbody tr')).toHaveLength(1)
  })

  it('prevents duplicate dashboard pagination requests while loading', async () => {
    const secondPage: AdminWorkspaceLeasePage = {
      items: [
        {
          ...lease,
          lease_id: 'lease-redacted-2',
          hospital_name: '第二页医院',
        },
      ],
      offset: 20,
      limit: 20,
      total: 21,
    }
    let resolvePage: (value: AdminWorkspaceLeasePage) => void = () => undefined
    const pendingPage = new Promise<AdminWorkspaceLeasePage>((resolve) => {
      resolvePage = resolve
    })
    const listAdminWorkspaceLeases = vi
      .fn()
      .mockResolvedValueOnce({
        items: [lease],
        offset: 0,
        limit: 20,
        total: 21,
      })
      .mockReturnValueOnce(pendingPage)
    const api = apiWith({ listAdminWorkspaceLeases })
    const wrapper = mount(AdminDashboard, { props: { api, user: admin } })
    await flushPromises()

    const next = wrapper
      .findAll('button')
      .find((button) => button.text() === '下一页')!
    await next.trigger('click')
    await flushPromises()
    await next.trigger('click')

    expect(listAdminWorkspaceLeases).toHaveBeenCalledTimes(2)
    expect(next.attributes('disabled')).toBeDefined()

    resolvePage(secondPage)
    await flushPromises()
    expect(wrapper.text()).toContain('第二页医院')
    expect(
      wrapper
        .findAll('button')
        .find((button) => button.text() === '下一页')
        ?.attributes('disabled'),
    ).toBeDefined()
  })

  it('prevents duplicate dashboard refresh requests while loading', async () => {
    let resolveSummary: (value: typeof summary) => void = () => undefined
    const pendingSummary = new Promise<typeof summary>((resolve) => {
      resolveSummary = resolve
    })
    const getAdminWorkspaceSummary = vi
      .fn()
      .mockResolvedValueOnce(summary)
      .mockReturnValueOnce(pendingSummary)
    const api = apiWith({ getAdminWorkspaceSummary })
    const wrapper = mount(AdminDashboard, { props: { api, user: admin } })
    await flushPromises()

    const refresh = wrapper
      .findAll('button')
      .find((button) => button.text() === '刷新')!
    await refresh.trigger('click')
    await flushPromises()
    await refresh.trigger('click')

    expect(getAdminWorkspaceSummary).toHaveBeenCalledTimes(2)
    expect(refresh.attributes('disabled')).toBeDefined()

    resolveSummary(summary)
    await flushPromises()
    expect(
      wrapper
        .findAll('button')
        .find((button) => button.text() === '刷新')
        ?.attributes('disabled'),
    ).toBeUndefined()
  })

  it.each([true, false])('requires reason and confirmation and locates feedback after force release (row remains: %s)', async (rowRemains) => {
    const api = apiWith({
      listAdminWorkspaceLeases: vi.fn()
        .mockResolvedValueOnce({ items: [lease], offset: 0, limit: 20, total: 1 })
        .mockResolvedValue({ items: rowRemains ? [lease] : [], offset: 0, limit: 20, total: Number(rowRemains) }),
    })
    const wrapper = mount(AdminDashboard, {
      attachTo: document.body,
      props: { api, user: admin },
    })
    await flushPromises()
    const releaseButton = wrapper
      .findAll('button')
      .find((button) => button.text() === '强制释放')
    await releaseButton?.trigger('click')
    const forceReleaseDialog = wrapper.get(
      '[aria-labelledby="force-release-title"]',
    )
    expect(forceReleaseDialog.attributes('role')).toBe('alertdialog')
    expect(forceReleaseDialog.get('.confirmation-target-name').text()).toContain(lease.remote_environment_name)
    expect(forceReleaseDialog.get('[type="submit"]').classes()).toEqual(expect.arrayContaining(['primary-button', 'danger-button']))
    expect(forceReleaseDialog.text()).toContain('状态：')
    expect(forceReleaseDialog.text()).toContain('使用中')
    expect(forceReleaseDialog.text()).toContain(`最后活动 ${formatApiDateTime(lease.last_activity_at)}`)
    expect(forceReleaseDialog.text()).not.toContain('IN_USE')
    expect(forceReleaseDialog.get('textarea').attributes('required')).toBeDefined()
    expect(forceReleaseDialog.get('[type="submit"]').attributes('disabled')).toBeDefined()
    await wrapper.get('.modal-card form').trigger('submit')
    expect(wrapper.text()).toContain('必须填写原因')
    await wrapper.get('textarea').setValue('脱敏测试原因')
    expect(forceReleaseDialog.get('[type="submit"]').attributes('disabled')).toBeDefined()
    await wrapper.get('input[type="checkbox"]').setValue(true)
    expect(forceReleaseDialog.get('[type="submit"]').attributes('disabled')).toBeUndefined()
    await wrapper.get('.modal-card form').trigger('submit')
    await flushPromises()
    expect(api.forceReleaseLease).toHaveBeenCalledWith('lease-redacted', {
      reason: '脱敏测试原因',
      confirmed: true,
    })
    expect(api.getAdminWorkspaceSummary).toHaveBeenCalledTimes(2)
    const notice = wrapper.get('[data-testid="lease-action-feedback"]')
    expect(notice.text()).toBe('工作空间已进入强制释放流程。')
    expect(notice.element.closest('tr') !== null).toBe(rowRemains)
    expect(document.activeElement).toBe(notice.element)
    wrapper.unmount()
  })

  it('blocks every force-release action while one request is pending', async () => {
    const secondLease = {
      ...lease,
      lease_id: 'lease-redacted-2',
      hospital_name: '第二家医院',
    }
    let resolveRelease: (value: unknown) => void = () => undefined
    const forceReleaseLease = vi.fn().mockImplementation(
      () =>
        new Promise<unknown>((resolve) => {
          resolveRelease = resolve
        }),
    )
    const api = apiWith({
      forceReleaseLease,
      listAdminWorkspaceLeases: vi.fn().mockResolvedValue({
        items: [lease, secondLease],
        offset: 0,
        limit: 20,
        total: 2,
      }),
    })
    const wrapper = mount(AdminDashboard, { props: { api, user: admin } })
    await flushPromises()

    const forceButtons = () =>
      wrapper
        .findAll('tbody .secondary-button')
        .filter((button) => button.text().includes('强制释放'))
    await forceButtons()[0]!.trigger('click')
    await wrapper.get('textarea').setValue('脱敏并发测试原因')
    await wrapper.get('input[type="checkbox"]').setValue(true)
    await wrapper.get('.modal-card form').trigger('submit')
    await flushPromises()

    expect(forceReleaseLease).toHaveBeenCalledOnce()
    expect(forceButtons()[1]!.attributes('disabled')).toBeDefined()
    await forceButtons()[1]!.trigger('click')
    expect(wrapper.findAll('.modal-card')).toHaveLength(1)
    expect(forceReleaseLease).toHaveBeenCalledOnce()

    resolveRelease({ status: 'RELEASED' })
    await flushPromises()
  })

  it('contains keyboard focus and restores it after cancelling the dialog', async () => {
    const wrapper = mount(AdminDashboard, {
      attachTo: document.body,
      props: { api: apiWith(), user: admin },
    })
    await flushPromises()
    const releaseButton = wrapper
      .findAll('button')
      .find((button) => button.text() === '强制释放')!
    ;(releaseButton.element as HTMLElement).focus()
    await releaseButton.trigger('click')
    await flushPromises()
    const textarea = wrapper.get('textarea')
    expect(document.activeElement).toBe(textarea.element)

    await textarea.trigger('keydown', { key: 'Tab', shiftKey: true })
    expect((document.activeElement as HTMLElement).textContent).toContain(
      '取消',
    )
    await wrapper.get('.modal-card').trigger('keydown', { key: 'Escape' })
    await flushPromises()

    expect(wrapper.find('.modal-card').exists()).toBe(false)
    expect(document.activeElement).toBe(releaseButton.element)
    wrapper.unmount()
  })

  it('does not call administrator APIs for an operator', async () => {
    const api = apiWith()
    const wrapper = mount(AdminDashboard, { props: { api, user: operator } })
    await flushPromises()
    expect(wrapper.text()).toContain('无权查看管理员看板')
    expect(wrapper.find('[data-testid="lease-lookup-form"]').exists()).toBe(false)
    expect(api.getAdminWorkspaceSummary).not.toHaveBeenCalled()
    expect(api.listAdminWorkspaceLeases).not.toHaveBeenCalled()
  })

  it('disables repeated force release while the lease is releasing', async () => {
    const releasing = {
      ...lease,
      status: 'RELEASING' as const,
      release_error_code: 'GUACAMOLE_DISCONNECT_PENDING',
    }
    const api = apiWith({
      listAdminWorkspaceLeases: vi.fn().mockResolvedValue({
        items: [releasing],
        offset: 0,
        limit: 20,
        total: 1,
      }),
    })
    const wrapper = mount(AdminDashboard, { props: { api, user: admin } })
    await flushPromises()

    const button = wrapper
      .findAll('button')
      .find((item) => item.text() === '释放处理中')
    expect(button?.attributes('disabled')).toBeDefined()
    expect(wrapper.text()).toContain('等待远程会话断开，请刷新。')
    expect(wrapper.find('.modal-card').exists()).toBe(false)
  })

  it('shows deidentified release diagnostics and retries only the current fence', async () => {
    const releasing = {
      ...lease,
      status: 'RELEASING' as const,
      release_error_code: 'GUACAMOLE_REVOKE_DEAD_LETTER',
    }
    const getReleaseRecovery = vi.fn().mockResolvedValue({
      lease_status: 'RELEASING',
      release_delivery_status: 'FAILED',
      blocker_reason: 'REVOKE_DEAD_LETTER',
      required_count: 1,
      succeeded_count: 0,
      pending_count: 0,
      failed_count: 1,
      rearmed_count: 0,
      idempotent_replay: false,
    })
    const retryReleaseRecovery = vi.fn().mockResolvedValue({
      lease_status: 'RELEASING',
      release_delivery_status: 'REVOKE_PENDING',
      blocker_reason: 'REVOKE_PENDING',
      required_count: 1,
      succeeded_count: 0,
      pending_count: 1,
      failed_count: 0,
      rearmed_count: 1,
      idempotent_replay: false,
    })
    const api = apiWith({
      listAdminWorkspaceLeases: vi.fn().mockResolvedValue({
        items: [releasing],
        offset: 0,
        limit: 20,
        total: 1,
      }),
      getReleaseRecovery,
      retryReleaseRecovery,
    })
    const wrapper = mount(AdminDashboard, { props: { api, user: admin } })
    await flushPromises()

    await wrapper.get('[data-testid="release-recovery-open"]').trigger('click')
    await flushPromises()
    expect(getReleaseRecovery).toHaveBeenCalledWith('lease-redacted')
    expect(wrapper.text()).toContain('撤销失败')
    expect(wrapper.text()).not.toContain('GUACAMOLE_REVOKE_DEAD_LETTER')

    await wrapper.get('[data-testid="release-recovery-retry"]').trigger('click')
    await flushPromises()
    expect(retryReleaseRecovery).toHaveBeenCalledWith(
      'lease-redacted',
      expect.objectContaining({ idempotency_key: expect.any(String) }),
    )
    expect(api.listAdminWorkspaceLeases).toHaveBeenCalledTimes(2)
    expect(wrapper.text()).toContain('重试已提交')
  })

  it('rechecks a pending collaboration without resending revoke or claiming release', async () => {
    const pending = {
      lease_status: 'RELEASING',
      release_delivery_status: 'WAITING_FOR_DISCONNECT',
      blocker_reason: 'COLLABORATION_CLOSE_PENDING',
      required_count: 1, succeeded_count: 1, failed_count: 0, pending_count: 0,
      rearmed_count: 0, idempotent_replay: false,
    }
    const api = apiWith({
      listAdminWorkspaceLeases: vi.fn().mockResolvedValue({
        items: [{ ...lease, status: 'RELEASING' }], total: 1, offset: 0, limit: 20,
      }),
      getReleaseRecovery: vi.fn().mockResolvedValue(pending),
      recheckReleaseRecovery: vi.fn().mockResolvedValueOnce(pending)
        .mockResolvedValueOnce({ ...pending, blocker_reason: 'COLLABORATION_FINALIZING' }),
      retryReleaseRecovery: vi.fn(),
    })
    const wrapper = mount(AdminDashboard, { props: { api, user: admin } })
    await flushPromises()
    await wrapper.get('[data-testid="release-recovery-open"]').trigger('click')
    await flushPromises()
    const button = '[data-testid="release-recovery-recheck"]'
    await wrapper.get(button).trigger('click')
    await flushPromises()
    expect(api.recheckReleaseRecovery).toHaveBeenCalledWith('lease-redacted')
    expect(wrapper.text()).toContain('资产仍保留')
    await wrapper.get(button).trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('已收到协作关闭确认')
    expect(wrapper.find(button).exists()).toBe(false)
    expect(api.retryReleaseRecovery).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('traps recovery dialog focus, restores the trigger, and locks Escape while retrying', async () => {
    const releasing = {
      ...lease,
      status: 'RELEASING' as const,
      release_error_code: 'GUACAMOLE_REVOKE_DEAD_LETTER',
    }
    let resolveRetry: ((value: unknown) => void) | undefined
    const retryReleaseRecovery = vi.fn().mockImplementation(
      () =>
        new Promise<unknown>((resolve) => {
          resolveRetry = resolve
        }),
    )
    const api = apiWith({
      listAdminWorkspaceLeases: vi.fn().mockResolvedValue({
        items: [releasing],
        offset: 0,
        limit: 20,
        total: 1,
      }),
      getReleaseRecovery: vi.fn().mockResolvedValue({
        lease_status: 'RELEASING',
        release_delivery_status: 'FAILED',
        blocker_reason: 'REVOKE_DEAD_LETTER',
        required_count: 1,
        succeeded_count: 0,
        pending_count: 0,
        failed_count: 1,
        rearmed_count: 0,
        idempotent_replay: false,
      }),
      retryReleaseRecovery,
    })
    const wrapper = mount(AdminDashboard, {
      attachTo: document.body,
      props: { api, user: admin },
    })
    await flushPromises()

    const trigger = wrapper.get('[data-testid="release-recovery-open"]')
    ;(trigger.element as HTMLElement).focus()
    await trigger.trigger('click')
    await flushPromises()
    const recoveryDialog = wrapper.get(
      '[aria-labelledby="release-recovery-title"]',
    )
    const closeButton = recoveryDialog.get('button')
    const retryButton = recoveryDialog.get(
      '[data-testid="release-recovery-retry"]',
    )
    expect(document.activeElement).toBe(closeButton.element)

    await closeButton.trigger('keydown', { key: 'Tab', shiftKey: true })
    expect(document.activeElement).toBe(retryButton.element)
    await recoveryDialog.trigger('keydown', { key: 'Escape' })
    await flushPromises()
    expect(
      wrapper.find('[aria-labelledby="release-recovery-title"]').exists(),
    ).toBe(false)
    expect(document.activeElement).toBe(trigger.element)

    await trigger.trigger('click')
    await flushPromises()
    await wrapper.get('[data-testid="release-recovery-retry"]').trigger('click')
    await flushPromises()
    const pendingDialog = wrapper.get(
      '[aria-labelledby="release-recovery-title"]',
    )
    expect(pendingDialog.get('button').attributes('disabled')).toBeDefined()
    await pendingDialog.trigger('keydown', { key: 'Escape' })
    expect(
      wrapper.find('[aria-labelledby="release-recovery-title"]').exists(),
    ).toBe(true)
    resolveRetry?.({
      lease_status: 'RELEASING',
      release_delivery_status: 'REVOKE_PENDING',
      blocker_reason: 'REVOKE_PENDING',
      required_count: 1,
      succeeded_count: 0,
      pending_count: 1,
      failed_count: 0,
      rearmed_count: 1,
      idempotent_replay: false,
    })
    await flushPromises()
    wrapper.unmount()
  })
})
