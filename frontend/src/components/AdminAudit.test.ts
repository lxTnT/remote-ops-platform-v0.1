import { flushPromises, mount } from '@vue/test-utils'
import { describe, expect, it, vi } from 'vitest'

import type { AdminAuditLogPage, AdminPlatformApi } from '@/api/admin'
import type { PlatformApi } from '@/api/platform'

import AdminAudit from './AdminAudit.vue'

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

function apiWith(
  listAdminAuditLogs: AdminPlatformApi['listAdminAuditLogs'],
): AdminPlatformApi & Pick<PlatformApi, 'listLocalUsers'> {
  return {
    getAdminWorkspaceSummary: vi.fn(),
    listAdminWorkspaceLeases: vi.fn(),
    listAdminAuditLogs,
    forceReleaseLease: vi.fn(),
    listLocalUsers: vi.fn().mockResolvedValue([
      {
        id: 'actor-redacted',
        username: 'operator-redacted',
        name: '脱敏运维',
        role: 'OPERATOR',
        status: 'ACTIVE',
        password_change_required: false,
        failed_attempts: 0,
        locked_until: null,
      },
    ]),
  }
}

describe('AdminAudit', () => {
  it('submits filters and uses server pagination metadata', async () => {
    const listAdminAuditLogs = vi.fn().mockResolvedValue({
      items: [
        {
          id: 'audit-redacted',
          actor_user_id: 'operator-redacted',
          actor_name: '脱敏运维',
          action: 'LEASE_ACQUIRED',
          object_type: 'WORKSPACE_LEASE',
          object_id: 'lease-redacted',
          result: 'SUCCESS',
          occurred_at: '2026-08-11T00:00:00',
        },
      ],
      offset: 0,
      limit: 20,
      total: 1,
    })
    const wrapper = mount(AdminAudit, {
      props: { api: apiWith(listAdminAuditLogs), user: admin },
    })
    await flushPromises()
    await wrapper
      .get('[data-testid="audit-action-filter"]')
      .setValue('LEASE_ACQUIRED')
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(listAdminAuditLogs).toHaveBeenLastCalledWith(
      expect.objectContaining({
        action: 'LEASE_ACQUIRED',
        offset: 0,
        limit: 20,
      }),
    )
    expect(wrapper.text()).toContain('脱敏运维')
    expect(wrapper.text()).toContain('时间格式异常')
    expect(wrapper.get('[data-testid="audit-actor-filter"]').text()).toContain(
      'operator-redacted',
    )
    expect(wrapper.get('.audit-success').text()).toBe('成功')
    expect(wrapper.get('form').classes()).toContain('dashboard-filters')
    expect(wrapper.findAll('#audit-action-options option')).toHaveLength(7)
  })

  it('keeps unknown object types readable with a diagnostic code', async () => {
    const listAdminAuditLogs = vi.fn().mockResolvedValue({
      items: [
        {
          id: 'audit-redacted-unknown',
          actor_user_id: null,
          actor_name: null,
          action: 'UNLISTED_ACTION',
          object_type: 'UNLISTED_OBJECT',
          object_id: 'object-redacted',
          result: 'FAILURE',
          occurred_at: '2026-08-11T00:00:00',
        },
      ],
      offset: 0,
      limit: 20,
      total: 1,
    })
    const wrapper = mount(AdminAudit, {
      props: { api: apiWith(listAdminAuditLogs), user: admin },
    })
    await flushPromises()

    expect(wrapper.text()).toContain('其他对象')
    expect(wrapper.get('.status-code').text()).toBe('UNLISTED_ACTION')
    expect(wrapper.text()).toContain('UNLISTED_OBJECT')
  })

  it('shows discarded observations as neutral and keeps the fixed raw result', async () => {
    const listAdminAuditLogs = vi.fn().mockResolvedValue({
      items: [
        {
          id: 'audit-redacted-success',
          actor_user_id: null,
          actor_name: null,
          action: 'PROXMOX_STATUS_REFRESHED',
          object_type: 'REMOTE_ENVIRONMENT',
          object_id: 'environment-redacted-success',
          result: 'SUCCESS',
          occurred_at: '2026-08-11T00:00:00Z',
        },
        {
          id: 'audit-redacted-failure',
          actor_user_id: null,
          actor_name: null,
          action: 'PROXMOX_STATUS_REFRESH_FAILED',
          object_type: 'REMOTE_ENVIRONMENT',
          object_id: 'environment-redacted-failure',
          result: 'FAILURE',
          occurred_at: '2026-08-11T00:00:01Z',
        },
        {
          id: 'audit-redacted-discarded',
          actor_user_id: null,
          actor_name: null,
          action: 'PROXMOX_STATUS_REFRESHED',
          object_type: 'REMOTE_ENVIRONMENT',
          object_id: 'environment-redacted-discarded',
          result: 'DISCARDED',
          occurred_at: '2026-08-11T00:00:02Z',
        },
      ],
      offset: 0,
      limit: 20,
      total: 3,
    })
    const wrapper = mount(AdminAudit, {
      props: { api: apiWith(listAdminAuditLogs), user: admin },
    })
    await flushPromises()

    const rows = wrapper.findAll('tbody tr')
    expect(rows).toHaveLength(3)
    expect(rows[0].find('.audit-success').text()).toBe('成功')
    expect(rows[1].find('.audit-failure').text()).toBe('失败')
    const discardedCell = rows[2].find('td:last-child')
    expect(discardedCell.text()).toContain('未采用')
    expect(discardedCell.text()).toContain('DISCARDED')
    expect(discardedCell.find('.audit-discarded').exists()).toBe(true)
    expect(discardedCell.find('.audit-success, .audit-failure').exists()).toBe(
      false,
    )
  })

  it('submits actor and object id filters without displaying raw request data', async () => {
    const listAdminAuditLogs = vi.fn().mockResolvedValue({
      items: [],
      offset: 0,
      limit: 20,
      total: 0,
    })
    const wrapper = mount(AdminAudit, {
      props: { api: apiWith(listAdminAuditLogs), user: admin },
    })
    await flushPromises()
    await wrapper
      .get('[data-testid="audit-actor-filter"]')
      .setValue('actor-redacted')
    await wrapper
      .get('input[placeholder="对象 ID"]')
      .setValue('object-redacted')
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(listAdminAuditLogs).toHaveBeenLastCalledWith(
      expect.objectContaining({
        actor_user_id: 'actor-redacted',
        object_id: 'object-redacted',
      }),
    )
    expect(wrapper.text()).not.toContain('request_body')
  })

  it('rejects an inverted audit time range before querying', async () => {
    const listAdminAuditLogs = vi.fn().mockResolvedValue({
      items: [],
      offset: 0,
      limit: 20,
      total: 0,
    })
    const wrapper = mount(AdminAudit, {
      props: { api: apiWith(listAdminAuditLogs), user: admin },
    })
    await flushPromises()
    const timeInputs = wrapper.findAll('input[type="datetime-local"]')
    await timeInputs[0]!.setValue('2026-08-11T12:00')
    await timeInputs[1]!.setValue('2026-08-11T11:00')
    await wrapper.get('form').trigger('submit')

    expect(wrapper.text()).toContain('结束时间不能早于开始时间')
    expect(listAdminAuditLogs).toHaveBeenCalledOnce()
  })

  it('prevents duplicate filter requests while an audit refresh is pending', async () => {
    const firstPage: AdminAuditLogPage = {
      items: [
        {
          id: 'audit-redacted',
          actor_user_id: 'operator-redacted',
          actor_name: '脱敏运维',
          action: 'LEASE_ACQUIRED',
          object_type: 'WORKSPACE_LEASE',
          object_id: 'lease-redacted',
          result: 'SUCCESS',
          occurred_at: '2026-08-11T00:00:00',
        },
      ],
      offset: 0,
      limit: 20,
      total: 1,
    }
    let resolveRefresh: (value: AdminAuditLogPage) => void = () => undefined
    const refresh = new Promise<AdminAuditLogPage>((resolve) => {
      resolveRefresh = resolve
    })
    const listAdminAuditLogs = vi
      .fn()
      .mockResolvedValueOnce(firstPage)
      .mockReturnValueOnce(refresh)
    const wrapper = mount(AdminAudit, {
      props: { api: apiWith(listAdminAuditLogs), user: admin },
    })
    await flushPromises()

    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(listAdminAuditLogs).toHaveBeenCalledTimes(2)
    expect(
      wrapper.get('form button.primary-button').attributes('disabled'),
    ).toBeDefined()

    await wrapper.get('form').trigger('submit')
    expect(listAdminAuditLogs).toHaveBeenCalledTimes(2)

    resolveRefresh(firstPage)
    await flushPromises()
    expect(
      wrapper.get('form button.primary-button').attributes('disabled'),
    ).toBeUndefined()
  })

  it('does not query audit data for an operator', async () => {
    const listAdminAuditLogs = vi.fn()
    const wrapper = mount(AdminAudit, {
      props: { api: apiWith(listAdminAuditLogs), user: operator },
    })
    await flushPromises()
    expect(wrapper.text()).toContain('无权查看审计记录')
    expect(listAdminAuditLogs).not.toHaveBeenCalled()
  })
})
