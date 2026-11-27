import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'

import type {
  AdminWorkspaceLease,
  AdminWorkspaceLeasePage,
  AdminWorkspaceOccupancyTrend,
} from '@/api/admin'

import WorkspaceOccupancyTrend from './WorkspaceOccupancyTrend.vue'

const period: AdminWorkspaceOccupancyTrend = {
  as_of: '2026-11-27T10:00:00Z',
  days: [
    { date: '2026-11-26', peak_occupied: 0 },
    { date: '2026-11-27', peak_occupied: 4 },
  ],
}
const lease: AdminWorkspaceLease = {
  lease_id: 'lease-11',
  workspace_instance_id: 'vm-5',
  remote_environment_id: 'env-1',
  hospital_id: 'hospital-1',
  user_id: 'operator-1',
  user_name: '示例运维',
  hospital_name: '示例医院',
  remote_environment_name: '日常远程',
  vm_name: '示例工作空间',
  status: 'RELEASED',
  started_at: '2026-11-26T15:30:00Z',
  expected_end_at: '2026-11-26T16:30:00Z',
  last_activity_at: null,
  released_at: '2026-11-26T16:20:00Z',
  occupied_seconds: 3000,
  current_occupancy: false,
  consistency: 'CONSISTENT',
  proxmox: null,
}

function createApi() {
  return {
    getAdminWorkspaceOccupancyTrend: vi.fn().mockResolvedValue(period),
    listAdminWorkspaceLeases: vi
      .fn()
      .mockResolvedValue({ items: [lease], offset: 0, limit: 10, total: 11 }),
  }
}

afterEach(() => window.history.replaceState({}, '', '/'))

describe('WorkspaceOccupancyTrend', () => {
  it('opens lifetime overlap details, pages them, and navigates to the chosen lease', async () => {
    const api = createApi()
    const wrapper = mount(WorkspaceOccupancyTrend, {
      props: { api, refreshId: 0 },
    })
    await flushPromises()
    expect(api.getAdminWorkspaceOccupancyTrend).toHaveBeenCalledWith(
      7,
      expect.any(AbortSignal),
    )
    expect(
      wrapper
        .get('[data-testid="occupancy-day-2026-11-26"]')
        .attributes('aria-label'),
    ).toBe('2026-11-26，峰值 0 台')
    await wrapper
      .get('[data-testid="occupancy-day-2026-11-27"]')
      .trigger('click')
    await flushPromises()
    expect(api.listAdminWorkspaceLeases).toHaveBeenLastCalledWith(
      { occupied_on: '2026-11-27', offset: 0, limit: 10 },
      expect.any(AbortSignal),
    )
    expect(wrapper.get('h3').text()).toBe('2026-11-27 占用租约')
    expect(wrapper.text()).toContain('23:30:00')
    expect(wrapper.text()).toContain('00:20:00')
    await wrapper.findAll('nav button')[1]!.trigger('click')
    await flushPromises()
    expect(api.listAdminWorkspaceLeases).toHaveBeenLastCalledWith(
      { occupied_on: '2026-11-27', offset: 10, limit: 10 },
      expect.any(AbortSignal),
    )
    await wrapper.get('.lease-list button').trigger('click')
    expect(window.location.pathname + window.location.search).toBe(
      '/admin/workspaces?lease_id=lease-11',
    )
    wrapper.unmount()
  })

  it('distinguishes missing data from zero and preserves range and selected date across refresh', async () => {
    const api = createApi()
    api.getAdminWorkspaceOccupancyTrend.mockRejectedValueOnce(
      new Error('network failure'),
    )
    const wrapper = mount(WorkspaceOccupancyTrend, {
      props: { api, refreshId: 0 },
    })
    await flushPromises()
    expect(wrapper.get('[role="alert"]').text()).toContain(
      '工作空间使用趋势读取失败',
    )
    expect(wrapper.find('[data-testid^="occupancy-day"]').exists()).toBe(false)
    await wrapper.findAll('.range-options button')[1]!.trigger('click')
    await flushPromises()
    expect(api.getAdminWorkspaceOccupancyTrend).toHaveBeenLastCalledWith(
      30,
      expect.any(AbortSignal),
    )
    await wrapper
      .get('[data-testid="occupancy-day-2026-11-27"]')
      .trigger('click')
    await flushPromises()
    await wrapper.setProps({ refreshId: 1 })
    await flushPromises()
    expect(api.getAdminWorkspaceOccupancyTrend).toHaveBeenLastCalledWith(
      30,
      expect.any(AbortSignal),
    )
    expect(api.listAdminWorkspaceLeases).toHaveBeenCalledTimes(2)
    expect(
      wrapper
        .get('[data-testid="occupancy-day-2026-11-27"]')
        .attributes('aria-pressed'),
    ).toBe('true')
    wrapper.unmount()
  })

  it('ignores slow responses when either range or date changes', async () => {
    const api = createApi()
    let resolveTrend!: (response: AdminWorkspaceOccupancyTrend) => void
    let resolveLease!: (response: AdminWorkspaceLeasePage) => void
    api.getAdminWorkspaceOccupancyTrend.mockReturnValueOnce(
      new Promise((resolve) => {
        resolveTrend = resolve
      }),
    )
    api.listAdminWorkspaceLeases
      .mockReturnValueOnce(
        new Promise((resolve) => {
          resolveLease = resolve
        }),
      )
      .mockResolvedValueOnce({ items: [], offset: 0, limit: 10, total: 0 })
    const wrapper = mount(WorkspaceOccupancyTrend, {
      props: { api, refreshId: 0 },
    })
    await wrapper.findAll('.range-options button')[1]!.trigger('click')
    resolveTrend({
      ...period,
      days: [{ date: '2026-01-01', peak_occupied: 100 }],
    })
    await flushPromises()
    expect(
      wrapper.find('[data-testid="occupancy-day-2026-01-01"]').exists(),
    ).toBe(false)
    await wrapper
      .get('[data-testid="occupancy-day-2026-11-27"]')
      .trigger('click')
    await wrapper
      .get('[data-testid="occupancy-day-2026-11-26"]')
      .trigger('click')
    resolveLease({ items: [lease], offset: 0, limit: 10, total: 1 })
    await flushPromises()
    expect(wrapper.get('h3').text()).toBe('2026-11-26 占用租约')
    expect(wrapper.text()).toContain('该日无占用租约')
    expect(wrapper.find('.lease-list').exists()).toBe(false)
    wrapper.unmount()
  })
})
