import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'

import type { PlatformApi, WorkspaceLease } from '@/api/platform'

import MySessions from './MySessions.vue'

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
    listWorkspaceInstances: vi.fn(),
    acquireLease: vi.fn(),
    listMyLeases: vi.fn().mockResolvedValue([activeLease]),
    renewLease: vi.fn().mockResolvedValue({
      ...activeLease,
      expected_end_at: '2026-08-11T09:00:00Z',
    }),
    releaseLease: vi
      .fn()
      .mockResolvedValue({ ...activeLease, status: 'RELEASED' }),
    launchLease: vi.fn(),
    redeemBrowserLaunch: vi.fn(),
    reconnectBrowserSession: vi.fn().mockResolvedValue(undefined),
    openBrowserHandoff: vi.fn(),
    ...overrides,
  }
}

afterEach(() => {
  vi.restoreAllMocks()
  sessionStorage.clear()
})

describe('MySessions', () => {
  it('reconnects a disconnected lease through the fixed Gateway endpoint', async () => {
    const api = apiWith()
    const wrapper = mount(MySessions, { props: { api, user: operator } })
    await flushPromises()

    await wrapper.get('button.primary-button').trigger('click')
    await flushPromises()

    expect(api.reconnectBrowserSession).toHaveBeenCalledOnce()
    expect(api.openBrowserHandoff).toHaveBeenCalledOnce()
    expect(api.launchLease).not.toHaveBeenCalled()
  })

  it('requires a second confirmation before releasing a lease', async () => {
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false)
    const api = apiWith()
    const wrapper = mount(MySessions, { props: { api, user: operator } })
    await flushPromises()

    const releaseButton = wrapper
      .findAll('button')
      .find((button) => button.text() === '释放')
    expect(releaseButton).toBeDefined()
    await releaseButton!.trigger('click')

    expect(confirm).toHaveBeenCalledOnce()
    expect(api.releaseLease).not.toHaveBeenCalled()
  })
})
