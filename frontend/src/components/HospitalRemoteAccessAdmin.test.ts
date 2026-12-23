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
  it('opens only the requested environment after reading the matching hospital', async () => {
    const target = { ...dedicated, id: 'requested', name: '指定远程环境' }
    const getHospital = vi.fn().mockResolvedValue({
      ...hospital('one'),
      remote_environments: [dedicated, target],
    })
    const wrapper = mount(HospitalRemoteAccessAdmin, {
      props: {
        api: apiWith({ getHospital }),
        pools: [],
        initialHospitalId: 'one',
        initialEnvironmentId: target.id,
      },
    })
    await flushPromises()
    expect(getHospital).toHaveBeenCalledExactlyOnceWith('one')
    const dialog = wrapper.get('[role="dialog"]')
    expect((dialog.get('#hospital-environment-name').element as HTMLInputElement).value).toBe(target.name)
    expect(dialog.get('[data-testid=hospital-environment-actions]').text()).toContain('保存配置')
    await dialog.get('[data-testid=hospital-environment-cancel]').trigger('click')
    expect(wrapper.find('[role="dialog"]').exists()).toBe(false)
    wrapper.unmount()
  })

  it.each(['missing', 'wrong-hospital', 'duplicate'])('leaves the hospital usable when the requested target is %s', async (kind) => {
    const requested = { ...dedicated, id: 'requested', hospital_id: kind === 'wrong-hospital' ? 'two' : 'one' }
    const remote_environments = kind === 'missing'
      ? [dedicated]
      : kind === 'duplicate' ? [dedicated, requested, requested] : [dedicated, requested]
    const getHospital = vi.fn().mockResolvedValue({ ...hospital('one'), remote_environments })
    const wrapper = mount(HospitalRemoteAccessAdmin, {
      props: { api: apiWith({ getHospital }), pools: [], initialHospitalId: 'one', initialEnvironmentId: 'requested' },
    })
    await flushPromises()
    expect(wrapper.get('[data-testid=environment-target-unconfirmed]').text()).toContain('未能核对指定环境')
    expect(wrapper.find('[role="dialog"]').exists()).toBe(false)
    await wrapper.get(`[data-environment-id="${dedicated.id}"] button`).trigger('click')
    expect((wrapper.get('#hospital-environment-name').element as HTMLInputElement).value).toBe(dedicated.name)
    wrapper.unmount()
  })

  it('ignores an older route response after switching targets within one hospital', async () => {
    let finishOlder: (detail: HospitalDetailsResponse) => void = () => {}
    const older = new Promise<HospitalDetailsResponse>((resolve) => { finishOlder = resolve })
    const target = { ...dedicated, id: 'newer', name: '最新指定环境' }
    const getHospital = vi.fn().mockReturnValueOnce(older).mockResolvedValue({
      ...hospital('one'), remote_environments: [dedicated, target],
    })
    const wrapper = mount(HospitalRemoteAccessAdmin, {
      props: { api: apiWith({ getHospital }), pools: [], initialHospitalId: 'one', initialEnvironmentId: dedicated.id },
    })
    await wrapper.setProps({ initialEnvironmentId: target.id })
    await flushPromises()
    finishOlder({ ...hospital('one'), remote_environments: [dedicated] })
    await flushPromises()
    expect((wrapper.get('#hospital-environment-name').element as HTMLInputElement).value).toBe(target.name)
    wrapper.unmount()
  })

  it('preserves a pending save when a new environment is requested during the write', async () => {
    const target = { ...dedicated, id: 'newer', name: '下一个环境' }
    let failUpdate: (reason: Error) => void = () => {}
    const update = vi.fn().mockReturnValue(new Promise<RemoteEnvironment>((_, reject) => { failUpdate = reject }))
    const getHospital = vi.fn().mockResolvedValue({ ...hospital('one'), remote_environments: [dedicated, target] })
    const wrapper = mount(HospitalRemoteAccessAdmin, {
      props: {
        api: apiWith({ getHospital, updateRemoteEnvironment: update }), pools: [],
        initialHospitalId: 'one', initialEnvironmentId: dedicated.id,
      },
    })
    await flushPromises()
    await wrapper.get('#hospital-environment-name').setValue('保存结果未知的编辑')
    await wrapper.get('[role="dialog"] form').trigger('submit')
    await wrapper.setProps({ initialEnvironmentId: target.id })
    expect(getHospital).toHaveBeenCalledTimes(1)
    failUpdate(new Error('response unavailable'))
    await flushPromises()
    expect(wrapper.text()).toContain('保存结果待确认')
    expect(wrapper.get('[data-testid=environment-target-unconfirmed]').text()).toContain('请先核对')
    expect((wrapper.get('#hospital-environment-name').element as HTMLInputElement).value).toBe('保存结果未知的编辑')
    expect(update).toHaveBeenCalledTimes(1)
    wrapper.unmount()
  })

  it('keeps selected assets at the top and in the saved configuration while searching', async () => {
    const assets = [
      { ...windowsAsset('one'), vm_name: 'Finance desktop', proxmox_vm_id: 112, status: 'IN_USE' as const },
      { ...windowsAsset('two'), vm_name: 'Training desktop', proxmox_vm_id: 113 },
      { ...windowsAsset('other'), vm_name: 'Spare desktop', proxmox_vm_id: 114 },
    ]
    const environment = { ...dedicated, asset_list_enabled: true, asset_ids: ['two'] }
    const saved = { ...environment, asset_ids: ['one', 'two'] }
    const save = vi.fn().mockResolvedValue(saved)
    const getHospital = vi.fn()
      .mockResolvedValueOnce({ ...hospital('one'), remote_environments: [environment] })
      .mockResolvedValue({ ...hospital('one'), remote_environments: [saved] })
    const wrapper = mount(HospitalRemoteAccessAdmin, {
      props: {
        api: apiWith({ getHospital, updateRemoteEnvironment: save, listWindowsAssets: vi.fn().mockResolvedValue({ ...inventory, items: assets }) }),
        pools: [], initialHospitalId: 'one', initialEnvironmentId: environment.id,
      },
    })
    await flushPromises()
    const search = wrapper.get('[data-testid=hospital-asset-search]')
    await search.setValue('VM 112')
    const options = () => wrapper.findAll('[data-testid=hospital-asset-option]')
    expect(options().map((option) => option.attributes('data-asset-id'))).toEqual(['two', 'one'])
    expect(options()[1]!.text()).toContain('使用中')
    expect(options()[1]!.text()).toContain('待复用确认')
    await options()[1]!.get('input[type=checkbox]').setValue(true)
    await search.setValue('finance DESKTOP')
    expect(options().map((option) => option.attributes('data-asset-id'))).toEqual(['one', 'two'])
    await search.setValue('does not match')
    expect(wrapper.text()).toContain('已选资产继续显示')
    for (const option of options()) expect((option.get('input').element as HTMLInputElement).checked).toBe(true)
    await wrapper.get('[role="dialog"] form').trigger('submit')
    await flushPromises()
    expect(save).toHaveBeenCalledExactlyOnceWith(environment.id, expect.objectContaining({ asset_ids: ['one', 'two'] }))
    wrapper.unmount()
  })

  it('links an exact evaluated asset from the card and focuses known invalid fields', async () => {
    const environment = {
      ...dedicated,
      asset_list_enabled: true,
      asset_ids: ['one'],
      evaluation: {
        ...dedicated.evaluation!,
        members: [{ instance_id: 'one', workspace_name: '待处理资产', safe: false, reason_codes: ['INSTANCE_PROXMOX_STALE'] }],
        member_count: 1,
      },
    }
    const getHospital = vi.fn().mockResolvedValue({ ...hospital('one'), remote_environments: [environment] })
    const save = vi.fn().mockRejectedValue(new ApiError(409, 'WINDOWS_ASSET_ASSIGNMENT_CONFLICT', 'conflict'))
    const wrapper = mount(HospitalRemoteAccessAdmin, {
      props: {
        api: apiWith({ getHospital, updateRemoteEnvironment: save, listWindowsAssets: vi.fn().mockResolvedValue(inventory) }),
        pools: [], initialHospitalId: 'one',
      },
      attachTo: document.body,
    })
    try {
      await flushPromises()
      expect(wrapper.get('[data-testid=environment-blocker]').text()).toContain('运行状态已过期，请刷新资产状态')
      const inspect = wrapper.get('[data-testid=inspect-environment-asset]')
      await inspect.trigger('click')
      expect(wrapper.emitted('inspect-asset')).toEqual([['one']])
      const edit = wrapper.findAll('button').find((button) => button.text() === '编辑配置')!
      await edit.trigger('click')
      await flushPromises()
      expect(inspect.attributes()).toHaveProperty('disabled')
      const field = wrapper.get('#hospital-environment-name')
      await field.setValue('  ')
      await wrapper.get('[role="dialog"] form').trigger('submit')
      await flushPromises()
      expect(document.activeElement).toBe(field.element)
      expect(save).not.toHaveBeenCalled()
      await field.setValue('新配置')
      await wrapper.get('[role="dialog"] form').trigger('submit')
      await flushPromises()
      const selector = wrapper.get('#hospital-asset-selector')
      expect(selector.attributes('aria-invalid')).toBe('true')
      expect(document.activeElement).toBe(selector.element)
    } finally {
      wrapper.unmount()
    }
  })

  it.each([{ ids: ['one'] }, { ids: ['one', 'other'] }])(
    'saves and requests activation from the full inventory',
    async ({ ids }) => {
      const saved: RemoteEnvironment = {
        ...dedicated,
        asset_list_enabled: true,
        asset_ids: ids,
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
          pools: [pool],
          initialHospitalId: 'one',
        },
      })
      await flushPromises()
      await wrapper.findAll('button').find((button) => button.text() === '新建远程环境')!.trigger('click')
      await flushPromises()

      const dialog = wrapper.get('[role="dialog"]')
      expect(dialog.text()).toContain('Windows other')
      expect(dialog.find('#hospital-workspace-pool').exists()).toBe(false)
      await dialog.get('#hospital-environment-name').setValue(saved.name)
      for (const id of ids) await dialog.get(`input[value="${id}"]`).setValue(true)
      await dialog.get('[data-testid="confirm-asset-cleanup"]').setValue(true)
      await dialog.findAll('button').find((button) => button.text() === '保存并启用')!.trigger('click')
      await flushPromises()

      expect(createRemoteEnvironment).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({
        asset_ids: [...ids].sort(),
        workspace_pool_id: null,
        status: 'ENABLED',
        confirm_asset_cleanup: true,
      }))
      expect(wrapper.find('[role="dialog"]').exists()).toBe(false)
      expect(wrapper.text()).toContain('配置已保存，尚未启用')
      expect(wrapper.text()).not.toContain('医院远程访问已启用')
    },
  )

  it.each([
    ['REMOTE_ENVIRONMENT_CONFLICT', '请检查该医院是否已有同名环境'],
    ['CATALOG_OPTION_SOURCE_UNAVAILABLE', '请核对资产的登记来源和获准用途'],
    ['WORKSPACE_CONFIGURATION_MAINTENANCE', '请在维护结束后重新保存'],
    ['RESOURCE_ONBOARDING_IN_PROGRESS', '请等接入操作完成后再保存'],
    ['WORKSPACE_IN_USE', '请在会话结束后再调整分配'],
  ])('explains a rejected asset-list activation for %s', async (code, guidance) => {
    const privateDetail = 'private error detail'
    const createRemoteEnvironment = vi.fn().mockRejectedValue(new ApiError(409, code, privateDetail))
    const wrapper = mount(HospitalRemoteAccessAdmin, {
      props: {
        api: apiWith({
          createRemoteEnvironment,
          listWindowsAssets: vi.fn().mockResolvedValue(inventory),
        }),
        initialHospitalId: 'one',
        pools: [],
      },
    })
    await flushPromises()
    await wrapper.findAll('button').find((button) => button.text() === '新建远程环境')!.trigger('click')
    await flushPromises()

    const dialog = wrapper.get('[role="dialog"]')
    await dialog.get('#hospital-environment-name').setValue(dedicated.name)
    await dialog.get('input[value="one"]').setValue(true)
    await dialog.findAll('button').find((button) => button.text() === '保存并启用')!.trigger('click')
    await flushPromises()

    expect(createRemoteEnvironment).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({
      asset_ids: ['one'],
      status: 'ENABLED',
    }))
    expect(dialog.get('[role="alert"]').text()).toContain(guidance)
    expect(dialog.text()).not.toContain(privateDetail)
    expect(dialog.get('input[value="one"]').element).toHaveProperty('checked', true)
    expect(wrapper.emitted('changed')).toBeUndefined()
  })

  it('does not record cleanup confirmation after the selection changes', async () => {
    const save = vi.fn().mockResolvedValue({
      ...dedicated,
      asset_list_enabled: true,
      asset_ids: ['one', 'two'],
      status: 'ENABLED',
    })
    const wrapper = mount(HospitalRemoteAccessAdmin, {
      props: {
        api: apiWith({
          createRemoteEnvironment: save,
          listWindowsAssets: vi.fn().mockResolvedValue(inventory),
        }),
        initialHospitalId: 'one',
        pools: [],
      },
    })
    await flushPromises()
    await wrapper.findAll('button').find((button) => button.text() === '新建远程环境')!.trigger('click')
    await flushPromises()

    const dialog = wrapper.get('[role="dialog"]')
    await dialog.get('#hospital-environment-name').setValue(dedicated.name)
    await dialog.get('input[value="one"]').setValue(true)
    await dialog.get('[data-testid="confirm-asset-cleanup"]').setValue(true)
    await dialog.get('input[value="two"]').setValue(true)
    await dialog.findAll('button').find((button) => button.text() === '保存并启用')!.trigger('click')
    await flushPromises()

    expect(save).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({
      asset_ids: ['one', 'two'],
      status: 'ENABLED',
    }))
    expect(save.mock.calls[0]![0]).not.toHaveProperty('confirm_asset_cleanup')
  })

  it('holds a direct save when the returned environment names a different asset', async () => {
    const mismatched: RemoteEnvironment = {
      ...dedicated,
      asset_list_enabled: true,
      asset_ids: ['two'],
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

  it('preloads published addresses and only submits changed access fields', async () => {
    const existing = { ...dedicated, access_vpn_entry: 'vpn.example.test:443', bastion_name: '示例入口', access_bastion_url: 'https://bastion.example.test' }
    const updated = { ...existing, access_vpn_entry: null, bastion_name: '运维入口' }
    const updateRemoteEnvironment = vi.fn().mockResolvedValue(updated)
    const wrapper = mount(HospitalRemoteAccessAdmin, {
      props: { api: apiWith({
        updateRemoteEnvironment,
        getHospital: vi.fn().mockResolvedValueOnce({ ...hospital('one'), remote_environments: [existing] })
          .mockResolvedValue({ ...hospital('one'), remote_environments: [updated] }),
      }), pools: [], initialHospitalId: 'one' },
    })
    await flushPromises()
    await wrapper.findAll('button').find(button => button.text() === '编辑配置')!.trigger('click')
    await flushPromises()
    expect((wrapper.get('#hospital-bastion-url').element as HTMLInputElement).value).toBe(existing.access_bastion_url)
    expect((wrapper.get('#hospital-vpn-entry').element as HTMLInputElement).value).toBe(existing.access_vpn_entry)
    await wrapper.get('#hospital-vpn-entry').setValue('  ')
    await wrapper.get('#hospital-bastion-name').setValue(' 运维入口 ')
    await wrapper.get('[role="dialog"] form').trigger('submit.prevent')
    await flushPromises()
    const patch = updateRemoteEnvironment.mock.calls[0]![1]
    expect(patch).toMatchObject({access_vpn_entry:null,bastion_name:'运维入口'})
    expect(patch).not.toHaveProperty('access_bastion_url')
    expect(patch).not.toHaveProperty('vpn_entry')
    expect(patch).not.toHaveProperty('bastion_url')
    wrapper.unmount()
  })

  it('loads the explicit association before saving an unchanged asset list', async () => {
    const existing: RemoteEnvironment = {
      ...dedicated,
      asset_list_enabled: true,
      asset_ids: ['other', 'one'],
    }
    const updated: RemoteEnvironment = { ...existing, vpn_vendor: 'VPN' }
    const updateRemoteEnvironment = vi.fn().mockResolvedValue(updated)
    const wrapper = mount(HospitalRemoteAccessAdmin, {
      props: {
        api: apiWith({
          updateRemoteEnvironment,
          listWindowsAssets: vi.fn().mockResolvedValue(inventory),
          getHospital: vi.fn().mockResolvedValueOnce({
            ...hospital('one'),
            remote_environments: [existing],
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
    await flushPromises()

    for (const id of ['one', 'other']) expect((wrapper.get(`input[value="${id}"]`).element as HTMLInputElement).checked).toBe(true)
    await wrapper.get('#hospital-vpn-vendor').setValue('VPN')
    await wrapper.get('[role="dialog"] form').trigger('submit.prevent')
    await flushPromises()

    expect(updateRemoteEnvironment).toHaveBeenCalledExactlyOnceWith(
      dedicated.id,
      expect.objectContaining({ asset_ids: ['one', 'other'], vpn_vendor: 'VPN' }),
    )
    expect(wrapper.find('[role="dialog"]').exists()).toBe(false)
  })

  it('holds a modern edit when its current asset list is missing', async () => {
    const updateRemoteEnvironment = vi.fn()
    const wrapper = mount(HospitalRemoteAccessAdmin, {
      props: {
        api: apiWith({
          updateRemoteEnvironment,
          listWindowsAssets: vi.fn().mockResolvedValue(inventory),
          getHospital: vi.fn().mockResolvedValue({
            ...hospital('one'),
            remote_environments: [{ ...dedicated, asset_list_enabled: true }],
          }),
        }),
        initialHospitalId: 'one',
        pools: [pool],
      },
    })
    await flushPromises()
    await wrapper.findAll('button').find((button) => button.text() === '编辑配置')!.trigger('click')
    await flushPromises()

    const dialog = wrapper.get('[role="dialog"]')
    expect(dialog.text()).toContain('Windows 资产清单读取失败')
    expect(dialog.get('button[type="submit"]').attributes()).toHaveProperty('disabled')
    await dialog.get('form').trigger('submit.prevent')
    expect(updateRemoteEnvironment).not.toHaveBeenCalled()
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
