import { flushPromises, mount } from '@vue/test-utils'
import { describe, expect, it, vi } from 'vitest'

import { ApiError, type PlatformApi } from '@/api/platform'

import SyncAdmin from './SyncAdmin.vue'

const admin = {
  id: 'admin-redacted',
  name: '脱敏管理员',
  role: 'ADMIN' as const,
  status: 'ACTIVE' as const,
}

function baseApi(overrides: Partial<PlatformApi> = {}): PlatformApi {
  return {
    getCurrentUser: vi.fn(),
    listHospitals: vi.fn(),
    getHospital: vi.fn(),
    listSyncRuns: vi.fn().mockResolvedValue([]),
    listSyncErrors: vi.fn().mockResolvedValue([]),
    triggerSync: vi.fn().mockResolvedValue({ run: { status: 'RUNNING' } }),
    createRemoteEnvironment: vi.fn(),
    updateRemoteEnvironment: vi.fn(),
    ...overrides,
  }
}

describe('SyncAdmin', () => {
  it('renders empty sync and error states', async () => {
    const wrapper = mount(SyncAdmin, { props: { api: baseApi(), user: admin } })
    await flushPromises()
    expect(wrapper.text()).toContain('暂无同步记录')
    expect(wrapper.text()).toContain('暂无失败明细')

    const forbidden = mount(SyncAdmin, {
      props: {
        api: baseApi({
          listSyncRuns: vi
            .fn()
            .mockRejectedValue(new ApiError(403, 'FORBIDDEN', '无权限')),
        }),
        user: admin,
      },
    })
    await flushPromises()
    expect(forbidden.text()).toContain('无权查看同步状态')
  })
})
