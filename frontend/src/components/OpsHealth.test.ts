import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { afterEach, expect, it, vi } from 'vitest'

import type { OpsHealthSummary } from '@/api/admin'
import { ApiError, type CurrentUser } from '@/api/platform'
import { navigate } from '@/router'

import OpsHealth from './OpsHealth.vue'

vi.mock('@/router', () => ({ navigate: vi.fn() }))

enableAutoUnmount(afterEach)

afterEach(() => {
  vi.clearAllMocks()
  vi.useRealTimers()
})

const admin: CurrentUser = {
  id: 'test-admin',
  name: '管理员',
  role: 'ADMIN',
  status: 'ACTIVE',
}
const operator: CurrentUser = {
  id: 'test-operator',
  name: '运维人员',
  role: 'OPERATOR',
  status: 'ACTIVE',
}
const observedAt = '2026-11-24T02:00:00Z'

function summary(): OpsHealthSummary {
  return {
    server_time: observedAt,
    sync: {
      state: 'FAILED',
      run_id: 'test-run',
      started_at: observedAt,
      finished_at: observedAt,
      last_success_at: null,
      reason_code: 'SYNC_DATABASE_ERROR',
    },
    pve: {
      state: 'DEGRADED',
      reason_code: 'SNAPSHOT_STALE',
      last_success_at: null,
      missing_count: 1,
      stale_count: 1,
      error_count: 1,
      items: [
        {
          asset_id: 'test-missing',
          vm_name: '尚未采集资产',
          vm_id: 100,
          state: 'MISSING',
          observed_at: null,
        },
        {
          asset_id: 'test-asset',
          vm_name: '测试资产',
          vm_id: 101,
          state: 'STALE',
          observed_at: observedAt,
        },
        {
          asset_id: 'test-error',
          vm_name: '采集异常资产',
          vm_id: 102,
          state: 'ERROR',
          observed_at: observedAt,
        },
      ],
    },
    releases: {
      total: 1,
      items: [
        {
          lease_id: 'test-lease',
          vm_name: '测试资产',
          environment_name: '测试环境',
          status: 'WAITING_FOR_DISCONNECT',
          reason_code: 'GUACAMOLE_DISCONNECT_TIMEOUT',
          since: observedAt,
        },
      ],
    },
    transfer: {
      enabled: true,
      kill_switch_enabled: true,
      active_count: 0,
      capacity_status: 'BLOCKED',
      reason_code: 'TRANSFER_VOLUME_THRESHOLD',
    },
  }
}

it('focuses the lease release section from a direct link', async () => {
  const wrapper = mount(OpsHealth, {
    attachTo: document.body,
    props: { api: { getOpsHealth: vi.fn().mockResolvedValue(summary()) }, user: admin, showLeaseReleases: true },
  })
  await flushPromises()
  expect(document.activeElement).toBe(wrapper.get('#ops-release-title').element)
})

it('renders the four states and opens each exact target in one click', async () => {
  const getOpsHealth = vi.fn().mockResolvedValue(summary())
  const wrapper = mount(OpsHealth, {
    props: { api: { getOpsHealth }, user: admin },
  })
  await flushPromises()

  expect(wrapper.text()).toContain('同步数据写入失败')
  expect(wrapper.text()).toContain('采集失败')
  expect(wrapper.text()).toContain('等待连接断开超时')
  expect(wrapper.text()).toContain('中转卷使用率达到保护阈值')

  await wrapper.get('[data-testid="ops-sync-run"]').trigger('click')
  await wrapper
    .get('[data-testid="ops-pve-asset"][data-asset-id="test-asset"]')
    .trigger('click')
  await wrapper
    .get('[data-testid="ops-release-lease"][data-lease-id="test-lease"]')
    .trigger('click')
  await wrapper.get('[data-testid="ops-transfer-settings"]').trigger('click')
  await wrapper.get('[data-testid="ops-sync-task-audit"]').trigger('click')
  await wrapper
    .get('[data-testid="ops-pve-task-audit"][data-asset-id="test-asset"]')
    .trigger('click')
  await wrapper
    .get('[data-testid="ops-release-task-audit"][data-lease-id="test-lease"]')
    .trigger('click')

  expect(vi.mocked(navigate).mock.calls).toEqual([
    [{ name: 'sync', initialRunId: 'test-run' }],
    [{ name: 'admin-resources', initialAssetId: 'test-asset' }],
    [{ name: 'admin-dashboard', initialLeaseId: 'test-lease' }],
    [{ name: 'admin-dashboard', showTransferSettings: true }],
    [{ name: 'admin-audit', taskKind: 'FEISHU_SYNC', taskTargetId: 'test-run' }],
    [{ name: 'admin-audit', taskKind: 'PVE_REFRESH', taskTargetId: 'test-asset' }],
    [{ name: 'admin-audit', taskKind: 'LEASE_RELEASE', taskTargetId: 'test-lease' }],
  ])
})

it('distinguishes unknown state from a known empty queue', async () => {
  const unknown = summary()
  unknown.sync = {
    state: 'UNKNOWN',
    run_id: null,
    started_at: null,
    finished_at: null,
    last_success_at: null,
    reason_code: null,
  }
  unknown.pve = {
    state: 'UNAVAILABLE',
    reason_code: 'NO_RUNTIME_REPORT',
    last_success_at: null,
    missing_count: 0,
    stale_count: 0,
    error_count: 0,
    items: [],
  }
  unknown.releases = { total: 0, items: [] }
  unknown.transfer = {
    enabled: true,
    kill_switch_enabled: null,
    active_count: 0,
    capacity_status: 'UNKNOWN',
    reason_code: null,
  }
  const wrapper = mount(OpsHealth, {
    props: {
      api: { getOpsHealth: vi.fn().mockResolvedValue(unknown) },
      user: admin,
    },
  })
  await flushPromises()

  expect(wrapper.text()).toContain('暂无可确认的同步记录')
  expect(wrapper.text()).toContain('刷新状态待确认')
  expect(wrapper.text()).toContain('容量待确认')
  expect(wrapper.text()).toContain('当前没有待完成的释放')
  expect(wrapper.find('[data-testid="ops-sync-run"]').exists()).toBe(false)
  expect(wrapper.text()).not.toContain('容量检查通过')

  await wrapper.get('[data-testid="ops-sync-task-audit"]').trigger('click')
  await wrapper.get('[data-testid="ops-pve-task-audit-all"]').trigger('click')
  await wrapper.get('[data-testid="ops-release-task-audit-all"]').trigger('click')

  expect(vi.mocked(navigate).mock.calls).toEqual([
    [{ name: 'admin-audit', taskKind: 'FEISHU_SYNC' }],
    [{ name: 'admin-audit', taskKind: 'PVE_REFRESH' }],
    [{ name: 'admin-audit', taskKind: 'LEASE_RELEASE' }],
  ])
})

it('marks an old observation or a failed refresh as stale and updates on recovery', async () => {
  vi.useFakeTimers()
  const getOpsHealth = vi
    .fn()
    .mockResolvedValueOnce(summary())
    .mockRejectedValueOnce(new Error('private diagnostic text'))
    .mockResolvedValueOnce({
      ...summary(),
      sync: { ...summary().sync, state: 'RUNNING' },
    })
  const wrapper = mount(OpsHealth, {
    props: { api: { getOpsHealth }, user: admin },
  })
  await flushPromises()

  await vi.advanceTimersByTimeAsync(60_000)
  expect(wrapper.find('[data-testid="ops-health-stale"]').exists()).toBe(true)
  await wrapper.get('[data-testid="ops-health-refresh"]').trigger('click')
  await flushPromises()
  expect(wrapper.get('[role="alert"]').text()).toContain(
    '暂时无法读取系统健康状态',
  )
  expect(wrapper.text()).not.toContain('private diagnostic text')
  expect(wrapper.text()).toContain('同步失败')

  await wrapper.get('[data-testid="ops-health-refresh"]').trigger('click')
  await flushPromises()
  expect(wrapper.text()).toContain('同步中')
  expect(wrapper.find('[data-testid="ops-health-stale"]').exists()).toBe(false)
  expect(wrapper.find('[role="alert"]').exists()).toBe(false)
})

it('does not request data as an operator or display a late response after a role change', async () => {
  let resolve!: (value: OpsHealthSummary) => void
  const pending = new Promise<OpsHealthSummary>((settle) => {
    resolve = settle
  })
  const getOpsHealth = vi.fn().mockReturnValue(pending)
  const wrapper = mount(OpsHealth, {
    props: { api: { getOpsHealth }, user: operator },
  })
  expect(getOpsHealth).not.toHaveBeenCalled()
  await wrapper.setProps({ user: admin })
  expect(getOpsHealth).toHaveBeenCalledTimes(1)
  await wrapper.setProps({ user: operator })
  resolve(summary())
  await flushPromises()

  expect(wrapper.text()).toContain('仅管理员可查看')
  expect(wrapper.text()).not.toContain('测试资产')
  expect(wrapper.find('[data-testid="ops-pve-asset"]').exists()).toBe(false)
})

it('clears prior admin data when a refresh is denied', async () => {
  const getOpsHealth = vi
    .fn()
    .mockResolvedValueOnce(summary())
    .mockRejectedValueOnce(new ApiError(403, 'FORBIDDEN', 'private denial'))
  const wrapper = mount(OpsHealth, {
    props: { api: { getOpsHealth }, user: admin },
  })
  await flushPromises()
  expect(wrapper.find('[data-testid="ops-release-lease"]').exists()).toBe(true)
  await wrapper.get('[data-testid="ops-health-refresh"]').trigger('click')
  await flushPromises()

  expect(wrapper.get('[role="alert"]').text()).toContain('当前账号无权')
  expect(wrapper.find('[data-testid="ops-release-lease"]').exists()).toBe(false)
})

it('hides cached data and discards an in-flight refresh when the same admin is disabled', async () => {
  let resolve!: (value: OpsHealthSummary) => void
  const pending = new Promise<OpsHealthSummary>((settle) => {
    resolve = settle
  })
  const getOpsHealth = vi
    .fn()
    .mockResolvedValueOnce(summary())
    .mockReturnValueOnce(pending)
  const wrapper = mount(OpsHealth, {
    props: { api: { getOpsHealth }, user: admin },
  })
  await flushPromises()
  expect(wrapper.find('[data-testid="ops-pve-asset"]').exists()).toBe(true)
  await wrapper.get('[data-testid="ops-health-refresh"]').trigger('click')
  await wrapper.setProps({ user: { ...admin, status: 'DISABLED' } })

  expect(wrapper.text()).toContain('当前账号已停用')
  expect(wrapper.find('[data-testid="ops-pve-asset"]').exists()).toBe(false)
  resolve(summary())
  await flushPromises()
  expect(wrapper.text()).not.toContain('测试资产')
  expect(wrapper.find('[data-testid="ops-health-refresh"]').exists()).toBe(false)
  expect(getOpsHealth).toHaveBeenCalledTimes(2)
})
