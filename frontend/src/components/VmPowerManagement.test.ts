import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'
import type { SettingsApi, VmPowerAsset } from '@/api/settings'
import AssetPowerManagement from './AssetPowerManagement.vue'
import VmPowerPolicySettings from './VmPowerPolicySettings.vue'

const unowned: VmPowerAsset = {
  revision: 0,
  enabled: false,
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

  it('only reads an opened asset and blocks enrollment without an authorized worker', async () => {
    const get = vi.fn().mockResolvedValue(unowned)
    const api: SettingsApi = {
      getVmPowerAsset: get,
      updateVmPowerAsset: vi.fn(),
    }
    const wrapper = mount(AssetPowerManagement, {
      props: { api, assetId: 'example-1', name: '演示桌面' },
    })
    expect(get).not.toHaveBeenCalled()
    const details = wrapper.get('details')
    details.element.open = true
    await details.trigger('toggle')
    await flushPromises()
    expect(get).toHaveBeenCalledWith('example-1', expect.any(AbortSignal))
    const enable = wrapper
      .findAll('button')
      .find((button) => button.text() === '启用托管')
    expect(enable?.attributes('disabled')).toBeDefined()
    expect(wrapper.text()).toContain('尚未就绪')
    await wrapper.setProps({ assetId: 'example-2' })
    expect(details.element.open).toBe(false)
    expect(wrapper.text()).not.toContain('尚未就绪')
  })
})
