import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'

import {
  ApiError,
  type PlatformApi,
  type RemoteEnvironment,
} from '@/api/platform'

import WorkspaceRequestModal from './WorkspaceRequestModal.vue'

const environment: RemoteEnvironment = {
  id: 'environment-redacted-1',
  name: '脱敏生产环境',
  environment_type: 'PRODUCTION',
  vpn_vendor: '脱敏厂商',
  vpn_auth_type: '人工认证',
  workspace_policy: 'DEDICATED',
  status: 'ENABLED',
  instructions: null,
}

function apiWith(overrides: Partial<PlatformApi> = {}): PlatformApi {
  return {
    getCurrentUser: vi.fn(),
    logout: vi.fn(),
    loginLocal: vi.fn(),
    changePassword: vi.fn(),
    listHospitals: vi.fn(),
    getHospital: vi.fn(),
    listSyncRuns: vi.fn(),
    listSyncErrors: vi.fn(),
    triggerSync: vi.fn(),
    listLocalUsers: vi.fn(),
    createLocalUser: vi.fn(),
    updateLocalUser: vi.fn(),
    resetLocalUserPassword: vi.fn(),
    unlockLocalUser: vi.fn(),
    createRemoteEnvironment: vi.fn(),
    updateRemoteEnvironment: vi.fn(),
    listWorkspaceInstances: vi.fn().mockResolvedValue([]),
    acquireLease: vi.fn().mockResolvedValue({
      id: 'lease-redacted-1',
      workspace_instance_id: 'workspace-redacted-1',
      remote_environment_id: environment.id,
      user_id: 'operator-redacted',
      status: 'LEASED',
      reason: '处理脱敏报修',
      ticket_no: null,
      started_at: '2026-08-11T01:00:00Z',
      expected_end_at: '2026-08-11T05:00:00Z',
      last_activity_at: null,
      released_at: null,
      release_reason: null,
      version: 1,
    }),
    listMyLeases: vi.fn(),
    renewLease: vi.fn(),
    disconnectLease: vi.fn(),
    releaseLease: vi.fn(),
    launchLease: vi.fn().mockResolvedValue({
      lease_id: 'lease-redacted-1',
      workspace_instance_id: 'workspace-redacted-1',
      launch_reference: 'opaque-launch-reference',
      status: 'PENDING',
      expires_at: '2026-08-11T01:05:00Z',
    }),
    redeemBrowserLaunch: vi.fn().mockResolvedValue(undefined),
    reconnectBrowserSession: vi.fn(),
    openBrowserHandoff: vi.fn(),
    ...overrides,
  }
}

describe('WorkspaceRequestModal', () => {
  afterEach(() => {
    window.history.replaceState({}, '', '/')
  })
  it('reuses its idempotency keys and completes the product handoff', async () => {
    const api = apiWith()
    const wrapper = mount(WorkspaceRequestModal, {
      props: { api, environment },
    })

    await wrapper.get('textarea').setValue('处理脱敏报修')
    await wrapper.get('form').trigger('submit.prevent')
    await flushPromises()

    expect(api.acquireLease).toHaveBeenCalledOnce()
    expect(api.launchLease).toHaveBeenCalledOnce()
    expect(api.redeemBrowserLaunch).toHaveBeenCalledWith(
      'opaque-launch-reference',
      expect.stringMatching(
        /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i,
      ),
    )
    expect(vi.mocked(api.redeemBrowserLaunch).mock.calls[0]?.[1]).toBe(
      vi.mocked(api.launchLease).mock.calls[0]?.[1],
    )
    expect(api.openBrowserHandoff).toHaveBeenCalledOnce()
    expect(wrapper.emitted('acquired')).toHaveLength(1)
    expect(
      JSON.stringify(vi.mocked(api.acquireLease).mock.calls[0][1]),
    ).not.toContain('opaque-launch-reference')
  })

  it('closes the request modal after the browser handoff succeeds', async () => {
    const api = apiWith()
    const wrapper = mount(WorkspaceRequestModal, {
      props: { api, environment },
    })

    await wrapper.get('textarea').setValue('处理脱敏报修')
    await wrapper.get('form').trigger('submit.prevent')
    await flushPromises()

    expect(api.openBrowserHandoff).toHaveBeenCalledOnce()
    expect(wrapper.emitted('close')).toHaveLength(1)
  })

  it('keeps a stable error without claiming success when the environment is busy', async () => {
    const api = apiWith({
      acquireLease: vi
        .fn()
        .mockRejectedValue(new ApiError(409, 'WORKSPACE_BUSY', 'busy')),
    })
    const wrapper = mount(WorkspaceRequestModal, {
      props: { api, environment },
    })
    await wrapper.get('textarea').setValue('处理脱敏报修')
    await wrapper.get('form').trigger('submit.prevent')
    await flushPromises()

    expect(wrapper.text()).toContain('远程环境当前已被占用')
    expect(api.launchLease).not.toHaveBeenCalled()
    expect(api.openBrowserHandoff).not.toHaveBeenCalled()
  })

  it('offers a sessions handoff after a lease is acquired but connection fails', async () => {
    const api = apiWith({
      launchLease: vi.fn().mockRejectedValue(new Error('transient handoff')),
    })
    const wrapper = mount(WorkspaceRequestModal, {
      props: { api, environment },
    })
    await wrapper.get('textarea').setValue('处理脱敏报修')
    await wrapper.get('form').trigger('submit.prevent')
    await flushPromises()

    await wrapper
      .findAll('button')
      .find((button) => button.text() === '前往我的会话')!
      .trigger('click')
    expect(window.location.pathname).toBe('/sessions')
    expect(wrapper.emitted('close')).toHaveLength(1)
  })
})
