import { flushPromises, mount } from '@vue/test-utils'
import { describe, expect, it, vi } from 'vitest'

import type { AdminFileTransferAuditPage } from '@/api/admin'
import { ApiError } from '@/api/platform'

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
const boundedFilters = new URLSearchParams({
  view: 'files',
  hospital_name: '脱敏%医院',
  operator_name: '实际发起人',
  direction: 'UPLOAD',
  status: 'FAILED',
  started_from: '2026-08-11T08:00:00+08:00',
  started_to: '2026-08-12T08:00:00+08:00',
  offset: '20',
}).toString()
const exportButton = '[data-testid="file-transfer-audit-export"]'

describe('FileTransferAuditPanel', () => {
  it('distinguishes observed bytes, empty data and uncertain legacy counts', async () => {
    const items = [
      { byte_count: 16387, reason_code: 'TRANSFER_COMPLETED' },
      { byte_count: 0, reason_code: 'TRANSFER_ZERO_BYTES' },
      { byte_count: null, reason_code: 'TRANSFER_NO_BLOB' },
      { byte_count: 0, reason_code: 'TRANSFER_COMPLETED' },
    ].map((evidence, index) => ({
      ...result.items[0], id: `example-${index}`, status: 'COMPLETED', ...evidence,
    }))
    const wrapper = mount(FileTransferAuditPanel, {
      props: {
        api: { listAdminFileTransferAudit: vi.fn().mockResolvedValue({ ...result, items, total: 4 }) },
        queryString: '', user: admin,
      },
    })
    await flushPromises()
    const rows = wrapper.findAll('tbody tr')
    expect(rows[0]!.text()).toContain('16,387 字节')
    expect(rows[1]!.text()).toContain('0 字节')
    expect(rows[2]!.text()).toContain('未观察到文件数据块')
    expect(rows[3]!.text()).toContain('字节数未确认')
    expect(wrapper.text()).toContain('协议结束不代表文件已保存')
    expect(wrapper.find('.audit-success').exists()).toBe(false)
    wrapper.unmount()
  })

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
    expect(wrapper.text()).toContain('文件传输失败')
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

  it('downloads the complete applied filter once without draft edits or pagination', async () => {
    let finishExport!: (blob: Blob) => void
    const exportAdminFileTransferAudit = vi.fn(
      () => new Promise<Blob>((resolve) => { finishExport = resolve }),
    )
    const createObjectURL = vi.fn(() => 'blob:local-audit-test')
    const revokeObjectURL = vi.fn()
    const anchorClick = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (
      this: HTMLAnchorElement,
    ) {
      expect(this.href).toBe('blob:local-audit-test')
      expect(this.download).toBe('file-transfer-audit.csv')
      expect(this.isConnected).toBe(true)
    })
    vi.stubGlobal('URL', class extends URL {
      static createObjectURL = createObjectURL
      static revokeObjectURL = revokeObjectURL
    })
    const wrapper = mount(FileTransferAuditPanel, {
      props: {
        api: {
          listAdminFileTransferAudit: vi.fn().mockResolvedValue({ ...result, offset: 20, total: 41 }),
          exportAdminFileTransferAudit,
        },
        queryString: boundedFilters,
        user: admin,
      },
    })
    try {
      await flushPromises()
      await wrapper.get('[data-testid="file-transfer-audit-hospital"]').setValue('未提交')
      const button = wrapper.get(exportButton)
      await button.trigger('click')
      expect(button.attributes('disabled')).toBeDefined()
      await button.trigger('click')
      expect(exportAdminFileTransferAudit).toHaveBeenCalledExactlyOnceWith({
        hospital_name: '脱敏%医院',
        operator_name: '实际发起人',
        direction: 'UPLOAD',
        status: 'FAILED',
        started_from: '2026-08-11T00:00:00.000Z',
        started_to: '2026-08-12T00:00:00.000Z',
        lease_id: undefined,
      }, expect.any(AbortSignal))
      vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
      const csv = new Blob(['\uFEFF开始时间（UTC）,方向,结果,字节数,租约编号\r\n'], { type: 'text/csv' })
      finishExport(csv)
      await Promise.resolve()
      expect(createObjectURL).toHaveBeenCalledExactlyOnceWith(csv)
      expect(anchorClick).toHaveBeenCalledOnce()
      expect(document.querySelector('a[download="file-transfer-audit.csv"]')).toBeNull()
      await vi.advanceTimersByTimeAsync(1000)
      expect(revokeObjectURL).toHaveBeenCalledExactlyOnceWith('blob:local-audit-test')
    } finally {
      wrapper.unmount()
      vi.useRealTimers()
      vi.unstubAllGlobals()
      anchorClick.mockRestore()
    }
  })

  it('requires an applied bounded time range and reports over-limit errors without raw details', async () => {
    const exportAdminFileTransferAudit = vi.fn().mockRejectedValue(
      new ApiError(422, 'AUDIT_EXPORT_TOO_MANY_ROWS', 'unexposed-provider-payload'),
    )
    const wrapper = mount(FileTransferAuditPanel, {
      props: {
        api: { listAdminFileTransferAudit: vi.fn().mockResolvedValue(result), exportAdminFileTransferAudit },
        queryString: 'view=files',
        user: admin,
      },
    })
    await flushPromises()
    expect(wrapper.get(exportButton).attributes('disabled')).toBeDefined()
    expect(wrapper.text()).toContain('时间范围最多 31 天')
    expect(exportAdminFileTransferAudit).not.toHaveBeenCalled()

    await wrapper.setProps({ queryString: 'view=files&started_from=2026-08-01T00%3A00%3A00Z&started_to=2026-09-02T00%3A00%3A00Z' })
    await flushPromises()
    expect(wrapper.get(exportButton).attributes('disabled')).toBeDefined()

    await wrapper.setProps({ queryString: boundedFilters })
    await flushPromises()
    await wrapper.get(exportButton).trigger('click')
    await flushPromises()
    expect(wrapper.get('[role="alert"]').text()).toContain('最多可导出 5,000 条记录')
    expect(wrapper.text()).not.toContain('unexposed-provider-payload')
    expect(wrapper.get(exportButton).attributes('disabled')).toBeUndefined()
    wrapper.unmount()
  })

  it.each(['route', 'identity', 'unmount'])('ignores a late CSV after %s changes', async (change) => {
    let finishExport!: (blob: Blob) => void
    let signal: AbortSignal | undefined
    const exportAdminFileTransferAudit = vi.fn((_query, abort: AbortSignal) => {
      signal = abort
      return new Promise<Blob>((resolve) => { finishExport = resolve })
    })
    const createObjectURL = vi.fn()
    vi.stubGlobal('URL', class extends URL { static createObjectURL = createObjectURL })
    const wrapper = mount(FileTransferAuditPanel, {
      props: {
        api: { listAdminFileTransferAudit: vi.fn().mockResolvedValue(result), exportAdminFileTransferAudit },
        queryString: boundedFilters,
        user: admin,
      },
    })
    try {
      await flushPromises()
      await wrapper.get(exportButton).trigger('click')
      if (change === 'route') await wrapper.setProps({ queryString: boundedFilters + '&x=1' })
      else if (change === 'identity') await wrapper.setProps({ user: { ...admin, id: 'different-admin' } })
      else wrapper.unmount()
      expect(signal?.aborted).toBe(true)
      finishExport(new Blob())
      await flushPromises()
      expect(createObjectURL).not.toHaveBeenCalled()
    } finally {
      if (change !== 'unmount') wrapper.unmount()
      vi.unstubAllGlobals()
    }
  })
})
