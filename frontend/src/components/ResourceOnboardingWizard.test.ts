import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'

import type {
  CurrentUser,
  PlatformApi,
  RegistrationRdpOptions,
  ResourceOnboardingOperation,
  ResourceOnboardingUpdateInput,
  WorkspaceInstanceAdmin,
} from '@/api/platform'
import {
  ApiError,
  COMPANY_TEST_RDP_CERTIFICATE_EXCEPTION_APPROVAL,
} from '@/api/platform'

import ResourceOnboardingWizard from './ResourceOnboardingWizard.vue'

const admin: CurrentUser = {
  id: 'admin-redacted',
  name: '脱敏管理员',
  role: 'ADMIN',
  status: 'ACTIVE',
}

const operator: CurrentUser = { ...admin, role: 'OPERATOR' }

const pool = {
  id: 'pool-redacted',
  name: '合成共享池',
  pool_type: 'SHARED' as const,
  enabled: true,
  compatibility_configured: true,
  member_count: 1,
  ready_member_count: 1,
}

const vm = {
  node: 'synthetic-node',
  vm_id: 901,
  name: '合成来源虚拟机',
  status: 'RUNNING',
  selection_marker: 'a'.repeat(64),
}

const instance: WorkspaceInstanceAdmin = {
  id: 'instance-redacted',
  workspace_instance_id: 'instance-redacted',
  pool_id: pool.id,
  dedicated_environment_id: null,
  assignment_type: 'POOL',
  vm_name: '合成向导实例',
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
  proxmox_last_synced_at: null,
  proxmox_last_error_at: null,
  proxmox_last_error_code: null,
  proxmox_node: vm.node,
  proxmox_vm_id: vm.vm_id,
  vm_ip: null,
  guacamole_connection_id: 'cid-redacted',
  compatibility_key: null,
  compatibility_marker: 'MATCHED',
}

const profile = {
  instance_id: instance.id, editable: true, reason_code: null, occupant_name: null,
  hostname: 'desktop.example.test', port: 3389, username: 'fixture', domain: 'DEMO',
  revision: 'd'.repeat(64),
}
const network = {
  mode: 'AUTO' as const, state: 'READY', ipv4: '192.0.2.20', failures: 0, agent_enabled: true,
  observed_at: '2026-11-10T10:00:00Z', revision: 8, reason: null,
}

function updateResult(input: ResourceOnboardingUpdateInput) {
  return operation({
    mode: 'CREDENTIAL_UPDATE', operation_key: input.operation_key,
    status: 'COMPLETED', stage: 'COMPLETED', instance_id: input.instance_id,
  })
}

function operation(
  overrides: Partial<ResourceOnboardingOperation> = {},
): ResourceOnboardingOperation {
  return {
    id: 'operation-redacted',
    operation_key: '11111111-1111-4111-8111-111111111111',
    mode: 'CREATE',
    proxmox_node: vm.node,
    proxmox_vm_id: vm.vm_id,
    pve_selection_marker: vm.selection_marker,
    pool_id: pool.id,
    dedicated_environment_id: null,
    instance_id: null,
    retry_of: null,
    status: 'QUEUED',
    stage: 'ACCEPTED',
    reason_code: 'NONE',
    credentials_received: true,
    result_instance_id: null,
    ...overrides,
  }
}

function apiWith(overrides: Partial<PlatformApi> = {}): PlatformApi {
  return {
    getAssetConnection: vi.fn().mockResolvedValue(profile),
    getResourceOnboardingCapabilities: vi.fn().mockResolvedValue({
      available: true,
      modes: ['CREATE', 'CREDENTIAL_UPDATE'],
      reason_code: null,
      certificate_policy: 'STRICT_NLA',
    }),
    listResourceOnboardingOperations: vi.fn().mockResolvedValue({
      items: [],
      total: 0,
      offset: 0,
      limit: 100,
    }),
    listRegistrationVms: vi.fn().mockResolvedValue({
      availability: 'AVAILABLE',
      reason: null,
      snapshot_at: '2026-10-19T00:00:00Z',
      total: 1,
      offset: 0,
      limit: 100,
      items: [vm],
    }),
    listWorkspacePools: vi.fn().mockResolvedValue([pool]),
    listRemoteEnvironmentOptions: vi.fn().mockResolvedValue({
      items: [
        {
          id: 'environment-redacted',
          name: '合成专属环境',
          hospital_id: 'hospital-redacted',
          status: 'ENABLED',
          workspace_policy: 'DEDICATED',
        },
      ],
      total: 1,
      offset: 0,
      limit: 100,
    }),
    createResourceOnboardingOperation: vi.fn().mockResolvedValue(operation()),
    getResourceOnboardingOperation: vi.fn(),
    confirmResourceOnboardingOperation: vi.fn(),
    ...overrides,
  } as unknown as PlatformApi
}

async function openCreate(wrapper: ReturnType<typeof mount>) {
  await flushPromises()
  await wrapper.get('[data-testid="open-resource-onboarding"]').trigger('click')
  await flushPromises()
}

async function fillCreateForm(
  wrapper: ReturnType<typeof mount>,
  selectPool = true,
) {
  await wrapper
    .get('[data-testid="onboarding-vm"]')
    .setValue(vm.selection_marker)
  if (selectPool) {
    await wrapper.get('[data-testid="onboarding-pool"]').setValue(pool.id)
  }
  await wrapper
    .get('[data-testid="onboarding-hostname"]')
    .setValue('192.0.2.10')
  await wrapper.get('[data-testid="onboarding-port"]').setValue('3389')
  await wrapper.get('[data-testid="onboarding-username"]').setValue('admin')
  await wrapper
    .get('[data-testid="onboarding-password"]')
    .setValue('secret-not-rendered')
}

afterEach(() => {
  vi.useRealTimers()
})

describe('Unified Windows asset registration', () => {
  const inventory = {
    ...pool,
    id: 'inventory-redacted',
    enabled: false,
    pool_config_version: 'inventory-version-redacted',
  }
  const asset = { ...instance, pool_id: inventory.id }
  const assetReference = {
    id: asset.id,
    proxmox_node: vm.node,
    proxmox_vm_id: vm.vm_id,
  }
  const marker = 'b'.repeat(64)
  const options: RegistrationRdpOptions = {
    availability: 'AVAILABLE',
    reason: null,
    asset_resolution: 'USE_APPROVED',
    asset_resolution_reason: null,
    registered_instance_id: null,
    source_version_marker: marker,
    items: [
      {
        connection_id: instance.guacamole_connection_id!,
        display_label: '合成已获准连接',
        protocol: 'rdp',
        compatibility_marker: 'STRICT_NLA',
        source_version_marker: marker,
      },
    ],
  }

  function mountInventory(
    response: RegistrationRdpOptions,
    overrides: Partial<PlatformApi> = {},
  ) {
    const api = apiWith({
      prepareWindowsAssetInventory: vi.fn().mockResolvedValue(inventory),
      listRegistrationRdpOptions: vi.fn().mockResolvedValue(response),
      createWorkspaceInstance: vi.fn().mockResolvedValue(asset),
      createResourceOnboardingOperation: vi.fn().mockResolvedValue(
        operation({
          pool_id: inventory.id,
          status: 'COMPLETED',
          stage: 'COMPLETED',
          result_instance_id: asset.id,
        }),
      ),
      ...overrides,
    })
    const wrapper = mount(ResourceOnboardingWizard, {
      props: { api, user: admin, instances: [], inventoryPoolId: inventory.id },
    })
    return { api, wrapper }
  }

  async function selectVm(
    wrapper: ReturnType<typeof mount>,
    selectionMarker = vm.selection_marker,
  ) {
    await wrapper.get('[data-testid="onboarding-vm"]').setValue(selectionMarker)
    await flushPromises()
  }

  it('does not submit an unverified or stale address, and reports a failed mode change after confirmed registration', async () => {
    const discoverAssetNetwork = vi.fn()
      .mockResolvedValueOnce({ ...network, state: 'WAIT_DHCP', reason: 'DHCP_PENDING' })
      .mockResolvedValueOnce(network)
    const updateAssetNetwork = vi.fn().mockRejectedValue(new Error('sensitive'))
    const { api, wrapper } = mountInventory(options, {
      discoverAssetNetwork, updateAssetNetwork,
      createWorkspaceInstance: vi.fn().mockResolvedValue({ ...asset, network: { ...network, mode: 'MANUAL' } }),
    })
    await openCreate(wrapper)
    await selectVm(wrapper)
    expect(wrapper.text()).toContain('暂未取得有效 IPv4')
    expect(wrapper.text()).not.toContain(network.ipv4)
    expect(wrapper.get('[data-testid="onboarding-register-approved"]').attributes('disabled')).toBeDefined()
    expect(api.createWorkspaceInstance).not.toHaveBeenCalled()
    await wrapper.get('[data-testid="discover-address"]').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain(network.ipv4)
    await wrapper.get('[data-testid="onboarding-register-approved"]').trigger('click')
    await flushPromises()
    expect(api.createWorkspaceInstance).toHaveBeenCalledOnce()
    expect(updateAssetNetwork).toHaveBeenCalledExactlyOnceWith(asset.id, { mode: 'AUTO', revision: 8 })
    expect(wrapper.text()).toContain('自动获取地址尚未确认')
    expect(wrapper.text()).not.toContain('sensitive')
    expect(wrapper.find('[data-testid="onboarding-register-approved"]').exists()).toBe(false)
    expect(wrapper.emitted('asset-registered')).toBeUndefined()
    wrapper.unmount()
  })

  it('changes only the address mode without resubmitting credentials', async () => {
    const api = apiWith({
      discoverAssetNetwork: vi.fn().mockResolvedValue(network),
      updateAssetNetwork: vi.fn().mockResolvedValue(network),
    })
    const wrapper = mount(ResourceOnboardingWizard, { props: { api, user: admin, instances: [asset] } })
    await flushPromises()
    await wrapper.vm.openUpdateWizard({ ...asset, network: { ...network, mode: 'MANUAL', revision: 7 } })
    await flushPromises()
    expect(wrapper.get<HTMLInputElement>('[data-testid="address-manual"]').element.checked).toBe(true)
    expect(api.discoverAssetNetwork).not.toHaveBeenCalled()
    await wrapper.get('[data-testid="address-auto"]').setValue()
    await flushPromises()
    expect(wrapper.text()).toContain('仅预览')
    expect(wrapper.get<HTMLInputElement>('[data-testid="onboarding-password"]').element.disabled).toBe(true)
    expect(wrapper.get<HTMLInputElement>('[data-testid="onboarding-username"]').element.disabled).toBe(true)
    expect(wrapper.get<HTMLInputElement>('[data-testid="onboarding-port"]').element.disabled).toBe(true)
    await wrapper.get('form').trigger('submit')
    expect(wrapper.text()).toContain('地址获取方式')
    await wrapper.get('[data-testid="submit-onboarding"]').trigger('click')
    await flushPromises()
    expect(api.updateAssetNetwork).toHaveBeenCalledExactlyOnceWith(asset.id, { mode: 'AUTO', revision: 7 })
    expect(api.createResourceOnboardingOperation).not.toHaveBeenCalled()
    expect(wrapper.emitted('connection-changed')).toHaveLength(1)
    wrapper.unmount()
  })

  it('does not reuse a previous VM address when the next discovery fails', async () => {
    const second = { ...vm, vm_id: 902, selection_marker: 'c'.repeat(64) }
    let finish!: (value: typeof network) => void
    const discover = vi.fn()
      .mockImplementationOnce(() => new Promise<typeof network>(resolve => { finish = resolve }))
      .mockResolvedValueOnce({ ...network, state: 'STALE' })
    const { wrapper } = mountInventory(options, {
      listRegistrationVms: vi.fn().mockResolvedValue({ availability: 'AVAILABLE', items: [vm, second] }),
      discoverAssetNetwork: discover, updateAssetNetwork: vi.fn(),
    })
    await openCreate(wrapper)
    await selectVm(wrapper)
    await selectVm(wrapper, second.selection_marker)
    finish(network)
    await flushPromises()
    expect(discover.mock.calls[0][2].aborted).toBe(true)
    expect(wrapper.text()).not.toContain(network.ipv4)
    expect(wrapper.get('[data-testid="onboarding-register-approved"]').attributes('disabled')).toBeDefined()
    wrapper.unmount()
  })

  it('never prefills an old host when switching an automatic asset to manual address mode', async () => {
    const api = apiWith({
      discoverAssetNetwork: vi.fn().mockResolvedValue({ ...network, state: 'OFFLINE', reason: 'VM_OFFLINE' }),
      updateAssetNetwork: vi.fn(),
    })
    const wrapper = mount(ResourceOnboardingWizard, { props: { api, user: admin, instances: [asset] } })
    await flushPromises()
    await wrapper.vm.openUpdateWizard({ ...asset, network })
    await flushPromises()
    expect(wrapper.find('[data-testid="onboarding-hostname"]').exists()).toBe(false)
    await wrapper.get('[data-testid="address-manual"]').setValue()
    expect(wrapper.get<HTMLInputElement>('[data-testid="onboarding-hostname"]').element.value).toBe('')
    await wrapper.get('form').trigger('submit')
    expect(wrapper.text()).toContain('请输入主机地址')
    expect(api.updateAssetNetwork).not.toHaveBeenCalled()
    expect(api.createResourceOnboardingOperation).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it.each([true, false])('requires a verified explicit host before turning off automatic mode (matched=%s)', async matched => {
    const approvedHost = 'desktop-updated.example.test'
    const read = vi.fn()
      .mockResolvedValueOnce(profile)
      .mockResolvedValueOnce({ ...profile, hostname: matched ? approvedHost : profile.hostname })
    const update = vi.fn(async (input: ResourceOnboardingUpdateInput) => updateResult(input))
    const api = apiWith({
      getAssetConnection: read,
      createResourceOnboardingOperation: update,
      discoverAssetNetwork: vi.fn().mockResolvedValue(network),
      updateAssetNetwork: vi.fn().mockResolvedValue({ ...network, mode: 'MANUAL', revision: 9 }),
    })
    const wrapper = mount(ResourceOnboardingWizard, { props: { api, user: admin, instances: [asset] } })
    await flushPromises()
    await wrapper.vm.openUpdateWizard({ ...asset, network })
    await flushPromises()
    await wrapper.get('[data-testid="address-manual"]').setValue()
    await wrapper.get('[data-testid="onboarding-hostname"]').setValue(approvedHost)
    await wrapper.get('form').trigger('submit')
    await wrapper.get('[data-testid="submit-onboarding"]').trigger('click')
    await flushPromises()
    expect(read).toHaveBeenCalledTimes(2)
    expect(update).toHaveBeenCalledOnce()
    expect(update.mock.calls[0][0].credentials.hostname).toBe(approvedHost)
    if (matched) {
      expect(api.updateAssetNetwork).toHaveBeenCalledExactlyOnceWith(asset.id, { mode: 'MANUAL', revision: 8 })
      expect(wrapper.text()).toContain('已确认地址模式：手动指定')
    } else {
      expect(api.updateAssetNetwork).not.toHaveBeenCalled()
      expect(wrapper.text()).toContain('地址模式待核对')
    }
    wrapper.unmount()
  })

  it('opens the exact existing asset even if the connection source is unavailable', async () => {
    const { api, wrapper } = mountInventory({
      ...options,
      asset_resolution: 'REGISTERED',
      availability: 'UNAVAILABLE',
      registered_instance_id: asset.id,
      source_version_marker: null,
      items: [],
    })
    await openCreate(wrapper)
    await selectVm(wrapper)
    expect(api.listRegistrationRdpOptions).toHaveBeenCalledWith(
      vm.node,
      vm.vm_id,
    )
    expect(wrapper.find('[data-testid="onboarding-password"]').exists()).toBe(
      false,
    )
    await wrapper
      .get('[data-testid="onboarding-open-existing"]')
      .trigger('click')
    expect(wrapper.find('[role="dialog"]').exists()).toBe(false)
    expect(wrapper.emitted('open-existing')).toEqual([[assetReference]])
    expect(api.prepareWindowsAssetInventory).not.toHaveBeenCalled()
    expect(api.createWorkspaceInstance).not.toHaveBeenCalled()
    expect(api.createResourceOnboardingOperation).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('registers the single eligible approved connection without collecting credentials', async () => {
    const { api, wrapper } = mountInventory(options, {
      getVmPowerAsset: vi.fn(),
      createWorkspaceInstance: vi.fn().mockResolvedValue({ ...asset, vm_power_enabled: true }),
      getResourceOnboardingCapabilities: vi
        .fn()
        .mockResolvedValue({ available: false }),
    })
    await openCreate(wrapper)
    await selectVm(wrapper)
    expect(
      wrapper.get('[data-testid="onboarding-approved-connection"]').text(),
    ).toContain(options.items[0].display_label)
    expect(wrapper.find('[data-testid="onboarding-password"]').exists()).toBe(
      false,
    )
    expect(api.prepareWindowsAssetInventory).not.toHaveBeenCalled()
    expect(wrapper.get<HTMLInputElement>('[data-testid="vm-power-enabled"]').element.checked).toBe(true)
    await wrapper
      .get('[data-testid="onboarding-register-approved"]')
      .trigger('click')
    await flushPromises()
    expect(api.prepareWindowsAssetInventory).toHaveBeenCalledOnce()
    expect(api.createWorkspaceInstance).toHaveBeenCalledExactlyOnceWith({
      pve_selection_marker: vm.selection_marker,
      rdp_source_version_marker: marker,
      pool_id: inventory.id,
      pool_config_version: inventory.pool_config_version,
      proxmox_node: vm.node,
      proxmox_vm_id: vm.vm_id,
      vm_name: vm.name,
      guacamole_connection_id: options.items[0].connection_id,
      status: 'MAINTENANCE',
      vm_power_enabled: true,
    })
    expect(api.createResourceOnboardingOperation).not.toHaveBeenCalled()
    expect(wrapper.emitted('asset-registered')).toEqual([[assetReference]])
    wrapper.unmount()
  })

  it('uses the credential wizard only when no approved connection is declared', async () => {
    const { api, wrapper } = mountInventory({
      ...options,
      asset_resolution: 'NEW_CONNECTION',
      items: [],
    }, { getVmPowerAsset: vi.fn(), updateVmPowerAsset: vi.fn() })
    await openCreate(wrapper)
    expect(wrapper.find('[data-testid="onboarding-password"]').exists()).toBe(
      false,
    )
    await selectVm(wrapper)
    await fillCreateForm(wrapper, false)
    await wrapper.get('[data-testid="vm-power-enabled"]').setValue(false)
    expect(api.prepareWindowsAssetInventory).not.toHaveBeenCalled()
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(api.prepareWindowsAssetInventory).toHaveBeenCalledOnce()
    expect(wrapper.get('[data-testid="onboarding-review"]').text()).toContain('关闭')
    await wrapper.get('[data-testid="submit-onboarding"]').trigger('click')
    await flushPromises()
    expect(api.createWorkspaceInstance).not.toHaveBeenCalled()
    expect(
      api.createResourceOnboardingOperation,
    ).toHaveBeenCalledExactlyOnceWith(
      expect.objectContaining({
        pool_id: inventory.id,
        pve_selection_marker: vm.selection_marker,
        vm_power_enabled: false,
      }),
    )
    await wrapper.get('[data-testid="view-onboarded-asset"]').trigger('click')
    expect(wrapper.emitted('asset-registered')).toEqual([[assetReference]])
    expect(api.updateVmPowerAsset).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('ignores an onboarding completion from a previous administrator context', async () => {
    let complete!: (result: ResourceOnboardingOperation) => void
    const { wrapper } = mountInventory(
      { ...options, asset_resolution: 'NEW_CONNECTION', items: [] },
      {
        createResourceOnboardingOperation: vi.fn(
          () =>
            new Promise<ResourceOnboardingOperation>((resolve) => {
              complete = resolve
            }),
        ),
      },
    )
    await openCreate(wrapper)
    await selectVm(wrapper)
    await fillCreateForm(wrapper, false)
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    await wrapper.get('[data-testid="submit-onboarding"]').trigger('click')
    await wrapper.setProps({ user: { ...admin, id: 'other-synthetic-admin' } })
    await openCreate(wrapper)
    complete(
      operation({
        pool_id: inventory.id,
        status: 'COMPLETED',
        stage: 'COMPLETED',
        result_instance_id: asset.id,
      }),
    )
    await flushPromises()
    expect(wrapper.find('[data-testid="view-onboarded-asset"]').exists()).toBe(
      false,
    )
    expect(wrapper.find('[data-testid="onboarding-vm"]').exists()).toBe(true)
    expect(wrapper.emitted('completed')).toBeUndefined()
    wrapper.unmount()
  })

  it.each(['BLOCKED', undefined, 'NEW_CONNECTION'] as const)(
    'withholds credentials when the source is unavailable (%s)',
    async (assetResolution) => {
      const { api, wrapper } = mountInventory({
        ...options,
        availability: 'UNAVAILABLE',
        source_version_marker: null,
        asset_resolution: assetResolution,
        items: [],
      })
      await openCreate(wrapper)
      await selectVm(wrapper)
      expect(wrapper.text()).toContain('无法确认这台虚拟机的登记状态和连接来源')
      expect(wrapper.find('[data-testid="onboarding-password"]').exists()).toBe(
        false,
      )
      expect(
        wrapper.find('[data-testid="onboarding-register-approved"]').exists(),
      ).toBe(false)
      await wrapper.get('form').trigger('submit')
      expect(api.prepareWindowsAssetInventory).not.toHaveBeenCalled()
      wrapper.unmount()
    },
  )

  it('ignores the earlier VM response when a subsequent selection completes first', async () => {
    const other = { ...vm, vm_id: 902, selection_marker: 'c'.repeat(64) }
    let sendFirst!: (response: RegistrationRdpOptions) => void
    const { wrapper } = mountInventory(options, {
      listRegistrationVms: vi
        .fn()
        .mockResolvedValue({ availability: 'AVAILABLE', items: [vm, other] }),
      listRegistrationRdpOptions: vi
        .fn()
        .mockImplementationOnce(
          () =>
            new Promise((resolve) => {
              sendFirst = resolve
            }),
        )
        .mockResolvedValueOnce({
          ...options,
          asset_resolution: 'REGISTERED',
          registered_instance_id: asset.id,
          items: [],
        }),
    })
    await openCreate(wrapper)
    await selectVm(wrapper)
    await selectVm(wrapper, other.selection_marker)
    sendFirst({ ...options, asset_resolution: 'NEW_CONNECTION', items: [] })
    await flushPromises()
    expect(wrapper.find('[data-testid="onboarding-password"]').exists()).toBe(
      false,
    )
    expect(wrapper.get('[data-testid="onboarding-open-existing"]').text()).toBe(
      '查看现有资产',
    )
    wrapper.unmount()
  })

  it('reads back a mismatched write response by exact identity without issuing a second write', async () => {
    const otherAsset = { ...asset, guacamole_connection_id: 'different-cid' }
    const listWindowsAssets = vi
      .fn()
      .mockResolvedValueOnce({ items: [], inventory_pool_id: inventory.id })
      .mockResolvedValueOnce({
        items: [asset],
        inventory_pool_id: inventory.id,
      })
    const { api, wrapper } = mountInventory(options, {
      createWorkspaceInstance: vi.fn().mockResolvedValue(otherAsset),
      listWindowsAssets,
    })
    await openCreate(wrapper)
    await selectVm(wrapper)
    await wrapper
      .get('[data-testid="onboarding-register-approved"]')
      .trigger('click')
    await flushPromises()
    expect(wrapper.emitted('asset-registered')).toBeUndefined()
    expect(wrapper.text()).toContain('登记结果待确认')
    await wrapper.get('button[aria-label="关闭"]').trigger('click')
    await openCreate(wrapper)
    await selectVm(wrapper)
    expect(
      wrapper.find('[data-testid="onboarding-register-approved"]').exists(),
    ).toBe(false)
    await wrapper
      .get('[data-testid="confirm-approved-registration"]')
      .trigger('click')
    await flushPromises()
    expect(wrapper.emitted('asset-registered')).toEqual([[assetReference]])
    expect(api.createWorkspaceInstance).toHaveBeenCalledOnce()
    wrapper.unmount()
  })

  it('opens a conflicting existing asset at the same VM without claiming the write succeeded', async () => {
    const observed = { ...asset, guacamole_connection_id: 'different-cid' }
    const { api, wrapper } = mountInventory(options, {
      createWorkspaceInstance: vi
        .fn()
        .mockRejectedValue(new Error('network timeout')),
      listWindowsAssets: vi
        .fn()
        .mockResolvedValue({
          items: [observed],
          inventory_pool_id: inventory.id,
        }),
    })
    await openCreate(wrapper)
    await selectVm(wrapper)
    await wrapper
      .get('[data-testid="onboarding-register-approved"]')
      .trigger('click')
    await flushPromises()
    expect(wrapper.emitted('asset-registered')).toBeUndefined()
    await wrapper
      .get('[data-testid="onboarding-open-existing"]')
      .trigger('click')
    expect(wrapper.emitted('open-existing')).toEqual([[assetReference]])
    expect(api.createWorkspaceInstance).toHaveBeenCalledOnce()
    wrapper.unmount()
  })

  it('refreshes selection after a definitive conflict and opens the now-registered asset', async () => {
    const listRegistrationRdpOptions = vi
      .fn()
      .mockResolvedValueOnce(options)
      .mockResolvedValueOnce({
        ...options,
        asset_resolution: 'REGISTERED',
        registered_instance_id: asset.id,
        items: [],
      })
    const { api, wrapper } = mountInventory(options, {
      listRegistrationRdpOptions,
      createWorkspaceInstance: vi
        .fn()
        .mockRejectedValue(
          new ApiError(
            409,
            'WORKSPACE_INSTANCE_REGISTRATION_CONFLICT',
            'conflict',
          ),
        ),
    })
    await openCreate(wrapper)
    await selectVm(wrapper)
    await wrapper
      .get('[data-testid="onboarding-register-approved"]')
      .trigger('click')
    await flushPromises()
    expect(
      wrapper.find('[data-testid="onboarding-register-approved"]').exists(),
    ).toBe(false)
    expect(wrapper.text()).toContain('状态已变化，请刷新来源')
    await wrapper
      .get('[data-testid="reload-onboarding-options"]')
      .trigger('click')
    await flushPromises()
    await selectVm(wrapper)
    await wrapper
      .get('[data-testid="onboarding-open-existing"]')
      .trigger('click')
    expect(wrapper.emitted('open-existing')).toEqual([[assetReference]])
    expect(api.createWorkspaceInstance).toHaveBeenCalledOnce()
    wrapper.unmount()
  })
})

describe('ResourceOnboardingWizard', () => {
  it('registers an unassigned Windows asset against a confirmed inventory version', async () => {
    const inventory = {
      ...pool,
      id: 'inventory-redacted',
      enabled: false,
      pool_config_version: 'inventory-version-redacted',
    }
    const prepareWindowsAssetInventory = vi.fn().mockResolvedValue(inventory)
    const create = vi.fn().mockResolvedValue(
      operation({
        pool_id: inventory.id,
        status: 'COMPLETED',
        stage: 'COMPLETED',
        result_instance_id: 'asset-redacted',
      }),
    )
    const api = apiWith({
      prepareWindowsAssetInventory,
      createResourceOnboardingOperation: create,
    })
    const wrapper = mount(ResourceOnboardingWizard, {
      props: { api, user: admin, instances: [], inventoryPoolId: inventory.id },
    })
    await flushPromises()
    expect(prepareWindowsAssetInventory).not.toHaveBeenCalled()
    expect(wrapper.get('[data-testid="open-resource-onboarding"]').text()).toBe(
      '新增 Windows 资产',
    )

    await openCreate(wrapper)
    expect(prepareWindowsAssetInventory).toHaveBeenCalledOnce()
    expect(api.listWorkspacePools).not.toHaveBeenCalled()
    expect(api.listRemoteEnvironmentOptions).not.toHaveBeenCalled()
    expect(wrapper.find('[data-testid="onboarding-assignment"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="onboarding-pool-ready"]').exists()).toBe(false)
    await fillCreateForm(wrapper, false)
    await wrapper.get('form').trigger('submit')

    expect(wrapper.get('[data-testid="onboarding-review"]').text()).toContain('未分配')
    await wrapper.get('[data-testid="submit-onboarding"]').trigger('click')
    await flushPromises()
    expect(create).toHaveBeenCalledOnce()
    expect(create).toHaveBeenCalledWith(
      expect.objectContaining({
        pool_id: inventory.id,
        pool_config_version: inventory.pool_config_version,
        dedicated_environment_id: null,
      }),
    )
    expect(wrapper.text()).toContain('资产已登记，尚未分配')
    expect(wrapper.emitted('completed')).toHaveLength(1)
    expect(wrapper.text()).not.toContain('secret-not-rendered')
    wrapper.unmount()
  })

  it('keeps inventory registration blocked if the prepared pool does not match', async () => {
    const api = apiWith({
      prepareWindowsAssetInventory: vi.fn().mockResolvedValue({
        ...pool,
        id: 'unexpected',
        enabled: false,
        pool_config_version: 'inventory-version-redacted',
      }),
    })
    const wrapper = mount(ResourceOnboardingWizard, {
      props: { api, user: admin, instances: [], inventoryPoolId: 'inventory-redacted' },
    })
    await openCreate(wrapper)
    expect(wrapper.text()).toContain('无法确认资产库')
    expect(wrapper.get('[data-testid="review-onboarding"]').attributes('disabled')).toBeDefined()
    expect(api.createResourceOnboardingOperation).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('keeps the existing approved-connection surface separate and submits one reviewed create operation', async () => {
    const create = vi.fn().mockResolvedValue(
      operation({
        status: 'COMPLETED',
        stage: 'COMPLETED',
        result_instance_id: 'instance-created-redacted',
      }),
    )
    const api = apiWith({ createResourceOnboardingOperation: create })
    const wrapper = mount(ResourceOnboardingWizard, {
      props: { api, user: admin, instances: [] },
    })

    await openCreate(wrapper)
    await fillCreateForm(wrapper)
    await wrapper.get('form').trigger('submit')

    expect(wrapper.find('[data-testid="onboarding-review"]').exists()).toBe(
      true,
    )
    expect(create).not.toHaveBeenCalled()
    await wrapper.get('[data-testid="submit-onboarding"]').trigger('click')
    await flushPromises()

    expect(create).toHaveBeenCalledTimes(1)
    expect(create).toHaveBeenCalledWith({
      operation_key: expect.any(String),
      mode: 'CREATE',
      proxmox_node: vm.node,
      proxmox_vm_id: vm.vm_id,
      pve_selection_marker: vm.selection_marker,
      pool_id: pool.id,
      dedicated_environment_id: null,
      credentials: {
        hostname: '192.0.2.10',
        port: 3389,
        username: 'admin',
        password: 'secret-not-rendered',
        domain: null,
      },
    })
    expect(wrapper.text()).not.toContain('secret-not-rendered')
    expect(wrapper.text()).toContain('已登记为维护')
  })

  it('allows a configured disabled pool and binds its version after readiness confirmation', async () => {
    const disabledPool = {
      ...pool,
      enabled: false,
      pool_config_version: 'pool-config-version-redacted',
    }
    const create = vi.fn().mockResolvedValue(
      operation({
        status: 'COMPLETED',
        stage: 'COMPLETED',
        result_instance_id: 'instance-created-redacted',
      }),
    )
    const api = apiWith({
      listWorkspacePools: vi.fn().mockResolvedValue([disabledPool]),
      createResourceOnboardingOperation: create,
    })
    const wrapper = mount(ResourceOnboardingWizard, {
      props: { api, user: admin, instances: [] },
    })

    await openCreate(wrapper)
    await fillCreateForm(wrapper)
    expect(wrapper.get('[data-testid="onboarding-pool"]').text()).toContain(
      '待启用',
    )
    await wrapper.get('form').trigger('submit')
    expect(wrapper.find('[data-testid="onboarding-review"]').exists()).toBe(
      false,
    )
    expect(wrapper.text()).toContain('请确认这台 VM 已按共享池要求准备好')

    await wrapper.get('[data-testid="onboarding-pool-ready"]').setValue(true)
    await wrapper.get('form').trigger('submit')
    await wrapper.get('[data-testid="submit-onboarding"]').trigger('click')
    await flushPromises()

    expect(create).toHaveBeenCalledWith(
      expect.objectContaining({
        pool_id: pool.id,
        pool_config_version: 'pool-config-version-redacted',
      }),
    )
    expect(create.mock.calls[0][0]).not.toHaveProperty('compatibility_key')
  })

  it('fails closed for invalid business fields before review or API submission', async () => {
    const create = vi.fn()
    const wrapper = mount(ResourceOnboardingWizard, {
      props: {
        api: apiWith({ createResourceOnboardingOperation: create }),
        user: admin,
        instances: [],
      },
    })
    await openCreate(wrapper)
    await wrapper
      .get('[data-testid="onboarding-vm"]')
      .setValue(vm.selection_marker)
    await wrapper.get('[data-testid="onboarding-pool"]').setValue(pool.id)
    await wrapper
      .get('[data-testid="onboarding-hostname"]')
      .setValue('rdp://192.0.2.10/path')
    await wrapper.get('[data-testid="onboarding-port"]').setValue('70000')
    await wrapper.get('[data-testid="onboarding-username"]').setValue('admin')
    await wrapper
      .get('[data-testid="onboarding-password"]')
      .setValue('secret-not-rendered')
    await wrapper.get('form').trigger('submit')

    expect(wrapper.find('[data-testid="onboarding-review"]').exists()).toBe(
      false,
    )
    expect(wrapper.text()).toContain('请输入主机地址')
    expect(wrapper.text()).toContain('端口必须是 1 到 65535 的整数')
    expect(create).not.toHaveBeenCalled()
    expect(wrapper.text()).not.toContain('secret-not-rendered')
  })

  it('retains the same operation key for an unknown network result and never echoes credentials', async () => {
    const create = vi
      .fn()
      .mockRejectedValueOnce(new Error('network dropped'))
      .mockResolvedValueOnce(operation({ status: 'QUEUED' }))
    const wrapper = mount(ResourceOnboardingWizard, {
      props: {
        api: apiWith({ createResourceOnboardingOperation: create }),
        user: admin,
        instances: [],
      },
    })
    await openCreate(wrapper)
    await fillCreateForm(wrapper)
    await wrapper.get('form').trigger('submit')
    await wrapper.get('[data-testid="submit-onboarding"]').trigger('click')
    await flushPromises()

    expect(wrapper.find('[data-testid="retry-onboarding"]').exists()).toBe(true)
    expect(wrapper.text()).not.toContain('network dropped')
    expect(wrapper.text()).not.toContain('secret-not-rendered')
    const firstKey = create.mock.calls[0][0].operation_key
    await wrapper.get('[data-testid="retry-onboarding"]').trigger('click')
    await flushPromises()
    expect(create).toHaveBeenCalledTimes(2)
    expect(create.mock.calls[1][0].operation_key).toBe(firstKey)
    expect(wrapper.text()).not.toContain('secret-not-rendered')
  })

  it('shows the fixed unavailable reason and keeps the entry disabled when capabilities are off', async () => {
    const wrapper = mount(ResourceOnboardingWizard, {
      props: {
        api: apiWith({
          getResourceOnboardingCapabilities: vi.fn().mockResolvedValue({
            available: false,
            modes: [],
            reason_code: 'FEATURE_DISABLED',
          }),
        }),
        user: admin,
        instances: [],
      },
    })
    await flushPromises()

    expect(
      wrapper
        .get('[data-testid="open-resource-onboarding"]')
        .attributes('disabled'),
    ).toBeDefined()
    expect(
      wrapper.get('[data-testid="resource-onboarding-unavailable"]').text(),
    ).toContain('接入能力未启用')
  })

  it('shows the site-wide certificate exception while keeping NLA and no per-VM approval step', async () => {
    const wrapper = mount(ResourceOnboardingWizard, {
      props: {
        api: apiWith({
          getResourceOnboardingCapabilities: vi.fn().mockResolvedValue({
            available: true,
            modes: ['CREATE', 'CREDENTIAL_UPDATE'],
            reason_code: null,
            certificate_policy: 'COMPANY_TEST_VM_EXCEPTION',
            certificate_exception_approval:
              COMPANY_TEST_RDP_CERTIFICATE_EXCEPTION_APPROVAL,
          }),
        }),
        user: admin,
        instances: [],
      },
    })
    await flushPromises()

    const policy = wrapper.get(
      '[data-testid="resource-onboarding-certificate-policy"]',
    )
    expect(policy.text()).toContain('公司测试环境证书例外（保留NLA）')
    expect(policy.text()).toContain('不会提供逐台批准')
    expect(wrapper.find('[data-testid="onboarding-approval"]').exists()).toBe(
      false,
    )
    expect(wrapper.text()).not.toContain(
      COMPANY_TEST_RDP_CERTIFICATE_EXCEPTION_APPROVAL,
    )
    wrapper.unmount()
  })

  it('fails closed when a capability claims the exception without the fixed approval reference', async () => {
    const wrapper = mount(ResourceOnboardingWizard, {
      props: {
        api: apiWith({
          getResourceOnboardingCapabilities: vi.fn().mockResolvedValue({
            available: true,
            modes: ['CREATE', 'CREDENTIAL_UPDATE'],
            reason_code: null,
            certificate_policy: 'COMPANY_TEST_VM_EXCEPTION',
            certificate_exception_approval: 'OTHER-APPROVAL',
          }),
        }),
        user: admin,
        instances: [],
      },
    })
    await flushPromises()

    expect(
      wrapper
        .get('[data-testid="open-resource-onboarding"]')
        .attributes('disabled'),
    ).toBeDefined()
    expect(
      wrapper.get('[data-testid="resource-onboarding-unavailable"]').text(),
    ).toContain('受控证书策略暂不可用')
    expect(wrapper.text()).not.toContain('公司测试环境证书例外（保留NLA）')
    wrapper.unmount()
  })

  it('treats legacy strict capability values as strict without adding approval fields', async () => {
    const wrapper = mount(ResourceOnboardingWizard, {
      props: {
        api: apiWith({
          getResourceOnboardingCapabilities: vi.fn().mockResolvedValue({
            available: true,
            modes: ['CREATE', 'CREDENTIAL_UPDATE'],
            reason_code: null,
            certificate_policy: 'STRICT_NLA',
          }),
        }),
        user: admin,
        instances: [],
      },
    })
    await flushPromises()

    expect(
      wrapper
        .get('[data-testid="resource-onboarding-certificate-policy"]')
        .text(),
    ).toContain('严格证书校验')
    expect(wrapper.text()).not.toContain('公司测试环境证书例外（保留NLA）')
    wrapper.unmount()
  })

  it('maps CSRF and missing-endpoint failures to fixed text without echoing server messages', async () => {
    const failures = [
      {
        error: new ApiError(
          403,
          'CSRF_ORIGIN_INVALID',
          'secret-not-rendered server detail',
        ),
        text: '请求来源校验失败，请刷新页面后重试。',
      },
      {
        error: new ApiError(
          404,
          'OPERATION_NOT_FOUND',
          'secret-not-rendered endpoint detail',
        ),
        text: '当前暂时无法登记资产。请刷新后重试。',
      },
    ]
    for (const failure of failures) {
      const wrapper = mount(ResourceOnboardingWizard, {
        props: {
          api: apiWith({
            createResourceOnboardingOperation: vi
              .fn()
              .mockRejectedValue(failure.error),
          }),
          user: admin,
          instances: [],
        },
      })
      await openCreate(wrapper)
      await fillCreateForm(wrapper)
      await wrapper.get('form').trigger('submit')
      await wrapper.get('[data-testid="submit-onboarding"]').trigger('click')
      await flushPromises()
      expect(wrapper.text()).toContain(failure.text)
      expect(wrapper.text()).not.toContain('secret-not-rendered')
      expect(wrapper.find('[data-testid="retry-onboarding"]').exists()).toBe(
        false,
      )
      wrapper.unmount()
    }
  })

  it('does not render an onboarding entry for an operator', async () => {
    const api = apiWith()
    const wrapper = mount(ResourceOnboardingWizard, {
      props: { api, user: operator, instances: [] },
    })
    await wrapper.vm.openUpdateWizard(instance)
    expect(api.getAssetConnection).not.toHaveBeenCalled()
    await flushPromises()
    expect(
      wrapper.find('[data-testid="resource-onboarding-entry"]').exists(),
    ).toBe(false)
    expect(
      wrapper.find('[data-testid="open-resource-onboarding"]').exists(),
    ).toBe(false)
  })

  it('sends explicit username/domain actions for a wizard-origin credential update', async () => {
    const update = vi.fn().mockImplementation(updateResult)
    const wrapper = mount(ResourceOnboardingWizard, {
      props: {
        api: apiWith({
          createResourceOnboardingOperation: update,
        }),
        user: admin,
        instances: [instance],
      },
    })
    await flushPromises()
    expect(wrapper.find('[data-testid="open-credential-update"]').exists()).toBe(false)
    await wrapper.vm.openUpdateWizard({ ...instance, onboarding_origin: 'RESOURCE_ONBOARDING' })
    await flushPromises()
    expect(wrapper.get<HTMLInputElement>('#onboarding-password').element.value).toBe('')
    await wrapper
      .get('[data-testid="onboarding-password"]')
      .setValue('secret-not-rendered')
    await wrapper.get('#onboarding-username').setValue('new-admin')
    await wrapper.get('#onboarding-domain').setValue('')
    await wrapper.get('form').trigger('submit')
    expect(wrapper.text()).toContain('明确清空')
    expect(wrapper.html()).not.toContain('secret-not-rendered')
    await wrapper.get('[data-testid="submit-onboarding"]').trigger('click')
    await flushPromises()

    expect(update).toHaveBeenCalledWith({
      operation_key: expect.any(String),
      mode: 'CREDENTIAL_UPDATE',
      instance_id: instance.id,
      credentials: {
        revision: profile.revision,
        password: 'secret-not-rendered',
        username_action: 'SET',
        username: 'new-admin',
        domain_action: 'CLEAR',
      },
    })
    expect(wrapper.text()).not.toContain('secret-not-rendered')
    expect(wrapper.text()).toContain('连接配置已更新')
    expect(wrapper.text()).not.toContain('已登记为维护')
    wrapper.unmount()
  })

  it('checks a lost response by operation key without resending an imported asset edit', async () => {
    const update = vi.fn<(input: ResourceOnboardingUpdateInput) => Promise<never>>()
      .mockRejectedValue(new Error('offline'))
    const list = vi.fn(async () => ({
      items: [updateResult(update.mock.calls[0][0])], total: 1, offset: 0, limit: 100,
    }))
    const imported = { ...profile, username: ' 示例\\用户', domain: 'EXAMPLE ' }
    const api = apiWith({
      createResourceOnboardingOperation: update,
      getAssetConnection: vi.fn().mockResolvedValue(imported),
      listResourceOnboardingOperations: list,
    })
    const asset = { ...instance, status: 'AVAILABLE' as const, vm_power_enabled: false }
    const wrapper = mount(ResourceOnboardingWizard, { props: { api, user: admin, instances: [asset] } })
    await wrapper.vm.openUpdateWizard(asset)
    await flushPromises()
    expect(api.listResourceOnboardingOperations).not.toHaveBeenCalled()
    expect(wrapper.get<HTMLInputElement>('#onboarding-hostname').element.value).toBe(profile.hostname)
    expect(wrapper.get<HTMLInputElement>('#onboarding-username').element.value).toBe(imported.username)
    expect(wrapper.get<HTMLInputElement>('#onboarding-domain').element.value).toBe(imported.domain)
    await wrapper.get('form').trigger('submit')
    expect(wrapper.text()).toContain('请至少修改一项')
    await wrapper.get('#onboarding-hostname').setValue('desktop.example.test:3389')
    await wrapper.get('#onboarding-port').setValue('65536')
    await wrapper.get('form').trigger('submit')
    expect(wrapper.text()).toContain('请输入主机地址')
    expect(wrapper.text()).toContain('65535')
    await wrapper.get('#onboarding-hostname').setValue(profile.hostname)
    await wrapper.get('#onboarding-port').setValue('3391')
    await wrapper.get('form').trigger('submit')
    expect(wrapper.text()).toContain('沿用原密码')
    expect(wrapper.text()).toContain('其他资产的连接和文件传输不受影响')
    await wrapper.get('[data-testid="submit-onboarding"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="retry-onboarding"]').exists()).toBe(false)
    expect(wrapper.text()).toContain('勿重复提交')
    await wrapper.get('[data-testid="locate-update-operation"]').trigger('click')
    await flushPromises()
    expect(update.mock.calls[0][0]).toEqual({
      mode: 'CREDENTIAL_UPDATE', operation_key: expect.any(String), instance_id: instance.id,
      credentials: { revision: profile.revision, port: 3391, username_action: 'KEEP', domain_action: 'KEEP' },
    })
    expect(list).toHaveBeenCalledExactlyOnceWith({ instanceId: asset.id, offset: 0, limit: 100 })
    expect(update).toHaveBeenCalledOnce()
    expect(wrapper.text()).toContain('平台未验证 Windows 登录')
    expect(wrapper.emitted('completed')).toHaveLength(1)
    wrapper.unmount()
  })

  it('never reports a different asset as completed after an ambiguous update', async () => {
    const update = vi.fn<(input: ResourceOnboardingUpdateInput) => Promise<never>>()
      .mockRejectedValue(new ApiError(500, 'INTERNAL', 'sensitive'))
    const api = apiWith({
      createResourceOnboardingOperation: update,
      listResourceOnboardingOperations: vi.fn(async () => ({
        items: [{ ...updateResult(update.mock.calls[0][0]), instance_id: 'other-asset' }],
        total: 1, offset: 0, limit: 100,
      })),
      listAssetOperations: vi.fn(),
    })
    const wrapper = mount(ResourceOnboardingWizard, { props: { api, user: admin, instances: [instance] } })
    await wrapper.vm.openUpdateWizard(instance)
    await wrapper.get('#onboarding-password').setValue('private-value')
    await wrapper.get('form').trigger('submit')
    await wrapper.get('[data-testid="submit-onboarding"]').trigger('click')
    await flushPromises()
    await wrapper.get('[data-testid="locate-update-operation"]').trigger('click')
    await flushPromises()
    expect(wrapper.html()).not.toMatch(/private-value|sensitive|连接配置已更新/)
    expect(wrapper.text()).toContain('暂时无法核实')
    expect(wrapper.emitted('completed')).toBeUndefined()
    await wrapper.findAll('button').find((item) => item.text() === '查看操作记录')!.trigger('click')
    expect(wrapper.emitted('open-operations')?.[0][0]).toMatchObject({ id: instance.id })
    expect(update).toHaveBeenCalledOnce()
    wrapper.unmount()
  })

  it('rechecks an interrupted update before continuing the original task only', async () => {
    let result: ResourceOnboardingOperation
    const update = vi.fn(async (input: ResourceOnboardingUpdateInput) => {
      result = updateResult(input)
      return operation({ ...result, status: 'NEEDS_ATTENTION', stage: 'NEEDS_ATTENTION', reason_code: 'CONFIG_EFFECT_UNKNOWN' })
    })
    const read = vi.fn().mockRejectedValueOnce(new Error('private')).mockImplementation(async () => result)
    const confirm = vi.fn(async () => result)
    const api = apiWith({
      createResourceOnboardingOperation: update, getResourceOnboardingOperation: read,
      confirmResourceOnboardingOperation: confirm,
    })
    const wrapper = mount(ResourceOnboardingWizard, { props: { api, user: admin, instances: [instance] } })
    await wrapper.vm.openUpdateWizard(instance)
    await wrapper.get('#onboarding-password').setValue('private-value')
    await wrapper.get('form').trigger('submit')
    await wrapper.get('[data-testid="submit-onboarding"]').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('连接更新待核对')
    await wrapper.get('[data-testid="check-update-operation"]').trigger('click')
    await flushPromises()
    expect(read).toHaveBeenCalledExactlyOnceWith('operation-redacted')
    expect(confirm).not.toHaveBeenCalled()
    expect(wrapper.html()).not.toContain('private')
    await wrapper.get('[data-testid="confirm-onboarding"]').trigger('click')
    await flushPromises()
    expect(confirm).toHaveBeenCalledExactlyOnceWith('operation-redacted')
    expect(update).toHaveBeenCalledOnce()
    expect(wrapper.text()).toContain('连接配置已更新')
    wrapper.unmount()
  })

  it('requires fresh readback after a stale source and discards the password', async () => {
    const update = vi.fn().mockRejectedValueOnce(new ApiError(409, 'SOURCE_CHANGED', 'private message'))
      .mockImplementation(updateResult)
    const read = vi.fn().mockResolvedValueOnce(profile).mockResolvedValue({
      ...profile, hostname: 'next.example.test', revision: 'a'.repeat(64),
    })
    const api = apiWith({ getAssetConnection: read, createResourceOnboardingOperation: update })
    const wrapper = mount(ResourceOnboardingWizard, { props: { api, user: admin, instances: [instance] } })
    await wrapper.vm.openUpdateWizard(instance)
    await flushPromises()
    await wrapper.get('#onboarding-password').setValue('private-value')
    await wrapper.get('form').trigger('submit')
    await wrapper.get('[data-testid="submit-onboarding"]').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('配置已被更新')
    expect(wrapper.html()).not.toMatch(/private-value|private message|desktop.example.test/)
    expect(wrapper.find('[data-testid="review-onboarding"]').exists()).toBe(false)
    await wrapper.get('[data-testid="reload-asset-connection"]').trigger('click')
    await flushPromises()
    expect(wrapper.get<HTMLInputElement>('#onboarding-password').element.value).toBe('')
    expect(wrapper.get<HTMLInputElement>('#onboarding-hostname').element.value).toBe('next.example.test')
    await wrapper.get('#onboarding-hostname').setValue('updated.example.test')
    await wrapper.get('form').trigger('submit')
    await wrapper.get('[data-testid="submit-onboarding"]').trigger('click')
    await flushPromises()
    expect(update.mock.calls[1][0].credentials).toEqual({
      revision: 'a'.repeat(64), hostname: 'updated.example.test', username_action: 'KEEP', domain_action: 'KEEP',
    })
    expect(update.mock.calls[1][0].operation_key).not.toBe(update.mock.calls[0][0].operation_key)
    wrapper.unmount()
  })

  it.each([true, false])('polls the exact update operation after waiting for idle, matching target %s', async (matching) => {
    vi.useFakeTimers()
    let result: ResourceOnboardingOperation
    const update = vi.fn().mockImplementation(async (input: ResourceOnboardingUpdateInput) => {
      result = updateResult(input)
      return { ...result, status: 'WAITING_FOR_IDLE', stage: 'WAITING_FOR_IDLE' }
    })
    const poll = vi.fn(async () => ({ ...result, instance_id: matching ? instance.id : 'wrong-asset' }))
    const api = apiWith({ createResourceOnboardingOperation: update, getResourceOnboardingOperation: poll })
    const wrapper = mount(ResourceOnboardingWizard, { props: { api, user: admin, instances: [instance] } })
    try {
      await wrapper.vm.openUpdateWizard(instance)
      await flushPromises()
      await wrapper.get('#onboarding-password').setValue('mock-only')
      await wrapper.get('form').trigger('submit')
      await wrapper.get('[data-testid="submit-onboarding"]').trigger('click')
      await flushPromises()
      expect(wrapper.text()).toContain('等待资产可更新')
      expect(wrapper.text()).not.toContain('等待当前会话结束')
      expect(wrapper.html()).not.toContain('mock-only')
      await vi.advanceTimersByTimeAsync(1500)
      await flushPromises()
      expect(poll).toHaveBeenCalledExactlyOnceWith('operation-redacted')
      expect(update).toHaveBeenCalledOnce()
      expect(wrapper.text().includes('连接配置已更新')).toBe(matching)
      expect(Boolean(wrapper.emitted('completed'))).toBe(matching)
      expect(wrapper.text()).not.toContain('已登记为维护')
    } finally {
      wrapper.unmount()
      vi.useRealTimers()
    }
  })

  it.each([{ revision: null }, { instance_id: 'other-instance' }, { editable: false, reason_code: 'TARGET_CHANGED' }])(
    'does not expose profile fields when the response is incomplete or mismatched',
    async (change) => {
      const api = apiWith({ getAssetConnection: vi.fn().mockResolvedValue({ ...profile, ...change }) })
      const wrapper = mount(ResourceOnboardingWizard, { props: { api, user: admin, instances: [instance] } })
      await wrapper.vm.openUpdateWizard(instance)
      await flushPromises()
      expect(wrapper.find('#onboarding-hostname').exists()).toBe(false)
      expect(wrapper.find('[data-testid="review-onboarding"]').exists()).toBe(false)
      expect(wrapper.text()).not.toContain(profile.hostname)
      wrapper.unmount()
    },
  )

  it('discards late connection details after switching users', async () => {
    let resolve!: (result: typeof profile) => void
    const api = apiWith({ getAssetConnection: vi.fn(() => new Promise<typeof profile>((done) => { resolve = done })) })
    const wrapper = mount(ResourceOnboardingWizard, { props: { api, user: admin, instances: [instance] } })
    await flushPromises()
    const pending = wrapper.vm.openUpdateWizard(instance)
    await wrapper.setProps({ user: operator })
    resolve(profile)
    await pending
    expect(wrapper.find('[role="dialog"]').exists()).toBe(false)
    expect(wrapper.html()).not.toContain(profile.hostname)
    wrapper.unmount()
  })

  it('confirms a NEEDS_ATTENTION operation by original id without replaying the terminal submit', async () => {
    const create = vi.fn().mockResolvedValue(
      operation({
        status: 'NEEDS_ATTENTION',
        stage: 'NEEDS_ATTENTION',
        reason_code: 'CONFIG_EFFECT_UNKNOWN',
        credentials_received: true,
      }),
    )
    const confirm = vi.fn().mockResolvedValue(
      operation({
        status: 'COMPLETED',
        stage: 'COMPLETED',
        result_instance_id: 'instance-created-redacted',
      }),
    )
    const wrapper = mount(ResourceOnboardingWizard, {
      props: {
        api: apiWith({
          createResourceOnboardingOperation: create,
          confirmResourceOnboardingOperation: confirm,
        }),
        user: admin,
        instances: [],
      },
    })
    await openCreate(wrapper)
    await fillCreateForm(wrapper)
    await wrapper.get('form').trigger('submit')
    await wrapper.get('[data-testid="submit-onboarding"]').trigger('click')
    await flushPromises()

    expect(wrapper.find('[data-testid="confirm-onboarding"]').exists()).toBe(
      true,
    )
    await wrapper.get('[data-testid="confirm-onboarding"]').trigger('click')
    await flushPromises()
    expect(create).toHaveBeenCalledTimes(1)
    expect(confirm).toHaveBeenCalledWith('operation-redacted')
    expect(wrapper.emitted('completed')).toHaveLength(1)
    expect(wrapper.text()).toContain('已登记为维护')
    expect(wrapper.text()).not.toContain('secret-not-rendered')
  })
})
