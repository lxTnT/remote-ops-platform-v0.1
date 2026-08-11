import { flushPromises, mount } from '@vue/test-utils'
import { describe, expect, it, vi } from 'vitest'

import { ApiError, type PlatformApi, type SyncRun } from '@/api/platform'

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
    logout: vi.fn(),
    loginLocal: vi.fn(),
    changePassword: vi.fn(),
    listLocalUsers: vi.fn(),
    createLocalUser: vi.fn(),
    updateLocalUser: vi.fn(),
    resetLocalUserPassword: vi.fn(),
    unlockLocalUser: vi.fn(),
    listHospitals: vi.fn(),
    getHospital: vi.fn(),
    listSyncRuns: vi.fn().mockResolvedValue([]),
    listSyncErrors: vi.fn().mockResolvedValue([]),
    triggerSync: vi.fn().mockResolvedValue({ run: { status: 'RUNNING' } }),
    createRemoteEnvironment: vi.fn(),
    updateRemoteEnvironment: vi.fn(),
    listWorkspaceInstances: vi.fn().mockResolvedValue([]),
    acquireLease: vi.fn(),
    listMyLeases: vi.fn().mockResolvedValue([]),
    renewLease: vi.fn(),
    disconnectLease: vi.fn(),
    releaseLease: vi.fn(),
    launchLease: vi.fn(),
    redeemBrowserLaunch: vi.fn(),
    reconnectBrowserSession: vi.fn(),
    openBrowserHandoff: vi.fn(),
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
      created_at: '2026-07-31T00:00:00',
    }))
    const listSyncErrors = vi.fn().mockResolvedValue(firstPage)
    const api = baseApi({ listSyncErrors })
    const wrapper = mount(SyncAdmin, { props: { api, user: admin } })
    await flushPromises()

    expect(wrapper.text()).toContain('record-redacted-0')
    expect(wrapper.text()).toContain('时间格式异常')
    expect(wrapper.text()).toContain('hospital-redacted-0')
    expect(wrapper.text()).toContain('name')
    expect(listSyncErrors).toHaveBeenCalledWith(undefined, 0, 8)

    await wrapper.get('.pagination button:last-child').trigger('click')
    await flushPromises()
    expect(listSyncErrors).toHaveBeenLastCalledWith(undefined, 8, 8)
  })

  it('hides historical region errors from the sync management page', async () => {
    const firstPage = [
      {
        id: 'error-redacted-region',
        sync_run_id: 'run-redacted-1',
        feishu_record_id: 'record-redacted-region',
        external_hospital_id: 'hospital-redacted-region',
        field_name: 'region',
        error_code: 'REGION_OPTION_LABEL_UNAVAILABLE',
        message: 'Invalid source record',
        created_at: '2026-07-31T00:00:00Z',
      },
      {
        id: 'error-redacted-name',
        sync_run_id: 'run-redacted-1',
        feishu_record_id: 'record-redacted-name',
        external_hospital_id: 'hospital-redacted-name',
        field_name: 'name',
        error_code: 'HOSPITAL_NAME_REQUIRED',
        message: 'Invalid source record',
        created_at: '2026-07-31T00:00:00Z',
      },
    ]
    const wrapper = mount(SyncAdmin, {
      props: {
        api: baseApi({ listSyncErrors: vi.fn().mockResolvedValue(firstPage) }),
        user: admin,
      },
    })
    await flushPromises()

    expect(wrapper.text()).toContain('record-redacted-name')
    expect(wrapper.text()).not.toContain('REGION_OPTION_LABEL_UNAVAILABLE')
    expect(wrapper.text()).not.toContain('record-redacted-region')
  })

  it('keeps pagination available when a full page is filtered out', async () => {
    const legacyPage = Array.from({ length: 8 }, (_, index) => ({
      id: `error-redacted-region-${index}`,
      sync_run_id: 'run-redacted-1',
      feishu_record_id: `record-redacted-region-${index}`,
      external_hospital_id: `hospital-redacted-region-${index}`,
      field_name: 'region',
      error_code: 'REGION_OPTION_LABEL_UNAVAILABLE',
      message: 'Invalid source record',
      created_at: '2026-07-31T00:00:00Z',
    }))
    const validPage = [
      {
        id: 'error-redacted-name-next',
        sync_run_id: 'run-redacted-1',
        feishu_record_id: 'record-redacted-name-next',
        external_hospital_id: 'hospital-redacted-name-next',
        field_name: 'name',
        error_code: 'HOSPITAL_NAME_REQUIRED',
        message: 'Invalid source record',
        created_at: '2026-07-31T00:00:00Z',
      },
    ]
    const listSyncErrors = vi
      .fn()
      .mockResolvedValueOnce(legacyPage)
      .mockResolvedValueOnce(validPage)
    const wrapper = mount(SyncAdmin, {
      props: { api: baseApi({ listSyncErrors }), user: admin },
    })
    await flushPromises()

    const pagination = wrapper.get('[aria-label="同步错误分页"]')
    expect(pagination.text()).toContain('每页 8 条')
    expect(
      pagination.get('button:last-child').attributes('disabled'),
    ).toBeUndefined()

    await pagination.get('button:last-child').trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain('record-redacted-name-next')
    expect(listSyncErrors).toHaveBeenLastCalledWith(undefined, 8, 8)
  })

  it('keeps the current error page and shows a retry after a page request fails', async () => {
    const firstPage = Array.from({ length: 8 }, (_, index) => ({
      id: `error-redacted-${index + 1}`,
      sync_run_id: 'run-redacted-1',
      feishu_record_id: `record-redacted-${index + 1}`,
      external_hospital_id: `hospital-redacted-${index + 1}`,
      field_name: 'name',
      error_code: 'HOSPITAL_NAME_REQUIRED',
      message: 'Invalid source record',
      created_at: '2026-07-31T00:00:00Z',
    }))
    const listSyncErrors = vi
      .fn()
      .mockResolvedValueOnce(firstPage)
      .mockRejectedValueOnce(new Error('分页请求失败'))
      .mockResolvedValueOnce(firstPage)
    const wrapper = mount(SyncAdmin, {
      props: { api: baseApi({ listSyncErrors }), user: admin },
    })
    await flushPromises()

    await wrapper
      .get('[aria-label="同步错误分页"] button:last-child')
      .trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('失败明细加载失败')
    expect(wrapper.text()).toContain('重试当前页')
    expect(wrapper.text()).toContain('record-redacted-1')

    await wrapper.get('.error-notice button').trigger('click')
    await flushPromises()
    expect(wrapper.text()).not.toContain('分页请求失败')
    expect(listSyncErrors).toHaveBeenLastCalledWith(undefined, 8, 8)
  })

  it('paginates sync runs without dropping the full last page', async () => {
    const firstPage = Array.from({ length: 20 }, (_, index) => ({
      id: `run-redacted-${index}`,
      provider: 'feishu_base',
      trigger: 'scheduled',
      status: 'SUCCEEDED' as const,
      started_at: '2026-07-31T00:00:00Z',
      finished_at: '2026-07-31T00:01:00Z',
      records_read: 1,
      records_created: 1,
      records_updated: 0,
      records_deactivated: 0,
      records_failed: 0,
      error_code: null,
    }))
    const listSyncRuns = vi
      .fn()
      .mockResolvedValueOnce(firstPage)
      .mockResolvedValueOnce([])
    const wrapper = mount(SyncAdmin, {
      props: { api: baseApi({ listSyncRuns }), user: admin },
    })
    await flushPromises()

    await wrapper
      .get('[aria-label="同步批次分页"] button:last-child')
      .trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain('已到同步批次最后一页')
    expect(wrapper.findAll('table tbody tr')).toHaveLength(20)
    expect(
      wrapper
        .get('[aria-label="同步批次分页"] button:last-child')
        .attributes('disabled'),
    ).toBeDefined()
  })

  it('polls a triggered run until it reaches a terminal status', async () => {
    const running: SyncRun = {
      id: 'run-redacted-triggered',
      provider: 'feishu_base',
      trigger: 'manual',
      status: 'RUNNING',
      started_at: '2026-08-11T00:00:00Z',
      finished_at: null,
      records_read: 0,
      records_created: 0,
      records_updated: 0,
      records_deactivated: 0,
      records_failed: 0,
      error_code: null,
    }
    const succeeded: SyncRun = {
      ...running,
      status: 'SUCCEEDED',
      finished_at: '2026-08-11T00:01:00Z',
      records_read: 10,
      records_created: 2,
    }
    const listSyncRuns = vi
      .fn()
      .mockResolvedValueOnce([])
      .mockResolvedValueOnce([running])
      .mockResolvedValueOnce([succeeded])
    const api = baseApi({
      listSyncRuns,
      triggerSync: vi.fn().mockResolvedValue({ run: running }),
    })
    const wrapper = mount(SyncAdmin, { props: { api, user: admin } })
    await flushPromises()

    await wrapper.get('button.primary-button').trigger('click')
    await flushPromises()

    expect(listSyncRuns).toHaveBeenCalledTimes(3)
    expect(wrapper.text()).toContain('成功')
    expect(wrapper.text()).toContain('同步任务已创建：运行中')
  })

  it('prevents duplicate manual sync triggers while the request is pending', async () => {
    let resolveTrigger: (value: {
      run: { status: SyncRun['status'] }
    }) => void = () => undefined
    const triggerSync = vi.fn().mockImplementation(
      () =>
        new Promise<{ run: { status: SyncRun['status'] } }>((resolve) => {
          resolveTrigger = resolve
        }),
    )
    const wrapper = mount(SyncAdmin, {
      props: { api: baseApi({ triggerSync }), user: admin },
    })
    await flushPromises()

    const trigger = wrapper.get('button.primary-button')
    await trigger.trigger('click')
    await flushPromises()
    await trigger.trigger('click')

    expect(triggerSync).toHaveBeenCalledOnce()
    expect(trigger.attributes('disabled')).toBeDefined()

    resolveTrigger({ run: { status: 'SUCCEEDED' } })
    await flushPromises()
    expect(
      wrapper.get('button.primary-button').attributes('disabled'),
    ).toBeUndefined()
  })
})
