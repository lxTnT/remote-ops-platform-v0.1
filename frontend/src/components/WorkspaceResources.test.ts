import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'

import type {
  CurrentUser,
  PlatformApi,
  RemoteEnvironment,
  WorkspaceInstance,
  WorkspacePool,
} from '@/api/platform'

import WorkspaceResources from './WorkspaceResources.vue'

const admin: CurrentUser = {
  id: 'admin-redacted',
  name: '脱敏管理员',
  role: 'ADMIN',
  status: 'ACTIVE',
}

const pool: WorkspacePool = {
  id: 'pool-redacted',
  name: '研发共享池',
  pool_type: 'SHARED',
  enabled: false,
  compatibility_configured: true,
  member_count: 1,
  ready_member_count: 0,
}

const instance: WorkspaceInstance = {
  id: 'instance-redacted',
  pool_id: pool.id,
  dedicated_environment_id: null,
  assignment_type: 'POOL',
  vm_name: '脱敏工作空间',
  status: 'MAINTENANCE',
  reuse_status: 'CLEANUP_REQUIRED',
  reuse_verified_at: null,
  last_heartbeat_at: null,
  compatibility_configured: true,
  proxmox_configured: true,
  vm_ip_configured: true,
  guacamole_configured: true,
  proxmox_status: 'RUNNING',
  proxmox_status_reason: null,
  proxmox_last_synced_at: '2026-08-15T00:00:00Z',
  proxmox_last_error_at: null,
  proxmox_last_error_code: null,
}

function apiWith(overrides: Partial<PlatformApi> = {}): PlatformApi {
  return {
    listWorkspacePools: vi.fn().mockResolvedValue([pool]),
    listWorkspaceInstances: vi.fn().mockResolvedValue([instance]),
    listRemoteEnvironments: vi.fn().mockResolvedValue([]),
    createWorkspacePool: vi.fn().mockResolvedValue(pool),
    updateWorkspacePool: vi.fn().mockResolvedValue({ ...pool, enabled: true }),
    createWorkspaceInstance: vi.fn().mockResolvedValue(instance),
    updateWorkspaceInstance: vi.fn().mockResolvedValue(instance),
    refreshWorkspaceInstance: vi.fn().mockResolvedValue(instance),
    verifyWorkspaceReuse: vi.fn().mockResolvedValue({
      ...instance,
      status: 'AVAILABLE',
      reuse_status: 'READY',
    }),
    ...overrides,
  } as unknown as PlatformApi
}

describe('WorkspaceResources', () => {
  afterEach(() => {
    vi.useRealTimers()
    Object.defineProperty(document, 'hidden', {
      configurable: true,
      value: false,
    })
    window.history.replaceState({}, '', '/')
  })

  it('keeps the last resource lists when an active-state poll fails', async () => {
    vi.useFakeTimers()
    Object.defineProperty(document, 'hidden', {
      configurable: true,
      value: false,
    })
    const activeInstance = { ...instance, status: 'IN_USE' as const }
    const listWorkspacePools = vi.fn().mockResolvedValue([pool])
    const listWorkspaceInstances = vi
      .fn()
      .mockResolvedValueOnce([activeInstance])
      .mockRejectedValue(new Error('resource poll failed'))
    const listRemoteEnvironments = vi
      .fn()
      .mockResolvedValueOnce([])
      .mockRejectedValue(new Error('resource poll failed'))
    const api = apiWith({
      listWorkspacePools,
      listWorkspaceInstances,
      listRemoteEnvironments,
    })
    const wrapper = mount(WorkspaceResources, { props: { api, user: admin } })
    await flushPromises()

    await vi.advanceTimersByTimeAsync(15_000)
    expect(listWorkspaceInstances).toHaveBeenCalledTimes(2)
    expect(wrapper.text()).toContain('脱敏工作空间')
    expect(
      wrapper.find('[data-testid="resource-checklist-panel"]').exists(),
    ).toBe(true)
    expect(wrapper.text()).toContain('状态可能陈旧')
    wrapper.unmount()
  })

  it('forces an immediate list read-back after an instance Proxmox refresh', async () => {
    const listWorkspaceInstances = vi
      .fn()
      .mockResolvedValueOnce([instance])
      .mockResolvedValueOnce([{ ...instance, proxmox_status: 'STOPPED' }])
    const refreshWorkspaceInstance = vi.fn().mockResolvedValue({
      ...instance,
      proxmox_status: 'STOPPED',
    })
    const api = apiWith({ listWorkspaceInstances, refreshWorkspaceInstance })
    const wrapper = mount(WorkspaceResources, { props: { api, user: admin } })
    await flushPromises()

    const refresh = wrapper
      .findAll('button')
      .find((button) => button.text() === '刷新')
    expect(refresh).toBeDefined()
    await refresh!.trigger('click')
    await flushPromises()

    expect(refreshWorkspaceInstance).toHaveBeenCalledWith(instance.id)
    expect(listWorkspaceInstances).toHaveBeenCalledTimes(2)
    expect(wrapper.text()).toContain('已停止')
    wrapper.unmount()
  })

  it('offers administrators a link to the existing current-occupancy dashboard', async () => {
    const api = apiWith()
    const wrapper = mount(WorkspaceResources, { props: { api, user: admin } })
    await flushPromises()

    const occupancyLink = wrapper.get('[data-testid="view-current-occupancy"]')
    expect(occupancyLink.text()).toContain('查看当前占用')

    await occupancyLink.trigger('click')

    expect(window.location.pathname).toBe('/admin/workspaces')
  })

  it('shows safe pool/member state and requires an explicit reuse confirmation', async () => {
    const api = apiWith()
    const wrapper = mount(WorkspaceResources, { props: { api, user: admin } })
    await flushPromises()

    expect(wrapper.text()).toContain('研发共享池')
    expect(wrapper.text()).toContain('待复核')
    expect(wrapper.text()).not.toContain('compatibility_key')
    await wrapper
      .findAll('button')
      .find((button) => button.text() === '复用复核')
      ?.trigger('click')
    expect(wrapper.text()).toContain('确认复用复核')
    expect(api.verifyWorkspaceReuse).not.toHaveBeenCalled()
    await wrapper
      .findAll('button')
      .find((button) => button.text() === '确认复用复核')
      ?.trigger('click')
    await flushPromises()
    expect(api.verifyWorkspaceReuse).toHaveBeenCalledWith(
      instance.id,
      expect.objectContaining({ confirmed: true }),
    )
  })

  it('renders the server-owned environment checklist and member exclusions', async () => {
    const environment: RemoteEnvironment = {
      id: 'environment-redacted',
      name: '脱敏专属环境',
      environment_type: 'PRODUCTION',
      vpn_vendor: null,
      vpn_auth_type: null,
      workspace_policy: 'DEDICATED',
      workspace_pool_id: null,
      status: 'ENABLED',
      instructions: null,
      computed_state: 'UNAVAILABLE',
      requestable: false,
      evaluation: {
        computed_state: 'UNAVAILABLE',
        requestable: false,
        reason_codes: ['ENVIRONMENT_NO_SAFE_MEMBER'],
        checks: [
          {
            key: 'ENVIRONMENT_ENABLED',
            passed: true,
            reason_code: null,
          },
        ],
        members: [
          {
            instance_id: 'instance-safe-redacted',
            safe: false,
            reason_codes: ['INSTANCE_REUSE_NOT_READY'],
          },
          {
            instance_id: 'instance-bad-redacted',
            safe: false,
            reason_codes: ['INSTANCE_PROXMOX_STALE'],
          },
        ],
        member_count: 2,
        safe_member_count: 0,
      },
    }
    const api = apiWith({
      listRemoteEnvironments: vi.fn().mockResolvedValue([environment]),
    })
    const wrapper = mount(WorkspaceResources, { props: { api, user: admin } })
    await flushPromises()

    const checklist = wrapper.get('[data-testid="resource-checklist-panel"]')
    expect(checklist.text()).toContain('环境配置检查')
    expect(checklist.text()).toContain('暂不可申请')
    expect(checklist.text()).toContain('INSTANCE_PROXMOX_STALE')
    expect(checklist.text()).toContain('已排除成员')
    expect(checklist.text()).toMatch(/安全成员\s*0\/\s*2/)
  })

  it('labels pool counts as instances and reusable instances', async () => {
    const api = apiWith()
    const wrapper = mount(WorkspaceResources, { props: { api, user: admin } })
    await flushPromises()

    const poolPanel = wrapper.get('[aria-labelledby="pool-list-title"]')
    const poolTable = poolPanel.get('thead').text()
    expect(poolTable).toContain('池内实例')
    expect(poolTable).toContain('可复用实例')
    expect(poolTable).not.toContain('成员')
    expect(poolPanel.get('.muted').text()).toContain('池内实例')
  })

  it('enables a pool only through the guarded API and refreshes the view', async () => {
    const api = apiWith()
    const wrapper = mount(WorkspaceResources, { props: { api, user: admin } })
    await flushPromises()

    const enable = wrapper
      .findAll('button')
      .find((button) => button.text() === '启用')
    expect(enable).toBeDefined()
    await enable!.trigger('click')
    await flushPromises()
    expect(api.updateWorkspacePool).toHaveBeenCalledWith(pool.id, {
      enabled: true,
    })
    expect(api.listWorkspacePools).toHaveBeenCalledTimes(2)
  })

  it('keeps resource writes behind an administrator role boundary', async () => {
    const api = apiWith()
    const wrapper = mount(WorkspaceResources, {
      props: {
        api,
        user: { ...admin, role: 'OPERATOR' },
      },
    })
    await flushPromises()
    expect(wrapper.text()).toContain('无权管理工作空间资源')
    expect(api.listWorkspacePools).not.toHaveBeenCalled()
  })

  it('exposes guarded status editing and redacted configured fields without requiring overwrite', async () => {
    const configuredInstance = {
      ...instance,
      status: 'PROVISIONING' as const,
      pool_id: null,
      dedicated_environment_id: 'environment-redacted',
      assignment_type: 'DEDICATED' as const,
      reuse_status: 'READY' as const,
    }
    const api = apiWith({
      listWorkspaceInstances: vi.fn().mockResolvedValue([configuredInstance]),
      listRemoteEnvironments: vi.fn().mockResolvedValue([
        {
          id: 'environment-redacted',
          name: '脱敏环境',
          environment_type: 'PRODUCTION',
          vpn_vendor: null,
          vpn_auth_type: null,
          workspace_policy: 'DEDICATED',
          workspace_pool_id: null,
          status: 'ENABLED',
          instructions: null,
        },
      ]),
    })
    const wrapper = mount(WorkspaceResources, { props: { api, user: admin } })
    await flushPromises()
    expect(wrapper.text()).toContain('运行中')
    expect(wrapper.text()).toContain('RUNNING')

    await wrapper
      .findAll('button')
      .find((button) => button.text() === '编辑')
      ?.trigger('click')

    expect(wrapper.get('[data-testid="instance-status"]').element).toBeTruthy()
    expect(wrapper.text()).toContain('已配置（脱敏）')
    expect(
      wrapper
        .get('[data-testid="instance-proxmox-node"]')
        .attributes('required'),
    ).toBeUndefined()
    await wrapper.get('[data-testid="instance-status"]').setValue('AVAILABLE')
    await wrapper.get('form').trigger('submit')
    expect(api.updateWorkspaceInstance).toHaveBeenCalledWith(
      configuredInstance.id,
      expect.objectContaining({ status: 'AVAILABLE' }),
    )
  })

  it('disables runtime status editing instead of presenting a 422-producing choice', async () => {
    const runtimeInstance = { ...instance, status: 'LEASED' as const }
    const api = apiWith({
      listWorkspaceInstances: vi.fn().mockResolvedValue([runtimeInstance]),
    })
    const wrapper = mount(WorkspaceResources, { props: { api, user: admin } })
    await flushPromises()

    await wrapper
      .findAll('button')
      .find((button) => button.text() === '编辑')
      ?.trigger('click')

    const status = wrapper.get('[data-testid="instance-status"]')
    expect(status.attributes('disabled')).toBeDefined()
    expect(wrapper.text()).toContain('只能由生命周期流程修改状态。')
    expect(
      status.findAll('option').map((option) => option.element.value),
    ).toEqual([
      'LEASED',
      'PROVISIONING',
      'AVAILABLE',
      'MAINTENANCE',
      'OFFLINE',
      'ERROR',
    ])
  })

  it('omits an unchanged runtime status from the instance PATCH body', async () => {
    const runtimeInstance = { ...instance, status: 'LEASED' as const }
    const api = apiWith({
      listWorkspaceInstances: vi.fn().mockResolvedValue([runtimeInstance]),
    })
    const wrapper = mount(WorkspaceResources, { props: { api, user: admin } })
    await flushPromises()

    await wrapper
      .findAll('button')
      .find((button) => button.text() === '编辑')
      ?.trigger('click')
    await wrapper.get('form').trigger('submit')
    await flushPromises()

    const updateInstance = api.updateWorkspaceInstance
    expect(updateInstance).toBeDefined()
    const call = vi.mocked(updateInstance!).mock.calls[0]
    expect(call?.[0]).toBe(runtimeInstance.id)
    expect(call?.[1]).not.toHaveProperty('status')
  })
})
