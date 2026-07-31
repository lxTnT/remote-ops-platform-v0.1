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

const operator = {
  id: 'operator-redacted',
  name: '脱敏运维',
  role: 'OPERATOR' as const,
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

  it('does not render admin operations for an operator on a direct admin route', async () => {
    const api = baseApi()
    const wrapper = mount(SyncAdmin, { props: { api, user: operator } })
    await flushPromises()

    expect(wrapper.text()).toContain('无权查看同步状态')
    expect(wrapper.text()).not.toContain('手动触发同步')
    expect(api.listSyncRuns).not.toHaveBeenCalled()
    expect(api.triggerSync).not.toHaveBeenCalled()
  })

  it('shows related source fields and requests paged error details', async () => {
    const firstPage = Array.from({ length: 8 }, (_, index) => ({
      id: `error-redacted-${index}`,
      sync_run_id: 'run-redacted-1',
      feishu_record_id: `record-redacted-${index}`,
      external_hospital_id: `hospital-redacted-${index}`,
      field_name: 'name',
      error_code: 'HOSPITAL_NAME_REQUIRED',
      message: 'Invalid source record',
      created_at: '2026-07-31T00:00:00Z',
    }))
    const listSyncErrors = vi.fn().mockResolvedValue(firstPage)
    const api = baseApi({ listSyncErrors })
    const wrapper = mount(SyncAdmin, { props: { api, user: admin } })
    await flushPromises()

    expect(wrapper.text()).toContain('record-redacted-0')
    expect(wrapper.text()).toContain('hospital-redacted-0')
    expect(wrapper.text()).toContain('name')
    expect(listSyncErrors).toHaveBeenCalledWith(undefined, 0, 8)

    await wrapper.get('.pagination button:last-child').trigger('click')
    await flushPromises()
    expect(listSyncErrors).toHaveBeenLastCalledWith(undefined, 8, 8)
  })
})
