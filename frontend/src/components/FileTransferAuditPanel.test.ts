import { flushPromises, mount } from '@vue/test-utils'
import { describe, expect, it, vi } from 'vitest'

import type { AdminFileTransferAuditPage } from '@/api/admin'

import FileTransferAuditPanel from './FileTransferAuditPanel.vue'

const admin = {
  id: 'admin-redacted',
  name: '脱敏管理员',
  role: 'ADMIN' as const,
  status: 'ACTIVE' as const,
}
const result = {
  items: [
    {
      id: 'transfer-redacted',
      lease_id: '20000000-0000-0000-0000-000000000002',
      hospital_name: '脱敏医院',
      environment_name: '脱敏环境',
      operator_name: '实际发起人',
      direction: 'UPLOAD',
      status: 'FAILED',
      byte_count: 25,
      started_at: '2026-08-11T00:00:00Z',
      finished_at: '2026-08-11T00:01:00Z',
      reason_code: 'TRANSFER_FAILED',
    },
  ],
  offset: 0,
  limit: 20,
  total: 1,
} satisfies AdminFileTransferAuditPage

describe('FileTransferAuditPanel', () => {
  it('keeps query failures distinct from an empty result and retries with the same query', async () => {
    const listAdminFileTransferAudit = vi
      .fn()
      .mockRejectedValueOnce(new Error('unexposed-provider-payload'))
      .mockResolvedValue({ ...result, items: [], total: 0 })
    const wrapper = mount(FileTransferAuditPanel, {
      props: {
        api: { listAdminFileTransferAudit },
        queryString: 'view=files&status=CANCELLED',
        user: admin,
      },
    })
    await flushPromises()
    expect(wrapper.text()).toContain('文件传输查询失败')
    expect(wrapper.text()).not.toContain('unexposed-provider-payload')
    expect(wrapper.text()).not.toContain('暂无文件传输记录')
    const retry = wrapper
      .findAll('button')
      .find((button) => button.text() === '重试')
    await retry!.trigger('click')
    await flushPromises()
    expect(listAdminFileTransferAudit).toHaveBeenLastCalledWith(
      expect.objectContaining({ status: 'CANCELLED', offset: 0 }),
    )
    expect(wrapper.text()).toContain('暂无文件传输记录')
    wrapper.unmount()
  })

  it('normalizes time zone offsets and sends only applied server-side filters', async () => {
    const listAdminFileTransferAudit = vi.fn().mockResolvedValue(result)
    const queryString = new URLSearchParams({
      view: 'files',
      hospital_name: '脱敏%医院',
      operator_name: '实际发起人',
      status: 'FAILED',
      direction: 'UPLOAD',
      lease_id: result.items[0]!.lease_id,
      started_from: '2026-08-11T08:00:00+08:00',
      started_to: '2026-08-11T09:00:00+08:00',
    }).toString()
    const wrapper = mount(FileTransferAuditPanel, {
      props: { api: { listAdminFileTransferAudit }, queryString, user: admin },
    })
    await flushPromises()
    expect(listAdminFileTransferAudit).toHaveBeenCalledExactlyOnceWith({
      hospital_name: '脱敏%医院',
      operator_name: '实际发起人',
      status: 'FAILED',
      direction: 'UPLOAD',
      lease_id: result.items[0]!.lease_id,
      started_from: '2026-08-11T00:00:00.000Z',
      started_to: '2026-08-11T01:00:00.000Z',
      offset: 0,
      limit: 20,
    })
    expect(wrapper.text()).toContain('实际发起人')
    expect(wrapper.text()).toContain('失败')
    expect(wrapper.text()).toContain('TRANSFER_FAILED')
    await wrapper
      .get('[data-testid="file-transfer-audit-hospital"]')
      .setValue('未提交')
    expect(listAdminFileTransferAudit).toHaveBeenCalledOnce()
    wrapper.unmount()
  })

  it('guards invalid time bounds and clears filters back to the first page', async () => {
    const listAdminFileTransferAudit = vi.fn().mockResolvedValue(result)
    const wrapper = mount(FileTransferAuditPanel, {
      props: {
        api: { listAdminFileTransferAudit },
        queryString: 'view=files&status=FAILED&offset=20',
        user: admin,
      },
    })
    await flushPromises()
    await wrapper
      .get('[data-testid="file-transfer-audit-started-from"]')
      .setValue('2026-08-11T09:00')
    await wrapper
      .get('[data-testid="file-transfer-audit-started-to"]')
      .setValue('2026-08-11T08:00')
    await wrapper.get('form').trigger('submit')
    expect(wrapper.get('[role="alert"]').text()).toContain(
      '结束时间须晚于开始时间',
    )
    expect(wrapper.emitted('search')).toBeUndefined()
    await wrapper
      .get('[data-testid="file-transfer-audit-clear"]')
      .trigger('click')
    expect(String(wrapper.emitted('search')?.[0]?.[0])).toBe('view=files')
    wrapper.unmount()
  })

  it.each([0, 10])(
    'lets the user return to the first page when results shrink to %i',
    async (total) => {
      const listAdminFileTransferAudit = vi
        .fn()
        .mockResolvedValue({ ...result, items: [], total, offset: 40 })
      const wrapper = mount(FileTransferAuditPanel, {
        props: {
          api: { listAdminFileTransferAudit },
          queryString: 'view=files&status=FAILED&offset=40',
          user: admin,
        },
      })
      await flushPromises()
      expect(wrapper.text()).toContain(
        total ? '当前页没有文件传输记录' : '当前筛选条件没有匹配结果。',
      )
      await wrapper
        .get('[data-testid="file-transfer-audit-prev"]')
        .trigger('click')
      expect(String(wrapper.emitted('search')?.[0]?.[0])).toBe(
        'view=files&status=FAILED',
      )
      wrapper.unmount()
    },
  )

  it('clears previous data and ignores a late response when identity changes', async () => {
    let completeEarlier!: (value: AdminFileTransferAuditPage) => void
    const pending = new Promise<AdminFileTransferAuditPage>((resolve) => {
      completeEarlier = resolve
    })
    const listAdminFileTransferAudit = vi
      .fn()
      .mockReturnValueOnce(pending)
      .mockResolvedValue({ ...result, items: [], total: 0 })
    const wrapper = mount(FileTransferAuditPanel, {
      props: {
        api: { listAdminFileTransferAudit },
        queryString: 'view=files',
        user: admin,
      },
    })
    await wrapper.setProps({ user: { ...admin, id: 'another-admin' } })
    await flushPromises()
    expect(wrapper.text()).toContain('暂无文件传输记录')
    completeEarlier(result)
    await flushPromises()
    expect(wrapper.text()).not.toContain('实际发起人')
    await wrapper.setProps({
      user: { ...admin, id: 'another-admin', status: 'DISABLED' },
    })
    expect(wrapper.find('[data-testid="file-transfer-audit"]').exists()).toBe(
      false,
    )
    expect(listAdminFileTransferAudit).toHaveBeenCalledTimes(2)
    wrapper.unmount()
  })
})
