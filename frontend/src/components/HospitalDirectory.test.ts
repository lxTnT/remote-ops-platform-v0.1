import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { ApiError, type PlatformApi } from '@/api/platform'

import HospitalDirectory from './HospitalDirectory.vue'

const user = {
  id: 'operator-redacted',
  name: '脱敏运维',
  role: 'OPERATOR' as const,
  status: 'ACTIVE' as const,
}

function apiWith(listHospitals: PlatformApi['listHospitals']): PlatformApi {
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
    listHospitals,
    getHospital: vi.fn(),
    listSyncRuns: vi.fn(),
    listSyncErrors: vi.fn(),
    triggerSync: vi.fn(),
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
  }
}

function hospitalPage(items: object[], total = items.length) {
  return { items, offset: 0, limit: 20, total }
}

describe('HospitalDirectory', () => {
  afterEach(() => {
    vi.useRealTimers()
    Object.defineProperty(document, 'hidden', {
      configurable: true,
      value: false,
    })
    window.history.replaceState({}, '', '/')
  })

  it('polls configuring hospitals only while visible and recovers after three failures', async () => {
    vi.useFakeTimers()
    Object.defineProperty(document, 'hidden', {
      configurable: true,
      value: false,
    })
    const configuring = {
      id: 'hospital-redacted-configuring',
      external_hospital_id: 'external-redacted-configuring',
      feishu_record_id: 'record-redacted-configuring',
      name: '配置中医院',
      source_status: 'ACTIVE',
      enabled: true,
      remote_status: 'CONFIGURING' as const,
      source_updated_at: null,
      last_synced_at: null,
    }
    const enabled = { ...configuring, remote_status: 'ENABLED' as const }
    const listHospitals = vi
      .fn()
      .mockResolvedValueOnce(hospitalPage([configuring]))
      .mockRejectedValueOnce(new Error('poll-1'))
      .mockRejectedValueOnce(new Error('poll-2'))
      .mockRejectedValueOnce(new Error('poll-3'))
      .mockResolvedValue(hospitalPage([enabled]))
    const wrapper = mount(HospitalDirectory, {
      props: { api: apiWith(listHospitals), user },
    })
    await flushPromises()

    await vi.advanceTimersByTimeAsync(5_000)
    await vi.advanceTimersByTimeAsync(5_000)
    await vi.advanceTimersByTimeAsync(5_000)
    expect(listHospitals).toHaveBeenCalledTimes(4)
    expect(wrapper.text()).toContain('状态可能陈旧')
    expect(wrapper.text()).toContain('配置中医院')

    await wrapper.get('[data-testid="refresh-directory"]').trigger('click')
    await flushPromises()
    expect(listHospitals).toHaveBeenCalledTimes(5)
    expect(wrapper.text()).toContain('已接入')
    expect(wrapper.text()).not.toContain('状态可能陈旧')
    wrapper.unmount()
  })

  it('does not poll a configuring directory while hidden, then refreshes on visibility', async () => {
    vi.useFakeTimers()
    Object.defineProperty(document, 'hidden', {
      configurable: true,
      value: false,
    })
    const configuring = {
      id: 'hospital-redacted-hidden',
      external_hospital_id: 'external-redacted-hidden',
      feishu_record_id: 'record-redacted-hidden',
      name: '隐藏状态医院',
      source_status: 'ACTIVE',
      enabled: true,
      remote_status: 'CONFIGURING' as const,
      source_updated_at: null,
      last_synced_at: null,
    }
    const listHospitals = vi
      .fn()
      .mockResolvedValueOnce(hospitalPage([configuring]))
      .mockResolvedValue(
        hospitalPage([{ ...configuring, remote_status: 'ENABLED' as const }]),
      )
    const wrapper = mount(HospitalDirectory, {
      props: { api: apiWith(listHospitals), user },
    })
    await flushPromises()
    Object.defineProperty(document, 'hidden', {
      configurable: true,
      value: true,
    })
    document.dispatchEvent(new Event('visibilitychange'))
    await vi.advanceTimersByTimeAsync(10_000)
    expect(listHospitals).toHaveBeenCalledTimes(1)

    Object.defineProperty(document, 'hidden', {
      configurable: true,
      value: false,
    })
    document.dispatchEvent(new Event('visibilitychange'))
    await flushPromises()
    expect(listHospitals).toHaveBeenCalledTimes(2)
    wrapper.unmount()
  })

  it('does not start a polling timer after unmounting during the initial request', async () => {
    vi.useFakeTimers()
    let resolveInitial: ((value: unknown) => void) | undefined
    const initial = new Promise((resolve) => {
      resolveInitial = resolve
    })
    const listHospitals = vi.fn().mockReturnValue(initial)
    const wrapper = mount(HospitalDirectory, {
      props: { api: apiWith(listHospitals), user },
    })
    wrapper.unmount()
    resolveInitial?.(hospitalPage([]))
    await flushPromises()
    await vi.advanceTimersByTimeAsync(10_000)
    expect(listHospitals).toHaveBeenCalledTimes(1)
  })
  it('renders only the server-provided operator results and paginates', async () => {
    const listHospitals = vi.fn().mockResolvedValue(
      hospitalPage([
        {
          id: 'hospital-redacted-1',
          external_hospital_id: 'external-redacted-1',
          feishu_record_id: 'record-redacted-1',
          name: '脱敏医院-一',
          source_status: 'ACTIVE',
          enabled: true,
          remote_status: 'ENABLED',
          source_updated_at: null,
          last_synced_at: '2026-07-31T00:00:00Z',
        },
      ]),
    )
    const wrapper = mount(HospitalDirectory, {
      props: { api: apiWith(listHospitals), user },
    })
    await flushPromises()

    expect(wrapper.text()).toContain('脱敏医院-一')
    expect(wrapper.text()).toContain('2026')
    expect(listHospitals).toHaveBeenCalledWith(
      expect.objectContaining({ offset: 0, limit: 20 }),
    )
    expect(wrapper.find('button').exists()).toBe(true)
  })

  it('exposes the server freshness contract and preserves search state on manual refresh', async () => {
    const listHospitals = vi.fn().mockResolvedValue({
      ...hospitalPage([]),
      freshness: {
        server_time: '2026-08-26T12:00:00Z',
        data_updated_at: '2026-08-26T11:59:00Z',
        last_successful_refresh_at: '2026-08-26T12:00:00Z',
      },
    })
    const wrapper = mount(HospitalDirectory, {
      props: { api: apiWith(listHospitals), user },
    })
    await flushPromises()

    await wrapper.get('[data-testid="refresh-directory"]').trigger('click')
    await flushPromises()

    expect(listHospitals).toHaveBeenCalledTimes(2)
    expect(wrapper.text()).toContain('最近成功刷新')
    expect(wrapper.get('input[type="search"]').element).toHaveProperty(
      'value',
      '',
    )
  })

  it('uses a text-first status treatment with a secondary diagnostic code', async () => {
    const listHospitals = vi.fn().mockResolvedValue(
      hospitalPage([
        {
          id: 'hospital-redacted-1',
          external_hospital_id: 'external-redacted-1',
          feishu_record_id: 'record-redacted-1',
          name: '脱敏医院-一',
          source_status: 'ACTIVE',
          enabled: true,
          remote_status: 'ENABLED',
          source_updated_at: null,
          last_synced_at: null,
        },
      ]),
    )
    const wrapper = mount(HospitalDirectory, {
      props: { api: apiWith(listHospitals), user },
    })
    await flushPromises()

    expect(wrapper.get('.status-pill').text()).toContain('已接入')
    expect(wrapper.get('.status-code').text()).toBe('ENABLED')
    expect(wrapper.get('.directory-id').text()).toContain('医院 ID')
  })

  it('does not interpret an unzoned sync time as browser-local time', async () => {
    const listHospitals = vi.fn().mockResolvedValue(
      hospitalPage([
        {
          id: 'hospital-redacted-1',
          external_hospital_id: 'external-redacted-1',
          feishu_record_id: 'record-redacted-1',
          name: '脱敏医院-一',
          source_status: 'ACTIVE',
          enabled: true,
          remote_status: 'ENABLED',
          source_updated_at: null,
          last_synced_at: '2026-07-31T00:00:00',
        },
      ]),
    )
    const wrapper = mount(HospitalDirectory, {
      props: { api: apiWith(listHospitals), user },
    })
    await flushPromises()

    expect(wrapper.text()).toContain('时间格式异常')
  })

  it('passes search criteria to the API and requests the next page', async () => {
    const page = Array.from({ length: 20 }, (_, index) => ({
      id: `hospital-redacted-${index}`,
      external_hospital_id: `external-redacted-${index}`,
      feishu_record_id: `record-redacted-${index}`,
      name: `脱敏医院-${index}`,
      source_status: 'ACTIVE',
      enabled: true,
      remote_status: 'ENABLED' as const,
      source_updated_at: null,
      last_synced_at: null,
    }))
    const listHospitals = vi.fn().mockResolvedValue(hospitalPage(page, 40))
    const wrapper = mount(HospitalDirectory, {
      props: { api: apiWith(listHospitals), user },
    })
    await flushPromises()

    await wrapper.get('input[type="search"]').setValue('医院关键词')
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(listHospitals).toHaveBeenLastCalledWith(
      expect.objectContaining({
        q: '医院关键词',
        offset: 0,
        limit: 20,
      }),
    )
    expect(listHospitals.mock.calls.at(-1)?.[0]).not.toHaveProperty('region')
    expect(wrapper.text()).toContain('搜索医院名称')
    expect(wrapper.text()).not.toContain('区域')

    await wrapper.get('.pagination button:last-child').trigger('click')
    await flushPromises()
    expect(listHospitals).toHaveBeenLastCalledWith(
      expect.objectContaining({ q: '医院关键词', offset: 20, limit: 20 }),
    )
    expect(wrapper.text()).toContain('第 2 / 2 页')
    expect(wrapper.text()).toContain('共 40 条')
  })

  it('keeps duplicate hospital names visible and uses the read-only ID only for disambiguation', async () => {
    const listHospitals = vi.fn().mockResolvedValue(
      hospitalPage([
        {
          id: 'hospital-redacted-1',
          external_hospital_id: 'external-redacted-1',
          feishu_record_id: 'record-redacted-1',
          name: '同名医院',
          source_status: 'ACTIVE',
          enabled: true,
          remote_status: 'ENABLED' as const,
          source_updated_at: null,
          last_synced_at: null,
        },
        {
          id: 'hospital-redacted-2',
          external_hospital_id: 'external-redacted-2',
          feishu_record_id: 'record-redacted-2',
          name: '同名医院',
          source_status: 'ACTIVE',
          enabled: true,
          remote_status: 'ENABLED' as const,
          source_updated_at: null,
          last_synced_at: null,
        },
      ]),
    )
    const wrapper = mount(HospitalDirectory, {
      props: { api: apiWith(listHospitals), user },
    })
    await flushPromises()

    expect(wrapper.findAll('h2')).toHaveLength(2)
    expect(wrapper.text()).toContain('external-redacted-1')
    expect(wrapper.text()).toContain('external-redacted-2')
    expect(wrapper.text()).not.toContain('区域')
  })

  it('keeps a full last page when the next-page probe returns an empty array', async () => {
    const page = Array.from({ length: 20 }, (_, index) => ({
      id: `hospital-redacted-${index}`,
      external_hospital_id: `external-redacted-${index}`,
      feishu_record_id: `record-redacted-${index}`,
      name: `脱敏医院-${index}`,
      source_status: 'ACTIVE',
      enabled: true,
      remote_status: 'ENABLED' as const,
      source_updated_at: null,
      last_synced_at: null,
    }))
    const listHospitals = vi
      .fn()
      .mockResolvedValueOnce(hospitalPage(page, 40))
      .mockResolvedValueOnce(hospitalPage([], 20))
    const wrapper = mount(HospitalDirectory, {
      props: { api: apiWith(listHospitals), user },
    })
    await flushPromises()

    await wrapper.get('.pagination button:last-child').trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain('已到目录最后一页')
    expect(wrapper.text()).toContain('脱敏医院-0')
    expect(
      wrapper.get('.pagination button:last-child').attributes('disabled'),
    ).toBeDefined()
  })

  it('shows empty, error, and permission states with retry', async () => {
    const listHospitals = vi
      .fn()
      .mockResolvedValueOnce(hospitalPage([]))
      .mockRejectedValueOnce(new Error('服务暂不可用'))
    const wrapper = mount(HospitalDirectory, {
      props: { api: apiWith(listHospitals), user },
    })
    await flushPromises()
    expect(wrapper.text()).toContain('没有匹配的医院')

    await wrapper.find('.state-panel button').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('医院目录加载失败')

    const forbiddenApi = apiWith(
      vi.fn().mockRejectedValue(new ApiError(403, 'FORBIDDEN', '无权限')),
    )
    const forbidden = mount(HospitalDirectory, {
      props: { api: forbiddenApi, user },
    })
    await flushPromises()
    expect(forbidden.text()).toContain('暂无目录权限')
  })

  it('restores query and page state from the browser URL', async () => {
    window.history.replaceState({}, '', '/?q=脱敏医院&offset=20')
    const listHospitals = vi.fn().mockResolvedValue(hospitalPage([], 20))
    const wrapper = mount(HospitalDirectory, {
      props: { api: apiWith(listHospitals), user },
    })
    await flushPromises()

    expect(listHospitals).toHaveBeenCalledWith({
      q: '脱敏医院',
      remoteStatus: undefined,
      offset: 20,
      limit: 20,
    })
    expect(wrapper.get('input[type="search"]').element).toHaveProperty(
      'value',
      '脱敏医院',
    )
  })

  it('does not let an older search response overwrite a newer browser query', async () => {
    const makeHospital = (id: string, name: string) => ({
      id,
      external_hospital_id: `external-${id}`,
      feishu_record_id: `record-${id}`,
      name,
      source_status: 'ACTIVE',
      enabled: true,
      remote_status: 'ENABLED' as const,
      source_updated_at: null,
      last_synced_at: null,
    })
    let resolveOld: (value: ReturnType<typeof hospitalPage>) => void = () =>
      undefined
    let resolveNew: (value: ReturnType<typeof hospitalPage>) => void = () =>
      undefined
    const oldSearch = new Promise<ReturnType<typeof hospitalPage>>(
      (resolve) => {
        resolveOld = resolve
      },
    )
    const newSearch = new Promise<ReturnType<typeof hospitalPage>>(
      (resolve) => {
        resolveNew = resolve
      },
    )
    const listHospitals = vi
      .fn()
      .mockResolvedValueOnce(
        hospitalPage([makeHospital('initial', '初始医院')]),
      )
      .mockReturnValueOnce(oldSearch)
      .mockReturnValueOnce(newSearch)
    const wrapper = mount(HospitalDirectory, {
      props: { api: apiWith(listHospitals), user },
    })
    await flushPromises()

    const input = wrapper.get('input[type="search"]')
    await input.setValue('旧查询')
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(input.attributes('disabled')).toBeDefined()

    window.history.replaceState({}, '', '/?q=新查询')
    window.dispatchEvent(new PopStateEvent('popstate'))
    await flushPromises()
    expect(listHospitals).toHaveBeenCalledTimes(3)
    expect(listHospitals.mock.calls[1]?.[0]).toEqual(
      expect.objectContaining({ q: '旧查询' }),
    )
    expect(listHospitals.mock.calls[2]?.[0]).toEqual(
      expect.objectContaining({ q: '新查询' }),
    )

    resolveNew(hospitalPage([makeHospital('new', '新查询医院')]))
    await flushPromises()
    expect(wrapper.text()).toContain('新查询医院')

    resolveOld(hospitalPage([makeHospital('old', '旧查询医院')]))
    await flushPromises()
    expect(wrapper.text()).toContain('新查询医院')
    expect(wrapper.text()).not.toContain('旧查询医院')
    expect(input.element).toHaveProperty('value', '新查询')
  })
})
