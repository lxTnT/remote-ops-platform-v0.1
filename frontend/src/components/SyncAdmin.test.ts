import { flushPromises, mount } from '@vue/test-utils'
import { describe, expect, it, vi } from 'vitest'

import {
  ApiError,
  type ApiCollection,
  type PlatformApi,
  type ProxmoxRefreshStatus,
  type SyncRun,
} from '@/api/platform'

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

const pveStatus: ProxmoxRefreshStatus = {
  schema_version: 1,
  server_time: '2026-10-04T02:00:00Z',
  state: 'RUNNING',
  reason_code: 'NONE',
  admission_enabled: true,
  capability_reported: true,
  report_at: '2026-10-04T01:59:30Z',
  report_fresh: true,
  last_success_at: '2026-10-04T01:58:00Z',
  eligible_count: 1,
  stale_count: 0,
  pending_present: false,
  claim_active: false,
  target_seconds: 300,
  snapshot_ttl_seconds: 900,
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
    getProxmoxRefreshStatus: vi.fn(),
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

const firstRun = 'aaaaaaaa-1111-2222-3333-444444444444'
const secondRun = 'bbbbbbbb-1111-2222-3333-444444444444'

function syncRun(id: string): SyncRun {
  return {
    id,
    provider: 'feishu_base',
    trigger: 'scheduled',
    status: 'PARTIAL',
    started_at: '2026-08-11T00:00:00Z',
    finished_at: '2026-08-11T00:02:00Z',
    records_read: 2,
    records_created: 1,
    records_updated: 0,
    records_deactivated: 0,
    records_failed: 1,
    error_code: null,
  }
}

describe('SyncAdmin', () => {
  it('reads and focuses the exact sync run with only its failed rows', async () => {
    const getSyncRun = vi.fn().mockResolvedValue(syncRun(firstRun))
    const listSyncRuns = vi.fn()
    const listSyncErrors = vi.fn().mockResolvedValue([{
      id: 'error-redacted',
      sync_run_id: firstRun,
      feishu_record_id: null,
      external_hospital_id: null,
      field_name: 'name',
      error_code: 'HOSPITAL_NAME_REQUIRED',
      message: '批次错误校验',
      created_at: '2026-08-11T00:01:00Z',
    }])
    const wrapper = mount(SyncAdmin, {
      attachTo: document.body,
      props: {
        api: baseApi({ getSyncRun, listSyncErrors, listSyncRuns }),
        user: admin,
        initialRunId: firstRun,
      },
    })
    await flushPromises()

    expect(getSyncRun).toHaveBeenCalledExactlyOnceWith(firstRun)
    expect(listSyncErrors).toHaveBeenCalledExactlyOnceWith(firstRun, 0, 8)
    expect(listSyncRuns).not.toHaveBeenCalled()
    expect(wrapper.get('[data-testid="sync-target-run"]').text()).toContain(firstRun)
    expect(wrapper.get('[data-testid="sync-target-errors"]').text()).toContain('批次错误校验')
    expect(document.activeElement).toBe(wrapper.get('#run-list-title').element)
    wrapper.unmount()
  })

  it('ignores delayed sync targets and refuses mismatched or unauthorized results', async () => {
    let finishFirst!: (value: SyncRun) => void
    const getSyncRun = vi.fn()
      .mockImplementationOnce(() => new Promise<SyncRun>((resolve) => { finishFirst = resolve }))
      .mockResolvedValueOnce(syncRun(secondRun))
      .mockResolvedValueOnce(syncRun(secondRun))
    const listSyncErrors = vi.fn().mockResolvedValue([])
    const wrapper = mount(SyncAdmin, {
      props: { api: baseApi({ getSyncRun, listSyncErrors }), user: admin, initialRunId: firstRun },
    })

    await wrapper.setProps({ initialRunId: secondRun })
    await flushPromises()
    finishFirst(syncRun(firstRun))
    await flushPromises()
    expect(wrapper.get('[data-testid="sync-target-run"]').text()).toContain(secondRun)
    expect(listSyncErrors).toHaveBeenCalledExactlyOnceWith(secondRun, 0, 8)

    await wrapper.setProps({ initialRunId: firstRun })
    await flushPromises()
    expect(wrapper.text()).toContain('同步批次待核对')
    expect(wrapper.find('[data-testid="sync-target-run"]').exists()).toBe(false)
    expect(listSyncErrors).toHaveBeenCalledOnce()

    await wrapper.setProps({ user: operator, initialRunId: secondRun })
    await flushPromises()
    expect(wrapper.get('h1').text()).toBe('飞书同步状态')
    expect(wrapper.get('.state-panel-forbidden h3').text()).toBe('无权查看同步状态')
    expect(getSyncRun).toHaveBeenCalledTimes(3)
    wrapper.unmount()
  })

  it('keeps the PVE card independent from the Feishu list request', async () => {
    const getProxmoxRefreshStatus = vi.fn().mockResolvedValue(pveStatus)
    const wrapper = mount(SyncAdmin, {
      props: {
        api: baseApi({ getProxmoxRefreshStatus }),
        user: admin,
      },
    })
    await flushPromises()

    expect(wrapper.text()).toContain('PVE 自动刷新')
    expect(wrapper.get('[data-testid="pve-state"]').text()).toBe('运行中')
    expect(getProxmoxRefreshStatus).toHaveBeenCalledOnce()
    wrapper.unmount()
  })

  it('keeps Feishu state visible when the PVE status request fails', async () => {
    const wrapper = mount(SyncAdmin, {
      props: {
        api: baseApi({
          getProxmoxRefreshStatus: vi
            .fn()
            .mockRejectedValue(new ApiError(503, 'UNAVAILABLE', '不可用')),
          listSyncRuns: vi.fn().mockResolvedValue([]),
          listSyncErrors: vi.fn().mockResolvedValue([]),
        }),
        user: admin,
      },
    })
    await flushPromises()

    expect(wrapper.text()).toContain('暂无同步记录')
    expect(wrapper.text()).toContain('PVE 自动刷新状态加载失败')
    wrapper.unmount()
  })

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
    expect(forbidden.get('h1').text()).toBe('飞书同步状态')
    expect(forbidden.get('.state-panel-forbidden h3').text()).toBe('无权查看同步状态')
    expect(forbidden.get('.state-panel-forbidden button').text()).toBe('重新检查权限')
  })

  it('displays freshness metadata when the sync run list is empty', async () => {
    const runs = [] as ApiCollection<SyncRun>
    runs.freshness = {
      server_time: '2026-08-27T00:00:00Z',
      data_updated_at: null,
      last_successful_refresh_at: '2026-08-27T00:00:00Z',
    }
    const wrapper = mount(SyncAdmin, {
      props: {
        api: baseApi({ listSyncRuns: vi.fn().mockResolvedValue(runs) }),
        user: admin,
      },
    })
    await flushPromises()

    expect(wrapper.get('[data-testid="sync-freshness"]').text()).toContain(
      '最近成功刷新',
    )
    const dataTime = wrapper.get('[data-testid="sync-freshness"] dl div:last-child')
    expect(dataTime.get('dt').text()).toBe('服务端数据时间')
    expect(dataTime.get('dd').text()).toBe('暂无记录')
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

  it('queues through the worker control API and never calls the retired direct trigger', async () => {
    const api = baseApi()
    const wrapper = mount(SyncAdmin, { props: { api, user: admin } })
    await flushPromises()

    expect(wrapper.text()).toContain('受控 sync-worker')
    expect(wrapper.text()).not.toContain('手动触发同步')
    expect(wrapper.get('#schedule-title').text()).toBe('飞书同步计划')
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
    expect(wrapper.text()).toContain('医院名称缺失')
    expect(wrapper.text()).toContain('HOSPITAL_NAME_REQUIRED')
    expect(wrapper.text()).toContain('hospital-redacted-0')
    expect(wrapper.text()).toContain('name')
    expect(listSyncErrors).toHaveBeenCalledWith(undefined, 0, 8)

    const errorItem = wrapper.get('.error-list-item')
    expect(errorItem.find('.status-code').text()).toBe('HOSPITAL_NAME_REQUIRED')
    expect(errorItem.element.children).toHaveLength(7)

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
})
