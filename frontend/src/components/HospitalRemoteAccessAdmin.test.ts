import { flushPromises, mount } from '@vue/test-utils'
import { describe, expect, it, vi } from 'vitest'

import {
  ApiError,
  type HospitalDetailsResponse,
  type PlatformApi,
  type RemoteEnvironment,
  type WorkspaceInstanceAdmin,
} from '@/api/platform'

import HospitalRemoteAccessAdmin from './HospitalRemoteAccessAdmin.vue'

const hospital = (
  id: string,
  name = `脱敏医院-${id}`,
): HospitalDetailsResponse => ({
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

const dedicated: RemoteEnvironment = {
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
  file_upload_enabled: true,
  file_download_enabled: false,
  evaluation: {
    computed_state: 'DISABLED',
    requestable: false,
    reason_codes: ['ENVIRONMENT_NOT_ENABLED', 'ENVIRONMENT_NO_SAFE_MEMBER'],
    checks: [
      {
        key: 'ENVIRONMENT_ENABLED',
        passed: false,
        reason_code: 'ENVIRONMENT_NOT_ENABLED',
      },
    ],
    members: [],
    member_count: 0,
    safe_member_count: 0,
  },
}

const pool = {
  id: 'pool-redacted',
  name: '脱敏共享池',
  pool_type: 'SHARED' as const,
  enabled: true,
  compatibility_configured: true,
  member_count: 1,
  ready_member_count: 1,
}

const inventoryPoolId = 'inventory'

function windowsAsset(id: string, poolId = inventoryPoolId): WorkspaceInstanceAdmin {
  return {
    id,
    workspace_instance_id: id,
    assignment_type: 'POOL',
    pool_id: poolId,
    dedicated_environment_id: null,
    vm_name: `Windows ${id}`,
    proxmox_node: 'test-node',
    proxmox_vm_id: 101,
    vm_ip: null,
    guacamole_connection_id: null,
    compatibility_key: null,
    compatibility_marker: 'UNCONFIGURED',
    status: 'MAINTENANCE',
    reuse_status: 'CLEANUP_REQUIRED',
    reuse_verified_at: null,
    last_heartbeat_at: null,
    compatibility_configured: false,
    proxmox_configured: true,
    vm_ip_configured: false,
    guacamole_configured: true,
    proxmox_status: null,
    proxmox_status_reason: null,
    proxmox_last_synced_at: null,
    proxmox_last_error_at: null,
    proxmox_last_error_code: null,
  }
}

const inventory = {
  inventory_pool_id: inventoryPoolId,
  items: [windowsAsset('one'), windowsAsset('two'), windowsAsset('other', pool.id)],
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
  it.each([
    { ids: ['one'], policy: 'DEDICATED', poolId: null },
    { ids: ['one', 'two'], policy: 'POOL', poolId: 'auto-pool' },
  ] as const)('saves $policy from a direct selection in one request', async ({ ids, policy, poolId }) => {
    const saved: RemoteEnvironment = {
      ...dedicated,
      workspace_policy: policy,
      workspace_pool_id: poolId,
      evaluation: {
        ...dedicated.evaluation!,
        member_count: ids.length,
        members: ids.map((id) => ({ instance_id: id, safe: false, reason_codes: [] })),
      },
    }
    const createRemoteEnvironment = vi.fn().mockResolvedValue(saved)
    const wrapper = mount(HospitalRemoteAccessAdmin, {
      props: {
        api: apiWith({
          createRemoteEnvironment,
          getHospital: vi.fn().mockResolvedValueOnce(hospital('one')).mockResolvedValue({
            ...hospital('one'),
            remote_environments: [saved],
          }),
          listWindowsAssets: vi.fn().mockResolvedValue(inventory),
        }),
        pools: [],
        initialHospitalId: 'one',
      },
    })
    await flushPromises()
    await wrapper.findAll('button').find((button) => button.text() === '新建远程环境')!.trigger('click')
    await flushPromises()

    const dialog = wrapper.get('[role="dialog"]')
    expect(dialog.text()).not.toContain('Windows other')
    await dialog.get('#hospital-environment-name').setValue(saved.name)
    await dialog.get('#hospital-environment-status').setValue('ENABLED')
    for (const id of ids) await dialog.get(`input[value="${id}"]`).setValue(true)
    await dialog.get('form').trigger('submit.prevent')
    await flushPromises()

    expect(createRemoteEnvironment).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({
      asset_ids: [...ids],
      workspace_policy: policy,
      workspace_pool_id: null,
      status: 'CONFIGURING',
    }))
    expect(wrapper.find('[role="dialog"]').exists()).toBe(false)
    expect(wrapper.text()).toContain('已分配')
    expect(wrapper.text()).toContain('尚未开放申请')
  })

  it('reuses an enabled asset group without sending a direct assignment', async () => {
    const save = vi.fn().mockResolvedValue({
      ...dedicated,
      workspace_policy: 'POOL',
      workspace_pool_id: pool.id,
    })
    const wrapper = mount(HospitalRemoteAccessAdmin, {
      props: {
        api: apiWith({
          createRemoteEnvironment: save,
          listWindowsAssets: vi.fn().mockResolvedValue(inventory),
        }),
        initialHospitalId: 'one',
        pools: [pool],
      },
    })
    await flushPromises()
    await wrapper.findAll('button').find((button) => button.text() === '新建远程环境')!.trigger('click')

    const dialog = wrapper.get('[role="dialog"]')
    await dialog.get('#hospital-environment-name').setValue('共享环境')
    await dialog.get('#hospital-asset-assignment').setValue('group')
    await dialog.get('#hospital-workspace-pool').setValue(pool.id)
    await dialog.get('form').trigger('submit.prevent')
    await flushPromises()

    expect(save).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({
      workspace_policy: 'POOL',
      workspace_pool_id: pool.id,
    }))
    expect(save.mock.calls[0]![0]).not.toHaveProperty('asset_ids')
  })

  it('holds a direct save when the returned environment names a different asset', async () => {
    const mismatched: RemoteEnvironment = {
      ...dedicated,
      evaluation: {
        ...dedicated.evaluation!,
        member_count: 1,
        members: [{ instance_id: 'two', safe: false, reason_codes: [] }],
      },
    }
    const createRemoteEnvironment = vi.fn().mockResolvedValue(mismatched)
    const wrapper = mount(HospitalRemoteAccessAdmin, {
      props: {
        api: apiWith({
          createRemoteEnvironment,
          listWindowsAssets: vi.fn().mockResolvedValue(inventory),
        }),
        pools: [],
        initialHospitalId: 'one',
      },
    })
    await flushPromises()
    await wrapper.findAll('button').find((button) => button.text() === '新建远程环境')!.trigger('click')
    await flushPromises()

    const dialog = wrapper.get('[role="dialog"]')
    await dialog.get('#hospital-environment-name').setValue(dedicated.name)
    await dialog.get('input[value="one"]').setValue(true)
    await dialog.get('form').trigger('submit.prevent')
    await flushPromises()

    expect(dialog.text()).toContain('保存结果待确认')
    expect(dialog.get('button[type="submit"]').attributes()).toHaveProperty('disabled')
    expect(createRemoteEnvironment).toHaveBeenCalledTimes(1)
    expect(wrapper.emitted('changed')).toBeUndefined()
  })

  it('switches a dedicated environment to an existing group with an explicit reallocation', async () => {
    const updated: RemoteEnvironment = {
      ...dedicated,
      workspace_policy: 'POOL',
      workspace_pool_id: pool.id,
    }
    const updateRemoteEnvironment = vi.fn().mockResolvedValue(updated)
    const wrapper = mount(HospitalRemoteAccessAdmin, {
      props: {
        api: apiWith({
          updateRemoteEnvironment,
          listWindowsAssets: vi.fn().mockResolvedValue(inventory),
          getHospital: vi.fn().mockResolvedValueOnce({
            ...hospital('one'),
            remote_environments: [dedicated],
          }).mockResolvedValue({
            ...hospital('one'),
            remote_environments: [updated],
          }),
        }),
        pools: [pool],
        initialHospitalId: 'one',
      },
    })
    await flushPromises()
    await wrapper.findAll('button').find((button) => button.text() === '编辑配置')!.trigger('click')

    const dialog = wrapper.get('[role="dialog"]')
    await dialog.get('#hospital-asset-assignment').setValue('group')
    await dialog.get('#hospital-workspace-pool').setValue(pool.id)
    await dialog.get('form').trigger('submit.prevent')
    await flushPromises()

    expect(updateRemoteEnvironment).toHaveBeenCalledExactlyOnceWith(
      dedicated.id,
      expect.objectContaining({
        asset_ids: [],
        workspace_policy: 'POOL',
        workspace_pool_id: pool.id,
      }),
    )
    expect(wrapper.find('[role="dialog"]').exists()).toBe(false)
  })

  it('keeps an existing pool assignment through configuration and activation', async () => {
    let current: RemoteEnvironment = {
      ...dedicated,
      workspace_policy: 'POOL',
      workspace_pool_id: pool.id,
    }
    const update = vi.fn().mockImplementation((_id, body) => {
      current = { ...current, ...body }
      return Promise.resolve(current)
    })
    const listWindowsAssets = vi.fn().mockResolvedValue(inventory)
    const wrapper = mount(HospitalRemoteAccessAdmin, {
      props: {
        api: apiWith({
          updateRemoteEnvironment: update,
          listWindowsAssets,
          getHospital: vi.fn().mockImplementation(() => Promise.resolve({
            ...hospital('one'),
            remote_environments: [current],
          })),
        }),
        initialHospitalId: 'one',
        pools: [{ ...pool, enabled: false }],
      },
    })
    await flushPromises()
    await wrapper.findAll('button').find((button) => button.text() === '编辑配置')!.trigger('click')
    await wrapper.get('#hospital-vpn-vendor').setValue('VPN')
    await wrapper.get('[role="dialog"] form').trigger('submit.prevent')
    await flushPromises()

    await wrapper.setProps({ pools: [pool] })
    await wrapper.findAll('button').find((button) => button.text() === '编辑配置')!.trigger('click')
    await wrapper.get('#hospital-environment-status').setValue('ENABLED')
    await wrapper.get('[role="dialog"] form').trigger('submit.prevent')
    await flushPromises()

    expect(update).toHaveBeenCalledTimes(2)
    for (const [id, body] of update.mock.calls) {
      expect(id).toBe(dedicated.id)
      expect(body).toMatchObject({ workspace_policy: 'POOL', workspace_pool_id: pool.id })
      expect(body).not.toHaveProperty('asset_ids')
    }
    expect(update.mock.calls[1]![1]).toMatchObject({ status: 'ENABLED' })
    expect(listWindowsAssets).not.toHaveBeenCalled()
    expect(wrapper.text()).toContain('医院远程访问已启用')
  })

  it('saves a dedicated environment and emits an add-VM continuation', async () => {
    const createRemoteEnvironment = vi.fn().mockResolvedValue(dedicated)
    const api = apiWith({
      getHospital: vi
        .fn()
        .mockResolvedValueOnce(hospital('one'))
        .mockResolvedValue({
          ...hospital('one'),
          remote_environments: [dedicated],
        }),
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
    expect(wrapper.emitted('resource-action')).toEqual([
      [
        {
          kind: 'register',
          hospitalId: 'one',
          environmentId: 'environment-redacted',
        },
      ],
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

  it('shows an exact stale VM and focuses its environment after resource return', async () => {
    const vm = {
      instance_id: 'instance-1',
      workspace_name: '脱敏 VM',
      safe: false,
      reason_codes: ['INSTANCE_PROXMOX_STALE'],
    }
    const blocked = {
      ...dedicated,
      evaluation: {
        ...dedicated.evaluation!,
        members: [vm],
        member_count: 1,
      },
    }
    const refreshed = {
      ...blocked,
      status: 'ENABLED' as const,
      requestable: true,
      evaluation: null,
    }
    const getHospital = vi
      .fn()
      .mockResolvedValueOnce({
        ...hospital('one'),
        remote_environments: [blocked],
      })
      .mockResolvedValue({
        ...hospital('one'),
        remote_environments: [refreshed],
      })
    const wrapper = mount(HospitalRemoteAccessAdmin, {
      props: {
        api: apiWith({ getHospital }),
        pools: [],
        initialHospitalId: 'one',
      },
      attachTo: document.body,
    })
    try {
      await flushPromises()
      expect(wrapper.get('[data-testid=environment-blocker]').text()).toContain(
        'VM 运行状态已过期',
      )
      await wrapper
        .findAll('button')
        .find((item) => item.text() === '查看 VM 并刷新状态')!
        .trigger('click')
      expect(wrapper.emitted('resource-action')?.at(-1)?.[0]).toMatchObject({
        kind: 'instance',
        hospitalId: 'one',
        environmentId: dedicated.id,
        instanceId: 'instance-1',
      })
      await wrapper.setProps({
        resourceReturn: { hospitalId: 'one', environmentId: dedicated.id },
      })
      await flushPromises()
      expect(getHospital).toHaveBeenCalledTimes(2)
      expect(wrapper.get('[data-testid=environment-readiness]').text()).toBe(
        '服务端确认可申请',
      )
      expect(wrapper.text()).toContain('实际 RDP')
      expect(document.activeElement).toBe(
        wrapper.get(`[data-environment-id="${dedicated.id}"]`).element,
      )
    } finally {
      wrapper.unmount()
    }
  })

  it('routes heterogeneous pool members to the exact shared pool instead of guessing a VM', async () => {
    const members = [
      {
        instance_id: 'stale-vm',
        safe: false,
        reason_codes: ['INSTANCE_PROXMOX_STALE'],
      },
      {
        instance_id: 'review-vm',
        safe: false,
        reason_codes: ['INSTANCE_REUSE_NOT_READY'],
      },
    ]
    const shared: RemoteEnvironment = {
      ...dedicated,
      workspace_policy: 'POOL',
      workspace_pool_id: pool.id,
      evaluation: { ...dedicated.evaluation!, member_count: 2, members },
    }
    const wrapper = mount(HospitalRemoteAccessAdmin, {
      props: {
        api: apiWith({
          getHospital: vi.fn().mockResolvedValue({
            ...hospital('one'),
            remote_environments: [shared],
          }),
        }),
        pools: [{ ...pool, member_count: 2, ready_member_count: 0 }],
        initialHospitalId: 'one',
      },
    })
    await flushPromises()
    await wrapper
      .findAll('button')
      .find((item) => item.text() === '查看此共享池')!
      .trigger('click')
    const action = wrapper.emitted('resource-action')?.at(-1)?.[0]
    expect(action).toMatchObject({
      kind: 'pool',
      hospitalId: 'one',
      environmentId: dedicated.id,
      poolId: pool.id,
    })
    expect(action).not.toMatchObject({ instanceId: expect.any(String) })
  })

  it('retains the unsaved shared form across first VM registration and pool enable', async () => {
    const api = apiWith()
    const newPool = {
      ...pool,
      enabled: false,
      member_count: 0,
      ready_member_count: 0,
    }
    const wrapper = mount(HospitalRemoteAccessAdmin, {
      props: { api, pools: [], initialHospitalId: 'one' },
    })
    await flushPromises()
    await wrapper
      .findAll('button')
      .find((item) => item.text() === '新建远程环境')!
      .trigger('click')
    const dialog = wrapper.get('[role=dialog]')
    await dialog.get('#hospital-environment-name').setValue('待配置共享环境')
    await dialog.get('#hospital-workspace-policy').setValue('POOL')
    await dialog
      .findAll('button')
      .find((item) => item.text() === '新建共享池')!
      .trigger('click')
    expect(wrapper.emitted('resource-action')?.at(-1)?.[0]).toMatchObject({
      kind: 'new-pool',
      hospitalId: 'one',
    })
    const context = { hospitalId: 'one', poolId: pool.id }

    await wrapper.setProps({ pools: [newPool], resourceReturn: { ...context } })
    await flushPromises()
    expect(wrapper.find('[role=dialog]').exists()).toBe(false)
    await wrapper
      .findAll('button')
      .find((item) => item.text() === '登记首台 VM')!
      .trigger('click')
    expect(wrapper.emitted('resource-action')?.at(-1)?.[0]).toMatchObject({
      kind: 'register',
      ...context,
    })
    expect(api.createRemoteEnvironment).not.toHaveBeenCalled()

    await wrapper.setProps({ pools: [pool], resourceReturn: { ...context } })
    await flushPromises()
    expect(
      wrapper.get<HTMLInputElement>('#hospital-environment-name').element.value,
    ).toBe('待配置共享环境')
    expect(
      wrapper.get<HTMLSelectElement>('#hospital-workspace-pool').element.value,
    ).toBe(pool.id)
    expect(api.createRemoteEnvironment).not.toHaveBeenCalled()
  })

  it.each(['transport error', 'missing response body'])(
    'blocks another create after a %s',
    async (failure) => {
      const createRemoteEnvironment =
        failure === 'transport error'
          ? vi.fn().mockRejectedValue(new TypeError('private network detail'))
          : vi.fn().mockResolvedValue(null)
      const getHospital = vi
        .fn()
        .mockResolvedValueOnce(hospital('one'))
        .mockResolvedValueOnce({
          ...hospital('one'),
          remote_environments: [dedicated],
        })
        .mockResolvedValue(hospital('two'))
      const wrapper = mount(HospitalRemoteAccessAdmin, {
        props: {
          api: apiWith({ getHospital, createRemoteEnvironment }),
          pools: [],
          initialHospitalId: 'one',
        },
      })
      await flushPromises()
      await wrapper
        .findAll('button')
        .find((item) => item.text() === '新建远程环境')!
        .trigger('click')
      await wrapper.get('#hospital-environment-name').setValue(dedicated.name)
      await wrapper.get('[role=dialog] form').trigger('submit')
      await flushPromises()
      expect(wrapper.text()).toContain('保存结果待确认')
      expect(wrapper.text()).not.toContain('private network detail')
      await wrapper
        .findAll('button')
        .find((item) => item.text() === '核对保存结果')!
        .trigger('click')
      await flushPromises()
      expect(wrapper.text()).toContain('保存结果待确认')
      await wrapper.get('[role=dialog] form').trigger('submit')
      expect(createRemoteEnvironment).toHaveBeenCalledTimes(1)
      await wrapper.setProps({ initialHospitalId: 'two' })
      await flushPromises()
      expect(wrapper.text()).not.toContain('保存结果待确认')
      expect(
        wrapper
          .findAll('button')
          .find((item) => item.text() === '新建远程环境')!
          .attributes('disabled'),
      ).toBeUndefined()
    },
  )

  it('preserves an acknowledged save when the readback is unavailable', async () => {
    const createRemoteEnvironment = vi.fn().mockResolvedValue(dedicated)
    const getHospital = vi
      .fn()
      .mockResolvedValueOnce(hospital('one'))
      .mockRejectedValue(
        new ApiError(503, 'SERVICE_UNAVAILABLE', 'private detail'),
      )
    const wrapper = mount(HospitalRemoteAccessAdmin, {
      props: {
        api: apiWith({ getHospital, createRemoteEnvironment }),
        pools: [],
        initialHospitalId: 'one',
      },
    })
    await flushPromises()
    await wrapper
      .findAll('button')
      .find((item) => item.text() === '新建远程环境')!
      .trigger('click')
    await wrapper.get('#hospital-environment-name').setValue(dedicated.name)
    await wrapper.get('[role=dialog] form').trigger('submit')
    await flushPromises()
    expect(
      wrapper.get('[data-environment-id]').attributes('data-environment-id'),
    ).toBe(dedicated.id)
    expect(wrapper.text()).toContain('已保存')
    expect(wrapper.text()).toContain('配置读回失败')
    expect(wrapper.text()).not.toContain('保存结果待确认')
  })

  it('allows explicit continuation only from a new ID with all submitted fields read back', async () => {
    const createRemoteEnvironment = vi
      .fn()
      .mockRejectedValue(new TypeError('network error'))
    const getHospital = vi
      .fn()
      .mockResolvedValueOnce(hospital('one'))
      .mockResolvedValueOnce({
        ...hospital('one'),
        remote_environments: [{ ...dedicated, vpn_vendor: '其他配置' }],
      })
      .mockResolvedValue({
        ...hospital('one'),
        remote_environments: [dedicated],
      })
    const wrapper = mount(HospitalRemoteAccessAdmin, {
      props: {
        api: apiWith({ getHospital, createRemoteEnvironment }),
        pools: [],
        initialHospitalId: 'one',
      },
    })
    const button = (text: string) =>
      wrapper.findAll('button').find((item) => item.text() === text)
    await flushPromises()
    await button('新建远程环境')!.trigger('click')
    await wrapper.get('#hospital-environment-name').setValue(dedicated.name)
    await wrapper.get('[role=dialog] form').trigger('submit')
    await flushPromises()
    await button('核对保存结果')!.trigger('click')
    await flushPromises()
    expect(button('使用此记录继续')).toBeUndefined()

    await button('核对保存结果')!.trigger('click')
    await flushPromises()
    expect(
      wrapper.get('[role=dialog] button[type=submit]').attributes('disabled'),
    ).toBeDefined()
    await button('使用此记录继续')!.trigger('click')
    await flushPromises()
    expect(wrapper.find('[role=dialog]').exists()).toBe(false)
    expect(wrapper.text()).toContain('原保存请求的结果仍待确认')
    expect(createRemoteEnvironment).toHaveBeenCalledTimes(1)
  })

  it.each([
    { scenario: 'disappeared', items: [] },
    { scenario: 'changed', items: [{ ...dedicated, vpn_vendor: '其他配置' }] },
    {
      scenario: 'ambiguous',
      items: [dedicated, { ...dedicated, id: 'different-id' }],
    },
    {
      scenario: 'another exact ID',
      items: [{ ...dedicated, id: 'different-id' }],
    },
  ])(
    'keeps the save pending if the reviewed record $scenario before continuation',
    async ({ items }) => {
      const createRemoteEnvironment = vi
        .fn()
        .mockRejectedValue(new TypeError('network error'))
      const getHospital = vi
        .fn()
        .mockResolvedValueOnce(hospital('one'))
        .mockResolvedValueOnce({
          ...hospital('one'),
          remote_environments: [dedicated],
        })
        .mockResolvedValue({ ...hospital('one'), remote_environments: items })
      const wrapper = mount(HospitalRemoteAccessAdmin, {
        props: {
          api: apiWith({ getHospital, createRemoteEnvironment }),
          pools: [],
          initialHospitalId: 'one',
        },
      })
      const button = (text: string) =>
        wrapper.findAll('button').find((item) => item.text() === text)
      await flushPromises()
      await button('新建远程环境')!.trigger('click')
      await wrapper.get('#hospital-environment-name').setValue(dedicated.name)
      await wrapper.get('[role=dialog] form').trigger('submit')
      await flushPromises()
      await button('核对保存结果')!.trigger('click')
      await flushPromises()
      await button('使用此记录继续')!.trigger('click')
      await flushPromises()
      expect(getHospital).toHaveBeenCalledTimes(3)
      expect(button('使用此记录继续')).toBeUndefined()
      expect(wrapper.text()).toContain('保存结果待确认')
      expect(
        wrapper.get('[role=dialog] button[type=submit]').attributes('disabled'),
      ).toBeDefined()
      expect(createRemoteEnvironment).toHaveBeenCalledTimes(1)
    },
  )

  it('does not infer absent environments or pools from incomplete reads', async () => {
    const wrapper = mount(HospitalRemoteAccessAdmin, {
      props: {
        api: apiWith({
          getHospital: vi.fn().mockResolvedValue({
            ...hospital('one'),
            remote_environments: undefined,
          }),
        }),
        pools: [],
        poolsLoaded: false,
        initialHospitalId: 'one',
      },
    })
    await flushPromises()
    expect(wrapper.text()).toContain('远程环境清单待确认')
    expect(wrapper.text()).toContain('共享池清单待确认')
    expect(wrapper.text()).not.toContain('暂无远程环境')
    expect(wrapper.text()).not.toContain('当前没有已启用共享池')
  })

  it.each([
    { reason_codes: null },
    { checks: [null] },
    {
      member_count: 1,
      members: [
        {
          instance_id: 13,
          safe: false,
          reason_codes: ['INSTANCE_PROXMOX_STALE'],
        },
      ],
    },
    {
      member_count: 1,
      members: [
        { instance_id: 'instance-1', safe: false, reason_codes: [null] },
      ],
    },
  ])(
    'keeps incomplete nested evaluation facts unconfirmed',
    async (malformed) => {
      const environment = {
        ...dedicated,
        evaluation: {
          ...dedicated.evaluation,
          ...malformed,
        } as unknown as RemoteEnvironment['evaluation'],
      }
      const getHospital = vi
        .fn()
        .mockResolvedValue({
          ...hospital('one'),
          remote_environments: [environment],
        })
      const wrapper = mount(HospitalRemoteAccessAdmin, {
        props: {
          api: apiWith({ getHospital }),
          pools: [],
          initialHospitalId: 'one',
        },
      })
      await flushPromises()
      const card = wrapper.get('[data-environment-id]')
      expect(card.get('[data-testid=environment-blocker]').text()).toBe(
        '资源状态待确认',
      )
      expect(card.text()).not.toContain('尚未登记')
      expect(card.findAll('button').map((button) => button.text())).toEqual([
        '编辑配置',
      ])
    },
  )
})
