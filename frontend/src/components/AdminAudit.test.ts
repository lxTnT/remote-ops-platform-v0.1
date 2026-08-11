import { flushPromises, mount } from '@vue/test-utils'
import { describe, expect, it, vi } from 'vitest'

import type { AdminPlatformApi } from '@/api/admin'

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
): AdminPlatformApi {
  return {
    getAdminWorkspaceSummary: vi.fn(),
    listAdminWorkspaceLeases: vi.fn(),
    listAdminAuditLogs,
    forceReleaseLease: vi.fn(),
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
      .get('input[placeholder="例如 LEASE_ACQUIRED"]')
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
      .get('input[placeholder="操作者用户 ID"]')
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
