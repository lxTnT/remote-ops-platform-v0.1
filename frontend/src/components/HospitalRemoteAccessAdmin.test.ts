import { flushPromises, mount } from '@vue/test-utils'
import { describe, expect, it, vi } from 'vitest'

import type { HospitalDetailsResponse, PlatformApi } from '@/api/platform'

import HospitalRemoteAccessAdmin from './HospitalRemoteAccessAdmin.vue'

const hospital = (id: string, name = `脱敏医院-${id}`) => ({
  id,
  external_hospital_id: `external-${id}`,
  feishu_record_id: null,
  name,
  source_status: 'ACTIVE',
  enabled: true,
  remote_status: 'UNCONFIGURED' as const,
  source_updated_at: null,
  last_synced_at: null,
  remote_environments: [],
})

const pool = {
  id: 'pool-redacted',
  name: '脱敏共享池',
  pool_type: 'SHARED' as const,
  enabled: true,
  compatibility_configured: true,
  member_count: 1,
  ready_member_count: 1,
}

function apiWith(overrides: Partial<PlatformApi> = {}): PlatformApi {
  return {
    getCurrentUser: vi.fn(),
    loginLocal: vi.fn(),
    logout: vi.fn(),
    changePassword: vi.fn(),
    listLocalUsers: vi.fn(),
    createLocalUser: vi.fn(),
    updateLocalUser: vi.fn(),
    resetLocalUserPassword: vi.fn(),
    unlockLocalUser: vi.fn(),
    listHospitals: vi.fn().mockResolvedValue({
      items: [hospital('one')],
      total: 1,
      offset: 0,
      limit: 20,
    }),
    getHospital: vi.fn().mockResolvedValue(hospital('one')),
    listSyncRuns: vi.fn(),
    listSyncErrors: vi.fn(),
    triggerSync: vi.fn(),
    getProxmoxRefreshStatus: vi.fn(),
    createRemoteEnvironment: vi.fn(),
    updateRemoteEnvironment: vi.fn(),
    listWorkspaceInstances: vi.fn().mockResolvedValue([]),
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

describe('HospitalRemoteAccessAdmin', () => {
  it('saves a dedicated environment and emits an add-VM continuation', async () => {
    const createRemoteEnvironment = vi.fn().mockResolvedValue({
      ...hospital('one').remote_environments,
      id: 'environment-redacted',
      hospital_id: 'one',
      name: '专属环境',
      environment_type: 'PRODUCTION',
      vpn_vendor: null,
      vpn_auth_type: null,
      workspace_policy: 'DEDICATED',
      workspace_pool_id: null,
      status: 'CONFIGURING',
      instructions: null,
    })
    const api = apiWith({
      getHospital: vi.fn().mockResolvedValue(hospital('one')),
      createRemoteEnvironment,
    })
    const wrapper = mount(HospitalRemoteAccessAdmin, {
      props: { api, pools: [], initialHospitalId: 'one' },
    })
    await flushPromises()

    const createButton = wrapper
      .findAll('button')
      .find((button) => button.text() === '新建远程环境')
    expect(createButton).toBeDefined()
    await createButton!.trigger('click')
    await wrapper.get('[role="dialog"] input').setValue('专属环境')
    await wrapper.get('[role="dialog"] form').trigger('submit.prevent')
    await flushPromises()

    expect(createRemoteEnvironment).toHaveBeenCalledWith(
      expect.objectContaining({
        hospital_id: 'one',
        name: '专属环境',
        workspace_policy: 'DEDICATED',
        status: 'CONFIGURING',
      }),
    )
    const addButton = wrapper
      .findAll('button')
      .find((button) => button.text() === '为此环境添加 VM')
    expect(addButton).toBeDefined()
    await addButton!.trigger('click')
    expect(wrapper.emitted('add-vm')).toEqual([
      [{ environmentId: 'environment-redacted' }],
    ])
  })

  it('saves a shared environment only with an enabled pool', async () => {
    const createRemoteEnvironment = vi.fn().mockResolvedValue({
      id: 'environment-shared',
      hospital_id: 'one',
      name: '共享环境',
      environment_type: 'PRODUCTION',
      vpn_vendor: null,
      vpn_auth_type: null,
      workspace_policy: 'POOL',
      workspace_pool_id: pool.id,
      status: 'CONFIGURING',
      instructions: null,
    })
    const api = apiWith({ createRemoteEnvironment })
    const wrapper = mount(HospitalRemoteAccessAdmin, {
      props: { api, pools: [pool], initialHospitalId: 'one' },
    })
    await flushPromises()
    const createButton = wrapper
      .findAll('button')
      .find((button) => button.text() === '新建远程环境')
    expect(createButton).toBeDefined()
    await createButton!.trigger('click')
    const dialog = wrapper.get('[role="dialog"]')
    await dialog.get('input').setValue('共享环境')
    await dialog.get('#hospital-workspace-policy').setValue('POOL')
    await dialog.get('#hospital-workspace-pool').setValue(pool.id)
    await dialog.get('form').trigger('submit.prevent')
    await flushPromises()

    expect(createRemoteEnvironment).toHaveBeenCalledWith(
      expect.objectContaining({
        workspace_policy: 'POOL',
        workspace_pool_id: pool.id,
      }),
    )
  })

  it('keeps the newest hospital when an older detail request resolves later', async () => {
    let resolveOne: ((value: HospitalDetailsResponse) => void) | undefined
    const first = new Promise<HospitalDetailsResponse>((resolve) => {
      resolveOne = resolve
    })
    const getHospital = vi.fn((id: string): Promise<HospitalDetailsResponse> =>
      id === 'one' ? first : Promise.resolve(hospital('two', '脱敏医院-二')),
    )
    const wrapper = mount(HospitalRemoteAccessAdmin, {
      props: {
        api: apiWith({ getHospital }),
        pools: [],
        initialHospitalId: 'one',
      },
    })
    await wrapper.setProps({ initialHospitalId: 'two' })
    await flushPromises()
    expect(wrapper.text()).toContain('脱敏医院-二')

    resolveOne?.(hospital('one', '旧医院'))
    await flushPromises()
    expect(wrapper.text()).toContain('脱敏医院-二')
    expect(wrapper.text()).not.toContain('旧医院')
  })
})
