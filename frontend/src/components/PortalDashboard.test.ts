import { flushPromises, mount } from '@vue/test-utils'
import { describe, expect, it, vi } from 'vitest'

import type {
  AdminPlatformApi,
  AdminWorkspaceSummary,
  OpsHealthSummary,
} from '@/api/admin'
import type { CurrentUser, PlatformApi } from '@/api/platform'

import PortalDashboard from './PortalDashboard.vue'

const operator = {
  id: 'op',
  name: '运维测试员',
  role: 'OPERATOR',
  status: 'ACTIVE',
} as CurrentUser
const admin = { ...operator, id: 'admin', role: 'ADMIN' } as CurrentUser
const summary: AdminWorkspaceSummary = {
  workspace_total: 10,
  available_count: 4,
  occupied_count: 3,
  maintenance_count: 3,
  offline_count: 0,
  error_count: 0,
  abnormal_count: 0,
  snapshot_stale_count: 0,
  active_lease_count: 3,
}
const health: OpsHealthSummary = {
  server_time: '2026-11-27T10:00:00Z',
  sync: {
    state: 'SUCCEEDED',
    run_id: 'run-3',
    started_at: null,
    finished_at: null,
    last_success_at: null,
    reason_code: null,
  },
  pve: {
    state: 'WAITING',
    reason_code: null,
    last_success_at: null,
    missing_count: 0,
    stale_count: 0,
    error_count: 0,
    items: [],
  },
  releases: { total: 1, items: [] },
  transfer: {
    enabled: true,
    kill_switch_enabled: false,
    active_count: 0,
    capacity_status: 'OK',
    reason_code: null,
  },
}

function setupData() {
  const mock = {
    listHospitals: vi
      .fn()
      .mockResolvedValue({ items: [], total: 12, offset: 0, limit: 1 }),
    getAdminWorkspaceSummary: vi.fn().mockResolvedValue(summary),
    getOpsHealth: vi.fn().mockResolvedValue(health),
    getAdminAttention: vi.fn().mockResolvedValue({ release_timeouts: 0, operations: 0, power: 0, network: 0, unavailable: 0 }),
    getAdminWorkspaceOccupancyTrend: vi
      .fn()
      .mockResolvedValue({ as_of: health.server_time, days: [] }),
    listAdminWorkspaceLeases: vi.fn(),
  }
  const api = mock as unknown as PlatformApi &
    Pick<
      AdminPlatformApi,
      | 'getAdminWorkspaceSummary'
      | 'getOpsHealth'
      | 'getAdminWorkspaceOccupancyTrend'
      | 'listAdminWorkspaceLeases'
    >
  return { api, mock }
}

function renderDashboard(
  api: ReturnType<typeof setupData>['api'],
  user: CurrentUser,
) {
  return mount(PortalDashboard, {
    props: { api, user },
    global: { stubs: { OperatorWorkSummary: true } },
  })
}

describe('PortalDashboard', () => {
  it('isolates certificate reminders to administrators and links to the HTTPS settings tab', async () => {
    const { api } = setupData()
    const getHttpsSettings = vi.fn().mockResolvedValueOnce({
      current: {
        observed_at: new Date().toISOString(),
        expires_at: new Date(Date.now() + 6 * 86_400_000).toISOString(),
        checks: [],
      },
    }).mockRejectedValueOnce(new Error('unavailable'))
    api.getHttpsSettings = getHttpsSettings
    const wrapper = renderDashboard(api, operator)
    await flushPromises()
    expect(getHttpsSettings).not.toHaveBeenCalled()
    await wrapper.setProps({ user: admin })
    await flushPromises()
    const warning = wrapper.get('.attention-panel .urgent')
    expect(warning.text()).toContain('紧急')
    expect(warning.attributes('href')).toBe('/admin/settings?section=https')
    await wrapper.get('header button').trigger('click')
    await flushPromises()
    expect(wrapper.get('.attention-panel .uncertain').text()).toContain('状态待核实')
    expect(wrapper.text()).toContain('当前租约')
    wrapper.unmount()
  })
  it('uses the authorized hospital total for operators and skips administrative queries', async () => {
    const { api, mock } = setupData()
    const wrapper = renderDashboard(api, operator)
    await flushPromises()
    expect(wrapper.text()).toContain('12 家可访问医院')
    expect(mock.listHospitals).toHaveBeenCalledWith(
      { offset: 0, limit: 1 },
      expect.any(AbortSignal),
    )
    expect(mock.getAdminWorkspaceSummary).not.toHaveBeenCalled()
    expect(mock.getOpsHealth).not.toHaveBeenCalled()
    expect(mock.getAdminAttention).not.toHaveBeenCalled()
    expect(mock.getAdminWorkspaceOccupancyTrend).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('keeps healthy results when one endpoint fails and opens an available detail after refresh', async () => {
    const { api, mock } = setupData()
    mock.getOpsHealth.mockRejectedValueOnce(new Error('temporary failure'))
    const wrapper = renderDashboard(api, admin)
    await flushPromises()
    expect(wrapper.get('[role="alert"]').text()).toContain('有数据暂时无法读取')
    expect(wrapper.text()).toContain('当前租约')
    expect(wrapper.text()).not.toContain('需关注的释放任务')
    await wrapper.get('header button').trigger('click')
    await flushPromises()
    expect(mock.getAdminWorkspaceOccupancyTrend).toHaveBeenCalledTimes(2)
    const sync = wrapper
      .findAll('a')
      .find((link) => link.text() === '同步详情')
    expect(sync).toBeDefined()
    await sync?.trigger('click')
    expect(window.location.pathname + window.location.search).toBe(
      '/admin/sync?run_id=run-3',
    )
    window.history.replaceState({}, '', '/')
    wrapper.unmount()
  })

  it('links to matching asset filters and keeps missing readings distinct from zero', async () => {
    const { api, mock } = setupData()
    mock.getAdminAttention.mockResolvedValueOnce({ release_timeouts: 1, operations: 2, power: 3, network: 2, unavailable: 4 })
      .mockRejectedValueOnce(new Error('offline'))
    mock.getOpsHealth.mockResolvedValueOnce({ ...health, transfer: { ...health.transfer, capacity_status: 'BLOCKED' } })
    const wrapper = renderDashboard(api, admin)
    await flushPromises()
    const alerts = wrapper.get('[aria-label="待处理异常"]')
    expect(alerts.findAll('a').map(link => link.attributes('href'))).toEqual([
      '/admin/ops-health?section=release', '/admin/resources?section=unavailable',
      '/admin/resources?section=operations', '/admin/resources?section=power',
      '/admin/resources?section=network',
      '/admin/workspaces?section=transfer',
    ])
    await wrapper.get('header button').trigger('click')
    await flushPromises()
    expect(wrapper.get('[aria-label="待处理异常"]').text()).toContain('待确认')
    expect(wrapper.text()).not.toContain('当前没有待处理异常')
    wrapper.unmount()
  })

  it('discards administrative responses from a previous viewer', async () => {
    const { api, mock } = setupData()
    let resolveHealth!: (data: OpsHealthSummary) => void
    mock.getOpsHealth.mockReturnValue(
      new Promise((resolve) => {
        resolveHealth = resolve
      }),
    )
    const wrapper = renderDashboard(api, admin)
    await wrapper.setProps({ user: operator })
    resolveHealth(health)
    await flushPromises()
    expect(wrapper.text()).toContain('12 家可访问医院')
    expect(wrapper.text()).not.toContain('飞书同步')
    expect(wrapper.text()).not.toContain('当前租约')
    expect(wrapper.text()).not.toContain('工作空间使用趋势')
    wrapper.unmount()
  })
})
