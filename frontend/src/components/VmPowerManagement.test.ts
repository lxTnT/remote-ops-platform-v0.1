import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'
import type { SettingsApi, VmPowerAsset } from '@/api/settings'
import AssetPowerManagement from './AssetPowerManagement.vue'
import VmPowerPolicySettings from './VmPowerPolicySettings.vue'
import { ApiError } from '@/api/platform'
import type { VmCapacityNode } from '@/api/settings'
import VmCapacityDashboard from './VmCapacityDashboard.vue'
import VmCapacityPolicySettings from './VmCapacityPolicySettings.vue'

const unowned: VmPowerAsset = {
  revision: 0,
  enabled: true,
  effective_status: 'PENDING',
  effective_reason: 'WORKER_OR_TARGET_UNAVAILABLE',
  phase: 'ONLINE',
  target_allowed: false,
  worker_available: false,
  last_error: null,
  idle_due_at: null,
}

afterEach(() => vi.restoreAllMocks())

describe('VM power management', () => {
  it('requires deliberate first enrollment and does not reuse confirmation across mode changes', async () => {
    const current = { ...unowned, enabled: false, mode: 'MANUAL', target_allowed: true, worker_available: true, effective_reason: null }
    const save = vi.fn().mockResolvedValue({
      ...current, mode: 'ALWAYS_ON', enabled: true, enrolled: true, revision: 1, effective_status: 'ACTIVE',
    })
    const wrapper = mount(AssetPowerManagement, {
      props: { assetId: 'fixture', api: { getVmPowerAsset: vi.fn().mockResolvedValue(current), updateVmPowerAsset: save } },
    })
    wrapper.get('details').element.open = true
    await wrapper.get('details').trigger('toggle')
    await flushPromises()
    await wrapper.get('select').setValue('AUTO')
    expect(wrapper.text()).toContain('确认首次纳管')
    expect(wrapper.text()).toContain('独占')
    expect(wrapper.get('.primary-button').attributes('disabled')).toBeDefined()
    await wrapper.get('input').setValue(true)
    await wrapper.get('select').setValue('ALWAYS_ON')
    expect(wrapper.get('.primary-button').attributes('disabled')).toBeDefined()
    await wrapper.get('input').setValue(true)
    await wrapper.get('.primary-button').trigger('click')
    await flushPromises()
    expect(save).toHaveBeenCalledWith('fixture', {
      enabled: true, revision: 0, mode: 'ALWAYS_ON', exclusive: false, confirm_enrollment: true,
    }, expect.any(AbortSignal))
    expect(wrapper.text()).toContain('已纳管')
    await wrapper.get('select').setValue('MANUAL')
    await wrapper.get('.primary-button').trigger('click')
    expect(save).toHaveBeenLastCalledWith('fixture', {
      enabled: false, revision: 1, mode: 'MANUAL', exclusive: false, confirm_enrollment: false,
    }, expect.any(AbortSignal))
    wrapper.unmount()
  })

  it('blocks automatic enrollment during maintenance', async () => {
    const view = { ...unowned, mode: 'AUTO', target_allowed: true, worker_available: true, effective_reason: 'ASSET_MAINTENANCE' }
    const api = { getVmPowerAsset: vi.fn().mockResolvedValue(view), updateVmPowerAsset: vi.fn() }
    const wrapper = mount(AssetPowerManagement, { props: { api, assetId: 'fixture', maintenance: true } })
    wrapper.get('details').element.open = true
    await wrapper.get('details').trigger('toggle')
    await flushPromises()
    expect(wrapper.text()).toContain('维护中')
    expect(wrapper.find('input').exists()).toBe(false)
    expect(wrapper.get('.primary-button').attributes('disabled')).toBeDefined()
    expect(api.updateVmPowerAsset).not.toHaveBeenCalled()
    wrapper.unmount()
  })
  it('saves the idle duration against the revision that was read', async () => {
    const update = vi.fn().mockResolvedValue({ idle_minutes: 15, revision: 4 })
    const wrapper = mount(VmPowerPolicySettings, {
      props: {
        api: {
          getVmPowerPolicy: vi
            .fn()
            .mockResolvedValue({ idle_minutes: 30, revision: 3 }),
          updateVmPowerPolicy: update,
        },
      },
    })
    await flushPromises()
    await wrapper.get('input').setValue('15')
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(update).toHaveBeenCalledWith(
      { idle_minutes: 15, revision: 3 },
      expect.any(AbortSignal),
    )
    expect(wrapper.text()).toContain('已保存')
  })

  it('reads effective status on demand and distinguishes the preference from PVE eligibility', async () => {
    const get = vi.fn().mockResolvedValue(unowned)
    const api: SettingsApi = {
      getVmPowerAsset: get,
      updateVmPowerAsset: vi.fn(),
    }
    const wrapper = mount(AssetPowerManagement, {
      props: { api, assetId: 'example-1', enabled: true },
    })
    expect(get).not.toHaveBeenCalled()
    const details = wrapper.get('details')
    details.element.open = true
    await details.trigger('toggle')
    await flushPromises()
    expect(get).toHaveBeenCalledWith('example-1', expect.any(AbortSignal))
    expect(wrapper.get('summary').text()).toContain('开启')
    expect(wrapper.text()).toContain('等待生效')
    expect(wrapper.text()).toContain('PVE 授权')
    await wrapper.setProps({ assetId: 'example-2' })
    expect(details.element.open).toBe(false)
    expect(wrapper.text()).not.toContain('等待生效')
    get.mockResolvedValue({ ...unowned, enabled: false, effective_status: 'DISABLED', effective_reason: null, phase: 'PARKED' })
    await wrapper.setProps({ enabled: false })
    details.element.open = true
    await details.trigger('toggle')
    await flushPromises()
    expect(wrapper.text()).toContain('已关闭')
    expect(wrapper.text()).toContain('手动开机')
    wrapper.unmount()
  })
})

const gib = 1024 ** 3
const capacity: VmCapacityNode = {
  node: 'sample-node', revision: 0, sampled_at: new Date().toISOString(), idle: 4, starting: 1, waiting: 2, in_use: 5,
  policy: {
    max_running: 12, reserve_gib: 16, reserve_percent: 15, overhead_mib: 512,
    cpu_pause: 80, cpu_resume: 70, cpu_seconds: 60, storage_pause: 90, storage_resume: 85,
    pressure_idle_minutes: 5, queue_minutes: 10,
  },
  metrics: {
    total_bytes: 160 * gib, available_bytes: 64 * gib, committed_bytes: 110 * gib, reserve_bytes: 24 * gib,
    slots: 0, reason: 'UNCONFIRMED', cpu_percent: 23.6, storage_percent: null, running: 10, external_running: 2,
  },
  history: [1, 48].map(hours => ({
    bucket_at: new Date(Date.now() - hours * 3600000).toISOString(), running: hours === 1 ? 7 : 11,
    waiting: 2, available_bytes: 64 * gib, cpu_percent: 20,
  })),
}
describe('node capacity', () => {
  it('previews both limits, validates paired thresholds and requires reload after a conflicting save', async () => {
    const getVmCapacity = vi.fn().mockResolvedValue({ nodes: [capacity] })
    const updateVmCapacity = vi.fn().mockRejectedValue(new ApiError(409, 'POWER_POLICY_CONFLICT', 'private'))
    const wrapper = mount(VmCapacityPolicySettings, { props: { api: { getVmCapacity, updateVmCapacity }, idleMinutes: 15 } })
    await flushPromises()
    expect(wrapper.text()).toContain('预计可新增 2 台')
    await wrapper.get('[name="max_running"]').setValue('18')
    expect(wrapper.text()).toContain('预计可新增 3 台')
    await wrapper.get('[name="cpu_pause"]').setValue('65')
    await wrapper.get('form').trigger('submit')
    expect(wrapper.text()).toContain('恢复阈值必须低于暂停阈值')
    expect(updateVmCapacity).not.toHaveBeenCalled()
    await wrapper.get('[name="cpu_pause"]').setValue('80')
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(updateVmCapacity).toHaveBeenCalledWith({
      node: capacity.node, revision: 0, policy: { ...capacity.policy, max_running: 18 },
    }, expect.any(AbortSignal))
    expect(wrapper.text()).toContain('重新载入')
    expect(wrapper.text()).not.toContain('private')
    expect(wrapper.get('[type="submit"]').attributes('disabled')).toBeDefined()
    getVmCapacity.mockResolvedValue({ nodes: [{ ...capacity, metrics: null }] })
    await wrapper.get('.secondary-button').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('缺少最新观测')
    expect(wrapper.get('[type="submit"]').attributes('disabled')).toBeDefined()
    wrapper.unmount()
  })
  it('switches chart ranges and never shows stale slot counts after refresh', async () => {
    const getVmCapacity = vi.fn().mockResolvedValue({ nodes: [capacity] })
    const wrapper = mount(VmCapacityDashboard, { props: { api: { getVmCapacity }, refreshId: 0 } })
    await flushPromises()
    expect(wrapper.text()).toContain('节点策略待管理员确认')
    expect(wrapper.text()).toContain('峰值 7 台')
    expect(wrapper.text()).not.toContain('峰值 11 台')
    await wrapper.get('button[aria-pressed="false"]').trigger('click')
    expect(wrapper.text()).toContain('峰值 11 台')
    getVmCapacity.mockResolvedValue({ nodes: [{ ...capacity, metrics: null }] })
    await wrapper.setProps({ refreshId: 1 })
    await flushPromises()
    expect(wrapper.text()).toContain('容量暂无法确认')
    expect(wrapper.text()).not.toContain('预计可再启动')
    wrapper.unmount()
  })
})
