import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'

import {
  ApiError,
  type Hospital,
  type HospitalQuery,
  type PlatformApi,
  type WorkspaceLease,
  platformApi,
  setSessionExpiredHandler,
} from '@/api/platform'
import { favoriteHospitalLimit, writeFavoriteHospitals } from '@/favoriteHospitals'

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
    listMyLeases: vi.fn().mockResolvedValue({
      items: [],
      offset: 0,
      limit: 20,
      total: 0,
    }),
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

function favoriteFixture(index: number): Hospital {
  return {
    id: `00000000-0000-4000-8000-${String(index).padStart(12, '0')}`,
    external_hospital_id: `external-${index}`,
    feishu_record_id: `record-${index}`,
    name: `合成医院 ${index}`,
    source_status: 'ACTIVE',
    enabled: true,
    remote_status: 'ENABLED',
    source_updated_at: null,
    last_synced_at: null,
  }
}

function shortcutLease(
  id: string,
  overrides: Partial<WorkspaceLease> = {},
): WorkspaceLease {
  return {
    id,
    workspace_instance_id: 'vm-redacted',
    remote_environment_id: 'environment-' + id,
    hospital_id: 'hospital-' + id,
    user_id: user.id,
    status: 'RELEASED',
    reason: null,
    ticket_no: null,
    started_at: '2026-11-20T10:00:00Z',
    expected_end_at: '2026-11-20T14:00:00Z',
    last_activity_at: null,
    released_at: null,
    release_reason: null,
    version: 1,
    environment_name: '同名环境',
    hospital_name: id,
    ...overrides,
  }
}

describe('HospitalDirectory', () => {
  afterEach(() => {
    vi.useRealTimers()
    vi.unstubAllGlobals()
    vi.restoreAllMocks()
    setSessionExpiredHandler(null)
    window.localStorage.clear()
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

  it('aborts the initial request and leaves no polling timer after unmounting', async () => {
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
    expect(listHospitals.mock.calls[0]?.[1]).toHaveProperty('aborted', true)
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
      expect.any(AbortSignal),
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
      expect.any(AbortSignal),
    )
    expect(listHospitals.mock.calls.at(-1)?.[0]).not.toHaveProperty('region')
    expect(wrapper.text()).toContain('搜索医院名称')
    expect(wrapper.text()).not.toContain('区域')

    await wrapper.get('.pagination button:last-child').trigger('click')
    await flushPromises()
    expect(listHospitals).toHaveBeenLastCalledWith(
      expect.objectContaining({ q: '医院关键词', offset: 20, limit: 20 }),
      expect.any(AbortSignal),
    )
    expect(wrapper.text()).toContain('第 2 / 2 页')
    expect(wrapper.text()).toContain('共 40 条')
  })

  it('queries favorites across directory pages and restores them on a new mount', async () => {
    const first = favoriteFixture(1)
    const second = favoriteFixture(21)
    const listHospitals = vi.fn().mockImplementation((criteria: HospitalQuery) =>
      Promise.resolve(
        criteria.hospitalIds
          ? hospitalPage([first, second].filter((item) => criteria.hospitalIds?.includes(item.id)))
          : hospitalPage([criteria.offset === 20 ? second : first], 21),
      ),
    )
    const props = { api: apiWith(listHospitals), user }
    const wrapper = mount(HospitalDirectory, { props })
    await flushPromises()
    await wrapper.get('[data-testid="hospital-favorite-toggle"]').trigger('click')
    await wrapper.get('.pagination button:last-child').trigger('click')
    await flushPromises()
    await wrapper.get('[data-testid="hospital-favorite-toggle"]').trigger('click')
    await wrapper.get('[data-testid="favorite-hospitals-tab"]').trigger('click')
    await flushPromises()

    expect(listHospitals).toHaveBeenLastCalledWith(
      expect.objectContaining({ hospitalIds: [first.id, second.id], offset: 0, limit: 20 }),
      expect.any(AbortSignal),
    )
    expect(wrapper.findAll('[data-testid="hospital-favorite-toggle"]').map((button) =>
      button.attributes('aria-pressed'),
    )).toEqual(['true', 'true'])
    expect(window.location.search).toBe('?view=favorites')
    expect(window.localStorage.getItem(`remote-ops:favorite-hospitals:${user.id}`)).toBe(
      JSON.stringify([first.id, second.id]),
    )
    wrapper.unmount()

    const reopened = mount(HospitalDirectory, { props })
    await flushPromises()
    expect(reopened.text()).toContain(second.name)
    await reopened.get('input[type="search"]').setValue('合成')
    await reopened.get('form').trigger('submit')
    await flushPromises()
    expect(listHospitals).toHaveBeenLastCalledWith(
      expect.objectContaining({ hospitalIds: [first.id, second.id], q: '合成' }),
      expect.any(AbortSignal),
    )
    await reopened.get('.directory-actions button:last-child').trigger('click')
    expect(window.location.pathname).toBe(`/hospitals/${first.id}`)
    reopened.unmount()
  })

  it('aborts the previous user’s favorites and suppresses a late session-expired response', async () => {
    const first = favoriteFixture(1)
    const second = favoriteFixture(2)
    const nextUser = { ...user, id: 'new-owner' }
    writeFavoriteHospitals(user.id, [first.id])
    writeFavoriteHospitals(nextUser.id, [second.id])
    window.history.replaceState({}, '', '/?view=favorites')
    let resolveOld!: (response: Response) => void
    const oldRead = new Promise<Response>((resolve) => {
      resolveOld = resolve
    })
    const fetchMock = vi.fn<typeof fetch>()
      .mockReturnValueOnce(oldRead)
      .mockResolvedValueOnce(Response.json(hospitalPage([second])))
    vi.stubGlobal('fetch', fetchMock)
    const sessionExpired = vi.fn()
    setSessionExpiredHandler(sessionExpired)
    const listHospitals = vi.fn(platformApi.listHospitals)
    const wrapper = mount(HospitalDirectory, { props: { api: apiWith(listHospitals), user } })
    await wrapper.setProps({ user: nextUser })
    await flushPromises()

    expect(listHospitals.mock.calls.map(([criteria]) => criteria.hospitalIds)).toEqual([
      [first.id], [second.id],
    ])
    expect(fetchMock.mock.calls[0]?.[1]?.signal).toBe(listHospitals.mock.calls[0]?.[1])
    expect(fetchMock.mock.calls[0]?.[1]?.signal?.aborted).toBe(true)
    expect(fetchMock.mock.calls[1]?.[1]?.signal?.aborted).toBe(false)
    expect(wrapper.text()).toContain(second.name)
    expect(wrapper.get('input[type="search"]').attributes('disabled')).toBeUndefined()
    resolveOld(Response.json({ error: { code: 'AUTHENTICATION_REQUIRED' } }, { status: 401 }))
    await flushPromises()
    expect(sessionExpired).not.toHaveBeenCalled()
    expect(wrapper.text()).not.toContain(first.name)
    expect(wrapper.text()).toContain(second.name)
    wrapper.unmount()
  })

  it('shows only server-visible favorites and removes the last displayed favorite without a broad query', async () => {
    const unavailable = favoriteFixture(1)
    const available = favoriteFixture(2)
    writeFavoriteHospitals(user.id, [unavailable.id, available.id])
    window.history.replaceState({}, '', '/?view=favorites')
    const listHospitals = vi.fn()
      .mockResolvedValueOnce(hospitalPage([available]))
      .mockResolvedValueOnce(hospitalPage([]))
    const wrapper = mount(HospitalDirectory, { props: { api: apiWith(listHospitals), user } })
    await flushPromises()
    expect(wrapper.findAll('.hospital-card')).toHaveLength(1)
    expect(wrapper.text()).toContain(available.name)
    expect(wrapper.text()).not.toContain(unavailable.name)

    await wrapper.get('[data-testid="hospital-favorite-toggle"]').trigger('click')
    await flushPromises()
    expect(listHospitals).toHaveBeenLastCalledWith(expect.objectContaining({
      hospitalIds: [unavailable.id],
    }), expect.any(AbortSignal))
    expect(wrapper.text()).toContain('没有匹配的医院')
    expect(wrapper.findAll('.hospital-card')).toHaveLength(0)

    writeFavoriteHospitals(user.id, [])
    await wrapper.get('[data-testid="refresh-directory"]').trigger('click')
    await flushPromises()
    expect(listHospitals).toHaveBeenCalledTimes(2)
    expect(wrapper.text()).toContain('暂无收藏医院')
    wrapper.unmount()
  })

  it('leaves the directory usable when browser storage cannot be read or written', async () => {
    const item = favoriteFixture(1)
    const read = vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => {
      throw new Error('synthetic read failure')
    })
    const listHospitals = vi.fn().mockResolvedValue(hospitalPage([item]))
    const wrapper = mount(HospitalDirectory, {
      props: { api: apiWith(listHospitals), user: { ...user, role: 'ADMIN' } },
    })
    await flushPromises()
    expect(wrapper.text()).toContain('当前浏览器无法读取收藏')
    await wrapper.get('[data-testid="favorite-hospitals-tab"]').trigger('click')
    expect(wrapper.text()).toContain('收藏暂不可用')
    expect(listHospitals).toHaveBeenCalledOnce()

    read.mockRestore()
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new Error('synthetic write failure')
    })
    await wrapper.get('[data-testid="all-hospitals-tab"]').trigger('click')
    await flushPromises()
    const toggle = wrapper.get('[data-testid="hospital-favorite-toggle"]')
    await toggle.trigger('click')
    expect(wrapper.text()).toContain('收藏未保存')
    expect(toggle.attributes('aria-pressed')).toBe('false')
    expect(wrapper.text()).toContain(item.name)
    wrapper.unmount()
  })

  it('bounds favorites loaded from storage and explains when the limit is reached', async () => {
    const saved = Array.from({ length: favoriteHospitalLimit + 1 }, (_, index) =>
      favoriteFixture(index + 1).id,
    )
    writeFavoriteHospitals(user.id, ['invalid-id', saved[0]!, ...saved])
    const extra = favoriteFixture(favoriteHospitalLimit + 2)
    const listHospitals = vi.fn().mockResolvedValueOnce(hospitalPage([extra]))
      .mockResolvedValueOnce(hospitalPage([]))
    const wrapper = mount(HospitalDirectory, { props: { api: apiWith(listHospitals), user } })
    await flushPromises()
    await wrapper.get('[data-testid="hospital-favorite-toggle"]').trigger('click')
    expect(wrapper.text()).toContain(`最多收藏 ${favoriteHospitalLimit} 家医院`)
    await wrapper.get('[data-testid="favorite-hospitals-tab"]').trigger('click')
    await flushPromises()
    expect(listHospitals).toHaveBeenLastCalledWith(expect.objectContaining({
      hospitalIds: saved.slice(0, favoriteHospitalLimit),
    }), expect.any(AbortSignal))
    wrapper.unmount()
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

    expect(wrapper.findAll('.hospital-card h2')).toHaveLength(2)
    expect(wrapper.text()).toContain('external-redacted-1')
    expect(wrapper.text()).toContain('external-redacted-2')
    expect(wrapper.text()).not.toContain('区域')
  })

  it('jumps directly to a selected page and starts a new page size with the applied filters', async () => {
    window.history.replaceState({}, '', '/?q=合成')
    const items = Array.from({ length: 101 }, (_, index) => favoriteFixture(index + 1))
    const listHospitals = vi.fn().mockImplementation(({ offset, limit }) =>
      Promise.resolve(hospitalPage(items.slice(offset, offset + limit), items.length)),
    )
    const wrapper = mount(HospitalDirectory, {
      props: { api: apiWith(listHospitals), user },
    })
    await flushPromises()

    await wrapper.get('input[type="search"]').setValue('尚未查询')
    await wrapper.get('input[aria-label="目标页码"]').setValue(5)
    await wrapper.get('.pagination form').trigger('submit')
    await flushPromises()

    expect(listHospitals.mock.calls.map(([criteria]) => criteria.offset)).toEqual([0, 80])
    expect(wrapper.text()).toContain('第 5 / 6 页')
    expect(wrapper.text()).toContain(items[80].name)
    expect(new URLSearchParams(window.location.search).get('offset')).toBe('80')
    await wrapper.get('select[aria-label="每页条数"]').setValue('50')
    await flushPromises()
    expect(listHospitals).toHaveBeenLastCalledWith(expect.objectContaining({
      offset: 0, limit: 50, q: '合成',
    }), expect.any(AbortSignal))
    expect(wrapper.text()).toContain('第 1 / 3 页')
    expect(new URLSearchParams(window.location.search).get('limit')).toBe('50')
    wrapper.unmount()
  })

  it('clears invalid last-page results before correcting the page and handles a zero total', async () => {
    window.history.replaceState({}, '', '/?offset=100')
    let finishCorrection!: (page: ReturnType<typeof hospitalPage>) => void
    const listHospitals = vi.fn()
      .mockResolvedValueOnce(hospitalPage([favoriteFixture(101)], 101))
      .mockResolvedValueOnce(hospitalPage([], 100))
      .mockImplementationOnce(() => new Promise((resolve) => { finishCorrection = resolve }))
      .mockResolvedValueOnce(hospitalPage([], 0))
    const wrapper = mount(HospitalDirectory, { props: { api: apiWith(listHospitals), user } })
    await flushPromises()
    expect(wrapper.text()).toContain('第 6 / 6 页')
    await wrapper.get('[data-testid="refresh-directory"]').trigger('click')
    await flushPromises()
    expect(wrapper.text()).not.toContain('合成医院 101')
    expect(listHospitals.mock.calls.map(([criteria]) => criteria.offset)).toEqual([100, 100, 80])
    finishCorrection(hospitalPage([favoriteFixture(81)], 100))
    await flushPromises()
    expect(wrapper.text()).toContain('第 5 / 5 页')
    expect(window.location.search).toBe('?offset=80')
    await wrapper.get('[data-testid="refresh-directory"]').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('没有匹配的医院')
    expect(wrapper.text()).not.toContain('合成医院 81')
    expect(window.location.search).toBe('')
    wrapper.unmount()
  })

  it('keeps failed navigation on the confirmed page and retries the requested target', async () => {
    const listHospitals = vi.fn()
      .mockResolvedValueOnce(hospitalPage([favoriteFixture(1)], 101))
      .mockRejectedValueOnce(new Error('synthetic failure'))
      .mockResolvedValueOnce(hospitalPage([favoriteFixture(101)], 101))
    const wrapper = mount(HospitalDirectory, { props: { api: apiWith(listHospitals), user } })
    await flushPromises()
    const input = wrapper.get('input[aria-label="目标页码"]')
    await input.setValue('9')
    await wrapper.get('.pagination form').trigger('submit')
    expect(listHospitals).toHaveBeenCalledTimes(1)
    await input.setValue('6')
    await wrapper.get('.pagination form').trigger('submit')
    await flushPromises()
    expect(window.location.search).toBe('')
    expect(wrapper.text()).toContain('第 1 / 6 页')
    expect(wrapper.text()).not.toContain('合成医院 101')
    await wrapper.get('.error-notice button').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('第 6 / 6 页')
    expect(window.location.search).toBe('?offset=100')
    wrapper.unmount()
  })

  it('restores a favorites page and normalizes invalid pagination on browser navigation', async () => {
    const items = Array.from({ length: 42 }, (_, index) => favoriteFixture(index + 1))
    writeFavoriteHospitals(user.id, items.map((item) => item.id))
    window.history.replaceState({}, '', '/?view=favorites&offset=40')
    const listHospitals = vi.fn().mockImplementation(({ offset, limit }) =>
      Promise.resolve(hospitalPage(items.slice(offset, offset + limit), items.length)),
    )
    const wrapper = mount(HospitalDirectory, { props: { api: apiWith(listHospitals), user } })
    await flushPromises()
    expect(wrapper.text()).toContain('第 3 / 3 页')
    expect(listHospitals).toHaveBeenLastCalledWith(expect.objectContaining({
      offset: 40, limit: 20, hospitalIds: items.map((item) => item.id),
    }), expect.any(AbortSignal))

    for (const invalid of ['offset=100020&limit=22', 'offset=40junk', 'offset=-20']) {
      window.history.replaceState({}, '', '/?view=favorites&' + invalid)
      window.dispatchEvent(new PopStateEvent('popstate'))
      await flushPromises()
      expect(wrapper.text()).toContain('第 1 / 3 页')
      expect(window.location.search).toBe('?view=favorites')
    }
    window.history.replaceState({}, '', '/?view=favorites&limit=100')
    window.dispatchEvent(new PopStateEvent('popstate'))
    await flushPromises()
    expect(wrapper.text()).toContain('第 1 / 1 页')
    expect(listHospitals).toHaveBeenLastCalledWith(expect.objectContaining({
      offset: 0, limit: 100, hospitalIds: items.map((item) => item.id),
    }), expect.any(AbortSignal))
    wrapper.unmount()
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

  it('removes previously visible cards and stale metadata when a refresh returns forbidden', async () => {
    const item = favoriteFixture(1)
    const page = {
      ...hospitalPage([item]),
      freshness: {
        server_time: '2026-11-25T03:00:00Z',
        data_updated_at: '2026-11-25T02:59:00Z',
        last_successful_refresh_at: '2026-11-25T03:00:00Z',
      },
    }
    const listHospitals = vi.fn()
      .mockResolvedValueOnce(page)
      .mockRejectedValueOnce(new ApiError(403, 'FORBIDDEN', '无权限'))
      .mockResolvedValueOnce(page)
    writeFavoriteHospitals(user.id, [item.id])
    window.history.replaceState({}, '', '/?view=favorites')
    const wrapper = mount(HospitalDirectory, { props: { api: apiWith(listHospitals), user } })
    await flushPromises()
    expect(wrapper.text()).toContain(item.name)
    expect(wrapper.text()).toContain('最近成功刷新')

    await wrapper.get('[data-testid="refresh-directory"]').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('暂无目录权限')
    expect(wrapper.findAll('.hospital-card')).toHaveLength(0)
    expect(wrapper.find('.freshness-status').exists()).toBe(false)
    expect(wrapper.find('.pagination').exists()).toBe(false)

    await wrapper.get('.state-panel button').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain(item.name)
    wrapper.unmount()
  })

  it('restores query and page state from the browser URL', async () => {
    window.history.replaceState({}, '', '/?q=脱敏医院&offset=20')
    const listHospitals = vi.fn().mockResolvedValue(hospitalPage([], 20))
    const wrapper = mount(HospitalDirectory, {
      props: { api: apiWith(listHospitals), user },
    })
    await flushPromises()

    expect(listHospitals).toHaveBeenCalledWith(
      {
        q: '脱敏医院',
        remoteStatus: undefined,
        offset: 20,
        limit: 20,
      },
      expect.any(AbortSignal),
    )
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
    expect(listHospitals.mock.calls[1]?.[1]).toHaveProperty('aborted', true)
    expect(listHospitals.mock.calls[2]?.[1]).toHaveProperty('aborted', false)

    resolveNew(hospitalPage([makeHospital('new', '新查询医院')]))
    await flushPromises()
    expect(wrapper.text()).toContain('新查询医院')

    resolveOld(hospitalPage([makeHospital('old', '旧查询医院')]))
    await flushPromises()
    expect(wrapper.text()).toContain('新查询医院')
    expect(wrapper.text()).not.toContain('旧查询医院')
    expect(input.element).toHaveProperty('value', '新查询')
  })

  it('uses bounded personal reads and exact IDs for continuing and reapplying', async () => {
    const active = shortcutLease('活动租约', { status: 'DISCONNECTED' })
    const recent = shortcutLease('最近租约')
    const listMyLeases = vi
      .fn()
      .mockImplementation((_offset: number, _limit: number, scope: string) =>
        Promise.resolve(
          hospitalPage(
            scope === 'current'
              ? [active]
              : [
                  active,
                  recent,
                  shortcutLease('同一环境旧记录', {
                    remote_environment_id: recent.remote_environment_id,
                  }),
                  shortcutLease('同一活动环境旧记录', {
                    remote_environment_id: active.remote_environment_id,
                  }),
                  shortcutLease('无法定位', { hospital_id: null }),
                  shortcutLease('其他账号', { user_id: 'another-owner' }),
                ],
          ),
        ),
      )
    const api = {
      ...apiWith(vi.fn().mockResolvedValue(hospitalPage([]))),
      listMyLeases,
    }
    const wrapper = mount(HospitalDirectory, { props: { api, user } })
    await flushPromises()

    const current = wrapper.get('[aria-labelledby="shortcut-current"]')
    const history = wrapper.get('[aria-labelledby="shortcut-recent"]')
    expect(listMyLeases.mock.calls).toEqual([
      [0, 20, 'current'],
      [0, 50, 'all'],
    ])
    expect(history.findAll('li')).toHaveLength(2)
    expect(history.text()).not.toContain('同一环境旧记录')
    expect(history.text()).not.toContain('其他账号')
    const recovery = history.get('[data-testid="recent-application-recovery"]')
    expect(recovery.text()).toContain('此记录缺少医院或环境定位信息')
    const focus = vi.spyOn(wrapper.get<HTMLInputElement>('input[type="search"]').element, 'focus')
    await recovery.get('[data-testid="recent-application-directory"]').trigger('click')
    expect(focus).toHaveBeenCalledOnce()
    await recovery.get('[data-testid="recent-application-history"]').trigger('click')
    expect(window.location.pathname).toBe('/sessions')
    expect(window.location.search).toBe('?section=history')

    await history.get('button').trigger('click')
    expect(decodeURIComponent(window.location.pathname)).toBe(
      '/hospitals/' + recent.hospital_id,
    )
    expect(
      new URLSearchParams(window.location.search).get('environment_id'),
    ).toBe(recent.remote_environment_id)
    await current.get('button').trigger('click')
    expect(window.location.pathname).toBe('/sessions')
    expect(new URLSearchParams(window.location.search).get('lease_id')).toBe(
      active.id,
    )
    expect(api.acquireLease).not.toHaveBeenCalled()
    expect(api.launchLease).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('keeps the directory and recent results usable when current leases fail to load', async () => {
    const listMyLeases = vi
      .fn()
      .mockRejectedValueOnce(new Error('private internal failure'))
      .mockResolvedValueOnce(hospitalPage([shortcutLease('最近记录')]))
      .mockResolvedValueOnce(hospitalPage([]))
    const api = {
      ...apiWith(vi.fn().mockResolvedValue(hospitalPage([]))),
      listMyLeases,
    }
    const wrapper = mount(HospitalDirectory, { props: { api, user } })
    await flushPromises()

    const current = wrapper.get('[aria-labelledby="shortcut-current"]')
    expect(current.text()).toContain('当前会话读取失败')
    expect(wrapper.get('[aria-labelledby="shortcut-recent"]').text()).toContain(
      '最近记录',
    )
    expect(wrapper.find('form').exists()).toBe(true)
    expect(wrapper.text()).not.toContain('private internal failure')
    await current.get('button').trigger('click')
    await flushPromises()
    expect(listMyLeases.mock.calls[2]).toEqual([0, 20, 'current'])
    expect(current.text()).toContain('暂无当前会话')
    wrapper.unmount()
  })

  it('ignores both personal responses from the previous account', async () => {
    let resolveOld!: (page: ReturnType<typeof hospitalPage>) => void
    const oldRead = new Promise<ReturnType<typeof hospitalPage>>((resolve) => {
      resolveOld = resolve
    })
    const nextUser = { ...user, id: 'new-owner' }
    const listMyLeases = vi
      .fn()
      .mockReturnValueOnce(oldRead)
      .mockReturnValueOnce(oldRead)
      .mockResolvedValueOnce(
        hospitalPage([
          shortcutLease('当前账号', { user_id: nextUser.id, status: 'LEASED' }),
        ]),
      )
      .mockResolvedValueOnce(hospitalPage([]))
    const api = {
      ...apiWith(vi.fn().mockResolvedValue(hospitalPage([]))),
      listMyLeases,
    }
    const wrapper = mount(HospitalDirectory, { props: { api, user } })
    await wrapper.setProps({ user: nextUser })
    resolveOld(hospitalPage([shortcutLease('原账号', { status: 'LEASED' })]))
    await flushPromises()
    expect(wrapper.text()).toContain('当前账号')
    expect(wrapper.text()).not.toContain('原账号')
    wrapper.unmount()
  })

  it('keeps both shortcuts out of the administrator directory', async () => {
    const api = apiWith(vi.fn().mockResolvedValue(hospitalPage([])))
    const wrapper = mount(HospitalDirectory, {
      props: { api, user: { ...user, role: 'ADMIN' } },
    })
    await flushPromises()
    expect(api.listMyLeases).not.toHaveBeenCalled()
    expect(wrapper.find('.shortcut-panels').exists()).toBe(false)
    wrapper.unmount()
  })

  it('refreshes the personal shortcuts only on an explicit directory refresh', async () => {
    const api = apiWith(vi.fn().mockResolvedValue(hospitalPage([])))
    const wrapper = mount(HospitalDirectory, { props: { api, user } })
    await flushPromises()
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(api.listMyLeases).toHaveBeenCalledTimes(2)
    await wrapper.get('[data-testid="refresh-directory"]').trigger('click')
    await flushPromises()
    expect(vi.mocked(api.listMyLeases).mock.calls).toEqual([
      [0, 20, 'current'],
      [0, 50, 'all'],
      [0, 20, 'current'],
      [0, 50, 'all'],
    ])
    wrapper.unmount()
  })
})
