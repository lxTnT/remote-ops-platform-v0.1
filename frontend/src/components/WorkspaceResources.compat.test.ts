import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'

import type {
  CurrentUser,
  PlatformApi,
  RemoteEnvironment,
  RemoteEnvironmentCollection,
} from '@/api/platform'
import WorkspaceResources from './WorkspaceResources.vue'

const admin: CurrentUser = {
  id: 'synthetic-admin',
  name: 'synthetic',
  role: 'ADMIN',
  status: 'ACTIVE',
}
const receipt = (state: 'AVAILABLE' | 'NOT_RUNNING' | null = null) => ({
  summary_state: state,
  summary_sort: 'CAPACITY',
})
function environment(
  name: string,
  available = false,
  withSummary = true,
): RemoteEnvironment {
  return {
    id: name,
    hospital_id: 'synthetic-hospital',
    name,
    environment_type: 'TEST',
    workspace_policy: 'DEDICATED',
    workspace_pool_id: null,
    status: 'ENABLED',
    requestable: available,
    computed_state: available ? 'READY' : 'UNAVAILABLE',
    availability_summary: withSummary
      ? {
          schema_version: 1,
          state: available ? 'AVAILABLE' : 'NOT_RUNNING',
          observation_state: available ? 'FRESH_RUNNING' : 'NOT_RUNNING',
          reason_codes: [],
          capacity_confirmed_available: available ? 1 : 0,
          capacity_unknown: 0,
          capacity_unavailable: available ? 0 : 1,
          capacity_total: 1,
          capacity_state: 'EXACT',
          last_success_at: null,
          last_attempt_at: null,
        }
      : null,
  } as RemoteEnvironment
}
function page(
  items: RemoteEnvironment[],
  applied: unknown = undefined,
  total = items.length,
): RemoteEnvironmentCollection {
  return Object.assign([...items], {
    total,
    offset: 0,
    limit: 10,
    applied_summary_query: applied,
  }) as RemoteEnvironmentCollection
}
function component(list: ReturnType<typeof vi.fn>) {
  return mount(WorkspaceResources, {
    props: {
      user: admin,
      api: {
        listRemoteEnvironments: list,
        listWorkspacePools: vi.fn().mockResolvedValue([]),
        listAdminWorkspaceInstances: vi.fn().mockResolvedValue([]),
      } as unknown as PlatformApi,
    },
  })
}
async function apply(wrapper: ReturnType<typeof component>, value: string) {
  await wrapper.get('#resource-summary-filter').setValue(value)
  await wrapper.get('[data-testid="resource-filters"] button').trigger('click')
  await flushPromises()
}
async function refresh(wrapper: ReturnType<typeof component>) {
  await wrapper
    .findAll('button')
    .find((button) => button.text() === '刷新列表')!
    .trigger('click')
  await flushPromises()
}
function deferred<T>() {
  let resolve!: (value: T) => void
  let reject!: (error: Error) => void
  const promise = new Promise<T>((yes, no) => {
    resolve = yes
    reject = no
  })
  return { promise, resolve, reject }
}

describe('S3-COMPAT applied summary query acknowledgement', () => {
  afterEach(() => {
    vi.useRealTimers()
    vi.restoreAllMocks()
  })

  it.each([true, false])(
    'does not advertise an AVAILABLE filter applied when an old backend ignores it (summary=%s)',
    async (withSummary) => {
      // Original independent counterexamples: HTTP 200 and item summaries cannot
      // confirm a query. The API may also roll back after a supported first page.
      const oldPage = () =>
        page([
          environment('synthetic-unmatched-stopped', false, withSummary),
          environment('synthetic-matched-running', true, withSummary),
        ])
      const list = vi
        .fn()
        .mockResolvedValueOnce(page([], receipt()))
        .mockImplementation(async () => oldPage())
      const wrapper = component(list)
      await flushPromises()
      await wrapper.get('#resource-name-filter').setValue('synthetic')
      await wrapper.get('#resource-status-filter').setValue('ENABLED')
      await apply(wrapper, 'AVAILABLE')
      expect(wrapper.get('[data-testid="resource-summary-query-unsupported"]').text()).toContain('当前条件尚未应用')
      expect(
        wrapper.get('#resource-summary-filter').attributes('disabled'),
      ).toBeDefined()
      expect(
        wrapper.find('[data-testid="resource-summary-query-applied"]').exists(),
      ).toBe(false)
      expect(wrapper.text()).toContain('synthetic-unmatched-stopped')
      expect(wrapper.text()).toContain('原有条件下的列表计数和顺序')
      expect(list).toHaveBeenCalledTimes(3)
      expect(list).toHaveBeenLastCalledWith({
        name: 'synthetic',
        status: 'ENABLED',
        offset: 0,
        limit: 10,
      })
      wrapper.unmount()
    },
  )

  it.each([
    ['missing', undefined],
    ['null', null],
    ['array', []],
    ['wrong state', receipt('AVAILABLE')],
    ['wrong sort', { summary_state: null, summary_sort: null }],
    ['missing key', { summary_sort: 'CAPACITY' }],
    ['unknown structure', { ...receipt(), version: 2 }],
  ])(
    'falls back once for an unconfirmed initial capacity query: %s',
    async (_label, applied) => {
      const list = vi
        .fn()
        .mockResolvedValueOnce(page([environment('unconfirmed')], applied))
        .mockResolvedValue(page([environment('legacy-record')]))
      const wrapper = component(list)
      await flushPromises()
      expect(list).toHaveBeenCalledTimes(2)
      expect(wrapper.text()).toContain('legacy-record')
      expect(wrapper.text()).not.toContain('unconfirmed')
      expect(wrapper.get('[data-testid="resource-summary-query-unsupported"]').text()).toContain('当前条件尚未应用')
      expect(list).toHaveBeenLastCalledWith({
        name: undefined,
        status: undefined,
        offset: 0,
        limit: 10,
      })
      wrapper.unmount()
    },
  )

  it.each([true, false])(
    'accepts a matching receipt on a normal new page (empty=%s)',
    async (empty) => {
      const list = vi
        .fn()
        .mockResolvedValue(
          page(empty ? [] : [environment('confirmed')], receipt()),
        )
      const wrapper = component(list)
      await flushPromises()
      expect(list).toHaveBeenCalledTimes(1)
      expect(
        wrapper.get('[data-testid="resource-summary-query-applied"]').text(),
      ).toContain('容量排序已应用')
      expect(
        wrapper.get('#resource-summary-filter').attributes('disabled'),
      ).toBeUndefined()
      expect(wrapper.find('[data-testid="resource-summary-query-unsupported"]').exists()).toBe(false)
      wrapper.unmount()
    },
  )

  it('confirms an applied AVAILABLE query even when the new backend returns no matches', async () => {
    const list = vi
      .fn()
      .mockResolvedValueOnce(page([], receipt()))
      .mockResolvedValueOnce(page([], receipt('AVAILABLE')))
    const wrapper = component(list)
    await flushPromises()
    await apply(wrapper, 'AVAILABLE')
    expect(list).toHaveBeenCalledTimes(2)
    expect(
      wrapper.get('[data-testid="resource-summary-query-applied"]').text(),
    ).toContain('已确认可用')
    expect(
      wrapper.get('[data-testid="resource-page-summary"]').text(),
    ).toContain('共 0 个结果')
    expect(
      wrapper.get('#resource-summary-filter').attributes('disabled'),
    ).toBeUndefined()
    wrapper.unmount()
  })

  it('does not probe automatically after an unsupported query, and permits explicit manual re-probing', async () => {
    vi.useFakeTimers()
    Object.defineProperty(document, 'hidden', {
      configurable: true,
      value: false,
    })
    const pending = environment('pending-legacy')
    pending.availability_summary!.state = 'PENDING_UPDATE'
    let supported = false
    const list = vi.fn(async (query?: unknown) => {
      void query
      return page([pending], supported ? receipt() : undefined)
    })
    const wrapper = component(list)
    await flushPromises()
    expect(list).toHaveBeenCalledTimes(2)
    await vi.advanceTimersByTimeAsync(6 * 60_000)
    document.dispatchEvent(new Event('visibilitychange'))
    await flushPromises()
    expect(list).toHaveBeenCalledTimes(2)
    // Basic filters remain usable without another capability probe.
    await wrapper.get('#resource-name-filter').setValue('pending')
    await wrapper
      .get('[data-testid="resource-filters"] button')
      .trigger('click')
    await flushPromises()
    expect(list).toHaveBeenCalledTimes(3)
    expect(list.mock.calls.at(-1)?.[0]).not.toHaveProperty('summary_sort')
    supported = true
    await refresh(wrapper)
    expect(list).toHaveBeenCalledTimes(4)
    expect(list).toHaveBeenLastCalledWith(
      expect.objectContaining({ name: 'pending', summary_sort: 'CAPACITY' }),
    )
    expect(
      wrapper.get('#resource-summary-filter').attributes('disabled'),
    ).toBeUndefined()
    expect(wrapper.find('[data-testid="resource-summary-query-unsupported"]').exists()).toBe(false)
    wrapper.unmount()
  })

  it('keeps the last successful page and timestamp when the one legacy fallback fails', async () => {
    const list = vi
      .fn()
      .mockResolvedValueOnce(page([environment('last-success')], receipt()))
      .mockResolvedValueOnce(page([environment('unconfirmed-filter')]))
      .mockRejectedValueOnce(new Error('synthetic fallback failure'))
    const wrapper = component(list)
    await flushPromises()
    const stamp = wrapper.get('[data-testid="resource-page-summary"]').text()
    await apply(wrapper, 'AVAILABLE')
    expect(list).toHaveBeenCalledTimes(3)
    expect(wrapper.text()).toContain('工作空间资源刷新失败')
    expect(wrapper.text()).toContain('last-success')
    expect(wrapper.text()).not.toContain('unconfirmed-filter')
    expect(wrapper.text()).toContain('保留上次成功列表')
    expect(wrapper.get('[data-testid="resource-page-summary"]').text()).toBe(
      stamp,
    )
    wrapper.unmount()
  })

  it('does not claim a previous successful page when the initial fallback fails', async () => {
    const list = vi
      .fn()
      .mockResolvedValueOnce(page([environment('unconfirmed')]))
      .mockRejectedValueOnce(new Error('synthetic initial fallback failure'))
    const wrapper = component(list)
    await flushPromises()
    expect(list).toHaveBeenCalledTimes(2)
    expect(wrapper.text()).toContain('当前条件下的列表尚未获取')
    expect(wrapper.text()).not.toContain('保留上次成功列表')
    expect(wrapper.text()).not.toContain('unconfirmed')
    wrapper.unmount()
  })

  it('reports an ordinary filter failure without retrying or replacing the successful page', async () => {
    const list = vi
      .fn()
      .mockResolvedValueOnce(page([environment('last-success')], receipt()))
      .mockRejectedValueOnce(new Error('synthetic filter failure'))
    const wrapper = component(list)
    await flushPromises()
    const stamp = wrapper.get('[data-testid="resource-page-summary"]').text()
    await apply(wrapper, 'AVAILABLE')
    expect(list).toHaveBeenCalledTimes(2)
    expect(wrapper.get('[role="alert"]').text()).toContain(
      '工作空间资源刷新失败',
    )
    expect(wrapper.text()).toContain('last-success')
    expect(wrapper.get('[data-testid="resource-page-summary"]').text()).toBe(
      stamp,
    )
    expect(wrapper.find('[data-testid="resource-summary-query-unsupported"]').exists()).toBe(false)
    wrapper.unmount()
  })

  it.each(['success', 'error'])(
    'discards a late %s after a newer query completes',
    async (outcome) => {
      const late = deferred<RemoteEnvironmentCollection>()
      const list = vi
        .fn()
        .mockResolvedValueOnce(page([], receipt()))
        .mockReturnValueOnce(late.promise)
        .mockResolvedValueOnce(
          page([environment('new-result')], receipt('NOT_RUNNING')),
        )
      const wrapper = component(list)
      await flushPromises()
      await apply(wrapper, 'AVAILABLE')
      await apply(wrapper, 'NOT_RUNNING')
      if (outcome === 'success') late.resolve(page([environment('old-result')]))
      else late.reject(new Error('synthetic late failure'))
      await flushPromises()
      expect(list).toHaveBeenCalledTimes(3)
      expect(wrapper.text()).toContain('new-result')
      expect(wrapper.text()).not.toContain('old-result')
      expect(wrapper.find('[role="alert"]').exists()).toBe(false)
      expect(wrapper.find('[data-testid="resource-summary-query-unsupported"]').exists()).toBe(false)
      wrapper.unmount()
    },
  )

  it('does not start a fallback after the page is unmounted', async () => {
    const late = deferred<RemoteEnvironmentCollection>()
    const list = vi.fn().mockReturnValue(late.promise)
    const wrapper = component(list)
    wrapper.unmount()
    late.resolve(page([environment('late-unconfirmed')]))
    await flushPromises()
    expect(list).toHaveBeenCalledTimes(1)
  })
})
