import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type {
  SnapshotApi,
  VmSnapshotOperation,
  VmSnapshots,
} from '@/api/snapshots'
import AssetSnapshotDialog from './AssetSnapshotDialog.vue'

const snapshot = {
  id: '54b61cdc-7799-45d7-be11-c58cfd5a0b7b',
  purpose: '升级客户端前',
  created_at: '2026-11-27T05:15:32Z',
}
const available: VmSnapshots = {
  can_operate: true,
  reason_code: null,
  snapshots: [snapshot],
  operations: [],
  active_operation_id: null,
}
let wrapper: VueWrapper
function button(label: string) {
  const found = wrapper.findAll('button').find((b) => b.text() === label)
  if (!found) throw new Error('Missing UI control: ' + label)
  return found
}
function open(api: SnapshotApi) {
  wrapper = mount(AssetSnapshotDialog, {
    attachTo: document.body,
    props: {
      api,
      assetId: 'asset-a',
      assetName: '测试桌面',
      vmId: 401,
      userId: 'admin-a',
    },
  })
  return flushPromises()
}
beforeEach(() => {
  // jsdom lacks native modal/top-layer rendering; the browser smoke tests that path.
  Object.defineProperty(HTMLDialogElement.prototype, 'showModal', {
    configurable: true,
    value(this: HTMLDialogElement) {
      this.open = true
    },
  })
  Object.defineProperty(HTMLDialogElement.prototype, 'close', {
    configurable: true,
    value(this: HTMLDialogElement) {
      this.open = false
    },
  })
})
afterEach(() => {
  wrapper?.unmount()
  sessionStorage.clear()
  vi.restoreAllMocks()
})

describe('Windows asset snapshots', () => {
  it('requires purpose; after a lost response the tab retries the original request, including after reopening', async () => {
    let current = available
    const create = vi
      .fn<NonNullable<SnapshotApi['createVmSnapshot']>>()
      .mockRejectedValueOnce(new Error('private-node.example'))
      .mockImplementationOnce(async (_id, input) => {
        const row: VmSnapshotOperation = {
          id: input.request_id,
          snapshot_id: input.request_id,
          action: 'CREATE',
          state: 'TRACKING',
          created_at: snapshot.created_at,
          finished_at: null,
          error_code: null,
        }
        current = {
          ...available,
          can_operate: false,
          reason_code: 'SNAPSHOT_IN_PROGRESS',
          active_operation_id: row.id,
          operations: [row],
        }
        return row
      })
    const api: SnapshotApi = {
      getVmSnapshots: vi.fn(async () => current),
      createVmSnapshot: create,
    }
    await open(api)
    await button('创建快照').trigger('click')
    expect(button('提交创建').attributes('disabled')).toBeDefined()
    await wrapper.get('input').setValue('  升级客户端前  ')
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    const key = create.mock.calls[0]![1].request_id
    expect(create).toHaveBeenCalledWith(
      'asset-a',
      { request_id: key, purpose: snapshot.purpose },
      expect.any(AbortSignal),
    )
    expect(wrapper.text()).toContain('待确认')
    expect(wrapper.text()).not.toContain('private-node')
    wrapper.unmount()
    await open(api)
    await button('刷新记录').trigger('click')
    await flushPromises()
    expect(create).toHaveBeenCalledTimes(1)
    await button('创建快照').trigger('click')
    await wrapper.get('input').setValue(snapshot.purpose)
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(create.mock.calls[1]![1].request_id).toBe(key)
    expect(wrapper.text()).toContain('执行中')
    expect(button('创建快照').attributes('disabled')).toBeDefined()
    expect(sessionStorage.length).toBe(0)
  })

  it('binds confirmation to the selected asset and snapshot, and clears it after cancel', async () => {
    const restore = vi
      .fn<NonNullable<SnapshotApi['restoreVmSnapshot']>>()
      .mockImplementation(async (_id, sid, input) => ({
        id: input.request_id,
        snapshot_id: sid,
        action: 'RESTORE',
        state: 'QUEUED',
        created_at: snapshot.created_at,
        finished_at: null,
        error_code: null,
      }))
    await open({
      getVmSnapshots: vi.fn(async () => available),
      restoreVmSnapshot: restore,
    })
    await button('恢复').trigger('click')
    expect(wrapper.get('form').text()).toContain('测试桌面 · VM 401')
    expect(wrapper.get('form').text()).toContain(snapshot.id)
    expect(wrapper.get('form').text()).toContain(snapshot.purpose)
    expect(wrapper.get('form').text()).toContain('覆盖')
    expect(wrapper.get('form').text()).toContain('VM 配置和磁盘')
    expect(wrapper.get('form').text()).toContain('中断，随后重新启动')
    await wrapper.get('form').trigger('submit')
    expect(restore).not.toHaveBeenCalled()
    await wrapper.get('input[type=checkbox]').setValue(true)
    await button('取消').trigger('click')
    await button('恢复').trigger('click')
    expect(button('确认恢复').attributes('disabled')).toBeDefined()
    await wrapper.get('input[type=checkbox]').setValue(true)
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(restore).toHaveBeenCalledOnce()
    expect(restore).toHaveBeenCalledWith(
      'asset-a',
      snapshot.id,
      { request_id: expect.any(String), confirmed: true },
      expect.any(AbortSignal),
    )
  })

  it('disables writes when eligibility is lost and displays an unknown task without exposing raw errors', async () => {
    const operation: VmSnapshotOperation = {
      id: 'op1',
      snapshot_id: snapshot.id,
      action: 'RESTORE',
      state: 'UNKNOWN',
      created_at: snapshot.created_at,
      finished_at: null,
      error_code: 'private provider response',
    }
    const get = vi
      .fn()
      .mockResolvedValueOnce(available)
      .mockResolvedValue({
        ...available,
        can_operate: false,
        active_operation_id: operation.id,
        reason_code: 'SNAPSHOT_DEDICATED_REQUIRED',
        operations: [operation],
      })
    const restore = vi.fn()
    await open({ getVmSnapshots: get, restoreVmSnapshot: restore })
    await button('恢复').trigger('click')
    await wrapper.get('input[type=checkbox]').setValue(true)
    await button('刷新记录').trigger('click')
    await flushPromises()
    expect(button('确认恢复').attributes('disabled')).toBeDefined()
    expect(wrapper.text()).toContain('独占')
    expect(wrapper.text()).toContain('结果待核实')
    expect(wrapper.text()).not.toContain('private provider')
    await wrapper.get('form').trigger('submit')
    expect(restore).not.toHaveBeenCalled()
  })
})
