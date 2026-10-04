import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'

import {
  ApiError,
  type CurrentUser,
  type PlatformApi,
  type ProxmoxRefreshStatus,
} from '@/api/platform'

import PveRefreshStatus from './PveRefreshStatus.vue'

const admin: CurrentUser = {
  id: 'admin-redacted',
  name: '脱敏管理员',
  role: 'ADMIN',
  status: 'ACTIVE',
}

const operator: CurrentUser = {
  id: 'operator-redacted',
  name: '脱敏运维',
  role: 'OPERATOR',
  status: 'ACTIVE',
}

const baseStatus: ProxmoxRefreshStatus = {
  schema_version: 1,
  server_time: '2026-10-04T02:00:00Z',
  state: 'RUNNING',
  reason_code: 'NONE',
  admission_enabled: true,
  capability_reported: true,
  report_at: '2026-10-04T01:59:30Z',
  report_fresh: true,
  last_success_at: '2026-10-04T01:58:00Z',
  eligible_count: 0,
  stale_count: 0,
  pending_present: false,
  claim_active: false,
  target_seconds: 300,
  snapshot_ttl_seconds: 900,
}

function status(
  overrides: Partial<ProxmoxRefreshStatus> = {},
): ProxmoxRefreshStatus {
  return { ...baseStatus, ...overrides }
}

function apiWith(
  getProxmoxRefreshStatus: ReturnType<typeof vi.fn>,
): PlatformApi {
  return { getProxmoxRefreshStatus } as unknown as PlatformApi
}

function deferred<T>() {
  let resolve!: (value: T) => void
  let reject!: (reason?: unknown) => void
  const promise = new Promise<T>((resolvePromise, rejectPromise) => {
    resolve = resolvePromise
    reject = rejectPromise
  })
  return { promise, resolve, reject }
}

function setDocumentHidden(hidden: boolean): void {
  Object.defineProperty(document, 'hidden', {
    configurable: true,
    value: hidden,
  })
}

const boundaryWrappers: ReturnType<typeof mount>[] = []

function mountBoundary(get: ReturnType<typeof vi.fn>) {
  const wrapper = mount(PveRefreshStatus, {
    props: { api: apiWith(get), user: admin },
  })
  boundaryWrappers.push(wrapper)
  return wrapper
}

afterEach(() => {
  boundaryWrappers.splice(0).forEach((wrapper) => wrapper.unmount())
  vi.clearAllTimers()
  vi.useRealTimers()
  setDocumentHidden(false)
})

describe('PveRefreshStatus', () => {
  it('renders read-only state, separates NULL from zero, and keeps report time distinct from success time', async () => {
    const get = vi.fn().mockResolvedValue(
      status({
        eligible_count: 0,
        stale_count: null,
        last_success_at: '2026-10-04T01:58:00Z',
        report_at: '2026-10-04T01:59:30Z',
      }),
    )
    const wrapper = mount(PveRefreshStatus, {
      props: { api: apiWith(get), user: admin },
    })
    await flushPromises()

    expect(wrapper.get('[data-testid="pve-state"]').text()).toBe('运行中')
    expect(wrapper.get('[data-testid="pve-reason"]').text()).toBe('无')
    expect(wrapper.get('[data-testid="pve-eligible-count"]').text()).toBe('0')
    expect(wrapper.get('[data-testid="pve-stale-count"]').text()).toBe('未知')
    expect(wrapper.get('[data-testid="pve-last-success"]').text()).not.toBe(
      '暂无后台成功记录',
    )
    expect(wrapper.get('[data-testid="pve-report-at"]').text()).not.toBe(
      wrapper.get('[data-testid="pve-last-success"]').text(),
    )
    expect(wrapper.text()).toContain('目标周期5分钟')
    expect(wrapper.text()).toContain('快照有效期15分钟')
    const buttonText = wrapper.findAll('button').map((button) => button.text())
    expect(buttonText.join('|')).not.toContain('启用')
    expect(buttonText.join('|')).not.toContain('停用')
    expect(buttonText.join('|')).not.toContain('立即刷新 PVE')
    expect(wrapper.find('[data-testid="pve-refresh-display"]').exists()).toBe(
      true,
    )
    expect(wrapper.find('[data-testid="pve-resources-link"]').exists()).toBe(
      true,
    )

    await wrapper.get('[data-testid="pve-refresh-display"]').trigger('click')
    await flushPromises()
    expect(get).toHaveBeenCalledTimes(2)
    wrapper.unmount()
  })

  it('does not render or request the status for a non-admin user', async () => {
    const get = vi.fn().mockResolvedValue(status())
    const wrapper = mount(PveRefreshStatus, {
      props: { api: apiWith(get), user: operator },
    })
    await flushPromises()

    expect(wrapper.find('[data-testid="pve-refresh-card"]').exists()).toBe(
      false,
    )
    expect(get).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('maps stopped and protected states to explicit non-healthy Chinese labels', async () => {
    const get = vi.fn().mockResolvedValue(
      status({
        state: 'STOPPED',
        reason_code: 'OPERATIONS_OR_PROTECTION_STOPPED',
      }),
    )
    const wrapper = mount(PveRefreshStatus, {
      props: { api: apiWith(get), user: admin },
    })
    await flushPromises()
    expect(wrapper.get('[data-testid="pve-state"]').text()).toBe('已停止')
    expect(wrapper.get('[data-testid="pve-reason"]').text()).toBe(
      '运维或保护机制已停止',
    )

    get.mockResolvedValueOnce(
      status({ state: 'PROTECTED', reason_code: 'CIRCUIT_OPEN' }),
    )
    await wrapper.get('[data-testid="pve-refresh-display"]').trigger('click')
    await flushPromises()
    expect(wrapper.get('[data-testid="pve-state"]').text()).toBe('保护中')
    expect(wrapper.get('[data-testid="pve-reason"]').text()).toBe('熔断保护')
    wrapper.unmount()
  })

  it('shows an unknown state for an invalid DTO instead of guessing health', async () => {
    const invalid = {
      ...status(),
      state: 'UNKNOWN_STATE',
    } as unknown as ProxmoxRefreshStatus
    const get = vi.fn().mockResolvedValue(invalid)
    const wrapper = mount(PveRefreshStatus, {
      props: { api: apiWith(get), user: admin },
    })
    await flushPromises()

    expect(wrapper.get('[data-testid="pve-state"]').text()).toBe('无法确认状态')
    expect(wrapper.get('[data-testid="pve-reason"]').text()).toBe(
      '状态响应无法验证',
    )
    expect(wrapper.text()).not.toContain('运行中')
    wrapper.unmount()
  })

  it('marks a backend report_fresh=false response as stale even when values are present', async () => {
    const get = vi.fn().mockResolvedValue(status({ report_fresh: false }))
    const wrapper = mount(PveRefreshStatus, {
      props: { api: apiWith(get), user: admin },
    })
    await flushPromises()

    expect(wrapper.get('[data-testid="pve-refresh-card"]').classes()).toContain(
      'pve-refresh-card--stale',
    )
    expect(wrapper.text()).toContain('数据过期/无法确认')
    wrapper.unmount()
  })

  it('marks a stale report and keeps the old values on a network or 503 error', async () => {
    const get = vi
      .fn()
      .mockResolvedValueOnce(status())
      .mockRejectedValueOnce(
        new ApiError(503, 'SERVICE_UNAVAILABLE', '服务不可用'),
      )
    const wrapper = mount(PveRefreshStatus, {
      props: { api: apiWith(get), user: admin },
    })
    await flushPromises()
    const oldReportTime = wrapper.get('[data-testid="pve-report-at"]').text()

    await wrapper.get('[data-testid="pve-refresh-display"]').trigger('click')
    await flushPromises()

    expect(wrapper.get('[data-testid="pve-state"]').text()).toBe('运行中')
    expect(wrapper.get('[data-testid="pve-report-at"]').text()).toBe(
      oldReportTime,
    )
    expect(wrapper.get('[data-testid="pve-refresh-card"]').classes()).toContain(
      'pve-refresh-card--stale',
    )
    expect(wrapper.text()).toContain('数据过期/无法确认')
    wrapper.unmount()
  })

  it.each([401, 403])(
    'clears old data and stops polling on %s',
    async (httpStatus) => {
      vi.useFakeTimers()
      const get = vi
        .fn()
        .mockResolvedValueOnce(status())
        .mockRejectedValueOnce(new ApiError(httpStatus, 'AUTH_ERROR', '拒绝'))
      const wrapper = mount(PveRefreshStatus, {
        props: { api: apiWith(get), user: admin },
      })
      await flushPromises()
      await wrapper.get('[data-testid="pve-refresh-display"]').trigger('click')
      await flushPromises()

      expect(wrapper.find('[data-testid="pve-state"]').exists()).toBe(false)
      expect(wrapper.text()).toContain(
        httpStatus === 401 ? '登录状态已失效' : '无权查看 PVE 自动刷新状态',
      )
      await vi.advanceTimersByTimeAsync(30_000)
      expect(get).toHaveBeenCalledTimes(2)
      wrapper.unmount()
    },
  )

  it('uses a 15 second single-flight loop and pauses while hidden', async () => {
    vi.useFakeTimers()
    const pending = deferred<ProxmoxRefreshStatus>()
    const get = vi
      .fn()
      .mockResolvedValueOnce(status())
      .mockReturnValueOnce(pending.promise)
      .mockResolvedValue(status())
    const wrapper = mount(PveRefreshStatus, {
      props: { api: apiWith(get), user: admin },
    })
    await flushPromises()

    await vi.advanceTimersByTimeAsync(14_999)
    expect(get).toHaveBeenCalledTimes(1)
    await vi.advanceTimersByTimeAsync(1)
    expect(get).toHaveBeenCalledTimes(2)
    await vi.advanceTimersByTimeAsync(15_000)
    expect(get).toHaveBeenCalledTimes(2)

    pending.resolve(status())
    await flushPromises()
    await vi.advanceTimersByTimeAsync(15_000)
    expect(get).toHaveBeenCalledTimes(3)

    setDocumentHidden(true)
    document.dispatchEvent(new Event('visibilitychange'))
    await vi.advanceTimersByTimeAsync(30_000)
    expect(get).toHaveBeenCalledTimes(3)
    setDocumentHidden(false)
    document.dispatchEvent(new Event('visibilitychange'))
    await flushPromises()
    expect(get).toHaveBeenCalledTimes(4)
    wrapper.unmount()
  })

  it('stops automatic polling after three failures and recovers with manual refresh', async () => {
    vi.useFakeTimers()
    const failure = new Error('network')
    const get = vi
      .fn()
      .mockResolvedValueOnce(status())
      .mockRejectedValueOnce(failure)
      .mockRejectedValueOnce(failure)
      .mockRejectedValueOnce(failure)
      .mockResolvedValue(status())
    const wrapper = mount(PveRefreshStatus, {
      props: { api: apiWith(get), user: admin },
    })
    await flushPromises()

    await vi.advanceTimersByTimeAsync(15_000)
    await vi.advanceTimersByTimeAsync(15_000)
    await vi.advanceTimersByTimeAsync(15_000)
    await flushPromises()
    expect(get).toHaveBeenCalledTimes(4)
    await vi.advanceTimersByTimeAsync(15_000)
    expect(get).toHaveBeenCalledTimes(4)

    await wrapper.get('[data-testid="pve-refresh-display"]').trigger('click')
    await flushPromises()
    expect(get).toHaveBeenCalledTimes(5)
    expect(wrapper.get('[data-testid="pve-state"]').text()).toBe('运行中')
    wrapper.unmount()
  })

  it('invalidates late responses when the account changes', async () => {
    const oldRequest = deferred<ProxmoxRefreshStatus>()
    const newRequest = deferred<ProxmoxRefreshStatus>()
    const get = vi
      .fn()
      .mockReturnValueOnce(oldRequest.promise)
      .mockReturnValueOnce(newRequest.promise)
    const wrapper = mount(PveRefreshStatus, {
      props: { api: apiWith(get), user: admin },
    })
    await flushPromises()

    await wrapper.setProps({
      user: { ...admin, id: 'admin-redacted-new' },
    })
    await flushPromises()
    expect(get).toHaveBeenCalledTimes(2)

    oldRequest.resolve(status({ state: 'RUNNING' }))
    await flushPromises()
    expect(wrapper.get('[data-testid="pve-state"]').text()).toBe('正在加载')

    newRequest.resolve(
      status({
        state: 'STOPPED',
        reason_code: 'OPERATIONS_OR_PROTECTION_STOPPED',
      }),
    )
    await flushPromises()
    expect(wrapper.get('[data-testid="pve-state"]').text()).toBe('已停止')
    wrapper.unmount()
  })

  it('ignores a late error from the previous account after the new status is ready', async () => {
    const oldRequest = deferred<ProxmoxRefreshStatus>()
    const newRequest = deferred<ProxmoxRefreshStatus>()
    const get = vi
      .fn()
      .mockReturnValueOnce(oldRequest.promise)
      .mockReturnValueOnce(newRequest.promise)
    const wrapper = mount(PveRefreshStatus, {
      props: { api: apiWith(get), user: admin },
    })
    await flushPromises()

    await wrapper.setProps({
      user: { ...admin, id: 'admin-redacted-late-error' },
    })
    oldRequest.reject(new Error('旧账号请求失败'))
    await flushPromises()
    newRequest.resolve(
      status({ state: 'WAITING', reason_code: 'WAITING_SCHEDULE' }),
    )
    await flushPromises()

    expect(wrapper.get('[data-testid="pve-state"]').text()).toBe('等待下一轮')
    expect(wrapper.text()).not.toContain('旧账号请求失败')
    wrapper.unmount()
  })

  it('expires the server age while a request is pending without comparing absolute client time', async () => {
    vi.useFakeTimers()
    vi.setSystemTime(new Date('2046-01-01T00:00:00Z'))
    const get = vi
      .fn()
      .mockResolvedValueOnce(status())
      .mockReturnValue(new Promise(() => {}))
    const wrapper = mountBoundary(get)
    await flushPromises()
    expect(
      wrapper.get('[data-testid="pve-refresh-card"]').classes(),
    ).not.toContain('pve-refresh-card--stale')
    await vi.advanceTimersByTimeAsync(16_000)
    expect(get).toHaveBeenCalledTimes(2)
    expect(wrapper.get('[data-testid="pve-refresh-card"]').classes()).toContain(
      'pve-refresh-card--stale',
    )
    expect(wrapper.text()).toContain('数据过期/无法确认')
  })

  it('replaces the single display expiry timer when a fresh response arrives', async () => {
    vi.useFakeTimers()
    const get = vi
      .fn()
      .mockResolvedValueOnce(status())
      .mockResolvedValueOnce(status({ report_at: baseStatus.server_time }))
      .mockReturnValue(new Promise(() => {}))
    const wrapper = mountBoundary(get)
    await flushPromises()
    await vi.advanceTimersByTimeAsync(5_000)
    await wrapper.get('[data-testid="pve-refresh-display"]').trigger('click')
    await flushPromises()
    await vi.advanceTimersByTimeAsync(11_000)
    expect(
      wrapper.get('[data-testid="pve-refresh-card"]').classes(),
    ).not.toContain('pve-refresh-card--stale')
    await vi.advanceTimersByTimeAsync(34_001)
    expect(get).toHaveBeenCalledTimes(3)
    expect(wrapper.get('[data-testid="pve-refresh-card"]').classes()).toContain(
      'pve-refresh-card--stale',
    )
  })

  it('rechecks elapsed age on visibility recovery even when the visible GET stays pending', async () => {
    vi.useFakeTimers()
    const get = vi
      .fn()
      .mockResolvedValueOnce(status())
      .mockReturnValue(new Promise(() => {}))
    const wrapper = mountBoundary(get)
    await flushPromises()
    setDocumentHidden(true)
    document.dispatchEvent(new Event('visibilitychange'))
    await vi.advanceTimersByTimeAsync(16_000)
    expect(get).toHaveBeenCalledTimes(1)
    setDocumentHidden(false)
    document.dispatchEvent(new Event('visibilitychange'))
    await flushPromises()
    expect(get).toHaveBeenCalledTimes(2)
    expect(wrapper.get('[data-testid="pve-refresh-card"]').classes()).toContain(
      'pve-refresh-card--stale',
    )
  })

  it.each(['success', 'error'])(
    'isolates a late old automatic %s from the new identity failure circuit',
    async (completion) => {
      vi.useFakeTimers()
      const pending = deferred<ProxmoxRefreshStatus>()
      const get = vi
        .fn()
        .mockResolvedValueOnce(status())
        .mockReturnValueOnce(pending.promise)
        .mockRejectedValue(new Error('new identity failure'))
      const wrapper = mountBoundary(get)
      await flushPromises()
      await vi.advanceTimersByTimeAsync(15_000)
      await wrapper.setProps({ user: { ...admin, id: 'new-admin' } })
      await flushPromises()
      expect(get).toHaveBeenCalledTimes(3)
      await vi.advanceTimersByTimeAsync(15_000)
      expect(get).toHaveBeenCalledTimes(4)
      if (completion === 'success') pending.resolve(status())
      else
        pending.reject(
          new ApiError(403, 'OLD_PERMISSION', 'old identity denial'),
        )
      await flushPromises()
      await vi.advanceTimersByTimeAsync(15_000)
      expect(get).toHaveBeenCalledTimes(5)
      await vi.advanceTimersByTimeAsync(15_000)
      expect(get).toHaveBeenCalledTimes(5)
      expect(
        wrapper
          .get('[data-testid="pve-refresh-display"]')
          .attributes('disabled'),
      ).toBeUndefined()
    },
  )

  it('counts first read and StatePanel retries together and recovers manually after three failures', async () => {
    vi.useFakeTimers()
    const get = vi
      .fn()
      .mockRejectedValueOnce(new Error('first'))
      .mockRejectedValueOnce(new Error('retry'))
      .mockRejectedValueOnce(new Error('third'))
      .mockResolvedValue(status({ report_at: baseStatus.server_time }))
    const wrapper = mountBoundary(get)
    await flushPromises()
    for (let retry = 0; retry < 2; retry += 1) {
      await wrapper
        .findAll('button')
        .find((button) => button.text() === '重试')!
        .trigger('click')
      await flushPromises()
    }
    expect(get).toHaveBeenCalledTimes(3)
    await vi.advanceTimersByTimeAsync(45_000)
    expect(get).toHaveBeenCalledTimes(3)
    await wrapper
      .findAll('button')
      .find((button) => button.text() === '重试')!
      .trigger('click')
    await flushPromises()
    expect(get).toHaveBeenCalledTimes(4)
    expect(
      wrapper.get('[data-testid="pve-refresh-card"]').classes(),
    ).not.toContain('pve-refresh-card--stale')
  })

  it('cleans both display and polling timers on unmount with an unresolved request', async () => {
    vi.useFakeTimers()
    const get = vi
      .fn()
      .mockResolvedValueOnce(status())
      .mockReturnValue(new Promise(() => {}))
    const wrapper = mountBoundary(get)
    await flushPromises()
    await vi.advanceTimersByTimeAsync(15_000)
    wrapper.unmount()
    await vi.advanceTimersByTimeAsync(60_000)
    expect(get).toHaveBeenCalledTimes(2)
    expect(vi.getTimerCount()).toBe(0)
  })
})
