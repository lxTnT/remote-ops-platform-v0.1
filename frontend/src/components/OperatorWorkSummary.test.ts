import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'

import type { WorkspaceLease } from '@/api/platform'

import OperatorWorkSummary from './OperatorWorkSummary.vue'

const user = {
  id: 'operator-redacted',
  name: '测试运维',
  role: 'OPERATOR' as const,
  status: 'ACTIVE' as const,
}

function hospitalPage(items: WorkspaceLease[]) {
  return { items, offset: 0, limit: 20, total: items.length }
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

describe('OperatorWorkSummary', () => {
  afterEach(() => window.history.replaceState({}, '', '/'))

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
    const api = { listMyLeases }
    const wrapper = mount(OperatorWorkSummary, { props: { api, user } })
    await flushPromises()

    const current = wrapper.get('[aria-labelledby="shortcut-current"]')
    const history = wrapper.get('[aria-labelledby="shortcut-recent"]')
    expect(listMyLeases.mock.calls).toEqual([
      [0, 20, 'current'],
      [0, 50, 'all'],
    ])
    expect(history.findAll('li')).toHaveLength(1)
    expect(history.text()).not.toContain('同一环境旧记录')
    expect(history.text()).not.toContain('其他账号')
    const recovery = history.get('[data-testid="recent-application-recovery"]')
    expect(recovery.text()).toContain('部分历史申请无法定位')
    await recovery.get('[data-testid="recent-application-directory"]').trigger('click')
    expect(window.location.pathname).toBe('/')
    await history.get('[data-testid="shortcut-section-link"]').trigger('click')
    expect(window.location.pathname).toBe('/sessions')
    expect(window.location.search).toBe('?section=history')

    expect(history.get('li a').attributes('href')).toContain('environment_id=')
    await history.get('li a').trigger('click')
    expect(decodeURIComponent(window.location.pathname)).toBe(
      '/hospitals/' + recent.hospital_id,
    )
    expect(
      new URLSearchParams(window.location.search).get('environment_id'),
    ).toBe(recent.remote_environment_id)
    expect(current.get('li a').attributes('href')).toContain('lease_id=')
    await current.get('li a').trigger('click')
    expect(window.location.pathname).toBe('/sessions')
    expect(new URLSearchParams(window.location.search).get('lease_id')).toBe(
      active.id,
    )
    wrapper.unmount()
  })

  it('keeps the recent results usable when current leases fail to load', async () => {
    const listMyLeases = vi
      .fn()
      .mockRejectedValueOnce(new Error('private internal failure'))
      .mockResolvedValueOnce(hospitalPage([shortcutLease('最近记录')]))
      .mockResolvedValueOnce(hospitalPage([]))
    const api = { listMyLeases }
    const wrapper = mount(OperatorWorkSummary, { props: { api, user } })
    await flushPromises()

    const current = wrapper.get('[aria-labelledby="shortcut-current"]')
    expect(current.text()).toContain('当前会话读取失败')
    expect(wrapper.get('[aria-labelledby="shortcut-recent"]').text()).toContain(
      '最近记录',
    )
    expect(wrapper.text()).not.toContain('private internal failure')
    await current.get('[role=alert] button').trigger('click')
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
    const api = { listMyLeases }
    const wrapper = mount(OperatorWorkSummary, { props: { api, user } })
    await wrapper.setProps({ user: nextUser })
    resolveOld(hospitalPage([shortcutLease('原账号', { status: 'LEASED' })]))
    await flushPromises()
    expect(wrapper.text()).toContain('当前账号')
    expect(wrapper.text()).not.toContain('原账号')
    wrapper.unmount()
  })

  it('does not load account data before authorization', async () => {
    const listMyLeases = vi.fn()
    const wrapper = mount(OperatorWorkSummary, {
      props: { api: { listMyLeases }, user: { ...user, access_pending: true } },
    })
    await flushPromises()
    expect(listMyLeases).not.toHaveBeenCalled()
    expect(wrapper.find('.shortcut-panels').exists()).toBe(false)
    wrapper.unmount()
  })
})
