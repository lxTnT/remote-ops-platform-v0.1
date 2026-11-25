import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'

import type { AdminTaskAuditPage, AdminTaskAuditRecord } from '@/api/admin'
import type { CurrentUser } from '@/api/platform'

import TaskAuditPanel from './TaskAuditPanel.vue'

const admin: CurrentUser = {
  id: 'synthetic-administrator',
  name: '测试管理员',
  role: 'ADMIN',
  status: 'ACTIVE',
}
const targetId = '20000000-0000-0000-0000-000000000002'
const record: AdminTaskAuditRecord = {
  id: 'synthetic-pve-record',
  kind: 'PVE_REFRESH',
  action: 'PROXMOX_STATUS_REFRESH_FAILED',
  result: 'DISCARDED',
  occurred_at: '2026-11-25T01:00:00Z',
  finished_at: null,
  target_id: targetId,
  target_name: '测试资产',
  reason_code: 'SUPERSEDED',
}
const emptyPage = { items: [], total: 0, offset: 0, limit: 20 }

describe('TaskAuditPanel', () => {
  afterEach(() => {
    window.history.replaceState({}, '', '/admin/audit')
  })

  it('uses authoritative target links, explains discarded rows, and keeps unknown objects neutral', async () => {
    const listAdminTaskAudit = vi.fn().mockResolvedValue({
      items: [
        record,
        {
          ...record,
          id: 'synthetic-global-record',
          target_id: null,
          target_name: null,
          result: 'FAILED',
          reason_code: null,
        },
      ],
      total: 2,
      offset: 0,
      limit: 20,
    })
    const wrapper = mount(TaskAuditPanel, {
      props: {
        api: { listAdminTaskAudit },
        user: admin,
        queryString: 'view=tasks&task_kind=PVE_REFRESH',
      },
    })
    await flushPromises()
    expect(listAdminTaskAudit).toHaveBeenCalledExactlyOnceWith(
      expect.objectContaining({ kind: 'PVE_REFRESH', target_id: undefined }),
    )
    expect(wrapper.text()).toContain('未采用')
    expect(wrapper.text()).toContain('记录已被较新的刷新取代')
    expect(wrapper.text()).toContain('暂无可显示原因')
    expect(wrapper.text()).toContain('未记录对象')
    const links = wrapper.findAll('[data-testid="task-audit-target"]')
    expect(links).toHaveLength(1)
    expect(links[0]!.attributes('data-target-id')).toBe(targetId)
    await links[0]!.trigger('click')
    expect(window.location.pathname + window.location.search).toBe(
      `/admin/resources?asset_id=${targetId}`,
    )
    wrapper.unmount()
  })

  it('validates the date interval and emits UTC date, result, and target filters', async () => {
    const listAdminTaskAudit = vi.fn().mockResolvedValue(emptyPage)
    const wrapper = mount(TaskAuditPanel, {
      props: {
        api: { listAdminTaskAudit },
        user: admin,
        queryString: 'view=tasks',
      },
    })
    await flushPromises()
    expect(wrapper.text()).toContain('暂无后台任务记录')
    const from = '2026-11-25T08:00'
    const to = '2026-11-25T09:00'
    await wrapper.get('[data-testid="task-audit-from"]').setValue(from)
    await wrapper.get('[data-testid="task-audit-to"]').setValue(from)
    await wrapper.get('form').trigger('submit')
    expect(wrapper.get('[role="alert"]').text()).toBe(
      '结束时间须晚于开始时间。',
    )
    expect(wrapper.emitted('search')).toBeUndefined()
    await wrapper.get('[data-testid="task-audit-to"]').setValue(to)
    await wrapper.get('[data-testid="task-audit-result"]').setValue('FAILED')
    await wrapper.get('[data-testid="task-audit-target-id"]').setValue(targetId)
    await wrapper.get('form').trigger('submit')
    const [params] = wrapper.emitted<[URLSearchParams]>('search')![0]!
    expect(Object.fromEntries(params)).toEqual({
      view: 'tasks',
      task_kind: 'FEISHU_SYNC',
      task_target_id: targetId,
      task_result: 'FAILED',
      task_from: new Date(from).toISOString(),
      task_to: new Date(to).toISOString(),
    })
    await wrapper.setProps({ queryString: params.toString() })
    expect(listAdminTaskAudit).toHaveBeenLastCalledWith({
      kind: 'FEISHU_SYNC',
      target_id: targetId,
      result: 'FAILED',
      occurred_from: new Date(from).toISOString(),
      occurred_to: new Date(to).toISOString(),
      offset: 0,
      limit: 20,
    })
    wrapper.unmount()
  })

  it('keeps query failures safe and discards pending results after permission loss', async () => {
    let resolvePending!: (page: AdminTaskAuditPage) => void
    const pending = new Promise<AdminTaskAuditPage>((resolve) => {
      resolvePending = resolve
    })
    const listAdminTaskAudit = vi
      .fn()
      .mockRejectedValueOnce(new Error('private-error-marker'))
      .mockReturnValueOnce(pending)
    const wrapper = mount(TaskAuditPanel, {
      props: {
        api: { listAdminTaskAudit },
        user: admin,
        queryString: 'view=tasks',
      },
    })
    await flushPromises()
    expect(wrapper.text()).toContain('后台任务查询失败')
    expect(wrapper.text()).not.toContain('private-error-marker')
    await wrapper.get('.state-panel button').trigger('click')
    expect(listAdminTaskAudit).toHaveBeenCalledTimes(2)
    await wrapper.setProps({ user: { ...admin, role: 'OPERATOR' } })
    resolvePending({ ...emptyPage, items: [record], total: 1 })
    await flushPromises()
    expect(wrapper.find('[data-testid="task-audit"]').exists()).toBe(false)
    expect(wrapper.text()).not.toContain('测试资产')
    expect(listAdminTaskAudit).toHaveBeenCalledTimes(2)
    wrapper.unmount()
  })
})
