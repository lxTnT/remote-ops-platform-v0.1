import { flushPromises, mount } from '@vue/test-utils'
import { nextTick } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import type {
  ApiCollection,
  AssetOperation,
  AvailabilitySummaryState,
  CurrentUser,
  HospitalDetailsResponse,
  PlatformApi,
  RemoteEnvironment,
  RemoteEnvironmentCollection,
  RemoteEnvironmentOption,
  WorkspaceInstanceAdmin,
  WorkspacePool,
  RegistrationRdpOptions,
} from '@/api/platform'
import {
  ApiError,
  COMPANY_TEST_RDP_CERTIFICATE_EXCEPTION_APPROVAL,
} from '@/api/platform'

import WorkspaceResources from './WorkspaceResources.vue'
import HospitalRemoteAccessAdmin from './HospitalRemoteAccessAdmin.vue'
import ResourceOnboardingWizard from './ResourceOnboardingWizard.vue'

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

const instance: WorkspaceInstanceAdmin = {
  id: 'instance-redacted',
  workspace_instance_id: 'instance-redacted',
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
  proxmox_node: 'redacted-node',
  proxmox_vm_id: 1001,
  vm_ip: '192.0.2.10',
  guacamole_connection_id: 'redacted-guacamole-id',
  compatibility_key: 'synthetic-compatible',
  compatibility_marker: 'MATCHED',
}

const secondInstance: WorkspaceInstanceAdmin = {
  ...instance,
  id: 'instance-redacted-2',
  workspace_instance_id: 'instance-redacted-2',
  vm_name: '第二个脱敏工作空间',
}

function apiWith(overrides: Partial<PlatformApi> = {}): PlatformApi {
  const api = {
    listRegistrationVms: vi.fn().mockResolvedValue({
      availability: 'AVAILABLE',
      reason: null,
      snapshot_at: '2026-10-16T00:00:00Z',
      total: 1,
      offset: 0,
      limit: 100,
      items: [
        {
          node: 'synthetic-node',
          vm_id: 901,
          name: '合成来源虚拟机',
          status: 'RUNNING',
          selection_marker: 'a'.repeat(64),
        },
      ],
    }),
    listRegistrationRdpOptions: vi.fn().mockResolvedValue({
      availability: 'AVAILABLE',
      reason: null,
      source_version_marker: '11111111-1111-4111-8111-111111111111',
      items: [
        {
          connection_id: 'synthetic-new-cid',
          display_label: 'synthetic-new-cid',
          protocol: 'rdp',
          compatibility_marker: 'STRICT',
          source_version_marker: '11111111-1111-4111-8111-111111111111',
        },
      ],
    }),
    getProxmoxRefreshStatus: vi.fn(),
    listWorkspacePools: vi.fn().mockResolvedValue([pool]),
    listAdminWorkspaceInstances: vi.fn().mockResolvedValue([instance]),
    listRemoteEnvironments: vi
      .fn()
      .mockResolvedValue(environmentPage([], 0, 0)),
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
  const listAdminWorkspaceInstances = api.listAdminWorkspaceInstances
  let listedInstances: WorkspaceInstanceAdmin[] = [instance]
  if (listAdminWorkspaceInstances) {
    api.listAdminWorkspaceInstances = vi.fn(async (query) => {
      const result = await listAdminWorkspaceInstances(query)
      listedInstances = [...result]
      return result
    })
  }
  if (
    !Object.prototype.hasOwnProperty.call(
      overrides,
      'getAdminWorkspaceInstance',
    )
  ) {
    api.getAdminWorkspaceInstance = vi.fn(async (id) => {
      const listedInstance = listedInstances.find((item) => item.id === id)
      if (!listedInstance) throw new Error('Admin instance detail not found')
      return listedInstance
    })
  }
  return api
}

function environmentFixture(
  index: number,
  overrides: Partial<RemoteEnvironment> = {},
): RemoteEnvironment {
  const available = index % 2 === 0
  const maintenance = !available && index % 4 === 1
  const reusePending = available && index % 10 === 0
  const configurationError = !available && !maintenance
  const requestable = available && !reusePending
  const status = available
    ? 'ENABLED'
    : maintenance
      ? 'MAINTENANCE'
      : 'CONFIGURING'
  return {
    id: 'environment-redacted-' + index,
    hospital_id: 'hospital-redacted-' + (index % 3),
    name: 'B合成环境-' + String(index).padStart(2, '0'),
    environment_type: available ? 'TEST' : 'PRODUCTION',
    vpn_vendor: null,
    vpn_auth_type: null,
    workspace_policy: 'DEDICATED',
    workspace_pool_id: null,
    status,
    instructions: null,
    computed_state: requestable
      ? 'READY'
      : maintenance
        ? 'DISABLED'
        : 'CONFIGURATION_ERROR',
    status_category: reusePending
      ? 'REUSE_PENDING'
      : available
        ? 'AVAILABLE'
        : maintenance
          ? 'MAINTENANCE'
          : 'CONFIGURATION_ERROR',
    requestable,
    availability_error_code: configurationError
      ? 'WORKSPACE_POOL_INVALID'
      : null,
    evaluation: {
      computed_state: requestable
        ? 'READY'
        : maintenance
          ? 'DISABLED'
          : 'CONFIGURATION_ERROR',
      requestable,
      reason_codes: configurationError ? ['WORKSPACE_POOL_INVALID'] : [],
      checks: [
        {
          key: 'ENVIRONMENT_ENABLED',
          passed: available,
          reason_code:
            available || maintenance ? null : 'ENVIRONMENT_NOT_ENABLED',
        },
      ],
      members: [
        {
          instance_id: 'member-redacted-' + index,
          workspace_name: '工作空间-' + index,
          safe: requestable,
          reason_codes: reusePending
            ? ['INSTANCE_REUSE_NOT_READY']
            : available
              ? []
              : maintenance
                ? ['INSTANCE_NOT_AVAILABLE']
                : ['INSTANCE_REUSE_NOT_READY'],
        },
      ],
      member_count: 1,
      safe_member_count: requestable ? 1 : 0,
    },
    ...overrides,
  }
}

function environmentPage(
  items: RemoteEnvironment[],
  total: number,
  offset: number,
  summaryState: AvailabilitySummaryState | null = null,
): RemoteEnvironmentCollection {
  const page = items as RemoteEnvironmentCollection
  page.total = total
  page.offset = offset
  page.limit = 10
  page.applied_summary_query = {
    summary_state: summaryState,
    summary_sort: 'CAPACITY',
  }
  return page
}

function deferred<T>(): {
  promise: Promise<T>
  resolve: (value: T) => void
  reject: (reason?: unknown) => void
} {
  let resolve!: (value: T) => void
  let reject!: (reason?: unknown) => void
  const promise = new Promise<T>((resolvePromise, rejectPromise) => {
    resolve = resolvePromise
    reject = rejectPromise
  })
  return { promise, resolve, reject }
}

function environmentOption(id: string, name: string): RemoteEnvironmentOption {
  return {
    id,
    name,
    hospital_id: 'hospital-redacted-options',
    status: 'ENABLED',
    workspace_policy: 'DEDICATED',
  }
}

function optionPage(
  items: RemoteEnvironmentOption[],
  total: number,
  offset: number,
) {
  return { items, total, offset, limit: 20 }
}

describe('WorkspaceResources', () => {
  beforeEach(() => {
    // jsdom does not implement native modal open/close.
    Object.defineProperty(HTMLDialogElement.prototype, 'showModal', {
      configurable: true,
      value(this: HTMLDialogElement) { this.open = true },
    })
    Object.defineProperty(HTMLDialogElement.prototype, 'close', {
      configurable: true,
      value(this: HTMLDialogElement) { this.open = false },
    })
  })

  afterEach(() => {
    vi.useRealTimers()
    Object.defineProperty(document, 'hidden', {
      configurable: true,
      value: false,
    })
    window.history.replaceState({}, '', '/')
  })

  it('filters dashboard issues against live activity without mislabeling occupied or wakeable assets', async () => {
    const activity = {
      observed_at: '2026-12-21T06:00:00Z', hospital_count: 2, occupied: false,
      occupant_name: null, expected_release_at: null, last_used_at: '2026-12-21T04:00:00Z',
      idle_since: '2026-12-21T05:52:00Z', idle_due_at: null, wakeable: false,
      unavailable: false, unavailable_reason: null, power_issue: null, power_phase: null,
    }
    const items = [
      { ...instance, activity: { ...activity, unavailable: true, unavailable_reason: 'INSTANCE_OFFLINE' } },
      { ...secondInstance, activity: { ...activity, power_issue: 'REVIEW' } },
      { ...instance, id: 'idle', activity: { ...activity, idle_due_at: '2026-12-21T06:22:00Z' } },
      { ...instance, id: 'cold', linked_environment_ids: ['one', 'two', 'three'], activity: { ...activity, wakeable: true } },
      { ...instance, id: 'busy', activity: {
        ...activity, occupied: true, occupant_name: '示例同事', expected_release_at: '2026-12-21T07:00:00Z',
      } },
    ]
    const api = apiWith({ listWindowsAssets: vi.fn().mockResolvedValue({ items, inventory_pool_id: pool.id }) })
    const wrapper = mount(WorkspaceResources, { props: { api, user: admin, initialAssetSection: 'unavailable' } })
    await flushPromises()
    expect(wrapper.findAll('[data-windows-asset-id]')).toHaveLength(1)
    expect(wrapper.text()).toContain('工作空间处于离线状态')
    await wrapper.setProps({ initialAssetSection: 'power' })
    expect(wrapper.text()).toContain('自动启停待检查')
    const filter = wrapper.get('[data-testid="asset-activity-filter"]')
    await filter.setValue('shutdown')
    expect(wrapper.text()).toContain('22 分钟后关机')
    expect(wrapper.text()).toContain('闲置 8 分钟')
    await filter.setValue('occupied')
    expect(wrapper.text()).toContain('示例同事')
    expect(wrapper.text()).toContain('预计释放')
    await filter.setValue('wakeable')
    expect(wrapper.findAll('[data-windows-asset-id]')).toHaveLength(1)
    expect(wrapper.get('[data-windows-asset-id="cold"]').text()).toContain('可唤醒')
    expect(wrapper.text()).toContain('2 家医院 · 3 个环境')
    await wrapper.get('[data-testid="asset-inventory-clear"]').trigger('click')
    expect(wrapper.findAll('[data-windows-asset-id]')).toHaveLength(5)
    wrapper.unmount()
  })

  it.each([
    ['APPLYING', '正在更新连接', '此资产暂不接受新申请。'],
    ['NEEDS_ATTENTION', '连接更新待核对', '请在操作记录中核对原任务'],
  ] as const)('limits the %s connection notice and action to the reserved asset', async (status, label, hint) => {
    const activity = {
      observed_at: '2026-12-21T06:00:00Z', hospital_count: 1, occupied: false,
      occupant_name: null, expected_release_at: null, last_used_at: null, idle_since: null,
      idle_due_at: null, wakeable: false, unavailable: false, unavailable_reason: null,
      power_issue: null, power_phase: null,
    }
    const items: WorkspaceInstanceAdmin[] = [
      { ...instance, status: 'AVAILABLE', activity: {
        ...activity, unavailable: true, unavailable_reason: 'RESOURCE_ONBOARDING_IN_PROGRESS',
        connection_update_status: status, connection_update_reason: status === 'APPLYING' ? 'NONE' : 'CONFIG_EFFECT_UNKNOWN',
      } },
      { ...secondInstance, status: 'AVAILABLE', activity },
    ]
    const api = apiWith({
      getAssetConnection: vi.fn(),
      listWindowsAssets: vi.fn().mockResolvedValue({ items, inventory_pool_id: pool.id }),
      listAssetOperations: vi.fn().mockResolvedValue({ items: [], total: 0, offset: 0, limit: 20 }),
    })
    const wrapper = mount(WorkspaceResources, { props: { api, user: admin } })
    try {
      await flushPromises()
      const target = wrapper.get(`[data-windows-asset-id="${instance.id}"]`)
      const other = wrapper.get(`[data-windows-asset-id="${secondInstance.id}"]`)
      expect(target.text()).toContain(label)
      expect(target.text()).toContain(hint)
      expect(target.find('[data-testid="edit-asset-connection"]').exists()).toBe(false)
      expect(other.text()).not.toContain(label)
      expect(other.text()).toContain('可用')
      expect(other.get('[data-testid="edit-asset-connection"]').attributes('disabled')).toBeUndefined()
      expect(wrapper.text()).not.toContain('受控资源来源未启用或已失效')
      await target.get('[data-testid="asset-inventory-detail"]').trigger('click')
      await flushPromises()
      expect(wrapper.get('dialog').text()).toContain(label)
      expect(wrapper.get('[data-testid="edit-detail-connection"]').attributes('disabled')).toBeDefined()
      await wrapper.get('[data-testid="close-asset-detail"]').trigger('click')
      await target.get('[data-testid="check-connection-operation"]').trigger('click')
      await flushPromises()
      expect(api.listAssetOperations).toHaveBeenCalledExactlyOnceWith(
        expect.objectContaining({ instanceId: instance.id }),
      )
      expect(api.getAssetConnection).not.toHaveBeenCalled()
    } finally {
      wrapper.unmount()
    }
  })

  it.each([true, false])('resolves waiting edits from history after closing the wizard, received=%s', async (received) => {
    const task: AssetOperation = {
      id: 'awaiting-operation', instance_id: instance.id, actor_name: '测试操作人',
      occurred_at: '2026-12-21T03:00:00Z', vm_id: instance.proxmox_vm_id, previous_vm_id: null,
      kind: 'CREDENTIAL_UPDATE', status: 'AWAITING_INPUT', reason_code: 'INPUT_REQUIRED',
    }
    const pending = {
      id: task.id, instance_id: task.instance_id, mode: task.kind, proxmox_vm_id: task.vm_id,
      proxmox_node: instance.proxmox_node, status: task.status, stage: task.status,
      reason_code: task.reason_code, credentials_received: false,
    }
    const submit = vi.fn().mockImplementation(async ({ operation_key }) => ({ ...pending, operation_key }))
    const read = vi.fn().mockResolvedValue(pending)
    const confirm = vi.fn().mockImplementation(async () => {
      task.status = received ? 'NEEDS_ATTENTION' : 'FAILED'
      task.reason_code = received ? 'NONE' : 'INPUT_NOT_RECEIVED'
      return { ...pending, status: task.status, reason_code: task.reason_code, credentials_received: received }
    })
    const api = apiWith({
      listWindowsAssets: vi.fn().mockResolvedValue({ items: [instance], inventory_pool_id: pool.id }),
      getAssetConnection: vi.fn().mockResolvedValue({
        instance_id: instance.id, editable: true, reason_code: null, occupant_name: null,
        hostname: 'desktop.example.test', port: 3389, username: 'fixture', domain: null, revision: 'a'.repeat(64),
      }),
      getResourceOnboardingCapabilities: vi.fn().mockResolvedValue({
        available: true, modes: ['CREDENTIAL_UPDATE'], reason_code: null,
      }),
      createResourceOnboardingOperation: submit,
      getResourceOnboardingOperation: read,
      resolveResourceOnboardingInput: confirm,
      confirmResourceOnboardingOperation: vi.fn(),
      listAssetOperations: vi.fn().mockImplementation(async () => ({
        items: [{ ...task }, { ...task, id: 'create-task', kind: 'CREATE', status: 'AWAITING_INPUT', reason_code: 'INPUT_REQUIRED' }],
        total: 2, limit: 20, offset: 0,
      })),
    })
    const props = { api, user: admin }
    const editor = mount(WorkspaceResources, { props })
    try {
      await flushPromises()
      await editor.get('[data-testid="edit-asset-connection"]').trigger('click')
      await flushPromises()
      await editor.get('#onboarding-password').setValue('private-fixture')
      await editor.get('[aria-labelledby="resource-onboarding-title"] form').trigger('submit')
      await editor.get('[data-testid="submit-onboarding"]').trigger('click')
      await flushPromises()
      expect(editor.text()).toContain('处理等待输入')
      await editor.get('[data-testid="close-onboarding-result"]').trigger('click')
      expect(editor.find('[aria-labelledby="resource-onboarding-title"]').exists()).toBe(false)
    } finally {
      editor.unmount()
    }
    const history = mount(WorkspaceResources, { props })
    const buttons = (name: string) => history.findAll('button').filter((button) => button.text() === name)
    try {
      await flushPromises()
      await history.get('[data-testid="open-asset-operations"]').trigger('click')
      await flushPromises()
      expect(buttons('处理等待输入')).toHaveLength(1)
      await buttons('核对原操作')[0].trigger('click')
      await flushPromises()
      expect(read).toHaveBeenCalledExactlyOnceWith(task.id)
      expect(confirm).not.toHaveBeenCalled()
      await buttons('处理等待输入')[0].trigger('click')
      await flushPromises()
      const prompt = history.get('dialog')
      expect(prompt.text()).toContain('VM 1001')
      expect(prompt.text()).toContain('配置服务确认未收到连接信息')
      expect(prompt.text()).toContain('释放这台资产的预留')
      expect(prompt.text()).toContain('需要重新编辑连接')
      expect(prompt.text()).toContain('只核对原任务')
      await buttons('取消')[0].trigger('click')
      await flushPromises()
      expect(confirm).not.toHaveBeenCalled()
      await buttons('处理等待输入')[0].trigger('click')
      await flushPromises()
      await buttons('核实并处理')[0].trigger('click')
      await flushPromises()
      expect(confirm).toHaveBeenCalledExactlyOnceWith(task.id)
      expect(api.confirmResourceOnboardingOperation).not.toHaveBeenCalled()
      expect(submit).toHaveBeenCalledOnce()
      expect(history.html()).not.toContain('private-fixture')
      expect(buttons('处理等待输入')).toHaveLength(0)
      if (received) {
        expect(history.text()).toContain('连接更新待核对')
        expect(buttons('继续原任务')).toHaveLength(1)
        expect(history.text()).not.toContain('资产预留已释放')
      } else {
        expect(history.text()).toContain('资产预留已释放')
        expect(history.text()).toContain('请重新编辑连接')
      }
    } finally {
      history.unmount()
    }
  })

  it('filters operation history and reconciles only the matching original task', async () => {
    const task: AssetOperation = {
      id: 'original-operation', instance_id: instance.id, actor_name: '测试操作人',
      occurred_at: '2026-12-21T03:00:00Z', vm_id: 879, previous_vm_id: null,
      kind: 'CREDENTIAL_UPDATE', status: 'NEEDS_ATTENTION', reason_code: 'CONFIG_EFFECT_UNKNOWN',
    }
    const rebound: AssetOperation = {
      ...task, id: 'binding', kind: 'REBIND', previous_vm_id: 879,
      vm_id: 889, status: 'COMPLETED', reason_code: null,
    }
    const listAssetOperations = vi.fn(async ({ status }) => ({
      items: status === 'COMPLETED' ? [rebound] : [task], total: 1, limit: 20, offset: 0,
    }))
    const confirmResourceOnboardingOperation = vi.fn().mockResolvedValue({
      id: task.id, instance_id: instance.id, mode: task.kind, proxmox_vm_id: 879, status: 'COMPLETED',
    })
    const api = apiWith({
      listWindowsAssets: vi.fn().mockResolvedValue({ items: [instance], inventory_pool_id: pool.id }),
      listAssetOperations, confirmResourceOnboardingOperation,
      getResourceOnboardingOperation: vi.fn().mockResolvedValue({ id: 'unrelated', status: 'COMPLETED' }),
      createResourceOnboardingOperation: vi.fn(),
    })
    const wrapper = mount(WorkspaceResources, { props: { api, user: admin, initialAssetSection: 'operations' } })
    const button = (text: string) => wrapper.findAll('button').find((candidate) => candidate.text() === text)!
    try {
      await flushPromises()
      expect(listAssetOperations).toHaveBeenCalledWith(expect.objectContaining({ status: 'ISSUES' }))
      expect(wrapper.text()).toContain('测试操作人')
      expect(wrapper.text()).toContain('VM 879')
      expect(wrapper.text()).toContain('配置生效情况待核对')
      await button('核对原操作').trigger('click')
      await flushPromises()
      expect(wrapper.text()).toContain('暂时无法核实')
      expect(confirmResourceOnboardingOperation).not.toHaveBeenCalled()
      await button('继续原任务').trigger('click')
      await flushPromises()
      expect(wrapper.get('dialog').text()).toContain('VM 879')
      await button('确认继续').trigger('click')
      await flushPromises()
      expect(confirmResourceOnboardingOperation).toHaveBeenCalledWith(task.id)
      expect(wrapper.text()).toContain('任务状态再次发生变化')
      expect(api.createResourceOnboardingOperation).not.toHaveBeenCalled()
      await wrapper.get('[data-testid="operation-status"]').setValue('COMPLETED')
      await flushPromises()
      expect(wrapper.text()).toMatch(/VM 879 →\s+VM 889/)
      expect(wrapper.text()).not.toContain('核对原操作')
      await wrapper.setProps({ initialAssetSection: undefined })
      await flushPromises()
      await wrapper.get('[data-testid="asset-inventory-detail"]').trigger('click')
      await flushPromises()
      await wrapper.get('[data-testid="detail-asset-operations"]').trigger('click')
      await flushPromises()
      expect(listAssetOperations).toHaveBeenLastCalledWith(expect.objectContaining({ instanceId: instance.id }))
      await button('查看当前资产').trigger('click')
      await flushPromises()
      expect(wrapper.get('[data-windows-asset-id]').text()).toContain('VM 1001')
      expect(wrapper.text()).toContain('已定位现有 Windows 资产')
    } finally {
      wrapper.unmount()
    }
  })

  it('shows inventory assets as unassigned and keeps the stock pool out of maintenance', async () => {
    const inventory = { ...pool, id: 'inventory-redacted', name: '库存内部池' }
    const stockAsset = {
      ...secondInstance,
      pool_id: inventory.id,
      vm_name: '未分配测试资产',
    }
    const linkedAsset = {
      ...secondInstance,
      id: 'linked-test-asset',
      vm_name: '待复核关联测试资产',
      pool_id: inventory.id,
      asset_is_unassigned: false,
      linked_environment_ids: ['a', 'b'],
      reuse_status: 'CLEANUP_REQUIRED' as const,
    }
    const api = apiWith({
      listWorkspacePools: vi.fn().mockResolvedValue([pool, inventory]),
      listWindowsAssets: vi.fn().mockResolvedValue({
        items: [instance, stockAsset, linkedAsset],
        inventory_pool_id: inventory.id,
      }),
    })
    const wrapper = mount(WorkspaceResources, { props: { api, user: admin } })
    await flushPromises()

    expect(wrapper.get('#instance-list-title').text()).toBe('Windows 资产')
    expect(api.listWindowsAssets).toHaveBeenCalledOnce()
    expect(api.listAdminWorkspaceInstances).not.toHaveBeenCalled()
    expect(wrapper.find('#pool-list-title').exists()).toBe(false)
    const stockRow = wrapper.findAll('tr').find((row) => row.text().includes(stockAsset.vm_name))!
    expect(stockRow.findAll('td')[1].text()).toBe('未分配')
    expect(stockRow.findAll('button').map((button) => button.text())).toEqual([
      stockAsset.vm_name,
      '更新运行状态',
    ])
    const linkedRow = wrapper.findAll('tr').find((row) => row.text().includes(linkedAsset.vm_name))!
    expect(linkedRow.findAll('td')[1].text()).toBe('2 个环境')
    expect(linkedRow.findAll('button').some((button) => button.text() === '复用复核')).toBe(true)
    await linkedRow.get('[data-testid="asset-inventory-detail"]').trigger('click')
    expect(wrapper.get('dialog[aria-labelledby="asset-detail-title"]').text()).toContain('更换已准备目标')
    expect(wrapper.text()).not.toContain('高级管理')
    expect(wrapper.text()).not.toContain(pool.name)
    expect(wrapper.text()).not.toContain(inventory.name)
    expect(wrapper.findAll('button').some((button) => button.text() === '复用复核')).toBe(true)
    wrapper.unmount()
  })

  it('reads only the selected connection from the row or detail, including the current occupant', async () => {
    const asset = { ...instance, status: 'IN_USE' as const }
    const getAssetConnection = vi.fn().mockResolvedValue({
      instance_id: asset.id, editable: false, reason_code: 'WORKSPACE_IN_USE', occupant_name: '示例同事',
    })
    const api = apiWith({
      getAssetConnection, getVmPowerAsset: vi.fn(),
      listWindowsAssets: vi.fn().mockResolvedValue({ items: [asset], inventory_pool_id: pool.id }),
    })
    const wrapper = mount(WorkspaceResources, { props: { api, user: admin } })
    await flushPromises()
    expect(getAssetConnection).not.toHaveBeenCalled()
    const row = wrapper.get('[data-windows-asset-id]')
    expect(row.text()).toContain('资产设置')
    await row.get('[data-testid="edit-asset-connection"]').trigger('click')
    await flushPromises()
    expect(getAssetConnection).toHaveBeenCalledExactlyOnceWith(asset.id)
    const dialog = wrapper.get('[aria-labelledby="resource-onboarding-title"]')
    expect(dialog.text()).toContain('当前占用人：示例同事')
    expect(dialog.find('input').exists()).toBe(false)
    expect(dialog.find('[data-testid="review-onboarding"]').exists()).toBe(false)
    await dialog.get('button[aria-label="关闭"]').trigger('click')
    await row.get('[data-testid="asset-inventory-detail"]').trigger('click')
    await flushPromises()
    expect(wrapper.get('dialog').text()).toContain('自动启停')
    await wrapper.get('[data-testid="edit-detail-connection"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[aria-labelledby="asset-detail-title"]').exists()).toBe(false)
    expect(getAssetConnection).toHaveBeenCalledTimes(2)
    expect(getAssetConnection).toHaveBeenLastCalledWith(asset.id)
    expect(wrapper.get('[aria-labelledby="resource-onboarding-title"]').text()).toContain('当前占用人：示例同事')
    wrapper.unmount()
  })

  it('restores an offline inventory asset without legacy pool fields or premature availability', async () => {
    const asset = {
      ...instance, status: 'OFFLINE' as const, asset_is_unassigned: true,
      compatibility_key: null, compatibility_configured: false,
    }
    const api = apiWith({
      getAssetConnection: vi.fn(),
      getVmPowerAsset: vi.fn(),
      getAdminWorkspaceInstance: vi.fn().mockResolvedValue(asset),
      listWindowsAssets: vi.fn().mockResolvedValue({ items: [asset], inventory_pool_id: pool.id }),
    })
    const wrapper = mount(WorkspaceResources, { props: { api, user: admin } })
    await flushPromises()
    await wrapper.get('[data-windows-asset-id]').findAll('button')
      .find((button) => button.text() === '资产设置')!.trigger('click')
    await flushPromises()
    const dialog = wrapper.get('[aria-labelledby="resource-dialog-title"]')
    expect(dialog.text()).toContain('资产尚未分配')
    expect(dialog.find('#instance-compatibility').exists()).toBe(false)
    expect(dialog.get('#instance-status option[value="AVAILABLE"]').attributes('disabled')).toBeDefined()
    await dialog.get('#instance-status').setValue('MAINTENANCE')
    await dialog.get('form').trigger('submit')
    await flushPromises()
    expect(api.updateWorkspaceInstance).toHaveBeenCalledExactlyOnceWith(asset.id, {
      vm_name: asset.vm_name, status: 'MAINTENANCE',
    })
    wrapper.unmount()
  })

  it('edits an unassigned Windows asset preference in one request before its power worker is ready', async () => {
    const asset = { ...instance, asset_is_unassigned: true, vm_power_enabled: true, vm_power_revision: 3 }
    const api = apiWith({
      getVmPowerAsset: vi.fn(),
      updateVmPowerAsset: vi.fn(),
      getAdminWorkspaceInstance: vi.fn().mockResolvedValue(asset),
      listWindowsAssets: vi.fn().mockResolvedValue({ items: [asset], inventory_pool_id: pool.id }),
    })
    const wrapper = mount(WorkspaceResources, { props: { api, user: admin } })
    await flushPromises()
    await wrapper.get('[data-windows-asset-id]').findAll('button')
      .find((button) => button.text() === '编辑')!.trigger('click')
    await flushPromises()
    const dialog = wrapper.get('[aria-labelledby="resource-dialog-title"]')
    const checkbox = dialog.get<HTMLInputElement>('[data-testid="vm-power-enabled"]')
    expect(checkbox.element.checked).toBe(true)
    await checkbox.setValue(false)
    await dialog.get('form').trigger('submit')
    await flushPromises()
    expect(api.updateWorkspaceInstance).toHaveBeenCalledExactlyOnceWith(asset.id, {
      vm_power_enabled: false, vm_power_revision: 3,
    })
    expect(api.updateVmPowerAsset).not.toHaveBeenCalled()
    expect(api.getVmPowerAsset).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('combines asset search and status, assignment and reuse filters without concealing an empty match', async () => {
    const items: WorkspaceInstanceAdmin[] = [
      { ...instance, vm_name: 'Ops Alpha', proxmox_vm_id: 112, linked_environment_ids: [] },
      { ...secondInstance, vm_name: 'Ops Beta', proxmox_vm_id: 113,
        linked_environment_ids: ['target-environment'], status: 'AVAILABLE', reuse_status: 'READY' },
      { ...instance, id: 'legacy-asset', workspace_instance_id: 'legacy-asset', vm_name: '旧资产', proxmox_vm_id: 114 },
    ]
    const api = apiWith({ listWindowsAssets: vi.fn().mockResolvedValue({ items, inventory_pool_id: 'inventory-redacted' }) })
    const wrapper = mount(WorkspaceResources, { props: { api, user: admin } })
    await flushPromises()

    const rows = () => wrapper.findAll('[data-windows-asset-id]').map((row) => row.attributes('data-windows-asset-id'))
    const search = wrapper.get('[data-testid="asset-inventory-search"]')
    await search.setValue('oPs')
    expect(rows()).toEqual([instance.id, secondInstance.id])
    await wrapper.get('[data-testid="asset-inventory-status"]').setValue('MAINTENANCE')
    await wrapper.get('[data-testid="asset-inventory-assignment"]').setValue('unassigned')
    await wrapper.get('[data-testid="asset-inventory-reuse"]').setValue('CLEANUP_REQUIRED')
    expect(rows()).toEqual([instance.id])
    await search.setValue('vm 113')
    expect(rows()).toEqual([])
    expect(wrapper.text()).toContain('没有符合筛选条件的资产')
    expect(wrapper.text()).not.toContain('暂无 Windows 资产')
    await wrapper.get('[data-testid="asset-inventory-clear"]').trigger('click')
    await search.setValue('VM 113')
    expect(rows()).toEqual([secondInstance.id])
    await search.setValue('')
    expect(wrapper.get('[data-windows-asset-id="legacy-asset"]').text()).toContain('关联待确认')
    await wrapper.get('[data-testid="asset-inventory-assignment"]').setValue('assigned')
    expect(rows()).toEqual([secondInstance.id])
    expect(api.listWindowsAssets).toHaveBeenCalledOnce()
    wrapper.unmount()
  })

  it('locates network issues from the dashboard and replaces a historical address after recheck', async () => {
    const network = {
      state: 'WAIT_DHCP', mode: 'AUTO', reason: 'DHCP_PENDING', ipv4: '192.0.2.100',
      revision: 3, observed_at: '2026-11-10T10:00:00Z', failures: 1, agent_enabled: true,
    }
    const api = apiWith({
      listWindowsAssets: vi.fn().mockResolvedValue({
        items: [
          { ...instance, network },
          { ...secondInstance, network: { ...network, state: 'OFFLINE', reason: 'VM_OFFLINE' } },
        ],
        inventory_pool_id: pool.id,
      }),
      checkAssetNetwork: vi.fn().mockResolvedValue({ ...network, ipv4: '192.0.2.101', state: 'READY', reason: null }),
    })
    const wrapper = mount(WorkspaceResources, { props: { api, user: admin, initialAssetSection: 'network' } })
    await flushPromises()
    expect(wrapper.findAll('[data-windows-asset-id]')).toHaveLength(1)
    expect(wrapper.text()).toContain('上次 IPv4：192.0.2.100')
    await wrapper.get('[data-testid="asset-inventory-detail"]').trigger('click')
    const panel = wrapper.get('[aria-label="资产网络"]')
    expect(panel.text()).toContain('暂未取得有效 IPv4')
    await panel.get('button').trigger('click')
    await flushPromises()
    expect(api.checkAssetNetwork).toHaveBeenCalledExactlyOnceWith(instance.id, expect.any(AbortSignal))
    expect(panel.text()).toContain('IPv4：192.0.2.101')
    expect(wrapper.findAll('[data-windows-asset-id]')).toHaveLength(0)
    wrapper.unmount()
  })

  it('retries an unavailable association and navigates using only an exactly read-back environment', async () => {
    const asset = { ...instance, linked_environment_ids: ['env-confirmed', 'env-missing'] }
    const confirmed = { ...environmentOption('env-confirmed', '测试环境'), hospital_name: '测试医院' }
    const listRemoteEnvironmentOptions = vi.fn()
      .mockRejectedValueOnce(new Error('temporary failure'))
      .mockResolvedValueOnce(optionPage([confirmed, environmentOption('not-associated', '不相关环境')], 2, 0))
    const api = apiWith({
      listWindowsAssets: vi.fn().mockResolvedValue({ items: [asset], inventory_pool_id: pool.id }),
      listRemoteEnvironmentOptions,
    })
    const wrapper = mount(WorkspaceResources, { props: { api, user: admin } })
    await flushPromises()
    expect(listRemoteEnvironmentOptions).not.toHaveBeenCalled()
    await wrapper.get('[data-testid="asset-linked-environments"]').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('关联环境读取失败。')
    expect(wrapper.find('[data-testid="asset-linked-environment"]').exists()).toBe(false)
    await wrapper.get('.asset-linked-environment-panel .link-button').trigger('click')
    await flushPromises()
    expect(listRemoteEnvironmentOptions).toHaveBeenLastCalledWith({ ids: ['env-confirmed', 'env-missing'], limit: 50 })
    expect(wrapper.text()).toContain('部分关联环境暂未确认。')
    expect(wrapper.text()).not.toContain('不相关环境')
    const link = wrapper.get('[data-testid="asset-linked-environment"]')
    expect(link.text()).toBe('测试医院 / 测试环境')
    await link.trigger('click')
    expect(window.location.pathname).toBe('/admin/resources')
    const query = new URLSearchParams(window.location.search)
    expect(query.get('hospital_id')).toBe(confirmed.hospital_id)
    expect(query.get('environment_id')).toBe(confirmed.id)
    wrapper.unmount()
  })

  it('ignores a late association response after opening another asset', async () => {
    const items = [
      { ...instance, linked_environment_ids: ['first-linked'] },
      { ...secondInstance, linked_environment_ids: ['second-linked'] },
    ]
    let fulfillFirst!: (page: ReturnType<typeof optionPage>) => void
    const listRemoteEnvironmentOptions = vi.fn()
      .mockImplementationOnce(() => new Promise((resolve) => { fulfillFirst = resolve }))
      .mockResolvedValueOnce(optionPage([environmentOption('second-linked', '当前核对环境')], 1, 0))
    const api = apiWith({
      listWindowsAssets: vi.fn().mockResolvedValue({ items, inventory_pool_id: pool.id }),
      listRemoteEnvironmentOptions,
    })
    const wrapper = mount(WorkspaceResources, { props: { api, user: admin } })
    await flushPromises()
    const toggles = wrapper.findAll('[data-testid="asset-linked-environments"]')
    await toggles[0].trigger('click')
    await wrapper.get('[data-testid="close-asset-detail"]').trigger('click')
    await toggles[1].trigger('click')
    await flushPromises()
    fulfillFirst(optionPage([environmentOption('first-linked', '过期核对环境')], 1, 0))
    await flushPromises()
    expect(wrapper.get('[data-testid="asset-linked-environment"]').text()).toBe('当前核对环境')
    expect(wrapper.text()).not.toContain('过期核对环境')
    wrapper.unmount()
  })

  it('opens the selected asset with its observation and keeps filter and focus after Escape', async () => {
    vi.useFakeTimers({ toFake: ['Date'] })
    vi.setSystemTime(new Date('2000-01-01T00:00:00Z'))
    const oldObservation = {
      ...instance,
      freshness: {
        server_time: '2026-08-15T00:20:00Z',
        data_updated_at: '2026-08-15T00:00:00Z',
        last_successful_refresh_at: '2026-08-15T00:20:00Z',
      },
      linked_environment_ids: ['one-target'],
    }
    const api = apiWith({
      listWindowsAssets: vi.fn().mockResolvedValue({
        items: [oldObservation, { ...secondInstance, linked_environment_ids: ['other-target'] }],
        inventory_pool_id: pool.id,
      }),
      listRemoteEnvironmentOptions: vi.fn().mockResolvedValue(optionPage([
        environmentOption('one-target', '当前资产环境'),
      ], 1, 0)),
      getVmPowerAsset: vi.fn(),
      getVmSnapshots: vi.fn(),
      getWorkspaceBindingHistory: vi.fn(),
    })
    const wrapper = mount(WorkspaceResources, { attachTo: document.body, props: { api, user: admin } })
    await flushPromises()
    expect(api.listRemoteEnvironmentOptions).not.toHaveBeenCalled()
    const status = wrapper.get<HTMLSelectElement>('[data-testid="asset-inventory-status"]')
    await status.setValue('MAINTENANCE')
    const trigger = wrapper.get<HTMLButtonElement>('[data-testid="asset-inventory-detail"]')
    trigger.element.focus()
    await trigger.trigger('click')
    await flushPromises()

    const dialog = wrapper.get<HTMLDialogElement>('dialog[aria-labelledby="asset-detail-title"]')
    expect(dialog.element.open).toBe(true)
    expect(dialog.get('h2').text()).toBe(oldObservation.vm_name)
    expect(dialog.text()).toContain('观测已陈旧（上次：运行中）')
    expect(dialog.text()).toContain('待复核')
    expect(dialog.text()).toContain('当前资产环境')
    expect(dialog.text()).toContain('自动启停')
    expect(dialog.text()).toContain('磁盘快照')
    expect(dialog.text()).toContain('绑定历史')
    expect(api.listRemoteEnvironmentOptions).toHaveBeenCalledExactlyOnceWith({ ids: ['one-target'], limit: 50 })
    expect(api.getVmPowerAsset).not.toHaveBeenCalled()
    expect(api.getVmSnapshots).not.toHaveBeenCalled()
    expect(api.getWorkspaceBindingHistory).not.toHaveBeenCalled()
    expect(document.activeElement).toBe(dialog.get('[data-testid="close-asset-detail"]').element)

    await dialog.trigger('cancel')
    expect(wrapper.find('dialog').exists()).toBe(false)
    expect(status.element.value).toBe('MAINTENANCE')
    expect(document.activeElement).toBe(trigger.element)
    await trigger.trigger('click')
    await wrapper.setProps({ user: { ...admin, role: 'OPERATOR' } })
    expect(wrapper.find('dialog').exists()).toBe(false)
    expect(wrapper.find('[data-testid="asset-inventory-detail"]').exists()).toBe(false)
    wrapper.unmount()
  })

  it('opens the existing snapshot workflow and reads only the selected asset', async () => {
    const api = apiWith({
      listWindowsAssets: vi.fn().mockResolvedValue({
        items: [instance, { ...secondInstance, proxmox_status_reason: 'binding_changed' }],
        inventory_pool_id: pool.id,
      }),
      getVmSnapshots: vi.fn().mockResolvedValue({
        can_operate: false, reason_code: 'SNAPSHOT_TARGET_BUSY',
        snapshots: [], operations: [], active_operation_id: null,
      }),
    })
    const wrapper = mount(WorkspaceResources, { attachTo: document.body, props: { api, user: admin } })
    await flushPromises()
    const secondAsset = wrapper.get(`[data-windows-asset-id="${secondInstance.id}"]`)
    const trigger = secondAsset.get('[data-testid="asset-inventory-detail"]')
    await trigger.trigger('click')
    expect(wrapper.get('dialog').text()).toContain('绑定已变更，待重新观测')
    expect(api.getVmSnapshots).not.toHaveBeenCalled()
    await wrapper.get('dialog').findAll('button')
      .find((button) => button.text() === '磁盘快照')!.trigger('click')
    await flushPromises()

    expect(wrapper.find('[aria-labelledby="asset-detail-title"]').exists()).toBe(false)
    const snapshots = wrapper.get('[aria-labelledby="snapshot-heading"]')
    expect(snapshots.text()).toContain(secondInstance.vm_name)
    expect(snapshots.text()).toContain('待释放完成后刷新')
    expect(api.getVmSnapshots).toHaveBeenCalledExactlyOnceWith(secondInstance.id, expect.any(AbortSignal))
    await snapshots.findAll('button')
      .find((button) => button.text() === '关闭')!.trigger('click')
    expect(document.activeElement).toBe(trigger.element)
    wrapper.unmount()
  })

  it('opens binding history for the selected asset and returns focus to that asset', async () => {
    const api = apiWith({
      listWindowsAssets: vi.fn().mockResolvedValue({
        items: [instance, secondInstance], inventory_pool_id: pool.id,
      }),
      getWorkspaceBindingHistory: vi.fn().mockResolvedValue({
        items: [], total: 0, offset: 0, limit: 20,
      }),
    })
    const wrapper = mount(WorkspaceResources, { attachTo: document.body, props: { api, user: admin } })
    await flushPromises()
    const trigger = wrapper.get(`[data-windows-asset-id="${secondInstance.id}"] [data-testid="asset-inventory-detail"]`)
    await trigger.trigger('click')
    await wrapper.get('[aria-labelledby="asset-detail-title"]').findAll('button')
      .find((button) => button.text() === '绑定历史')!.trigger('click')
    await flushPromises()
    expect(api.getWorkspaceBindingHistory).toHaveBeenCalledExactlyOnceWith(secondInstance.id, { offset: 0, limit: 20 })
    const history = wrapper.get('[aria-labelledby="rebind-title"]')
    expect(history.text()).toContain('暂无受控绑定变更记录')
    await history.findAll('button').find((button) => button.text() === '关闭')!.trigger('click')
    expect(document.activeElement).toBe(trigger.element)
    wrapper.unmount()
  })

  it('focuses the exact requested asset on fresh readback and removes only conflicting filters', async () => {
    const asset = { ...secondInstance, proxmox_vm_id: 112 }
    const listWindowsAssets = vi.fn().mockResolvedValue({ items: [instance, asset], inventory_pool_id: pool.id })
    const api = apiWith({ listWindowsAssets })
    const wrapper = mount(WorkspaceResources, { attachTo: document.body, props: { api, user: admin } })
    await flushPromises()
    await wrapper.get('[data-testid="asset-inventory-search"]').setValue('VM 1001')
    await wrapper.get('[data-testid="asset-inventory-status"]').setValue('MAINTENANCE')
    expect(wrapper.find(`[data-windows-asset-id="${asset.id}"]`).exists()).toBe(false)

    await wrapper.setProps({ initialAssetId: asset.id })
    await flushPromises()
    expect(listWindowsAssets).toHaveBeenCalledTimes(2)
    expect(wrapper.get<HTMLInputElement>('[data-testid="asset-inventory-search"]').element.value).toBe('')
    expect(wrapper.get<HTMLSelectElement>('[data-testid="asset-inventory-status"]').element.value).toBe('MAINTENANCE')
    expect(document.activeElement).toBe(wrapper.get(`[data-windows-asset-id="${asset.id}"]`).element)
    await wrapper.setProps({ initialAssetId: 'missing-asset' })
    await flushPromises()
    expect(wrapper.text()).toContain('未在当前资产库找到该资产。')
    wrapper.unmount()
  })

  it.each([
    ['open-existing', '已定位现有 Windows 资产。'],
    ['asset-registered', 'Windows 资产已登记，可在医院远程配置中选择。'],
  ] as const)('shows one inventory entry and focuses the asset after %s readback', async (event, message) => {
    const inventory = { ...pool, id: 'inventory-redacted' }
    const asset = { ...secondInstance, pool_id: inventory.id }
    const sameNameAsset = { ...instance, vm_name: asset.vm_name, pool_id: inventory.id }
    const listWindowsAssets = vi.fn()
      .mockResolvedValueOnce({ items: [sameNameAsset], inventory_pool_id: inventory.id })
      .mockResolvedValueOnce({ items: [sameNameAsset, asset], inventory_pool_id: inventory.id })
    const api = apiWith({
      listWindowsAssets,
      prepareWindowsAssetInventory: vi.fn(),
    })
    const wrapper = mount(WorkspaceResources, {
      attachTo: document.body,
      props: { api, user: admin },
    })
    await flushPromises()

    const buttons = wrapper.findAll('.page-actions button').map((button) => button.text())
    expect(buttons.filter((label) => label === '新增 Windows 资产')).toHaveLength(1)
    expect(buttons).not.toContain('使用已批准的 RDP 连接')
    expect(wrapper.find(`[data-windows-asset-id="${asset.id}"]`).exists()).toBe(false)

    wrapper.getComponent(ResourceOnboardingWizard).vm.$emit(event, asset)
    await flushPromises()

    const row = wrapper.get(`[data-windows-asset-id="${asset.id}"]`)
    expect(listWindowsAssets).toHaveBeenCalledTimes(2)
    expect(row.text()).toContain(asset.vm_name)
    expect(document.activeElement).toBe(row.element)
    expect(wrapper.text()).toContain(message)
    expect(wrapper.find('[role="dialog"]').exists()).toBe(false)
    expect(api.getAdminWorkspaceInstance).not.toHaveBeenCalled()
    expect(api.createWorkspaceInstance).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it.each([
    { ...instance },
    { ...secondInstance, proxmox_vm_id: secondInstance.proxmox_vm_id + 1 },
  ])('leaves the result unconfirmed if readback returns a different physical asset', async (observedAsset) => {
    const inventory = { ...pool, id: 'inventory-redacted' }
    const api = apiWith({
      prepareWindowsAssetInventory: vi.fn(),
      listWindowsAssets: vi.fn().mockResolvedValue({ items: [observedAsset], inventory_pool_id: inventory.id }),
    })
    const wrapper = mount(WorkspaceResources, {
      attachTo: document.body,
      props: { api, user: admin },
    })
    await flushPromises()
    const trigger = wrapper.get<HTMLButtonElement>('[data-testid="refresh-resources"]')
    trigger.element.focus()

    wrapper.getComponent(ResourceOnboardingWizard).vm.$emit('asset-registered', secondInstance)
    await flushPromises()

    expect(api.listWindowsAssets).toHaveBeenCalledTimes(2)
    expect(wrapper.text()).toContain('暂未能在资产库确认该资产')
    expect(wrapper.text()).not.toContain('Windows 资产已登记')
    expect(document.activeElement).not.toBe(wrapper.get(`[data-windows-asset-id="${observedAsset.id}"]`).element)
    expect(api.createWorkspaceInstance).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('renders the effective site-wide certificate exception through the onboarding entry', async () => {
    const api = apiWith({
      getResourceOnboardingCapabilities: vi.fn().mockResolvedValue({
        available: true,
        modes: ['CREATE', 'CREDENTIAL_UPDATE'],
        reason_code: null,
        certificate_policy: 'COMPANY_TEST_VM_EXCEPTION',
        certificate_exception_approval:
          COMPANY_TEST_RDP_CERTIFICATE_EXCEPTION_APPROVAL,
      }),
    })
    const wrapper = mount(WorkspaceResources, { props: { api, user: admin } })
    await flushPromises()

    expect(
      wrapper
        .get('[data-testid="resource-onboarding-certificate-policy"]')
        .text(),
    ).toContain('公司测试环境证书例外（保留NLA）')
    expect(wrapper.find('[data-testid="onboarding-approval"]').exists()).toBe(
      false,
    )
    wrapper.unmount()
  })

  it('keeps the last resource lists when an active-state poll fails', async () => {
    vi.useFakeTimers()
    Object.defineProperty(document, 'hidden', {
      configurable: true,
      value: false,
    })
    const activeInstance = { ...instance, status: 'IN_USE' as const }
    const listWorkspacePools = vi.fn().mockResolvedValue([pool])
    const listAdminWorkspaceInstances = vi
      .fn()
      .mockResolvedValueOnce([activeInstance])
      .mockRejectedValue(new Error('resource poll failed'))
    const listRemoteEnvironments = vi
      .fn()
      .mockResolvedValueOnce(environmentPage([], 0, 0))
      .mockRejectedValue(new Error('resource poll failed'))
    const api = apiWith({
      listWorkspacePools,
      listAdminWorkspaceInstances,
      listRemoteEnvironments,
    })
    const wrapper = mount(WorkspaceResources, { props: { api, user: admin } })
    await flushPromises()

    await vi.advanceTimersByTimeAsync(15_000)
    expect(listAdminWorkspaceInstances).toHaveBeenCalledTimes(2)
    expect(wrapper.text()).toContain('脱敏工作空间')
    expect(
      wrapper.find('[data-testid="resource-checklist-panel"]').exists(),
    ).toBe(true)
    expect(wrapper.text()).toContain('状态可能陈旧')
    wrapper.unmount()
  })

  it('forces an immediate list read-back after an instance Proxmox refresh', async () => {
    const listAdminWorkspaceInstances = vi
      .fn()
      .mockResolvedValueOnce([instance])
      .mockResolvedValueOnce([{ ...instance, proxmox_status: 'STOPPED' }])
    const refreshWorkspaceInstance = vi.fn().mockResolvedValue({
      ...instance,
      proxmox_status: 'STOPPED',
    })
    const api = apiWith({
      listAdminWorkspaceInstances,
      refreshWorkspaceInstance,
    })
    const wrapper = mount(WorkspaceResources, { props: { api, user: admin } })
    await flushPromises()

    const refresh = wrapper
      .findAll('button')
      .find((button) => button.text() === '更新运行状态')
    expect(refresh).toBeDefined()
    await refresh!.trigger('click')
    await flushPromises()

    expect(refreshWorkspaceInstance).toHaveBeenCalledWith(instance.id)
    expect(listAdminWorkspaceInstances).toHaveBeenCalledTimes(2)
    expect(wrapper.text()).toContain('已停止')
    wrapper.unmount()
  })

  it('keeps resource setup prominent and places the guide in the additional-actions menu', async () => {
    const api = apiWith()
    const wrapper = mount(WorkspaceResources, { props: { api, user: admin } })
    await flushPromises()

    expect(wrapper.get('.page-actions .primary-button').text()).toContain('配置医院远程访问')
    expect(wrapper.find('[data-testid="view-current-occupancy"]').exists()).toBe(false)
    expect(wrapper.get('.page-actions details [data-testid="assets-manual-link"]').attributes('href')).toBe('/help?chapter=windows-assets')
    wrapper.unmount()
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
    expect(checklist.text()).toContain('待复用检查')
    expect(checklist.text()).toContain('工作空间清理未完成')
    expect(checklist.text()).toContain('已排除成员')
    expect(checklist.text()).toContain('可用性摘要')
    expect(checklist.text()).toContain('状态待确认')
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

  it('repairs an old empty pool through the guarded fill operation', async () => {
    const emptyPool = {
      ...pool,
      enabled: false,
      compatibility_configured: false,
      member_count: 0,
      ready_member_count: 0,
      pool_config_version: undefined,
    }
    const updateWorkspacePool = vi.fn().mockResolvedValue({
      ...emptyPool,
      compatibility_configured: true,
      pool_config_version: 'pool-config-version-redacted',
    })
    const api = apiWith({
      listWorkspacePools: vi.fn().mockResolvedValue([emptyPool]),
      updateWorkspacePool,
    })
    const wrapper = mount(WorkspaceResources, { props: { api, user: admin } })
    await flushPromises()

    await wrapper
      .findAll('button')
      .find((button) => button.text() === '补填兼容性')
      ?.trigger('click')
    await wrapper.get('#pool-compatibility').setValue('synthetic-compatible')
    await wrapper.get('[role="dialog"] form').trigger('submit')
    await flushPromises()

    expect(updateWorkspacePool).toHaveBeenCalledWith(emptyPool.id, {
      compatibility_key: 'synthetic-compatible',
      fill_missing_compatibility: true,
    })
  })

  it('keeps the hospital context when handing off to the two registration methods', async () => {
    const hospital: HospitalDetailsResponse = {
      id: 'hospital-context-redacted',
      external_hospital_id: 'external-hospital-redacted',
      feishu_record_id: 'record-redacted',
      name: '脱敏医院',
      source_status: 'ACTIVE',
      enabled: true,
      remote_status: 'CONFIGURING',
      source_updated_at: null,
      last_synced_at: null,
      remote_environments: [],
    }
    const api = apiWith({
      getHospital: vi.fn().mockResolvedValue(hospital),
      listWindowsAssets: vi.fn().mockResolvedValue({
        items: [instance],
        inventory_pool_id: 'inventory-redacted',
      }),
      prepareWindowsAssetInventory: vi.fn(),
    })
    const wrapper = mount(WorkspaceResources, {
      props: {
        api,
        user: admin,
        initialHospitalId: hospital.id,
      },
    })
    await flushPromises()

    const access = wrapper.findComponent(HospitalRemoteAccessAdmin)
    expect(access.exists()).toBe(true)
    access.vm.$emit('resource-action', {
      kind: 'register',
      hospitalId: hospital.id,
      environmentId: 'environment-context',
      poolId: pool.id,
    })
    await flushPromises()

    expect(
      wrapper.get('[data-testid="registration-context-panel"]').text(),
    ).toContain('准备新 RDP 连接并登记')
    expect(wrapper.find('[data-testid="context-approved-rdp"]').exists()).toBe(
      true,
    )
    await wrapper.get('[data-testid="context-approved-rdp"]').trigger('click')
    await flushPromises()
    expect(wrapper.get<HTMLSelectElement>('#instance-pool').element.value).toBe(pool.id)
    expect(api.prepareWindowsAssetInventory).not.toHaveBeenCalled()
    await wrapper
      .get('[aria-labelledby="resource-dialog-title"] [aria-label="关闭"]')
      .trigger('click')
    const readsBeforeReturn = vi.mocked(api.getHospital).mock.calls.length
    await wrapper
      .findAll('button')
      .find((button) => button.text() === '返回医院配置')!
      .trigger('click')
    await flushPromises()
    expect(access.props('resourceReturn')).toEqual({
      hospitalId: hospital.id,
      environmentId: 'environment-context',
      poolId: pool.id,
    })
    expect(api.getHospital).toHaveBeenLastCalledWith(hospital.id)
    expect(api.getHospital).toHaveBeenCalledTimes(readsBeforeReturn + 1)
    expect(
      wrapper.find('[data-testid="registration-context-panel"]').exists(),
    ).toBe(false)
    wrapper.unmount()
  })

  it('manages the exact newly created pool through review and enable, then returns its identity', async () => {
    const hospitalId = 'hospital-new-pool'
    let createdPool: WorkspacePool | undefined
    let member: WorkspaceInstanceAdmin | undefined
    const api = apiWith({
      listWorkspacePools: vi
        .fn()
        .mockImplementation(async () => [
          pool,
          ...(createdPool ? [createdPool] : []),
        ]),
      createWorkspacePool: vi.fn(async () => {
        createdPool = {
          ...pool,
          id: 'created-pool',
          name: '本轮新建共享池',
          member_count: 0,
        }
        return createdPool
      }),
      listAdminWorkspaceInstances: vi.fn(async (query) =>
        query?.poolId === 'created-pool'
          ? member
            ? [member]
            : []
          : [instance],
      ),
      verifyWorkspaceReuse: vi.fn(async () => {
        member = { ...member!, reuse_status: 'READY', status: 'AVAILABLE' }
        createdPool = { ...createdPool!, ready_member_count: 1 }
        return member
      }),
      updateWorkspacePool: vi.fn(async () => {
        createdPool = { ...createdPool!, enabled: true }
        return createdPool
      }),
    })
    const wrapper = mount(WorkspaceResources, {
      attachTo: document.body,
      props: { api, user: admin, initialHospitalId: hospitalId },
    })
    await flushPromises()
    const access = wrapper.getComponent(HospitalRemoteAccessAdmin)
    access.vm.$emit('resource-action', { kind: 'new-pool', hospitalId })
    await nextTick()
    await wrapper.get('#pool-name').setValue('本轮新建共享池')
    await wrapper.get('#pool-compatibility').setValue('test-only-compatibility')
    await wrapper
      .get('[aria-labelledby="resource-dialog-title"] form')
      .trigger('submit')
    await flushPromises()

    const row = wrapper.get('[data-context-resource-id="created-pool"]')
    expect(row.text()).toContain('本轮新建共享池')
    expect(document.activeElement).toBe(row.element)
    expect(
      wrapper.get('[aria-labelledby="pool-list-title"]').text(),
    ).not.toContain(pool.name)
    expect(api.listAdminWorkspaceInstances).toHaveBeenLastCalledWith({
      limit: 100,
      poolId: 'created-pool',
    })
    expect(api.updateWorkspacePool).not.toHaveBeenCalled()

    await row
      .findAll('button')
      .find((button) => button.text() === '登记首台 VM')!
      .trigger('click')
    expect(
      wrapper.find('[data-testid="registration-context-panel"]').exists(),
    ).toBe(true)
    await wrapper.get('[data-testid="context-approved-rdp"]').trigger('click')
    await flushPromises()
    expect(
      (wrapper.get('#instance-pool').element as HTMLSelectElement).value,
    ).toBe('created-pool')
    await wrapper
      .get('[aria-labelledby="resource-dialog-title"] [aria-label="关闭"]')
      .trigger('click')
    await flushPromises()
    expect(
      wrapper
        .findAll('button')
        .some((button) => button.text() === '返回医院配置'),
    ).toBe(true)

    member = {
      ...instance,
      id: 'new-member',
      workspace_instance_id: 'new-member',
      pool_id: 'created-pool',
    }
    createdPool = { ...createdPool!, member_count: 1 }
    await wrapper.get('[data-testid="refresh-resources"]').trigger('click')
    await flushPromises()
    await wrapper
      .findAll('button')
      .find((button) => button.text() === '复用复核')!
      .trigger('click')
    await wrapper
      .get('[aria-labelledby="resource-dialog-title"]')
      .findAll('button')
      .find((button) => button.text() === '确认复用复核')!
      .trigger('click')
    await flushPromises()
    expect(api.verifyWorkspaceReuse).toHaveBeenCalledWith(
      'new-member',
      expect.objectContaining({ confirmed: true }),
    )
    await row
      .findAll('button')
      .find((button) => button.text() === '启用')!
      .trigger('click')
    await flushPromises()
    expect(api.updateWorkspacePool).toHaveBeenCalledWith('created-pool', {
      enabled: true,
    })
    expect(row.text()).toContain('启用')

    await wrapper
      .findAll('button')
      .find((button) => button.text() === '返回医院配置')!
      .trigger('click')
    await flushPromises()
    expect(access.props('resourceReturn')).toEqual({
      hospitalId,
      environmentId: undefined,
      poolId: 'created-pool',
    })
    expect(
      wrapper.find('[data-context-resource-id="created-pool"]').exists(),
    ).toBe(false)
    wrapper.unmount()
  })

  it('reads the exact targeted instance and rejects a stale assignment without routing an action', async () => {
    const getAdminWorkspaceInstance = vi.fn().mockResolvedValue({
      ...secondInstance,
      pool_id: 'different-pool',
    })
    const api = apiWith({ getAdminWorkspaceInstance })
    const wrapper = mount(WorkspaceResources, {
      props: { api, user: admin, initialHospitalId: 'hospital-instance' },
    })
    await flushPromises()
    wrapper
      .getComponent(HospitalRemoteAccessAdmin)
      .vm.$emit('resource-action', {
        kind: 'instance',
        hospitalId: 'hospital-instance',
        environmentId: 'environment-instance',
        instanceId: secondInstance.id,
        poolId: pool.id,
      })
    await flushPromises()
    expect(getAdminWorkspaceInstance).toHaveBeenLastCalledWith(
      secondInstance.id,
    )
    expect(wrapper.text()).toContain('当前资源无法确认')
    expect(
      wrapper.find('[aria-labelledby="instance-list-title"]').exists(),
    ).toBe(false)
    expect(api.refreshWorkspaceInstance).not.toHaveBeenCalled()
    expect(api.verifyWorkspaceReuse).not.toHaveBeenCalled()
  })

  it('discards a targeted instance reply when navigation selects another hospital', async () => {
    const detail = deferred<WorkspaceInstanceAdmin>()
    const api = apiWith({
      getAdminWorkspaceInstance: vi.fn().mockReturnValue(detail.promise),
    })
    const wrapper = mount(WorkspaceResources, {
      props: { api, user: admin, initialHospitalId: 'hospital-instance-old' },
    })
    await flushPromises()
    const access = wrapper.getComponent(HospitalRemoteAccessAdmin)
    access.vm.$emit('resource-action', {
      kind: 'instance',
      hospitalId: 'hospital-instance-old',
      environmentId: 'environment-instance',
      instanceId: secondInstance.id,
      poolId: pool.id,
    })
    await flushPromises()
    await wrapper.setProps({ initialHospitalId: 'hospital-instance-new' })
    detail.resolve(secondInstance)
    await flushPromises()
    expect(access.props('initialHospitalId')).toBe('hospital-instance-new')
    expect(access.props('resourceReturn')).toBeUndefined()
    expect(
      wrapper
        .find('[aria-labelledby="hospital-resource-action-title"]')
        .exists(),
    ).toBe(false)
    expect(api.refreshWorkspaceInstance).not.toHaveBeenCalled()
  })

  it('targets the exact instance and waits for an explicit runtime refresh', async () => {
    const getAdminWorkspaceInstance = vi.fn().mockResolvedValue(secondInstance)
    const api = apiWith({ getAdminWorkspaceInstance })
    const wrapper = mount(WorkspaceResources, {
      attachTo: document.body,
      props: { api, user: admin, initialHospitalId: 'hospital-instance' },
    })
    await flushPromises()
    wrapper
      .getComponent(HospitalRemoteAccessAdmin)
      .vm.$emit('resource-action', {
        kind: 'instance',
        hospitalId: 'hospital-instance',
        environmentId: 'environment-instance',
        instanceId: secondInstance.id,
        poolId: pool.id,
      })
    await flushPromises()
    const row = wrapper.get('[data-context-resource-id="instance-redacted-2"]')
    expect(row.text()).toContain(secondInstance.vm_name)
    expect(document.activeElement).toBe(row.element)
    expect(api.refreshWorkspaceInstance).not.toHaveBeenCalled()
    await row
      .findAll('button')
      .find((button) => button.text() === '更新运行状态')!
      .trigger('click')
    await flushPromises()
    expect(api.refreshWorkspaceInstance).toHaveBeenCalledExactlyOnceWith(
      secondInstance.id,
    )
    expect(getAdminWorkspaceInstance).toHaveBeenCalledTimes(2)
    wrapper.unmount()
  })

  it('preserves unknown new-pool creation context and blocks resubmission after leaving the modal', async () => {
    const hospitalId = 'hospital-unknown-pool'
    const createWorkspacePool = vi
      .fn()
      .mockRejectedValue(new TypeError('offline'))
    const api = apiWith({ createWorkspacePool })
    const wrapper = mount(WorkspaceResources, {
      props: { api, user: admin, initialHospitalId: hospitalId },
    })
    await flushPromises()
    const access = wrapper.getComponent(HospitalRemoteAccessAdmin)
    const action = { kind: 'new-pool', hospitalId }
    access.vm.$emit('resource-action', action)
    await nextTick()
    await wrapper.get('#pool-name').setValue('结果未知的池')
    await wrapper.get('#pool-compatibility').setValue('test-only-compatibility')
    await wrapper
      .get('[aria-labelledby="resource-dialog-title"] form')
      .trigger('submit')
    await flushPromises()
    const dialog = wrapper.get('[aria-labelledby="resource-dialog-title"]')
    expect(
      dialog.get('button[type="submit"]').attributes('disabled'),
    ).toBeDefined()
    expect(dialog.text()).toContain('共享池保存结果待确认')
    await dialog.get('[aria-label="关闭"]').trigger('click')
    await wrapper
      .findAll('button')
      .find((button) => button.text() === '返回医院配置')!
      .trigger('click')
    await flushPromises()
    expect(access.props('resourceReturn')).toEqual({
      hospitalId,
      environmentId: undefined,
      poolId: undefined,
    })
    access.vm.$emit('resource-action', action)
    await flushPromises()
    expect(
      wrapper.find('[aria-labelledby="resource-dialog-title"]').exists(),
    ).toBe(false)
    expect(wrapper.text()).toContain('共享池创建结果待确认')
    expect(createWorkspacePool).toHaveBeenCalledTimes(1)
    await wrapper
      .findAll('button')
      .find((button) => button.text() === '选用现有共享池')!
      .trigger('click')
    await flushPromises()
    expect(
      wrapper.find('[data-context-resource-id="pool-redacted"]').exists(),
    ).toBe(true)
    expect(createWorkspacePool).toHaveBeenCalledTimes(1)
  })

  it('preserves the new hospital modal when the previous hospital registration resolves', async () => {
    const registration = deferred<WorkspaceInstanceAdmin>()
    const createWorkspaceInstance = vi
      .fn()
      .mockReturnValue(registration.promise)
    const api = apiWith({ createWorkspaceInstance })
    const wrapper = mount(WorkspaceResources, {
      props: { api, user: admin, initialHospitalId: 'hospital-old-write' },
    })
    await flushPromises()
    const access = wrapper.getComponent(HospitalRemoteAccessAdmin)
    access.vm.$emit('resource-action', {
      kind: 'register',
      hospitalId: 'hospital-old-write',
      poolId: pool.id,
    })
    await flushPromises()
    await wrapper.get('[data-testid="context-approved-rdp"]').trigger('click')
    await flushPromises()
    await wrapper.get('#registration-vm').setValue('a'.repeat(64))
    await flushPromises()
    await wrapper.get('#registration-rdp').setValue('synthetic-new-cid')
    await wrapper
      .get('[aria-labelledby="resource-dialog-title"] form')
      .trigger('submit')
    expect(createWorkspaceInstance).toHaveBeenCalledTimes(1)

    await wrapper.setProps({ initialHospitalId: 'hospital-new-write' })
    access.vm.$emit('resource-action', {
      kind: 'new-pool',
      hospitalId: 'hospital-new-write',
    })
    await flushPromises()
    await wrapper.get('#pool-name').setValue('新医院正在编辑的共享池')
    registration.resolve(instance)
    await flushPromises()
    expect((wrapper.get('#pool-name').element as HTMLInputElement).value).toBe(
      '新医院正在编辑的共享池',
    )
    expect(wrapper.text()).not.toContain('工作空间资源已创建')
    expect(api.createWorkspacePool).not.toHaveBeenCalled()
  })

  it('keeps a late reuse failure out of the new hospital modal', async () => {
    const verification = deferred<WorkspaceInstanceAdmin>()
    const verifyWorkspaceReuse = vi.fn().mockReturnValue(verification.promise)
    const api = apiWith({ verifyWorkspaceReuse })
    const wrapper = mount(WorkspaceResources, {
      props: { api, user: admin, initialHospitalId: 'hospital-old-reuse' },
    })
    await flushPromises()
    const access = wrapper.getComponent(HospitalRemoteAccessAdmin)
    access.vm.$emit('resource-action', {
      kind: 'instance',
      hospitalId: 'hospital-old-reuse',
      poolId: pool.id,
      instanceId: instance.id,
    })
    await flushPromises()
    await wrapper
      .findAll('button')
      .find((button) => button.text() === '复用复核')!
      .trigger('click')
    await wrapper
      .findAll('button')
      .find((button) => button.text() === '确认复用复核')!
      .trigger('click')
    expect(verifyWorkspaceReuse).toHaveBeenCalledTimes(1)

    await wrapper.setProps({ initialHospitalId: 'hospital-new-reuse' })
    access.vm.$emit('resource-action', {
      kind: 'new-pool',
      hospitalId: 'hospital-new-reuse',
    })
    await flushPromises()
    verification.reject(
      new ApiError(422, 'WORKSPACE_REUSE_INVALID', 'input rejected'),
    )
    await flushPromises()
    expect(wrapper.find('#pool-name').exists()).toBe(true)
    expect(wrapper.find('#resource-modal-error').exists()).toBe(false)
  })

  it.each([
    new TypeError('offline'),
    new ApiError(408, 'TIMEOUT', 'timed out'),
    new ApiError(503, 'UNAVAILABLE', 'backend unavailable'),
    new ApiError(409, 'HTTP_ERROR', 'unstructured response'),
  ])(
    'blocks another contextual reuse submission until exact readback after %s',
    async (error) => {
      const verifyWorkspaceReuse = vi.fn().mockRejectedValue(error)
      const getAdminWorkspaceInstance = vi
        .fn()
        .mockResolvedValueOnce(instance)
        .mockResolvedValueOnce(instance)
        .mockResolvedValue({
          ...instance,
          reuse_status: 'READY',
          status: 'AVAILABLE',
        })
      const api = apiWith({ verifyWorkspaceReuse, getAdminWorkspaceInstance })
      const wrapper = mount(WorkspaceResources, {
        props: {
          api,
          user: admin,
          initialHospitalId: 'hospital-unknown-reuse',
        },
      })
      await flushPromises()
      wrapper
        .getComponent(HospitalRemoteAccessAdmin)
        .vm.$emit('resource-action', {
          kind: 'instance',
          hospitalId: 'hospital-unknown-reuse',
          poolId: pool.id,
          instanceId: instance.id,
        })
      await flushPromises()
      const button = (label: string) =>
        wrapper.findAll('button').find((item) => item.text() === label)!
      await button('复用复核').trigger('click')
      await button('确认复用复核').trigger('click')
      await flushPromises()
      expect(wrapper.text()).toContain(
        '复用复核结果待确认。请返回列表刷新并核对。',
      )
      expect(button('确认复用复核').attributes('disabled')).toBeDefined()
      await button('确认复用复核').trigger('click')
      await wrapper
        .get('[aria-labelledby="resource-dialog-title"] [aria-label="关闭"]')
        .trigger('click')
      expect(button('复用复核结果待确认').attributes('disabled')).toBeDefined()
      await button('复用复核结果待确认').trigger('click')
      expect(verifyWorkspaceReuse).toHaveBeenCalledTimes(1)

      await wrapper.get('[data-testid="refresh-resources"]').trigger('click')
      await flushPromises()
      expect(
        wrapper.get('[data-context-resource-id="instance-redacted"]').text(),
      ).toContain('可复用')
      expect(wrapper.text()).not.toContain('复用复核结果待确认')
      expect(verifyWorkspaceReuse).toHaveBeenCalledTimes(1)
    },
  )

  it('holds an uncertain pool state change across the hospital return until exact readback', async () => {
    let visiblePool = { ...pool }
    const updateWorkspacePool = vi
      .fn()
      .mockRejectedValue(
        new ApiError(503, 'UNAVAILABLE', 'upstream unavailable'),
      )
    const api = apiWith({
      listWorkspacePools: vi.fn(async () => [visiblePool]),
      updateWorkspacePool,
    })
    const hospitalId = 'hospital-pool-state'
    const wrapper = mount(WorkspaceResources, {
      props: { api, user: admin, initialHospitalId: hospitalId },
    })
    await flushPromises()
    const access = wrapper.getComponent(HospitalRemoteAccessAdmin)
    const context = { kind: 'pool', hospitalId, poolId: pool.id }
    const row = () => wrapper.get('[data-context-resource-id="pool-redacted"]')
    const action = (label: string) =>
      row()
        .findAll('button')
        .find((button) => button.text() === label)!

    access.vm.$emit('resource-action', context)
    await flushPromises()
    await action('启用').trigger('click')
    await flushPromises()
    expect(row().text()).toContain('共享池状态更新结果待确认')
    expect(action('启用').attributes('disabled')).toBeDefined()
    await wrapper
      .findAll('button')
      .find((button) => button.text() === '返回医院配置')!
      .trigger('click')
    await flushPromises()
    access.vm.$emit('resource-action', context)
    await flushPromises()
    expect(action('启用').attributes('disabled')).toBeDefined()
    await action('启用').trigger('click')
    expect(updateWorkspacePool).toHaveBeenCalledExactlyOnceWith(pool.id, {
      enabled: true,
    })

    visiblePool = { ...pool, enabled: true }
    await action('核对结果').trigger('click')
    await flushPromises()
    expect(row().text()).not.toContain('共享池状态更新结果待确认')
    expect(action('停用').attributes('disabled')).toBeUndefined()
    expect(updateWorkspacePool).toHaveBeenCalledTimes(1)
  })

  it('holds a contextual compatibility fill after closing the modal and shows only readback facts', async () => {
    let visiblePool = {
      ...pool,
      compatibility_configured: false,
      member_count: 0,
    }
    const updateWorkspacePool = vi
      .fn()
      .mockRejectedValue(new TypeError('offline'))
    const api = apiWith({
      listWorkspacePools: vi.fn(async () => [visiblePool]),
      updateWorkspacePool,
    })
    const hospitalId = 'hospital-pool-compat'
    const wrapper = mount(WorkspaceResources, {
      props: { api, user: admin, initialHospitalId: hospitalId },
    })
    await flushPromises()
    const access = wrapper.getComponent(HospitalRemoteAccessAdmin)
    const context = { kind: 'pool', hospitalId, poolId: pool.id }
    const row = () => wrapper.get('[data-context-resource-id="pool-redacted"]')
    const action = (label: string) =>
      row()
        .findAll('button')
        .find((button) => button.text() === label)!
    access.vm.$emit('resource-action', context)
    await flushPromises()
    await action('补填兼容性').trigger('click')
    await wrapper.get('#pool-compatibility').setValue('test-only-compatibility')
    const dialog = wrapper.get('[aria-labelledby="resource-dialog-title"]')
    await dialog.get('form').trigger('submit')
    await flushPromises()
    expect(
      dialog.get('button[type="submit"]').attributes('disabled'),
    ).toBeDefined()
    await dialog.get('[aria-label="关闭"]').trigger('click')
    await wrapper
      .findAll('button')
      .find((button) => button.text() === '返回医院配置')!
      .trigger('click')
    await flushPromises()
    access.vm.$emit('resource-action', context)
    await flushPromises()
    expect(row().text()).toContain('共享池兼容性更新结果待确认')
    expect(action('补填兼容性').attributes('disabled')).toBeDefined()
    await action('补填兼容性').trigger('click')
    expect(updateWorkspacePool).toHaveBeenCalledExactlyOnceWith(pool.id, {
      compatibility_key: 'test-only-compatibility',
      fill_missing_compatibility: true,
    })
    visiblePool = { ...visiblePool, compatibility_configured: true }
    await action('核对结果').trigger('click')
    await flushPromises()
    expect(row().text()).toContain('已配置')
    expect(row().text()).not.toContain('共享池兼容性更新结果待确认')
    expect(wrapper.text()).not.toContain('共享池兼容性配置已补填')
    expect(updateWorkspacePool).toHaveBeenCalledTimes(1)
  })

  it('locks the same physical VM after uncertain contextual registration across dialog and hospital changes', async () => {
    const otherPool = { ...pool, id: 'other-registration-pool' }
    const expected = {
      ...instance,
      proxmox_node: 'synthetic-node',
      proxmox_vm_id: 901,
      guacamole_connection_id: 'synthetic-new-cid',
    }
    let visibleInstances: WorkspaceInstanceAdmin[] = []
    const createWorkspaceInstance = vi
      .fn()
      .mockRejectedValue(new ApiError(408, 'TIMEOUT', 'timed out'))
    const api = apiWith({
      listWorkspacePools: vi.fn().mockResolvedValue([pool, otherPool]),
      listAdminWorkspaceInstances: vi.fn(async (query) =>
        visibleInstances.filter(
          (row) => !query?.poolId || query.poolId === row.pool_id,
        ),
      ),
      createWorkspaceInstance,
    })
    const wrapper = mount(WorkspaceResources, {
      props: { api, user: admin, initialHospitalId: 'registration-origin' },
    })
    await flushPromises()
    const access = wrapper.getComponent(HospitalRemoteAccessAdmin)
    const openRegistration = async (hospitalId: string, poolId: string) => {
      access.vm.$emit('resource-action', {
        kind: 'register',
        hospitalId,
        poolId,
      })
      await flushPromises()
      await wrapper.get('[data-testid="context-approved-rdp"]').trigger('click')
      await flushPromises()
      await wrapper.get('#registration-vm').setValue('a'.repeat(64))
      await flushPromises()
      await wrapper.get('#registration-rdp').setValue('synthetic-new-cid')
      return wrapper.get('[aria-labelledby="resource-dialog-title"]')
    }

    const first = await openRegistration('registration-origin', pool.id)
    await first.get('form').trigger('submit')
    await flushPromises()
    expect(first.text()).toContain('当前虚拟机的登记结果待确认')
    await first.get('[aria-label="关闭"]').trigger('click')
    await wrapper.setProps({ initialHospitalId: 'registration-other' })
    visibleInstances = [{ ...expected, pool_id: otherPool.id }]
    const second = await openRegistration('registration-other', otherPool.id)
    expect(
      second.get('button[type="submit"]').attributes('disabled'),
    ).toBeDefined()
    await second.get('form').trigger('submit')
    await second
      .findAll('button')
      .find((button) => button.text() === '核对结果')!
      .trigger('click')
    await flushPromises()
    expect(second.text()).toContain('当前虚拟机的登记结果待确认')
    expect(createWorkspaceInstance).toHaveBeenCalledTimes(1)

    await second.get('[aria-label="关闭"]').trigger('click')
    await wrapper.setProps({ initialHospitalId: 'registration-origin' })
    const corrected = await openRegistration('registration-origin', pool.id)
    visibleInstances = [expected]
    await corrected
      .findAll('button')
      .find((button) => button.text() === '核对结果')!
      .trigger('click')
    await flushPromises()
    expect(
      wrapper.find('[aria-labelledby="resource-dialog-title"]').exists(),
    ).toBe(false)
    expect(wrapper.text()).toContain('已读回相同 VM、连接和归属的登记记录。')
    expect(createWorkspaceInstance).toHaveBeenCalledTimes(1)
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
      listAdminWorkspaceInstances: vi
        .fn()
        .mockResolvedValue([configuredInstance]),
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

  it('shows actual administrator registration values and preserves blank edits', async () => {
    const updateWorkspaceInstance = vi.fn().mockResolvedValue(instance)
    const api = apiWith({
      getAdminWorkspaceInstance: vi.fn().mockResolvedValue(instance),
      updateWorkspaceInstance,
    })
    const wrapper = mount(WorkspaceResources, { props: { api, user: admin } })
    await flushPromises()

    await wrapper
      .findAll('button')
      .find((button) => button.text() === '编辑')
      ?.trigger('click')
    await flushPromises()

    const readback = wrapper.get('[data-testid="instance-readback"]')
    expect(readback.text()).toContain('redacted-node')
    expect(readback.text()).toContain('1001')
    expect(readback.text()).toContain('192.0.2.10')
    expect(readback.text()).toContain('redacted-guacamole-id')
    expect(readback.text()).toContain('synthetic-compatible')
    expect(readback.text()).toContain('MATCHED')
    expect(readback.text()).toContain('不作为 RDP 目标')

    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(updateWorkspaceInstance).toHaveBeenCalledWith(
      instance.id,
      expect.not.objectContaining({
        proxmox_node: expect.anything(),
        proxmox_vm_id: expect.anything(),
        vm_ip: expect.anything(),
        guacamole_connection_id: expect.anything(),
        compatibility_key: expect.anything(),
      }),
    )
    wrapper.unmount()
  })

  it('locks instance edits until the administrator detail read-back completes', async () => {
    const detail = deferred<WorkspaceInstanceAdmin>()
    const getAdminWorkspaceInstance = vi.fn().mockReturnValue(detail.promise)
    const api = apiWith({ getAdminWorkspaceInstance })
    const wrapper = mount(WorkspaceResources, { props: { api, user: admin } })
    await flushPromises()

    await wrapper
      .findAll('button')
      .find((button) => button.text() === '编辑')
      ?.trigger('click')
    await nextTick()

    expect(
      wrapper.get('#instance-vm-name').attributes('disabled'),
    ).toBeDefined()
    expect(
      wrapper.get('form button[type="submit"]').attributes('disabled'),
    ).toBeDefined()

    detail.resolve({ ...instance, vm_name: '详情回读名称' })
    await flushPromises()
    expect(wrapper.get('#instance-vm-name').element).toHaveProperty(
      'value',
      '详情回读名称',
    )
    expect(
      wrapper.get('#instance-vm-name').attributes('disabled'),
    ).toBeUndefined()
    wrapper.unmount()
  })

  it('ignores stale detail success after switching to another instance', async () => {
    const firstDetail = deferred<WorkspaceInstanceAdmin>()
    const secondDetail = deferred<WorkspaceInstanceAdmin>()
    const getAdminWorkspaceInstance = vi
      .fn()
      .mockReturnValueOnce(firstDetail.promise)
      .mockReturnValueOnce(secondDetail.promise)
    const api = apiWith({
      listAdminWorkspaceInstances: vi
        .fn()
        .mockResolvedValue([instance, secondInstance]),
      getAdminWorkspaceInstance,
    })
    const wrapper = mount(WorkspaceResources, { props: { api, user: admin } })
    await flushPromises()
    const editButtons = () =>
      wrapper.findAll('button').filter((button) => button.text() === '编辑')

    await editButtons()[0]?.trigger('click')
    await wrapper
      .get('[role="dialog"] button[aria-label="关闭"]')
      .trigger('click')
    await editButtons()[1]?.trigger('click')

    firstDetail.resolve({ ...instance, vm_name: '过期详情名称' })
    await flushPromises()
    expect(
      wrapper.find('[data-testid="instance-detail-loading"]').exists(),
    ).toBe(true)
    expect(wrapper.get('#instance-vm-name').element).toHaveProperty(
      'value',
      secondInstance.vm_name,
    )

    secondDetail.resolve({ ...secondInstance, vm_name: '当前详情名称' })
    await flushPromises()
    expect(wrapper.get('#instance-vm-name').element).toHaveProperty(
      'value',
      '当前详情名称',
    )
    expect(wrapper.text()).not.toContain('过期详情名称')
    wrapper.unmount()
  })

  it('ignores stale detail errors after switching to another instance', async () => {
    const firstDetail = deferred<WorkspaceInstanceAdmin>()
    const secondDetail = deferred<WorkspaceInstanceAdmin>()
    const getAdminWorkspaceInstance = vi
      .fn()
      .mockReturnValueOnce(firstDetail.promise)
      .mockReturnValueOnce(secondDetail.promise)
    const api = apiWith({
      listAdminWorkspaceInstances: vi
        .fn()
        .mockResolvedValue([instance, secondInstance]),
      getAdminWorkspaceInstance,
    })
    const wrapper = mount(WorkspaceResources, { props: { api, user: admin } })
    await flushPromises()
    const editButtons = () =>
      wrapper.findAll('button').filter((button) => button.text() === '编辑')

    await editButtons()[0]?.trigger('click')
    await wrapper
      .get('[role="dialog"] button[aria-label="关闭"]')
      .trigger('click')
    await editButtons()[1]?.trigger('click')

    firstDetail.reject(new Error('过期详情失败'))
    await flushPromises()
    expect(
      wrapper.find('[data-testid="instance-detail-loading"]').exists(),
    ).toBe(true)
    expect(wrapper.text()).not.toContain('工作空间资源详情读取失败')
    expect(wrapper.get('#instance-vm-name').element).toHaveProperty(
      'value',
      secondInstance.vm_name,
    )

    secondDetail.resolve({ ...secondInstance, vm_name: '当前详情名称' })
    await flushPromises()
    expect(wrapper.get('#instance-vm-name').element).toHaveProperty(
      'value',
      '当前详情名称',
    )
    wrapper.unmount()
  })

  it('restores focus and ignores stale detail errors after closing and reopening the same instance', async () => {
    const firstDetail = deferred<WorkspaceInstanceAdmin>()
    const secondDetail = deferred<WorkspaceInstanceAdmin>()
    const getAdminWorkspaceInstance = vi
      .fn()
      .mockReturnValueOnce(firstDetail.promise)
      .mockReturnValueOnce(secondDetail.promise)
    const api = apiWith({ getAdminWorkspaceInstance })
    const wrapper = mount(WorkspaceResources, {
      attachTo: document.body,
      props: { api, user: admin },
    })
    await flushPromises()

    const editButton = wrapper
      .findAll('button')
      .find((button) => button.text() === '编辑')
    expect(editButton).toBeDefined()
    await editButton?.trigger('click')
    await wrapper
      .get('[role="dialog"] button[aria-label="关闭"]')
      .trigger('click')
    await nextTick()
    expect(document.activeElement).toBe(editButton?.element)

    await editButton?.trigger('click')
    firstDetail.reject(new Error('过期详情失败'))
    await flushPromises()
    expect(wrapper.text()).not.toContain('工作空间资源详情读取失败')
    expect(
      wrapper.find('[data-testid="instance-detail-loading"]').exists(),
    ).toBe(true)
    expect(
      wrapper.get('form button[type="submit"]').attributes('disabled'),
    ).toBeDefined()

    secondDetail.resolve({ ...instance, vm_name: '重新打开详情名称' })
    await flushPromises()
    expect(wrapper.get('#instance-vm-name').element).toHaveProperty(
      'value',
      '重新打开详情名称',
    )
    wrapper.unmount()
  })

  it('keeps a reopened detail locked when a capacity refresh interleaves with a stale detail error', async () => {
    const firstDetail = deferred<WorkspaceInstanceAdmin>()
    const secondDetail = deferred<WorkspaceInstanceAdmin>()
    const capacityRefresh = deferred<RemoteEnvironmentCollection>()
    const getAdminWorkspaceInstance = vi
      .fn()
      .mockReturnValueOnce(firstDetail.promise)
      .mockReturnValueOnce(secondDetail.promise)
    const refreshedEnvironment = environmentFixture(0, {
      id: 'environment-capacity-refresh',
      name: '容量刷新结果',
      availability_summary: {
        schema_version: 1,
        state: 'AVAILABLE',
        observation_state: 'FRESH_RUNNING',
        reason_codes: [],
        capacity_confirmed_available: 2,
        capacity_unknown: 0,
        capacity_unavailable: 0,
        capacity_total: 2,
        capacity_state: 'EXACT',
        last_success_at: null,
        last_attempt_at: null,
      },
    })
    const listRemoteEnvironments = vi
      .fn()
      .mockResolvedValueOnce(environmentPage([], 0, 0))
      .mockReturnValueOnce(capacityRefresh.promise)
    const api = apiWith({ getAdminWorkspaceInstance, listRemoteEnvironments })
    const wrapper = mount(WorkspaceResources, {
      attachTo: document.body,
      props: { api, user: admin },
    })
    await flushPromises()

    const editButton = wrapper
      .findAll('button')
      .find((button) => button.text() === '编辑')
    expect(editButton).toBeDefined()
    await editButton?.trigger('click')
    await wrapper.get('[data-testid="refresh-resources"]').trigger('click')
    await flushPromises()
    expect(listRemoteEnvironments).toHaveBeenCalledTimes(2)

    await wrapper
      .get('[role="dialog"] button[aria-label="关闭"]')
      .trigger('click')
    await nextTick()

    capacityRefresh.resolve(environmentPage([refreshedEnvironment], 1, 0))
    await flushPromises()
    expect(wrapper.text()).toContain('容量刷新结果')
    expect(
      wrapper.get('[data-testid="resource-summary-query-applied"]').text(),
    ).toContain('容量排序已应用')

    await editButton?.trigger('click')
    await nextTick()
    const reopenedDialog = wrapper.get('[role="dialog"]')
    const focusAfterReopen = document.activeElement
    expect(reopenedDialog.element.contains(focusAfterReopen)).toBe(true)

    firstDetail.reject(new Error('过期详情失败'))
    await flushPromises()
    expect(wrapper.text()).not.toContain('工作空间资源详情读取失败')
    expect(
      wrapper.find('[data-testid="instance-detail-loading"]').exists(),
    ).toBe(true)
    expect(
      wrapper.get('form button[type="submit"]').attributes('disabled'),
    ).toBeDefined()
    expect(document.activeElement).toBe(focusAfterReopen)
    expect(
      wrapper.get('form button[type="submit"]').attributes('disabled'),
    ).toBeDefined()

    secondDetail.resolve({ ...instance, vm_name: '当前重开详情' })
    await flushPromises()
    expect(wrapper.get('#instance-vm-name').element).toHaveProperty(
      'value',
      '当前重开详情',
    )
    expect(
      wrapper.get('form button[type="submit"]').attributes('disabled'),
    ).toBeUndefined()
    wrapper.unmount()
  })

  it('exposes a retry when the current detail read-back fails', async () => {
    const failedDetail = deferred<WorkspaceInstanceAdmin>()
    const recoveredDetail = deferred<WorkspaceInstanceAdmin>()
    const getAdminWorkspaceInstance = vi
      .fn()
      .mockReturnValueOnce(failedDetail.promise)
      .mockReturnValueOnce(recoveredDetail.promise)
    const updateWorkspaceInstance = vi.fn().mockResolvedValue(instance)
    const api = apiWith({ getAdminWorkspaceInstance, updateWorkspaceInstance })
    const wrapper = mount(WorkspaceResources, { props: { api, user: admin } })
    await flushPromises()

    await wrapper
      .findAll('button')
      .find((button) => button.text() === '编辑')
      ?.trigger('click')
    failedDetail.reject(new Error('当前详情失败'))
    await flushPromises()

    expect(wrapper.text()).toContain('工作空间资源详情读取失败')
    expect(
      wrapper.get('form button[type="submit"]').attributes('disabled'),
    ).toBeDefined()
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(updateWorkspaceInstance).not.toHaveBeenCalled()
    const retry = wrapper.get('[data-testid="retry-instance-detail"]')
    await retry.trigger('click')
    recoveredDetail.resolve({ ...instance, vm_name: '重试详情名称' })
    await flushPromises()
    expect(wrapper.text()).not.toContain('工作空间资源详情读取失败')
    expect(wrapper.get('#instance-vm-name').element).toHaveProperty(
      'value',
      '重试详情名称',
    )
    expect(
      wrapper.get('form button[type="submit"]').attributes('disabled'),
    ).toBeUndefined()
    wrapper.unmount()
  })

  it('fails closed when an optional admin detail method is missing', async () => {
    const updateWorkspaceInstance = vi.fn().mockResolvedValue(instance)
    const api = apiWith({
      getAdminWorkspaceInstance: undefined,
      updateWorkspaceInstance,
    })
    const wrapper = mount(WorkspaceResources, { props: { api, user: admin } })
    await flushPromises()
    await wrapper
      .findAll('button')
      .find((button) => button.text() === '编辑')
      ?.trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain('管理员详情读取能力尚未加载')
    expect(
      wrapper.get('form button[type="submit"]').attributes('disabled'),
    ).toBeDefined()
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(updateWorkspaceInstance).not.toHaveBeenCalled()

    await wrapper.get('[data-testid="retry-instance-detail"]').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('管理员详情读取能力尚未加载')
    expect(
      wrapper.get('form button[type="submit"]').attributes('disabled'),
    ).toBeDefined()
    expect(updateWorkspaceInstance).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('fails closed when admin detail returns a different instance id', async () => {
    const updateWorkspaceInstance = vi.fn().mockResolvedValue(instance)
    const mismatched = {
      ...instance,
      id: 'instance-not-the-requested-one',
      workspace_instance_id: 'instance-not-the-requested-one',
    }
    const api = apiWith({
      getAdminWorkspaceInstance: vi.fn().mockResolvedValue(mismatched),
      updateWorkspaceInstance,
    })
    const wrapper = mount(WorkspaceResources, { props: { api, user: admin } })
    await flushPromises()
    await wrapper
      .findAll('button')
      .find((button) => button.text() === '编辑')
      ?.trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain('详情返回的实例标识不匹配')
    expect(
      wrapper.get('form button[type="submit"]').attributes('disabled'),
    ).toBeDefined()
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(updateWorkspaceInstance).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('keeps create available when admin detail capability is absent', async () => {
    const createWorkspaceInstance = vi.fn().mockResolvedValue(instance)
    const api = apiWith({
      getAdminWorkspaceInstance: undefined,
      createWorkspaceInstance,
    })
    const wrapper = mount(WorkspaceResources, { props: { api, user: admin } })
    await flushPromises()
    await wrapper
      .findAll('button')
      .find((button) => button.text() === '使用已批准的 RDP 连接')
      ?.trigger('click')

    expect(wrapper.text()).not.toContain('管理员详情读取能力尚未加载')
    await wrapper.get('#instance-assignment-type').setValue('POOL')
    await flushPromises()
    await wrapper.get('#registration-vm').setValue('a'.repeat(64))
    await flushPromises()
    await wrapper.get('#registration-rdp').setValue('synthetic-new-cid')
    expect(
      wrapper.get('form button[type="submit"]').attributes('disabled'),
    ).toBeUndefined()
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(createWorkspaceInstance).toHaveBeenCalledTimes(1)
    wrapper.unmount()
  })

  it('does not restore old trigger focus when another modal opens immediately', async () => {
    const wrapper = mount(WorkspaceResources, {
      attachTo: document.body,
      props: { api: apiWith(), user: admin },
    })
    await flushPromises()
    const editButton = wrapper
      .findAll('button')
      .find((button) => button.text() === '编辑')
    expect(editButton).toBeDefined()
    await editButton?.trigger('click')
    await flushPromises()
    const oldTriggerFocus = vi.spyOn(
      editButton!.element as HTMLElement,
      'focus',
    )
    const closeButton = wrapper.get('[role="dialog"] button[aria-label="关闭"]')
    const newPoolDialogButton = wrapper
      .findAll('button')
      .find((button) => button.text() === '新建共享池')
    expect(newPoolDialogButton).toBeDefined()

    void closeButton.trigger('click')
    void newPoolDialogButton!.trigger('click')
    await nextTick()

    expect(wrapper.get('[role="dialog"] h2').text()).toBe('新建共享池')
    expect(oldTriggerFocus).not.toHaveBeenCalled()
    expect(document.activeElement).toBe(wrapper.get('#pool-name').element)
    wrapper.unmount()
  })

  it('does not restore trigger focus after the component unmounts', async () => {
    const wrapper = mount(WorkspaceResources, {
      attachTo: document.body,
      props: { api: apiWith(), user: admin },
    })
    await flushPromises()
    const editButton = wrapper
      .findAll('button')
      .find((button) => button.text() === '编辑')
    expect(editButton).toBeDefined()
    await editButton?.trigger('click')
    await flushPromises()
    const oldTriggerFocus = vi.spyOn(
      editButton!.element as HTMLElement,
      'focus',
    )

    void wrapper
      .get('[role="dialog"] button[aria-label="关闭"]')
      .trigger('click')
    wrapper.unmount()
    await nextTick()

    expect(oldTriggerFocus).not.toHaveBeenCalled()
  })

  it('keeps save locked when detail finishes before environment resolution', async () => {
    const bound = {
      ...instance,
      pool_id: null,
      dedicated_environment_id: 'environment-bound',
      assignment_type: 'DEDICATED' as const,
    }
    const detail = deferred<WorkspaceInstanceAdmin>()
    const optionList = deferred<ReturnType<typeof optionPage>>()
    const optionIds = deferred<ReturnType<typeof optionPage>>()
    const listRemoteEnvironmentOptions = vi
      .fn()
      .mockImplementation((query?: { ids?: string[] }) =>
        query?.ids ? optionIds.promise : optionList.promise,
      )
    const api = apiWith({
      listAdminWorkspaceInstances: vi.fn().mockResolvedValue([bound]),
      listRemoteEnvironments: vi.fn().mockResolvedValue([]),
      listRemoteEnvironmentOptions,
      getAdminWorkspaceInstance: vi.fn().mockReturnValue(detail.promise),
    })
    const wrapper = mount(WorkspaceResources, { props: { api, user: admin } })
    await flushPromises()
    await wrapper
      .findAll('button')
      .find((button) => button.text() === '编辑')
      ?.trigger('click')
    await flushPromises()

    detail.resolve({ ...bound, vm_name: '详情先到' })
    await flushPromises()
    expect(wrapper.get('#instance-vm-name').element).toHaveProperty(
      'value',
      '详情先到',
    )
    expect(
      wrapper.get('form button[type="submit"]').attributes('disabled'),
    ).toBeDefined()

    const page = optionPage(
      [environmentOption('environment-bound', '绑定环境')],
      1,
      0,
    )
    optionList.resolve(page)
    optionIds.resolve(page)
    await flushPromises()
    expect(
      wrapper.get('form button[type="submit"]').attributes('disabled'),
    ).toBeUndefined()
    wrapper.unmount()
  })

  it('keeps save locked when environment resolves before detail failure and retry', async () => {
    const bound = {
      ...instance,
      pool_id: null,
      dedicated_environment_id: 'environment-bound',
      assignment_type: 'DEDICATED' as const,
    }
    const firstDetail = deferred<WorkspaceInstanceAdmin>()
    const retryDetail = deferred<WorkspaceInstanceAdmin>()
    const optionList = deferred<ReturnType<typeof optionPage>>()
    const optionIds = deferred<ReturnType<typeof optionPage>>()
    const listRemoteEnvironmentOptions = vi
      .fn()
      .mockImplementation((query?: { ids?: string[] }) =>
        query?.ids ? optionIds.promise : optionList.promise,
      )
    const getAdminWorkspaceInstance = vi
      .fn()
      .mockReturnValueOnce(firstDetail.promise)
      .mockReturnValueOnce(retryDetail.promise)
    const updateWorkspaceInstance = vi.fn().mockResolvedValue(bound)
    const api = apiWith({
      listAdminWorkspaceInstances: vi.fn().mockResolvedValue([bound]),
      listRemoteEnvironments: vi.fn().mockResolvedValue([]),
      listRemoteEnvironmentOptions,
      getAdminWorkspaceInstance,
      updateWorkspaceInstance,
    })
    const wrapper = mount(WorkspaceResources, { props: { api, user: admin } })
    await flushPromises()
    await wrapper
      .findAll('button')
      .find((button) => button.text() === '编辑')
      ?.trigger('click')
    await flushPromises()

    const page = optionPage(
      [environmentOption('environment-bound', '绑定环境')],
      1,
      0,
    )
    optionList.resolve(page)
    optionIds.resolve(page)
    await flushPromises()
    expect(
      wrapper.get('form button[type="submit"]').attributes('disabled'),
    ).toBeDefined()

    firstDetail.reject(new Error('当前详情失败'))
    await flushPromises()
    expect(wrapper.get('[data-testid="retry-instance-detail"]')).toBeDefined()
    expect(
      wrapper.get('form button[type="submit"]').attributes('disabled'),
    ).toBeDefined()

    await wrapper.get('[data-testid="retry-instance-detail"]').trigger('click')
    retryDetail.resolve({ ...bound, vm_name: '重试后详情' })
    await flushPromises()
    expect(
      wrapper.get('form button[type="submit"]').attributes('disabled'),
    ).toBeUndefined()
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(updateWorkspaceInstance).toHaveBeenCalledWith(
      bound.id,
      expect.objectContaining({
        pool_id: null,
        dedicated_environment_id: bound.dedicated_environment_id,
      }),
    )
    wrapper.unmount()
  })

  it('disables runtime status editing instead of presenting a 422-producing choice', async () => {
    const runtimeInstance = { ...instance, status: 'LEASED' as const }
    const api = apiWith({
      listAdminWorkspaceInstances: vi.fn().mockResolvedValue([runtimeInstance]),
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

  it('omits runtime status and the retired collaboration toggle from instance editing', async () => {
    const runtimeInstance = {
      ...instance,
      status: 'LEASED' as const,
      collaboration_enabled: false,
    }
    const api = apiWith({
      listAdminWorkspaceInstances: vi.fn().mockResolvedValue([runtimeInstance]),
      getAdminWorkspaceInstance: vi.fn().mockResolvedValue(runtimeInstance),
    })
    const wrapper = mount(WorkspaceResources, { props: { api, user: admin } })
    await flushPromises()

    await wrapper
      .findAll('button')
      .find((button) => button.text() === '编辑')
      ?.trigger('click')
    await flushPromises()
    expect(wrapper.find('#instance-collaboration').exists()).toBe(false)
    await wrapper.get('form').trigger('submit')
    await flushPromises()

    const updateInstance = api.updateWorkspaceInstance
    expect(updateInstance).toBeDefined()
    const call = vi.mocked(updateInstance!).mock.calls[0]
    expect(call?.[0]).toBe(runtimeInstance.id)
    expect(call?.[1]).not.toHaveProperty('status')
    expect(call?.[1]).not.toHaveProperty('collaboration_enabled')
  })

  it('renders 50 mixed environments through server pagination and scoped counts', async () => {
    const allEnvironments = Array.from({ length: 50 }, (_, index) =>
      environmentFixture(index),
    )
    const listRemoteEnvironments = vi
      .fn()
      .mockImplementation(
        async (query?: {
          name?: string
          status?: 'CONFIGURING' | 'ENABLED' | 'MAINTENANCE' | 'DISABLED'
          offset?: number
          limit?: number
        }) => {
          const name = query?.name ?? ''
          const status = query?.status
          const filtered = allEnvironments.filter(
            (environment) =>
              environment.name.includes(name) &&
              (!status || environment.status === status),
          )
          const offset = query?.offset ?? 0
          const limit = query?.limit ?? 10
          return environmentPage(
            filtered.slice(offset, offset + limit),
            filtered.length,
            offset,
          )
        },
      )
    const api = apiWith({ listRemoteEnvironments })
    const wrapper = mount(WorkspaceResources, { props: { api, user: admin } })
    await flushPromises()

    expect(wrapper.findAll('[data-testid="resource-card"]')).toHaveLength(10)
    expect(
      wrapper.get('[data-testid="resource-page-summary"]').text(),
    ).toContain('共 50 个结果')
    expect(
      wrapper
        .findAll('[data-testid="resource-checklist-panel"] details')
        .every((details) => details.attributes('open') === undefined),
    ).toBe(true)
    expect(wrapper.text()).toContain('可申请')
    expect(wrapper.text()).toContain('配置异常')
    expect(wrapper.text()).toContain('待复用检查')
    expect(wrapper.text()).toContain('工作空间清理未完成')

    await wrapper
      .get('[data-testid="resource-pagination"] button:last-child')
      .trigger('click')
    await flushPromises()
    expect(listRemoteEnvironments).toHaveBeenLastCalledWith(
      expect.objectContaining({ offset: 10, limit: 10 }),
    )

    await wrapper.get('#resource-name-filter').setValue('B合成环境-4')
    await wrapper.get('#resource-status-filter').setValue('ENABLED')
    await wrapper
      .get('[data-testid="resource-filters"] button')
      .trigger('click')
    await flushPromises()
    expect(listRemoteEnvironments).toHaveBeenLastCalledWith({
      name: 'B合成环境-4',
      status: 'ENABLED',
      summary_state: undefined,
      summary_sort: 'CAPACITY',
      offset: 0,
      limit: 10,
    })
    expect(
      wrapper.get('[data-testid="resource-page-summary"]').text(),
    ).toContain('共 5 个结果')
    wrapper.unmount()
  })

  it('finds the only AVAILABLE environment beyond page one and resets filtered pagination', async () => {
    const all = Array.from({ length: 11 }, (_, index) =>
      environmentFixture(index, {
        name: `synthetic-${index}`,
        availability_summary: {
          schema_version: 1,
          state: index === 10 ? 'AVAILABLE' : 'NOT_RUNNING',
          observation_state: index === 10 ? 'FRESH_RUNNING' : 'NOT_RUNNING',
          reason_codes: [],
          capacity_confirmed_available: index === 10 ? 1 : 0,
          capacity_unknown: 0,
          capacity_unavailable: index === 10 ? 0 : 1,
          capacity_total: 1,
          capacity_state: 'EXACT',
          last_success_at: null,
          last_attempt_at: null,
        },
      }),
    )
    const listRemoteEnvironments = vi.fn(
      async (query?: {
        summary_state?: AvailabilitySummaryState
        offset?: number
        limit?: number
      }) => {
        const filtered = query?.summary_state
          ? all.filter(
              (item) =>
                item.availability_summary?.state === query.summary_state,
            )
          : all
        const offset = query?.offset ?? 0
        return environmentPage(
          filtered.slice(offset, offset + (query?.limit ?? 10)),
          filtered.length,
          offset,
          query?.summary_state ?? null,
        )
      },
    )
    const wrapper = mount(WorkspaceResources, {
      props: { api: apiWith({ listRemoteEnvironments }), user: admin },
    })
    await flushPromises()
    await wrapper.get('#resource-summary-filter').setValue('AVAILABLE')
    await wrapper
      .get('[data-testid="resource-filters"] button')
      .trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('synthetic-10')
    expect(listRemoteEnvironments).toHaveBeenLastCalledWith(
      expect.objectContaining({
        summary_state: 'AVAILABLE',
        summary_sort: 'CAPACITY',
        offset: 0,
        limit: 10,
      }),
    )
    expect(
      wrapper.get('[data-testid="resource-page-summary"]').text(),
    ).toContain('共 1 个结果')
    expect(
      wrapper.get('[data-testid="resource-page-summary"]').text(),
    ).toContain('第 1 / 1 页')
    expect(wrapper.findAll('[data-testid="resource-card"]')).toHaveLength(1)
    await wrapper
      .get('[data-testid="resource-filters"] button:last-child')
      .trigger('click')
    await flushPromises()
    await wrapper
      .get('[data-testid="resource-pagination"] button:last-child')
      .trigger('click')
    await flushPromises()
    await wrapper.get('#resource-summary-filter').setValue('AVAILABLE')
    await wrapper
      .get('[data-testid="resource-filters"] button')
      .trigger('click')
    await flushPromises()
    expect(listRemoteEnvironments).toHaveBeenLastCalledWith(
      expect.objectContaining({ offset: 0, limit: 10 }),
    )
    expect(
      wrapper.get('[data-testid="resource-page-summary"]').text(),
    ).toContain('第 1 / 1 页')
    expect(listRemoteEnvironments).toHaveBeenCalledTimes(5)
    wrapper.unmount()
  })

  it('renders server-ordered summary results with a safe missing-summary fallback', async () => {
    const summary = (state: 'AVAILABLE' | 'PENDING_UPDATE') => ({
      schema_version: 1 as const,
      state,
      observation_state:
        state === 'AVAILABLE'
          ? ('FRESH_RUNNING' as const)
          : ('PENDING_UPDATE' as const),
      reason_codes: [],
      capacity_confirmed_available: state === 'AVAILABLE' ? 2 : 0,
      capacity_unknown: state === 'AVAILABLE' ? 0 : 1,
      capacity_unavailable: 0,
      capacity_total: 2,
      capacity_state:
        state === 'AVAILABLE' ? ('EXACT' as const) : ('UNKNOWN' as const),
      last_success_at: null,
      last_attempt_at: null,
    })
    const environments = [
      environmentFixture(2, {
        id: 'environment-summary-missing',
        name: '缺少摘要环境',
        availability_summary: null,
      }),
      environmentFixture(1, {
        id: 'environment-summary-unknown',
        name: '待更新环境',
        availability_summary: summary('PENDING_UPDATE'),
      }),
      environmentFixture(0, {
        id: 'environment-summary-confirmed',
        name: '已确认环境',
        availability_summary: summary('AVAILABLE'),
      }),
    ]
    const listRemoteEnvironments = vi
      .fn()
      .mockResolvedValueOnce(
        environmentPage(
          [environments[2]!, environments[0]!, environments[1]!],
          3,
          0,
        ),
      )
      .mockResolvedValueOnce(
        environmentPage([environments[1]!], 1, 0, 'PENDING_UPDATE'),
      )
    const wrapper = mount(WorkspaceResources, {
      props: { api: apiWith({ listRemoteEnvironments }), user: admin },
    })
    await flushPromises()

    const cards = wrapper.findAll('[data-testid="resource-card"]')
    expect(cards[0]?.text()).toContain('已确认 2')
    expect(wrapper.text()).toContain('缺少摘要环境')
    expect(
      wrapper.get('[data-testid="availability-summary-missing"]').text(),
    ).toContain('状态待确认')

    await wrapper.get('#resource-summary-filter').setValue('PENDING_UPDATE')
    await wrapper
      .get('[data-testid="resource-filters"] button')
      .trigger('click')
    await flushPromises()
    expect(wrapper.findAll('[data-testid="resource-card"]')).toHaveLength(1)
    expect(wrapper.text()).toContain('待更新环境')
    expect(wrapper.text()).not.toContain('已确认环境')
    expect(listRemoteEnvironments).toHaveBeenLastCalledWith(
      expect.objectContaining({
        summary_state: 'PENDING_UPDATE',
        summary_sort: 'CAPACITY',
        offset: 0,
      }),
    )
    wrapper.unmount()
  })

  it('polls pending availability summaries every 15 seconds and caps attempts', async () => {
    vi.useFakeTimers()
    Object.defineProperty(document, 'hidden', {
      configurable: true,
      value: false,
    })
    const pendingSummary = {
      schema_version: 1 as const,
      state: 'PENDING_UPDATE' as const,
      observation_state: 'PENDING_UPDATE' as const,
      reason_codes: ['INSTANCE_PROXMOX_STALE'],
      capacity_confirmed_available: 0,
      capacity_unknown: 1,
      capacity_unavailable: 0,
      capacity_total: 1,
      capacity_state: 'UNKNOWN' as const,
      last_success_at: null,
      last_attempt_at: null,
    }
    const listRemoteEnvironments = vi.fn().mockResolvedValue(
      environmentPage(
        [
          environmentFixture(0, {
            availability_summary: pendingSummary,
          }),
        ],
        1,
        0,
      ),
    )
    const wrapper = mount(WorkspaceResources, {
      props: { api: apiWith({ listRemoteEnvironments }), user: admin },
    })
    await flushPromises()
    expect(listRemoteEnvironments).toHaveBeenCalledTimes(1)

    for (let attempt = 0; attempt < 20; attempt += 1) {
      await vi.advanceTimersByTimeAsync(15_000)
      await flushPromises()
    }
    expect(listRemoteEnvironments).toHaveBeenCalledTimes(21)

    await vi.advanceTimersByTimeAsync(15_000)
    await flushPromises()
    expect(listRemoteEnvironments).toHaveBeenCalledTimes(21)
    wrapper.unmount()
  })

  it('drops stale filter responses when filters change quickly', async () => {
    const oldResponse = deferred<ApiCollection<RemoteEnvironment>>()
    const newResponse = deferred<ApiCollection<RemoteEnvironment>>()
    const listRemoteEnvironments = vi
      .fn()
      .mockResolvedValueOnce(environmentPage([environmentFixture(0)], 1, 0))
      .mockImplementationOnce(() => oldResponse.promise)
      .mockImplementationOnce(() => newResponse.promise)
    const api = apiWith({ listRemoteEnvironments })
    const wrapper = mount(WorkspaceResources, { props: { api, user: admin } })
    await flushPromises()

    await wrapper.get('#resource-name-filter').setValue('旧筛选')
    void wrapper.get('[data-testid="resource-filters"] button').trigger('click')
    await flushPromises()
    await wrapper.get('#resource-name-filter').setValue('新筛选')
    void wrapper.get('[data-testid="resource-filters"] button').trigger('click')
    await flushPromises()

    newResponse.resolve(
      environmentPage([environmentFixture(2, { name: '新筛选结果' })], 1, 0),
    )
    await flushPromises()
    oldResponse.resolve(
      environmentPage([environmentFixture(0, { name: '旧筛选结果' })], 1, 0),
    )
    await flushPromises()

    expect(wrapper.text()).toContain('新筛选结果')
    expect(wrapper.text()).not.toContain('旧筛选结果')
    wrapper.unmount()
  })

  it('backs up to the last valid page when the filtered total shrinks', async () => {
    const allEnvironments = Array.from({ length: 25 }, (_, index) =>
      environmentFixture(index),
    )
    let shrink = false
    const listRemoteEnvironments = vi.fn().mockImplementation(async (query) => {
      const offset = query?.offset ?? 0
      if (shrink && offset === 20) return environmentPage([], 15, 20)
      const total = shrink ? 15 : 25
      return environmentPage(
        allEnvironments.slice(offset, Math.min(offset + 10, total)),
        total,
        offset,
      )
    })
    const api = apiWith({ listRemoteEnvironments })
    const wrapper = mount(WorkspaceResources, { props: { api, user: admin } })
    await flushPromises()

    await wrapper
      .get('[data-testid="resource-pagination"] button:last-child')
      .trigger('click')
    await flushPromises()
    await wrapper
      .get('[data-testid="resource-pagination"] button:last-child')
      .trigger('click')
    await flushPromises()
    expect(
      wrapper.get('[data-testid="resource-page-summary"]').text(),
    ).toContain('21–25')

    shrink = true
    await wrapper.get('[data-testid="refresh-resources"]').trigger('click')
    await flushPromises()

    expect(
      wrapper.get('[data-testid="resource-page-summary"]').text(),
    ).toContain('11–15')
    expect(
      wrapper.get('[data-testid="resource-page-summary"]').text(),
    ).toContain('共 15 个结果')
    expect(wrapper.findAll('[data-testid="resource-card"]')).toHaveLength(5)
    expect(listRemoteEnvironments).toHaveBeenLastCalledWith(
      expect.objectContaining({ offset: 10, limit: 10 }),
    )
    wrapper.unmount()
  })

  it('keeps list refresh GET-only and runtime refresh exact with read-back', async () => {
    const listAdminWorkspaceInstances = vi
      .fn()
      .mockResolvedValueOnce([instance])
      .mockResolvedValueOnce([instance])
      .mockResolvedValueOnce([instance])
    const refreshWorkspaceInstance = vi.fn().mockResolvedValue({
      ...instance,
      proxmox_status: 'STOPPED',
      proxmox_last_synced_at: '2026-08-16T00:00:00Z',
    })
    const api = apiWith({
      listAdminWorkspaceInstances,
      refreshWorkspaceInstance,
    })
    const wrapper = mount(WorkspaceResources, { props: { api, user: admin } })
    await flushPromises()

    await wrapper.get('[data-testid="refresh-resources"]').trigger('click')
    await flushPromises()
    expect(refreshWorkspaceInstance).not.toHaveBeenCalled()
    expect(listAdminWorkspaceInstances).toHaveBeenCalledTimes(2)

    await wrapper
      .findAll('button')
      .find((button) => button.text() === '更新运行状态')
      ?.trigger('click')
    await flushPromises()
    expect(refreshWorkspaceInstance).toHaveBeenCalledWith(instance.id)
    expect(listAdminWorkspaceInstances).toHaveBeenCalledTimes(3)
    expect(wrapper.text()).toContain('PVE观测')
    wrapper.unmount()
  })

  it('keeps the previous observation when an exact runtime refresh fails', async () => {
    const refreshWorkspaceInstance = vi
      .fn()
      .mockRejectedValue(new Error('synthetic status failure'))
    const api = apiWith({ refreshWorkspaceInstance })
    const wrapper = mount(WorkspaceResources, { props: { api, user: admin } })
    await flushPromises()

    await wrapper
      .findAll('button')
      .find((button) => button.text() === '更新运行状态')
      ?.trigger('click')
    await flushPromises()
    expect(refreshWorkspaceInstance).toHaveBeenCalledWith(instance.id)
    expect(wrapper.text()).toContain('原有观测结果已保留')
    expect(wrapper.text()).toContain('运行中')
    wrapper.unmount()
  })

  it('shows the read-back observation time when the exact refresh is stale', async () => {
    const staleInstance = {
      ...instance,
      proxmox_status: 'UNKNOWN',
      proxmox_last_synced_at: '2026-08-14T00:00:00Z',
    }
    const listAdminWorkspaceInstances = vi
      .fn()
      .mockResolvedValueOnce([instance])
      .mockResolvedValueOnce([staleInstance])
    const refreshWorkspaceInstance = vi.fn().mockResolvedValue(staleInstance)
    const api = apiWith({
      listAdminWorkspaceInstances,
      refreshWorkspaceInstance,
    })
    const wrapper = mount(WorkspaceResources, { props: { api, user: admin } })
    await flushPromises()

    await wrapper
      .findAll('button')
      .find((button) => button.text() === '更新运行状态')
      ?.trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain('状态待确认')
    expect(wrapper.text()).toContain('2026年8月14日')
    wrapper.unmount()
  })

  it('keeps form labels associated and groups infrastructure fields responsively', async () => {
    const api = apiWith()
    const wrapper = mount(WorkspaceResources, { props: { api, user: admin } })
    await flushPromises()

    await wrapper
      .findAll('button')
      .find((button) => button.text() === '使用已批准的 RDP 连接')
      ?.trigger('click')
    expect(
      wrapper
        .get('label[for="instance-vm-name"]')
        .get('input')
        .attributes('id'),
    ).toBe('instance-vm-name')
    expect(
      wrapper
        .get('label[for="instance-status"]')
        .get('select')
        .attributes('id'),
    ).toBe('instance-status')
    expect(wrapper.findAll('.resource-form-grid')).toHaveLength(1)
    expect(
      wrapper.get('label[for="registration-vm"] select').attributes('id'),
    ).toBe('registration-vm')
    expect(
      wrapper.get('label[for="registration-rdp"] select').attributes('id'),
    ).toBe('registration-rdp')
    expect(wrapper.text()).toContain('池内实例保存后会进入“待复核”')
    wrapper.unmount()
  })

  it('maps server validation details to stable field errors and focuses the field', async () => {
    const updateWorkspaceInstance = vi
      .fn()
      .mockRejectedValue(
        new ApiError(422, 'VALIDATION_ERROR', 'Request validation failed', [
          { loc: ['body', 'vm_name'], msg: 'Field required' },
        ]),
      )
    const api = apiWith({ updateWorkspaceInstance })
    const wrapper = mount(WorkspaceResources, {
      attachTo: document.body,
      props: { api, user: admin },
    })
    await flushPromises()
    await wrapper
      .findAll('button')
      .find((button) => button.text() === '编辑')
      ?.trigger('click')
    await wrapper.get('#instance-vm-name').setValue('仍然有效的名称')
    await wrapper.get('form').trigger('submit')
    await flushPromises()

    const field = wrapper.get('#instance-vm-name')
    expect(field.attributes('aria-invalid')).toBe('true')
    const describedBy = field.attributes('aria-describedby')
    expect(describedBy).toBe('resource-field-error-instance-vm-name')
    expect(wrapper.get('#' + describedBy).text()).toContain(
      '请填写工作空间名称',
    )
    expect(wrapper.find('#resource-modal-error').exists()).toBe(false)
    await nextTick()
    expect(document.activeElement).toBe(field.element)
    wrapper.unmount()
  })

  it('keeps unknown save failures in the global modal alert', async () => {
    const updateWorkspaceInstance = vi
      .fn()
      .mockRejectedValue(
        new ApiError(500, 'INTERNAL_ERROR', '资源保存暂不可用'),
      )
    const api = apiWith({ updateWorkspaceInstance })
    const wrapper = mount(WorkspaceResources, { props: { api, user: admin } })
    await flushPromises()
    await wrapper
      .findAll('button')
      .find((button) => button.text() === '编辑')
      ?.trigger('click')
    await wrapper.get('#instance-vm-name').setValue('仍然有效的名称')
    await wrapper.get('form').trigger('submit')
    await flushPromises()

    expect(wrapper.get('#resource-modal-error').text()).toContain(
      '远程运维服务暂时不可用',
    )
    expect(
      wrapper.get('#instance-vm-name').attributes('aria-invalid'),
    ).toBeUndefined()
    wrapper.unmount()
  })

  it('does not let an older rejected filter load overwrite a newer empty result', async () => {
    const oldResponse = deferred<ApiCollection<RemoteEnvironment>>()
    const newResponse = deferred<ApiCollection<RemoteEnvironment>>()
    const listRemoteEnvironments = vi
      .fn()
      .mockResolvedValueOnce(environmentPage([environmentFixture(0)], 1, 0))
      .mockImplementationOnce(() => oldResponse.promise)
      .mockImplementationOnce(() => newResponse.promise)
    const api = apiWith({ listRemoteEnvironments })
    const wrapper = mount(WorkspaceResources, { props: { api, user: admin } })
    await flushPromises()

    await wrapper.get('#resource-name-filter').setValue('旧筛选')
    void wrapper.get('[data-testid="resource-filters"] button').trigger('click')
    await flushPromises()
    await wrapper.get('#resource-name-filter').setValue('新筛选')
    void wrapper.get('[data-testid="resource-filters"] button').trigger('click')
    await flushPromises()

    newResponse.resolve(environmentPage([], 0, 0))
    await flushPromises()
    oldResponse.reject(new Error('旧筛选失败'))
    await flushPromises()

    expect(
      wrapper.get('[data-testid="resource-page-summary"]').text(),
    ).toContain('共 0 个结果')
    expect(wrapper.text()).not.toContain('工作空间资源刷新失败')
    wrapper.unmount()
  })

  it('keeps summary filtering separate from an existing dedicated binding option lookup and PATCH', async () => {
    const bound = {
      ...instance,
      pool_id: null,
      dedicated_environment_id: 'environment-bound',
      assignment_type: 'DEDICATED' as const,
    }
    const listAdminWorkspaceInstances = vi.fn().mockResolvedValue([bound])
    const listRemoteEnvironments = vi
      .fn()
      .mockResolvedValueOnce(environmentPage([], 0, 0))
      .mockResolvedValueOnce(environmentPage([], 0, 0, 'PENDING_UPDATE'))
    const listRemoteEnvironmentOptions = vi
      .fn()
      .mockImplementation(async (query?: { ids?: string[] }) =>
        optionPage(
          query?.ids?.length
            ? [environmentOption('environment-bound', '原绑定环境')]
            : [environmentOption('environment-page-1', '第一页环境')],
          query?.ids?.length ? 1 : 1,
          0,
        ),
      )
    const updateWorkspaceInstance = vi.fn().mockResolvedValue(bound)
    const api = apiWith({
      listAdminWorkspaceInstances,
      listRemoteEnvironments,
      listRemoteEnvironmentOptions,
      updateWorkspaceInstance,
    })
    const wrapper = mount(WorkspaceResources, { props: { api, user: admin } })
    await flushPromises()
    await wrapper.get('#resource-summary-filter').setValue('PENDING_UPDATE')
    await wrapper
      .get('[data-testid="resource-filters"] button')
      .trigger('click')
    await flushPromises()
    expect(listRemoteEnvironments).toHaveBeenLastCalledWith(
      expect.objectContaining({ summary_state: 'PENDING_UPDATE' }),
    )
    expect(
      wrapper.get('[data-testid="resource-summary-query-applied"]').text(),
    ).toContain('摘要筛选已应用')

    await wrapper
      .findAll('button')
      .find((button) => button.text() === '编辑')
      ?.trigger('click')
    await flushPromises()

    const select = wrapper.get('[data-testid="instance-environment"]')
    expect((select.element as HTMLSelectElement).value).toBe(
      'environment-bound',
    )
    expect(listRemoteEnvironmentOptions).toHaveBeenCalledWith(
      expect.objectContaining({ ids: ['environment-bound'] }),
    )
    expect(
      listRemoteEnvironmentOptions.mock.calls.every(([query]) =>
        query
          ? !Object.prototype.hasOwnProperty.call(query, 'summary_state') &&
            !Object.prototype.hasOwnProperty.call(query, 'summary_sort')
          : true,
      ),
    ).toBe(true)
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(updateWorkspaceInstance).toHaveBeenCalledWith(
      bound.id,
      expect.objectContaining({
        pool_id: null,
        dedicated_environment_id: 'environment-bound',
      }),
    )
    wrapper.unmount()
  })

  it('selects a different second-page option and keeps it after returning to page one', async () => {
    const pageOne = Array.from({ length: 20 }, (_, index) =>
      environmentOption(`environment-page-${index}`, `第一页环境-${index}`),
    )
    const pageTwo = [environmentOption('environment-page-20', '第二页目标环境')]
    const listRemoteEnvironmentOptions = vi
      .fn()
      .mockImplementation(async (query?: { offset?: number }) =>
        optionPage(
          query?.offset === 20 ? pageTwo : pageOne,
          21,
          query?.offset ?? 0,
        ),
      )
    const createWorkspaceInstance = vi.fn().mockResolvedValue(instance)
    const api = apiWith({
      listRemoteEnvironments: vi.fn().mockResolvedValue([]),
      listRemoteEnvironmentOptions,
      createWorkspaceInstance,
    })
    const wrapper = mount(WorkspaceResources, { props: { api, user: admin } })
    await flushPromises()
    await wrapper
      .findAll('button')
      .find((button) => button.text() === '使用已批准的 RDP 连接')
      ?.trigger('click')
    await flushPromises()
    await wrapper.get('#instance-assignment-type').setValue('DEDICATED')
    await wrapper
      .get('[data-testid="environment-option-pagination"] button:last-child')
      .trigger('click')
    await flushPromises()
    await wrapper
      .get('[data-testid="instance-environment"]')
      .setValue('environment-page-20')
    await wrapper
      .get('[data-testid="environment-option-pagination"] button:first-of-type')
      .trigger('click')
    await flushPromises()

    const select = wrapper.get('[data-testid="instance-environment"]')
    expect((select.element as HTMLSelectElement).value).toBe(
      'environment-page-20',
    )
    expect(wrapper.text()).toContain('第二页目标环境')
    await wrapper.get('#registration-vm').setValue('a'.repeat(64))
    await flushPromises()
    await wrapper.get('#registration-rdp').setValue('synthetic-new-cid')
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(createWorkspaceInstance).toHaveBeenCalledWith(
      expect.objectContaining({
        pool_id: null,
        dedicated_environment_id: 'environment-page-20',
      }),
    )
    wrapper.unmount()
  })

  it.each([401, 403])(
    'clears a cached option after %s and only re-enables on an explicit retry',
    async (status) => {
      const bound = {
        ...instance,
        pool_id: null,
        dedicated_environment_id: 'environment-auth-bound',
        assignment_type: 'DEDICATED' as const,
      }
      const failed = new ApiError(status, 'AUTH_EXPIRED', '环境选项读取失败')
      let authFailed = false
      const listRemoteEnvironmentOptions = vi
        .fn()
        .mockImplementation(
          async (query?: { ids?: string[]; name?: string }) => {
            if (query?.name === '新搜索' && !authFailed) {
              authFailed = true
              throw failed
            }
            return optionPage(
              [
                environmentOption(
                  'environment-auth-bound',
                  authFailed ? '重试新环境' : '旧缓存环境',
                ),
              ],
              1,
              0,
            )
          },
        )
      const api = apiWith({
        listAdminWorkspaceInstances: vi.fn().mockResolvedValue([bound]),
        listRemoteEnvironments: vi.fn().mockResolvedValue([]),
        listRemoteEnvironmentOptions,
        updateWorkspaceInstance: vi.fn().mockResolvedValue(bound),
      })
      const wrapper = mount(WorkspaceResources, { props: { api, user: admin } })
      await flushPromises()
      await wrapper
        .findAll('button')
        .find((button) => button.text() === '编辑')
        ?.trigger('click')
      await flushPromises()
      expect(wrapper.text()).toContain('旧缓存环境')

      await wrapper
        .get('[data-testid="environment-option-search"]')
        .setValue('新搜索')
      await wrapper
        .get('[data-testid="environment-option-search-submit"]')
        .trigger('click')
      await flushPromises()
      expect(wrapper.text()).not.toContain('旧缓存环境')
      expect(
        wrapper.get('form button[type="submit"]').attributes('disabled'),
      ).toBeDefined()

      await wrapper
        .get('[data-testid="retry-environment-options"]')
        .trigger('click')
      await flushPromises()
      expect(wrapper.text()).toContain('重试新环境')
      expect(wrapper.text()).not.toContain('旧缓存环境')
      expect(
        wrapper.get('form button[type="submit"]').attributes('disabled'),
      ).toBeUndefined()
      wrapper.unmount()
    },
  )

  it('ignores an option response from a closed dialog after reopening it', async () => {
    const firstResponse = deferred<ReturnType<typeof optionPage>>()
    const secondResponse = deferred<ReturnType<typeof optionPage>>()
    const listRemoteEnvironmentOptions = vi
      .fn()
      .mockImplementationOnce(() => firstResponse.promise)
      .mockImplementationOnce(() => secondResponse.promise)
    const api = apiWith({
      listRemoteEnvironments: vi.fn().mockResolvedValue([]),
      listRemoteEnvironmentOptions,
    })
    const wrapper = mount(WorkspaceResources, { props: { api, user: admin } })
    await flushPromises()
    await wrapper
      .findAll('button')
      .find((button) => button.text() === '使用已批准的 RDP 连接')
      ?.trigger('click')
    await flushPromises()
    await wrapper.get('button[aria-label="关闭"]').trigger('click')
    await wrapper
      .findAll('button')
      .find((button) => button.text() === '使用已批准的 RDP 连接')
      ?.trigger('click')
    await flushPromises()

    secondResponse.resolve(
      optionPage(
        [environmentOption('environment-new-dialog', '新对话环境')],
        1,
        0,
      ),
    )
    await flushPromises()
    firstResponse.resolve(
      optionPage(
        [environmentOption('environment-old-dialog', '旧对话环境')],
        1,
        0,
      ),
    )
    await flushPromises()

    expect(wrapper.text()).toContain('新对话环境')
    expect(wrapper.text()).not.toContain('旧对话环境')
    wrapper.unmount()
  })

  it('batches visible dedicated bindings into bounded option-id lookups', async () => {
    const dedicatedInstances = Array.from({ length: 51 }, (_, index) => ({
      ...instance,
      id: `instance-dedicated-${index}`,
      pool_id: null,
      dedicated_environment_id: `environment-dedicated-${index}`,
      assignment_type: 'DEDICATED' as const,
    }))
    const listRemoteEnvironmentOptions = vi
      .fn()
      .mockResolvedValue(optionPage([], 0, 0))
    const api = apiWith({
      listAdminWorkspaceInstances: vi
        .fn()
        .mockResolvedValue(dedicatedInstances),
      listRemoteEnvironments: vi.fn().mockResolvedValue([]),
      listRemoteEnvironmentOptions,
    })
    const wrapper = mount(WorkspaceResources, { props: { api, user: admin } })
    await flushPromises()
    const calls = listRemoteEnvironmentOptions.mock.calls.map(
      ([query]) => query,
    )
    expect(calls).toHaveLength(2)
    expect(calls.every((query) => query.limit === 50)).toBe(true)
    expect(calls.map((query) => query.ids?.length)).toEqual([50, 1])
    wrapper.unmount()
  })

  it('submits only an explicit source selection and starts in maintenance', async () => {
    const createWorkspaceInstance = vi.fn().mockResolvedValue(instance)
    const api = apiWith({ createWorkspaceInstance })
    const wrapper = mount(WorkspaceResources, { props: { api, user: admin } })
    await flushPromises()
    await wrapper
      .findAll('button')
      .find((button) => button.text() === '使用已批准的 RDP 连接')
      ?.trigger('click')
    await flushPromises()
    await wrapper.get('#instance-assignment-type').setValue('POOL')
    expect(
      wrapper.get('form button[type="submit"]').attributes('disabled'),
    ).toBeDefined()
    expect(wrapper.find('#instance-proxmox-node').exists()).toBe(false)
    expect(wrapper.find('#instance-guacamole-id').exists()).toBe(false)
    await wrapper.get('#registration-vm').setValue('a'.repeat(64))
    await flushPromises()
    await wrapper.get('#registration-rdp').setValue('synthetic-new-cid')
    await wrapper
      .get('#instance-compatibility')
      .setValue('synthetic-compatible')
    expect(wrapper.get('#instance-status').attributes('disabled')).toBeDefined()
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(createWorkspaceInstance).toHaveBeenCalledWith(
      expect.objectContaining({
        proxmox_node: 'synthetic-node',
        proxmox_vm_id: 901,
        guacamole_connection_id: 'synthetic-new-cid',
        pve_selection_marker: 'a'.repeat(64),
        rdp_source_version_marker: '11111111-1111-4111-8111-111111111111',
        status: 'MAINTENANCE',
        vm_ip: null,
      }),
    )
    wrapper.unmount()
  })

  it('has no free-text fallback when the selected VM has no approved unbound target', async () => {
    const api = apiWith({
      listRegistrationRdpOptions: vi.fn().mockResolvedValue({
        availability: 'AVAILABLE',
        reason: 'NO_APPROVED_UNBOUND_TARGETS',
        source_version_marker: '11111111-1111-4111-8111-111111111111',
        items: [],
      }),
    })
    const wrapper = mount(WorkspaceResources, { props: { api, user: admin } })
    await flushPromises()
    await wrapper
      .findAll('button')
      .find((button) => button.text() === '使用已批准的 RDP 连接')
      ?.trigger('click')
    await flushPromises()
    await wrapper.get('#registration-vm').setValue('a'.repeat(64))
    await flushPromises()
    expect(wrapper.text()).toContain('没有已批准且未绑定的 RDP 目标')
    expect(
      wrapper.get('#registration-rdp').attributes('disabled'),
    ).toBeDefined()
    expect(
      wrapper.get('form button[type="submit"]').attributes('disabled'),
    ).toBeDefined()
    expect(wrapper.find('#instance-guacamole-id').exists()).toBe(false)
    wrapper.unmount()
  })

  it('discards late RDP options after another VM is selected and clears private selection on role loss', async () => {
    let resolveFirst!: (value: RegistrationRdpOptions) => void
    const first = new Promise<RegistrationRdpOptions>((resolve) => {
      resolveFirst = resolve
    })
    const option = (cid: string): RegistrationRdpOptions => ({
      availability: 'AVAILABLE',
      reason: null,
      source_version_marker: '11111111-1111-4111-8111-111111111111',
      items: [
        {
          connection_id: cid,
          display_label: cid,
          protocol: 'rdp',
          compatibility_marker: 'STRICT',
          source_version_marker: '11111111-1111-4111-8111-111111111111',
        },
      ],
    })
    const api = apiWith({
      listRegistrationVms: vi.fn().mockResolvedValue({
        availability: 'AVAILABLE',
        reason: null,
        snapshot_at: '2026-10-16T00:00:00Z',
        total: 2,
        offset: 0,
        limit: 100,
        items: [
          {
            node: 'node-one',
            vm_id: 901,
            name: '第一个私有来源',
            status: 'RUNNING',
            selection_marker: 'a'.repeat(64),
          },
          {
            node: 'node-two',
            vm_id: 902,
            name: '第二个私有来源',
            status: 'RUNNING',
            selection_marker: 'b'.repeat(64),
          },
        ],
      }),
      listRegistrationRdpOptions: vi
        .fn()
        .mockImplementation((node: string) =>
          node === 'node-one' ? first : Promise.resolve(option('second-cid')),
        ),
    })
    const wrapper = mount(WorkspaceResources, { props: { api, user: admin } })
    await flushPromises()
    await wrapper
      .findAll('button')
      .find((button) => button.text() === '使用已批准的 RDP 连接')
      ?.trigger('click')
    await flushPromises()
    await wrapper.get('#registration-vm').setValue('a'.repeat(64))
    await wrapper.get('#registration-vm').setValue('b'.repeat(64))
    await flushPromises()
    resolveFirst(option('first-cid'))
    await flushPromises()
    expect(wrapper.get('#registration-rdp').text()).toContain('second-cid')
    expect(wrapper.get('#registration-rdp').text()).not.toContain('first-cid')
    await wrapper.setProps({ user: { ...admin, role: 'OPERATOR' } })
    await flushPromises()
    expect(wrapper.text()).not.toContain('第一个私有来源')
    expect(wrapper.text()).not.toContain('第二个私有来源')
    expect(wrapper.text()).not.toContain('second-cid')
    wrapper.unmount()
  })
})
