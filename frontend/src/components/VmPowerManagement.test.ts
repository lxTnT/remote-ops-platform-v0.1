import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'
import type { SettingsApi, VmPowerAsset } from '@/api/settings'
import AssetPowerManagement from './AssetPowerManagement.vue'
import VmPowerPolicySettings from './VmPowerPolicySettings.vue'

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
