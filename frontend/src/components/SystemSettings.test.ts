import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { ApiError, type PlatformApi } from '@/api/platform'
import type { FeishuSyncSchedule, SettingsApi } from '@/api/settings'
import { durationFixture } from './settingsTestFixture'
import SystemSettings from './SystemSettings.vue'
import FeishuSchedule from './FeishuSchedule.vue'

const admin = {
  id: 'fixture-admin',
  name: '管理员',
  role: 'ADMIN' as const,
  status: 'ACTIVE' as const,
}
const schedule: FeishuSyncSchedule = {
  interval_seconds: 3600,
  revision: 1,
  next_run_at: null,
  pending_request_id: null,
  pending_requested_at: null,
  latest_run: null,
}
function api(fields: SettingsApi) {
  return fields as PlatformApi
}
afterEach(() => {
  sessionStorage.clear()
  vi.restoreAllMocks()
})

describe('system settings', () => {
  it('only the admin loads editable strategy and the integrations summary', async () => {
    const read = vi.fn().mockResolvedValue(durationFixture())
    const connection = vi.fn().mockResolvedValue({ status: 'OK' })
    const integrations = vi.fn().mockResolvedValue({
      ldap: {
        enabled: true,
        configured: true,
        transport: 'plain',
        self_service_enabled: true,
        last_verified_at: null,
      },
      pve: { configured: true, control_enabled: null, last_success_at: null },
      feishu: { last_success_at: null },
      browser: {
        transport: 'https',
        certificate_observed_at: null,
        certificate_expires_at: null,
      },
    })
    const wrapper = mount(SystemSettings, {
      props: {
        api: api({
          getWorkspaceDurationPolicy: read,
          getIntegrationSettings: integrations,
          testDirectoryConnection: connection,
        }),
        user: { ...admin, role: 'OPERATOR' },
      },
    })
    await flushPromises()
    expect(read).not.toHaveBeenCalled()
    expect(integrations).not.toHaveBeenCalled()
    await wrapper.setProps({ user: admin })
    await flushPromises()
    expect(wrapper.text()).toContain('当前申请默认 4 小时')
    expect(wrapper.text()).toContain('暂无核验记录')
    expect(wrapper.text()).toContain('HTTPS')
    expect(connection).not.toHaveBeenCalled()
    await wrapper.get('.integration-details button').trigger('click')
    await flushPromises()
    expect(connection).toHaveBeenCalledOnce()
    expect(wrapper.text()).toContain('连接成功，已读取目录服务信息')
    wrapper.unmount()
  })
  it('validates duration choices, preserves edits on conflict, and explicitly reloads', async () => {
    const update = vi
      .fn()
      .mockRejectedValue(
        new ApiError(409, 'DURATION_POLICY_CONFLICT', 'fixture stale'),
      )
    const read = vi
      .fn()
      .mockResolvedValueOnce(durationFixture())
      .mockResolvedValue({
        options_minutes: [15, 45],
        default_request_minutes: 15,
        default_renew_minutes: 45,
        max_minutes: 60,
        revision: 3,
      })
    const wrapper = mount(SystemSettings, {
      props: {
        api: api({
          getWorkspaceDurationPolicy: read,
          updateWorkspaceDurationPolicy: update,
        }),
        user: admin,
      },
    })
    await flushPromises()
    const form = wrapper.get('form[data-testid="duration-policy-form"]')
    const input = form.get('input')
    await input.setValue('30、30')
    await form.trigger('submit')
    expect(form.text()).toContain('不同的正整数')
    expect(update).not.toHaveBeenCalled()
    await input.setValue('30, 240')
    await form.trigger('submit')
    await flushPromises()
    expect(update.mock.calls[0][0]).toMatchObject({
      options_minutes: [30, 240],
      revision: 0,
    })
    expect(form.text()).toContain('其他管理员')
    expect((input.element as HTMLInputElement).value).toBe('30, 240')
    await form.trigger('submit')
    expect(update).toHaveBeenCalledTimes(1)
    await wrapper.get('.panel-heading button').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('当前申请默认 15 分钟')
    wrapper.unmount()
  })
  it('uses the same manual request ID after a lost reply and disables a queued request', async () => {
    const enqueue = vi
      .fn()
      .mockRejectedValueOnce(new Error())
      .mockResolvedValue({ ...schedule, pending_request_id: 'queued' })
    const wrapper = mount(FeishuSchedule, {
      props: {
        api: api({
          getFeishuSyncSchedule: vi.fn().mockResolvedValue(schedule),
          requestFeishuSync: enqueue,
        }),
        userId: 'admin-a',
      },
    })
    await flushPromises()
    const action = wrapper.get('.panel-heading button')
    await action.trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('重试同一请求')
    await action.trigger('click')
    await flushPromises()
    expect(enqueue.mock.calls[0][0]).toEqual(enqueue.mock.calls[1][0])
    expect(enqueue.mock.calls[0][0].request_id).toMatch(/^[a-f\d-]{36}$/)
    expect(action.attributes('disabled')).toBeDefined()
    expect(wrapper.text()).toContain('已排队')
    wrapper.unmount()
  })
  it('submits the displayed interval in seconds with the original revision', async () => {
    const update = vi
      .fn()
      .mockResolvedValue({ ...schedule, interval_seconds: 1800, revision: 2 })
    const wrapper = mount(FeishuSchedule, {
      props: {
        api: api({
          getFeishuSyncSchedule: vi.fn().mockResolvedValue(schedule),
          updateFeishuSyncSchedule: update,
        }),
        userId: admin.id,
      },
    })
    await flushPromises()
    await wrapper
      .findAll('button')
      .find((b) => b.text() === '调整同步周期')!
      .trigger('click')
    await wrapper.get('input').setValue(30)
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(update.mock.calls[0][0]).toEqual({
      interval_seconds: 1800,
      expected_revision: 1,
    })
    expect(wrapper.text()).toContain('30 分钟')
    wrapper.unmount()
  })
})
