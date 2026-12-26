import { flushPromises, mount } from '@vue/test-utils'
import { durationFixture } from './settingsTestFixture'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { nextTick } from 'vue'

import {
  ApiError,
  type PlatformApi,
  type RemoteEnvironment,
  type WorkspaceLease,
} from '@/api/platform'

import WorkspaceRequestModal from './WorkspaceRequestModal.vue'
import MySessions from './MySessions.vue'
import { desktopTabFixture, mockDesktopTab } from '@/desktopTabTestFixture'
import { clearWorkspaceState } from '@/workspaceFlow'

const userId = 'operator-redacted'
const leaseId = '1045cdaf-adc2-4b16-8943-de75330e08a1'

const environment: RemoteEnvironment = {
  id: 'environment-redacted-1',
  name: '脱敏生产环境',
  environment_type: 'PRODUCTION',
  vpn_vendor: '脱敏厂商',
  vpn_auth_type: '人工认证',
  workspace_policy: 'DEDICATED',
  status: 'ENABLED',
  instructions: null,
}

const pendingLaunch = {
  lease_id: leaseId,
  workspace_instance_id: 'workspace-redacted-1',
  launch_reference: 'synthetic-launch-reference',
  status: 'PENDING',
  expires_at: '2026-08-11T01:05:00Z',
}

function apiWith(overrides: Partial<PlatformApi> = {}): PlatformApi {
  return {
    getCurrentUser: vi.fn(),
    getWorkspaceDurationPolicy: vi.fn().mockResolvedValue(durationFixture()),
    logout: vi.fn(),
    loginLocal: vi.fn(),
    changePassword: vi.fn(),
    listHospitals: vi.fn(),
    getHospital: vi.fn(),
    listSyncRuns: vi.fn(),
    listSyncErrors: vi.fn(),
    triggerSync: vi.fn(),
    getProxmoxRefreshStatus: vi.fn(),
    listLocalUsers: vi.fn(),
    createLocalUser: vi.fn(),
    updateLocalUser: vi.fn(),
    resetLocalUserPassword: vi.fn(),
    unlockLocalUser: vi.fn(),
    createRemoteEnvironment: vi.fn(),
    updateRemoteEnvironment: vi.fn(),
    listWorkspaceInstances: vi.fn().mockResolvedValue([]),
    acquireLease: vi.fn().mockResolvedValue({
      id: leaseId,
      workspace_instance_id: 'workspace-redacted-1',
      remote_environment_id: environment.id,
      user_id: userId,
      status: 'LEASED',
      reason: '处理脱敏报修',
      ticket_no: null,
      started_at: '2026-08-11T01:00:00Z',
      expected_end_at: '2026-08-11T05:00:00Z',
      last_activity_at: null,
      released_at: null,
      release_reason: null,
      version: 1,
    }),
    listMyLeases: vi.fn(),
    renewLease: vi.fn(),
    disconnectLease: vi.fn(),
    releaseLease: vi.fn(),
    launchLease: vi.fn().mockResolvedValue({
      lease_id: leaseId,
      workspace_instance_id: 'workspace-redacted-1',
      launch_reference: 'opaque-launch-reference',
      status: 'PENDING',
      expires_at: '2026-08-11T01:05:00Z',
    }),
    redeemBrowserLaunch: vi.fn().mockResolvedValue(undefined),
    reconnectBrowserSession: vi.fn(),
    openBrowserHandoff: vi.fn(),
    ...overrides,
  }
}

describe('WorkspaceRequestModal', () => {
  beforeEach(mockDesktopTab)
  afterEach(() => {
    clearWorkspaceState()
    window.history.replaceState({}, '', '/')
    vi.unstubAllGlobals()
  })

  it('reuses a confirmed lease after its first tab closes and rotates only a confirmed expired launch key', async () => {
    let completeLaunch!: (value: typeof pendingLaunch) => void
    const launch = vi.fn()
      .mockImplementationOnce(() => new Promise((resolve) => { completeLaunch = resolve }))
      .mockRejectedValueOnce(new ApiError(409, 'GUACAMOLE_LAUNCH_EXPIRED', 'Expired launch'))
      .mockResolvedValueOnce(pendingLaunch)
    const tab = desktopTabFixture()
    vi.stubGlobal('open', vi.fn(() => desktopTabFixture()).mockReturnValueOnce(tab))
    const api = apiWith({ launchLease: launch })
    const wrapper = mount(WorkspaceRequestModal, { props: { api, environment, userId } })
    await flushPromises()
    await wrapper.get('textarea').setValue('验证租约在标签页提前关闭后保留')
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(launch).toHaveBeenCalledOnce()
    tab.closed = true
    completeLaunch(pendingLaunch)
    await flushPromises()
    expect(api.redeemBrowserLaunch).not.toHaveBeenCalled()

    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(launch).toHaveBeenCalledTimes(2)
    expect(launch.mock.calls[1]?.[1]).toBe(launch.mock.calls[0]?.[1])
    expect(api.redeemBrowserLaunch).not.toHaveBeenCalled()

    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(launch).toHaveBeenCalledTimes(3)
    expect(launch.mock.calls[2]?.[1]).not.toBe(launch.mock.calls[1]?.[1])
    expect(api.acquireLease).toHaveBeenCalledOnce()
    expect(api.redeemBrowserLaunch).toHaveBeenCalledOnce()
    wrapper.unmount()
  })

  it('waits for a detached request to settle before a new view can issue another browser handoff', async () => {
    let finishRedeem!: () => void
    const redeem = vi.fn(() => new Promise<void>((resolve) => { finishRedeem = resolve }))
    const oldTab = desktopTabFixture()
    const open = vi.fn(() => desktopTabFixture()).mockReturnValueOnce(oldTab)
    vi.stubGlobal('open', open)
    const firstApi = apiWith({ redeemBrowserLaunch: redeem })
    const request = mount(WorkspaceRequestModal, { props: { api: firstApi, environment, userId } })
    await flushPromises()
    await request.get('textarea').setValue('验证跨视图连接衔接')
    await request.get('form').trigger('submit')
    await flushPromises()
    expect(redeem).toHaveBeenCalledOnce()
    request.unmount()
    expect(oldTab.close).toHaveBeenCalledOnce()

    const acquired = await vi.mocked(firstApi.acquireLease).mock.results[0]?.value
    const nextApi = apiWith({ listMyLeases: vi.fn().mockResolvedValue({
      items: [{ ...acquired, status: 'DISCONNECTED' }], offset: 0, limit: 20, total: 1,
    }) })
    const sessions = mount(MySessions, { props: { api: nextApi, user: { id: userId, role: 'OPERATOR', status: 'ACTIVE', name: '示例运维' } } })
    await flushPromises()
    const reconnect = () => sessions.findAll('button').find((item) => item.text() === '重连')!
    await reconnect().trigger('click')
    expect(open).toHaveBeenCalledOnce()
    expect(nextApi.launchLease).not.toHaveBeenCalled()
    expect(sessions.text()).toContain('上一次远程桌面连接仍在处理')
    expect(sessions.text()).not.toContain('在本页打开')

    finishRedeem()
    await flushPromises()
    expect(firstApi.openBrowserHandoff).not.toHaveBeenCalled()
    await reconnect().trigger('click')
    await flushPromises()
    expect(nextApi.launchLease).toHaveBeenCalledOnce()
    expect(nextApi.openBrowserHandoff).toHaveBeenCalledOnce()
    sessions.unmount()
  })

  it('waits for an explicit new-tab retry after blocking the original popup', async () => {
    const api = apiWith()
    const tab = desktopTabFixture()
    const open = vi.fn().mockReturnValueOnce(null).mockReturnValueOnce(tab)
    vi.stubGlobal('open', open)
    const wrapper = mount(WorkspaceRequestModal, { props: { api, environment, userId } })
    await flushPromises()
    await wrapper.get('form').trigger('submit')
    expect(open).not.toHaveBeenCalled()

    await wrapper.get('textarea').setValue('验证被拦截后的接续')
    await wrapper.get('form').trigger('submit')
    expect(open).toHaveBeenCalledOnce()
    expect(api.acquireLease).not.toHaveBeenCalled()
    expect(api.launchLease).not.toHaveBeenCalled()
    expect(api.openBrowserHandoff).not.toHaveBeenCalled()
    expect(wrapper.text()).toContain('在本页打开')

    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(open).toHaveBeenCalledTimes(2)
    expect(open.mock.invocationCallOrder[1]).toBeLessThan(vi.mocked(api.acquireLease).mock.invocationCallOrder[0]!)
    expect(api.acquireLease).toHaveBeenCalledOnce()
    expect(api.redeemBrowserLaunch).toHaveBeenCalledOnce()
    expect(api.openBrowserHandoff).toHaveBeenCalledOnce()
    wrapper.unmount()
  })
  it('uses the server choices and request default, and blocks until the policy is known', async () => {
    const api = apiWith({getWorkspaceDurationPolicy:vi.fn().mockRejectedValueOnce(new Error()).mockResolvedValue({
      options_minutes:[15,90],default_request_minutes:90,default_renew_minutes:15,max_minutes:180,revision:2,
    })})
    const wrapper=mount(WorkspaceRequestModal,{props:{api,environment,userId}})
    await flushPromises()
    expect(wrapper.get('button[type="submit"]').attributes('disabled')).toBeDefined()
    await wrapper.findAll('button').find(button=>button.text()==='重试')!.trigger('click')
    await flushPromises()
    const select=wrapper.get<HTMLSelectElement>('select')
    expect(select.element.value).toBe('90')
    expect(select.findAll('option').map(option=>option.attributes('value'))).toEqual(['15','90'])
    await wrapper.get('textarea').setValue('测试申请变更后的策略')
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(vi.mocked(api.acquireLease).mock.calls[0][1].duration_minutes).toBe(90)
    wrapper.unmount()
  })

  it('identifies the hospital, workspace, and production environment before a request', () => {
    const wrapper = mount(WorkspaceRequestModal, {
      props: {
        api: apiWith(),
        environment: { ...environment, name: '示例生产环境', environment_type: 'PRODUCTION' },
        hospitalName: '示例医院',
        userId,
      },
    })
    const dialog = wrapper.get('[role="dialog"]')
    expect(dialog.attributes('aria-labelledby')).toBe('workspace-request-hospital workspace-request-title')
    expect(dialog.get('#workspace-request-hospital').text()).toBe('示例医院')
    expect(dialog.get('#workspace-request-title').text()).toBe('示例生产环境')
    expect(dialog.get('[data-environment-type="PRODUCTION"]').text()).toBe('生产环境')
    expect(dialog.get('[role="note"]').text()).toContain('这是生产环境')
    wrapper.unmount()
  })

  it('associates a missing reason with its field before opening a desktop tab', async () => {
    const api = apiWith()
    const wrapper = mount(WorkspaceRequestModal, { attachTo: document.body, props: { api, environment, userId } })
    await flushPromises()

    const reason = wrapper.get('textarea')
    await reason.setValue('   ')
    await wrapper.get('form').trigger('submit.prevent')
    await flushPromises()

    expect(reason.attributes('aria-invalid')).toBe('true')
    expect(wrapper.get(`#${reason.attributes('aria-describedby')}`).text()).toBe('请填写使用原因。')
    expect(document.activeElement).toBe(reason.element)
    expect(api.acquireLease).not.toHaveBeenCalled()
    expect(window.open).not.toHaveBeenCalled()
    await reason.setValue('脱敏报修')
    expect(reason.attributes('aria-invalid')).toBeUndefined()
    wrapper.unmount()
  })

  it('rejects pasted control characters before a handoff but accepts Chinese and newlines', async () => {
    const api = apiWith()
    const wrapper = mount(WorkspaceRequestModal, { props: { api, environment, userId } })
    await flushPromises()
    const reason = wrapper.get('textarea')
    const ticket = wrapper.get('input[maxlength="128"]')
    await reason.setValue('检查\u0000环境')
    await wrapper.get('form').trigger('submit.prevent')
    expect(reason.attributes('aria-invalid')).toBe('true')
    await reason.setValue('检查「设备」\n二次确认')
    await ticket.setValue('编号\u0085A')
    await wrapper.get('form').trigger('submit.prevent')
    expect(ticket.attributes('aria-invalid')).toBe('true')
    expect(api.acquireLease).not.toHaveBeenCalled()
    expect(window.open).not.toHaveBeenCalled()
    await ticket.setValue('编号-A')
    await wrapper.get('form').trigger('submit.prevent')
    expect(api.acquireLease).toHaveBeenCalledWith(environment.id, expect.objectContaining({
      reason: '检查「设备」\n二次确认', ticket_no: '编号-A',
    }))
    wrapper.unmount()
  })

  it('associates an allowlisted validation failure without displaying raw server details', async () => {
    const api = apiWith({
      acquireLease: vi.fn().mockRejectedValue(new ApiError(422, 'VALIDATION_ERROR', 'private-validation-detail', [
        { loc: ['body', 'ticket_no'], msg: 'private-validation-message' },
      ])),
    })
    const wrapper = mount(WorkspaceRequestModal, { attachTo: document.body, props: { api, environment, userId } })
    await flushPromises()
    await wrapper.get('textarea').setValue('脱敏报修')
    await wrapper.get('form').trigger('submit.prevent')
    await flushPromises()

    const ticket = wrapper.get('input[maxlength="128"]')
    expect(ticket.attributes('aria-invalid')).toBe('true')
    expect(wrapper.get(`#${ticket.attributes('aria-describedby')}`).text()).toBe('请核对工单号，最多填写 128 字。')
    expect(document.activeElement).toBe(ticket.element)
    expect(wrapper.text()).not.toContain('private-validation')
    expect(api.launchLease).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('reuses its idempotency keys and completes the product handoff', async () => {
    const api = apiWith()
    const wrapper = mount(WorkspaceRequestModal, {
      props: { api, environment, userId },
    })

    expect(wrapper.get('.request-progress').text()).toContain('填写申请')
    expect(wrapper.get('.request-progress').text()).toContain('取得租约')
    expect(wrapper.get('.request-progress').text()).toContain('连接远程桌面')
    expect(wrapper.get('.request-progress').text()).toContain('完成或恢复')
    expect(wrapper.get('.request-progress [aria-current="step"]').text()).toContain('填写申请')
    expect(wrapper.find('.request-progress .done').exists()).toBe(false)
    await flushPromises()
    const duration = wrapper.get<HTMLSelectElement>('select')
    expect(duration.findAll('option').map((option) => option.attributes('value'))).toEqual([
      '30', '60', '120', '240', '480',
    ])
    expect(duration.element.value).toBe('240')

    await wrapper.get('textarea').setValue('处理脱敏报修')
    await wrapper.get('form').trigger('submit.prevent')
    await flushPromises()

    expect(api.acquireLease).toHaveBeenCalledOnce()
    expect(api.launchLease).toHaveBeenCalledOnce()
    expect(api.redeemBrowserLaunch).toHaveBeenCalledWith(
      'opaque-launch-reference',
      expect.stringMatching(
        /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i,
      ),
    )
    expect(vi.mocked(api.redeemBrowserLaunch).mock.calls[0]?.[1]).toBe(
      vi.mocked(api.launchLease).mock.calls[0]?.[1],
    )
    expect(api.openBrowserHandoff).toHaveBeenCalledOnce()
    expect(wrapper.emitted('acquired')).toHaveLength(1)
    expect(
      JSON.stringify(vi.mocked(api.acquireLease).mock.calls[0][1]),
    ).not.toContain('opaque-launch-reference')
  })

  it('follows the one reserved wake application without launching or acquiring twice', async () => {
    const api = apiWith({ acquireLease: vi.fn().mockResolvedValue({
      request_id: leaseId, remote_environment_id: environment.id, state: 'STARTING',
    }) })
    const wrapper = mount(WorkspaceRequestModal, { props: { api, environment, userId } })
    await flushPromises()
    await wrapper.get('textarea').setValue('合成冷启动验收')
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(window.location.pathname).toBe('/sessions')
    expect(api.acquireLease).toHaveBeenCalledOnce()
    expect(api.launchLease).not.toHaveBeenCalled()
    expect(wrapper.emitted('acquired')).toBeUndefined()
    wrapper.unmount()
  })
  it('follows queue progress in the modal and rechecks a cancellation race without creating a new lease', async () => {
    const queued = {
      request_id: leaseId, remote_environment_id: environment.id, state: 'STARTING',
      stage: 'QUEUED', reason: 'MEMORY', ahead: 1, cancellable: true,
    }
    const api = apiWith({
      acquireLease: vi.fn().mockResolvedValue(queued),
      cancelWakeRequest: vi.fn().mockRejectedValue(new ApiError(409, 'POWER_QUEUE_CONFLICT', 'raw-error')),
      listMyLeases: vi.fn().mockResolvedValue({
        items: [], offset: 0, limit: 20, total: 0,
        wake_requests: [{ ...queued, stage: 'WAIT_RDP', cancellable: false }],
      }),
    })
    const wrapper = mount(WorkspaceRequestModal, { props: { api, environment, userId } })
    await flushPromises()
    await wrapper.get('textarea').setValue('合成排队验收')
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(wrapper.text()).toContain('当前可用内存不足')
    expect(wrapper.text()).toContain('前方还有 1 个申请')
    expect(wrapper.find('form').exists()).toBe(false)
    await wrapper.get('.wake-status button').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('正在等待远程桌面就绪')
    expect(wrapper.find('.wake-status button').exists()).toBe(false)
    expect(wrapper.text()).not.toContain('raw-error')
    expect(api.acquireLease).toHaveBeenCalledOnce()
    expect(api.launchLease).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('shows only safe network progress, retrying a failed reservation only on an explicit new submission', async () => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    try {
      const pending = {
        request_id: leaseId, remote_environment_id: environment.id, state: 'STARTING',
        stage: 'WAIT_AGENT', network_reason: 'AGENT_UNAVAILABLE',
      }
      const page = (fields: object) => ({
        items: [], offset: 0, limit: 20, total: 0, wake_requests: [{ ...pending, ...fields }],
      })
      const api = apiWith({
        acquireLease: vi.fn().mockResolvedValue(pending),
        listMyLeases: vi.fn()
          .mockResolvedValueOnce(page({ stage: 'WAIT_DHCP', network_reason: 'DHCP_PENDING' }))
          .mockResolvedValueOnce(page({ stage: 'WAIT_RDP', switched: true }))
          .mockResolvedValueOnce(page({ state: 'FAILED', network_reason: 'unsafe:192.0.2.12' })),
      })
      const wrapper = mount(WorkspaceRequestModal, { props: { api, environment, userId } })
      await flushPromises()
      await wrapper.get('textarea').setValue('合成网络等待')
      await wrapper.get('form').trigger('submit')
      await flushPromises()
      expect(wrapper.text()).toContain('等待 Windows 网络服务响应')
      await vi.advanceTimersByTimeAsync(5000)
      expect(wrapper.text()).toContain('等待网络地址分配')
      await vi.advanceTimersByTimeAsync(5000)
      expect(wrapper.text()).toContain('已改用当前环境的另一台资产')
      await vi.advanceTimersByTimeAsync(5000)
      expect(wrapper.text()).not.toContain('192.0.2.12')
      expect(wrapper.text()).not.toContain('申请已提交')
      expect(wrapper.text()).toContain('网络未通过核对')
      await wrapper.get('[data-testid="network-retry"]').trigger('click')
      expect(api.acquireLease).toHaveBeenCalledOnce()
      await wrapper.get('form').trigger('submit')
      await flushPromises()
      const attempts = vi.mocked(api.acquireLease).mock.calls
      expect(attempts).toHaveLength(2)
      expect(attempts[1][1].idempotency_key).not.toBe(attempts[0][1].idempotency_key)
      expect(api.launchLease).not.toHaveBeenCalled()
      wrapper.unmount()
    } finally {
      vi.useRealTimers()
    }
  })

  it('closes the request modal after the browser handoff succeeds', async () => {
    const api = apiWith()
    const wrapper = mount(WorkspaceRequestModal, {
      props: { api, environment, userId },
    })

    await wrapper.get('textarea').setValue('处理脱敏报修')
    await wrapper.get('form').trigger('submit.prevent')
    await flushPromises()

    expect(api.openBrowserHandoff).toHaveBeenCalledOnce()
    expect(wrapper.emitted('close')).toHaveLength(1)
  })

  it('keeps a stable error without claiming success when the environment is busy', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined)
    vi.stubGlobal('navigator', { clipboard: { writeText } })
    const api = apiWith({
      acquireLease: vi
        .fn()
        .mockRejectedValue(new ApiError(409, 'WORKSPACE_BUSY', 'private-message', {
          detail: 'private-error-details',
        })),
    })
    const wrapper = mount(WorkspaceRequestModal, {
      props: { api, environment, userId },
    })
    await wrapper.get('textarea').setValue('private-reason')
    await wrapper.get('input').setValue('private-ticket')
    await wrapper.get('form').trigger('submit.prevent')
    await flushPromises()

    expect(wrapper.text()).toContain('远程环境当前已被占用')
    expect(wrapper.text()).toContain('申请未通过，尚无已确认的租约编号')
    expect(wrapper.get('.support-diagnostics').attributes('open')).toBeUndefined()
    expect(wrapper.get('.support-diagnostics').text()).toContain('WORKSPACE_BUSY')
    expect(wrapper.find('[data-testid="lease-support-reference"]').exists()).toBe(false)
    await wrapper.get('[data-testid="copy-workspace-report"]').trigger('click')
    const [report] = writeText.mock.calls[0] as [string]
    expect(report.split('\n')).toEqual([
      '操作阶段：申请工作空间',
      expect.stringMatching(/^时间（UTC）：\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$/),
      '处理状态：请求已拒绝',
      '错误码：WORKSPACE_BUSY',
    ])
    expect(report).not.toMatch(/private-|租约编号|environment-redacted|operator-redacted/)
    expect(report).not.toContain(vi.mocked(api.acquireLease).mock.calls[0][1].idempotency_key)
    expect(wrapper.emitted('busy')).toEqual([[environment.id]])
    expect(wrapper.get('button[type="submit"]').attributes('disabled')).toBeDefined()
    await wrapper.get('form').trigger('submit.prevent')
    expect(api.acquireLease).toHaveBeenCalledOnce()
    expect(api.launchLease).not.toHaveBeenCalled()
    expect(api.openBrowserHandoff).not.toHaveBeenCalled()
  })

  it('shows status confirmation, disables repeats, and retries with the same acquire key', async () => {
    let resolveRetry: ((lease: WorkspaceLease) => void) | undefined
    const retryResult = new Promise<WorkspaceLease>((resolve) => {
      resolveRetry = resolve
    })
    const api = apiWith({
      acquireLease: vi
        .fn()
        .mockRejectedValueOnce(
          new ApiError(409, 'VM_EXTERNAL_STATUS_UNSAFE', 'unsafe'),
        )
        .mockReturnValueOnce(retryResult),
    })
    const wrapper = mount(WorkspaceRequestModal, {
      props: { api, environment, userId },
    })

    await wrapper.get('textarea').setValue('处理脱敏报修')
    await wrapper.get('form').trigger('submit.prevent')
    await flushPromises()
    expect(wrapper.get('[role="alert"]').text()).toContain('外部状态')

    const retrySubmit = wrapper.get('form').trigger('submit.prevent')
    await nextTick()
    expect(wrapper.get('[data-testid="workspace-request-status"]').text()).toBe(
      '正在确认工作空间状态',
    )
    expect(
      wrapper.get('button[type="submit"]').attributes('disabled'),
    ).toBeDefined()
    expect(vi.mocked(api.acquireLease)).toHaveBeenCalledTimes(2)
    expect(vi.mocked(api.acquireLease).mock.calls[0]?.[1].idempotency_key).toBe(
      vi.mocked(api.acquireLease).mock.calls[1]?.[1].idempotency_key,
    )

    resolveRetry?.({
      id: leaseId,
      workspace_instance_id: 'workspace-redacted-1',
      remote_environment_id: environment.id,
      user_id: userId,
      status: 'LEASED',
      reason: '处理脱敏报修',
      ticket_no: null,
      started_at: '2026-08-11T01:00:00Z',
      expected_end_at: '2026-08-11T05:00:00Z',
      last_activity_at: null,
      released_at: null,
      release_reason: null,
      version: 1,
    })
    await retrySubmit
  })

  it('offers a sessions handoff after a lease is acquired but connection fails', async () => {
    const api = apiWith({
      launchLease: vi.fn().mockRejectedValue(new Error('transient handoff')),
    })
    const wrapper = mount(WorkspaceRequestModal, {
      props: { api, environment, userId },
    })
    await wrapper.get('textarea').setValue('处理脱敏报修')
    await wrapper.get('form').trigger('submit.prevent')
    await flushPromises()

    await wrapper
      .findAll('button')
      .find((button) => button.text() === '前往我的会话')!
      .trigger('click')
    expect(window.location.pathname).toBe('/sessions')
    expect(wrapper.emitted('close')).toHaveLength(1)
  })

  it('requires a second confirmation before releasing a failed connection lease', async () => {
    let resolveRelease: ((value: WorkspaceLease) => void) | undefined
    const releaseLease = vi.fn().mockImplementation(
      () =>
        new Promise<WorkspaceLease>((resolve) => {
          resolveRelease = resolve
        }),
    )
    const api = apiWith({
      launchLease: vi.fn().mockRejectedValue(new Error('transient handoff')),
      releaseLease,
    })
    const wrapper = mount(WorkspaceRequestModal, {
      attachTo: document.body,
      props: { api, environment, userId, hospitalName: '脱敏医院' },
    })
    await wrapper.get('textarea').setValue('处理脱敏报修')
    await wrapper.get('form').trigger('submit.prevent')
    await flushPromises()

    expect(
      wrapper.get('[data-testid="workspace-request-status"]').text(),
    ).toContain('租约已保留')
    expect(
      wrapper.get('.request-progress li:nth-child(4)').classes(),
    ).toContain('active')
    expect(wrapper.findAll('.request-progress .done')).toHaveLength(3)
    expect(
      wrapper.find('[data-testid="workspace-release-trigger"]').exists(),
    ).toBe(true)
    const trigger = wrapper.get<HTMLButtonElement>('[data-testid="workspace-release-trigger"]')
    trigger.element.focus()
    await trigger.trigger('click')
    const confirmation = wrapper.get('[role="alertdialog"]')
    expect(confirmation.get('.confirmation-target').text()).toContain('脱敏医院 · 脱敏生产环境')
    expect(confirmation.get('.confirmation-production-warning').text()).toContain('这是生产环境')
    expect(wrapper.get('form').attributes('inert')).toBeDefined()
    expect(confirmation.get('[data-testid="workspace-release-confirm"]').classes()).toContain('primary-button')
    expect(
      wrapper.find('[data-testid="workspace-release-confirm"]').exists(),
    ).toBe(true)
    expect(releaseLease).not.toHaveBeenCalled()

    await wrapper
      .get('[data-testid="workspace-release-cancel"]')
      .trigger('click')
    expect(
      wrapper.find('[data-testid="workspace-release-confirm"]').exists(),
    ).toBe(false)
    expect(document.activeElement).toBe(trigger.element)
    await wrapper
      .get('[data-testid="workspace-release-trigger"]')
      .trigger('click')
    await wrapper
      .get('[data-testid="workspace-release-confirm"]')
      .trigger('click')
    await nextTick()

    expect(releaseLease).toHaveBeenCalledOnce()
    expect(
      wrapper.get('[data-testid="workspace-request-status"]').text(),
    ).toContain('正在释放已取得租约')
    expect(
      wrapper.get('[data-testid="workspace-request-status"]').text(),
    ).not.toContain('正在连接远程桌面')
    expect(
      wrapper.get('button[aria-label="关闭"]').attributes('disabled'),
    ).toBeDefined()

    resolveRelease?.({
      id: leaseId,
      workspace_instance_id: 'workspace-redacted-1',
      remote_environment_id: environment.id,
      user_id: userId,
      status: 'RELEASED',
      reason: '处理脱敏报修',
      ticket_no: null,
      started_at: '2026-08-11T01:00:00Z',
      expected_end_at: '2026-08-11T05:00:00Z',
      last_activity_at: null,
      released_at: '2026-08-11T01:05:00Z',
      release_reason: null,
      version: 2,
    })
    await flushPromises()
    expect(wrapper.emitted('released')).toHaveLength(1)
    expect(wrapper.emitted('close')).toHaveLength(1)
    wrapper.unmount()
  })

  it('reports an uncertain acquisition without a lease number or raw diagnostics', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined)
    vi.stubGlobal('navigator', { clipboard: { writeText } })
    const api = apiWith({
      acquireLease: vi.fn().mockRejectedValue(
        new ApiError(503, 'UNTRUSTED_CODE', 'raw-acquisition-details'),
      ),
    })
    const wrapper = mount(WorkspaceRequestModal, {
      props: { api, environment, userId },
    })
    await wrapper.get('textarea').setValue('脱敏验证')
    await wrapper.get('form').trigger('submit.prevent')
    await flushPromises()

    expect(wrapper.text()).toContain('是否取得租约尚未确认')
    expect(wrapper.text()).not.toContain('raw-acquisition-details')
    expect(wrapper.text()).not.toContain('UNTRUSTED_CODE')
    expect(wrapper.find('[data-testid="lease-support-reference"]').exists()).toBe(false)
    await wrapper.get('[data-testid="copy-workspace-report"]').trigger('click')
    const [report] = writeText.mock.calls[0] as [string]
    expect(report).toContain('处理状态：操作结果待确认')
    expect(report).not.toMatch(/UNTRUSTED_CODE|raw-acquisition-details|租约编号/)
    expect(api.launchLease).not.toHaveBeenCalled()
  })

  it('keeps an already running acquisition in the unconfirmed state', async () => {
    const api = apiWith({
      acquireLease: vi.fn().mockRejectedValue(
        new ApiError(409, 'LEASE_ACQUISITION_IN_PROGRESS', 'already running'),
      ),
    })
    const wrapper = mount(WorkspaceRequestModal, {
      props: { api, environment, userId },
    })
    await wrapper.get('textarea').setValue('脱敏验证')
    await wrapper.get('form').trigger('submit.prevent')
    await flushPromises()

    expect(wrapper.text()).toContain('是否取得租约尚未确认')
    expect(wrapper.get('.support-diagnostics').attributes('open')).toBeUndefined()
    expect(wrapper.get('.support-diagnostics').text()).toContain('LEASE_ACQUISITION_IN_PROGRESS')
    expect(wrapper.find('[data-testid="lease-support-reference"]').exists()).toBe(false)
  })

  it('withholds a lease returned for another user', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined)
    vi.stubGlobal('navigator', { clipboard: { writeText } })
    const api = apiWith()
    const response = await api.acquireLease(environment.id, {
      duration_minutes: 240,
      idempotency_key: 'test-receipt',
      reason: '脱敏验证',
    })
    vi.mocked(api.acquireLease).mockResolvedValue({ ...response, user_id: 'another-user' })
    const wrapper = mount(WorkspaceRequestModal, {
      props: { api, environment, userId },
    })
    await wrapper.get('textarea').setValue('脱敏验证')
    await wrapper.get('form').trigger('submit.prevent')
    await flushPromises()

    expect(wrapper.text()).toContain('是否取得租约尚未确认')
    expect(wrapper.text()).not.toContain(leaseId)
    await wrapper.get('[data-testid="copy-workspace-report"]').trigger('click')
    const [report] = writeText.mock.calls[0] as [string]
    expect(report).toContain('处理状态：操作结果待确认')
    expect(report).not.toContain(leaseId)
    expect(api.launchLease).not.toHaveBeenCalled()
    expect(wrapper.emitted('acquired')).toBeUndefined()
  })

  it('copies only the same confirmed lease number for enter and release failures', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined)
    vi.stubGlobal('navigator', { clipboard: { writeText } })
    const api = apiWith({
      launchLease: vi.fn()
        .mockResolvedValueOnce({
          lease_id: leaseId,
          workspace_instance_id: 'workspace-redacted-1',
          launch_reference: 'opaque-launch-reference',
          status: 'FAILED',
          expires_at: '2026-08-11T01:05:00Z',
        })
        .mockRejectedValue(new Error('private launch detail')),
      releaseLease: vi.fn().mockRejectedValue(new Error('private release detail')),
    })
    const wrapper = mount(WorkspaceRequestModal, {
      props: { api, environment, userId },
    })
    await wrapper.get('textarea').setValue('脱敏验证')
    await wrapper.get('form').trigger('submit.prevent')
    await flushPromises()

    const reference = () => wrapper.get('[data-testid="lease-support-reference"]')
    expect(reference().get('input').element.value).toBe(leaseId)
    await reference().get('button').trigger('click')
    expect(writeText).toHaveBeenLastCalledWith(leaseId)
    await wrapper.get('[data-testid="copy-workspace-report"]').trigger('click')
    const [connectReport] = writeText.mock.calls[1] as [string]
    expect(connectReport).toContain('操作阶段：进入远程桌面')
    expect(connectReport).toContain('错误码：GUACAMOLE_LAUNCH_FAILED')
    expect(connectReport).toContain(`租约编号：${leaseId}`)
    expect(connectReport).not.toContain('opaque-launch-reference')
    await wrapper.get('form').trigger('submit.prevent')
    await flushPromises()
    expect(api.acquireLease).toHaveBeenCalledOnce()
    expect(api.launchLease).toHaveBeenCalledTimes(2)
    expect(reference().get('input').element.value).toBe(leaseId)

    await wrapper.get('[data-testid="workspace-release-trigger"]').trigger('click')
    await wrapper.get('[data-testid="workspace-release-confirm"]').trigger('click')
    await flushPromises()
    expect(reference().get('input').element.value).toBe(leaseId)
    await reference().get('button').trigger('click')
    expect(writeText).toHaveBeenLastCalledWith(leaseId)
    await wrapper.get('[data-testid="copy-workspace-report"]').trigger('click')
    const [releaseReport] = writeText.mock.calls[3] as [string]
    expect(releaseReport).toContain('操作阶段：释放工作空间')
    expect(releaseReport).toContain(`租约编号：${leaseId}`)
    expect(releaseReport).not.toContain('private release detail')
    expect(wrapper.text()).not.toContain('private launch detail')
    expect(wrapper.text()).not.toContain('private release detail')
  })

  it('selects the sanitized report for manual copying when clipboard access fails', async () => {
    const writeText = vi.fn().mockRejectedValue(new Error('permission denied'))
    vi.stubGlobal('navigator', { clipboard: { writeText } })
    const api = apiWith({
      acquireLease: vi.fn().mockRejectedValue(new Error('raw transport failure')),
    })
    const wrapper = mount(WorkspaceRequestModal, {
      props: { api, environment, userId },
      attachTo: document.body,
    })
    await wrapper.get('textarea').setValue('private-reason')
    await wrapper.get('form').trigger('submit.prevent')
    await flushPromises()

    await wrapper.get('[data-testid="copy-workspace-report"]').trigger('click')
    await flushPromises()
    const input = wrapper.get<HTMLTextAreaElement>('[data-testid="workspace-report-manual"]').element
    expect(input.readOnly).toBe(true)
    expect(document.activeElement).toBe(input)
    expect(input.value.slice(input.selectionStart, input.selectionEnd)).toBe(input.value)
    expect(input.value).toContain('操作结果待确认')
    expect(input.value).not.toMatch(/private-reason|raw transport failure|租约编号/)
    expect(api.acquireLease).toHaveBeenCalledOnce()

    await wrapper.setProps({ userId: 'other-operator' })
    expect(wrapper.find('[data-testid="workspace-report-manual"]').exists()).toBe(false)
    wrapper.unmount()
  })

  it('keeps an old acquisition failure out of a new report after switching context', async () => {
    let rejectOld: ((error: unknown) => void) | undefined
    const oldRequest = new Promise<WorkspaceLease>((_resolve, reject) => {
      rejectOld = reject
    })
    const api = apiWith({
      acquireLease: vi.fn()
        .mockReturnValueOnce(oldRequest)
        .mockRejectedValueOnce(new ApiError(409, 'WORKSPACE_BUSY', 'busy')),
    })
    const writeText = vi.fn().mockResolvedValue(undefined)
    vi.stubGlobal('navigator', { clipboard: { writeText } })
    const wrapper = mount(WorkspaceRequestModal, {
      props: { api, environment, userId },
    })
    await wrapper.get('textarea').setValue('原操作')
    await wrapper.get('form').trigger('submit.prevent')
    await wrapper.setProps({ userId: 'other-operator' })
    expect(wrapper.find('[data-testid="copy-workspace-report"]').exists()).toBe(false)
    await wrapper.get('textarea').setValue('新操作')
    await wrapper.get('form').trigger('submit.prevent')
    await flushPromises()
    rejectOld?.(new ApiError(409, 'VM_OFFLINE', 'old failure'))
    await flushPromises()

    await wrapper.get('[data-testid="copy-workspace-report"]').trigger('click')
    const [report] = writeText.mock.calls[0] as [string]
    expect(report).toContain('错误码：WORKSPACE_BUSY')
    expect(report).not.toContain('VM_OFFLINE')
  })
})
