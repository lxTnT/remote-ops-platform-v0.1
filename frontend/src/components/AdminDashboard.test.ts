import { flushPromises, mount } from '@vue/test-utils'
import { describe, expect, it, vi } from 'vitest'

import type { AdminPlatformApi } from '@/api/admin'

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

function apiWith(overrides: Partial<AdminPlatformApi> = {}): AdminPlatformApi {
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
    ...overrides,
  }
}

describe('AdminDashboard', () => {
  it('loads summary and current leases for an administrator', async () => {
    const api = apiWith()
    const wrapper = mount(AdminDashboard, { props: { api, user: admin } })
    await flushPromises()
    expect(wrapper.text()).toContain('工作空间看板')
    expect(wrapper.text()).toContain('脱敏医院')
    expect(wrapper.text()).toContain('时间格式异常')
    expect(wrapper.text()).toContain('开始时间')
    expect(wrapper.text()).toContain('预计结束')
    expect(wrapper.text()).toContain('最后活动')
    expect(api.listAdminWorkspaceLeases).toHaveBeenCalledWith({
      current_only: true,
      offset: 0,
      limit: 20,
    })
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

  it('requires reason and confirmation, then reloads after force release', async () => {
    const api = apiWith()
    const wrapper = mount(AdminDashboard, { props: { api, user: admin } })
    await flushPromises()
    const releaseButton = wrapper
      .findAll('button')
      .find((button) => button.text() === '强制释放')
    await releaseButton?.trigger('click')
    await wrapper
      .findAll('button')
      .find((button) => button.text() === '确认强制释放')
      ?.trigger('click')
    expect(wrapper.text()).toContain('必须填写原因')
    await wrapper.get('textarea').setValue('脱敏测试原因')
    await wrapper.get('input[type="checkbox"]').setValue(true)
    await wrapper
      .findAll('button')
      .find((button) => button.text() === '确认强制释放')
      ?.trigger('click')
    await flushPromises()
    expect(api.forceReleaseLease).toHaveBeenCalledWith('lease-redacted', {
      reason: '脱敏测试原因',
      confirmed: true,
    })
    expect(api.getAdminWorkspaceSummary).toHaveBeenCalledTimes(2)
  })

  it('does not call administrator APIs for an operator', async () => {
    const api = apiWith()
    const wrapper = mount(AdminDashboard, { props: { api, user: operator } })
    await flushPromises()
    expect(wrapper.text()).toContain('无权查看管理员看板')
    expect(api.getAdminWorkspaceSummary).not.toHaveBeenCalled()
    expect(api.listAdminWorkspaceLeases).not.toHaveBeenCalled()
  })
})
