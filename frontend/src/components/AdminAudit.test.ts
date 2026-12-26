import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import type {
  AdminAuditLogPage,
  AdminFileTransferAuditQuery,
  AdminLeaseAuditPage,
  AdminPlatformApi,
  AdminTaskAuditQuery,
  AdminWorkspaceLease,
} from '@/api/admin'
import type { PlatformApi } from '@/api/platform'
import { parseRoute, routePath } from '@/router'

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
  beforeEach(() => {
    window.history.replaceState({}, '', '/admin/audit')
  })

  it('shows collaboration facts and restores the exact query after visiting its lease', async () => {
    const leaseId = '10000000-0000-4000-8000-000000000010'
    const route = '/admin/audit?view=collaborations'
    expect(routePath(parseRoute(route))).toBe(route)
    window.history.replaceState({}, '', route)
    const listCollaborationAudit = vi.fn().mockResolvedValue({
      items: [{
        id: 'synthetic-collaboration',
        lease_id: leaseId,
        owner_name: '发起甲',
        guest_name: '协作乙',
        hospital_name: '示例医院',
        environment_name: '测试环境',
        vm_id: null,
        vm_name: null,
        invited_at: '2026-12-22T01:00:00Z',
        accepted_at: '2026-12-22T01:00:02Z',
        activated_at: '2026-12-22T01:00:03Z',
        joined_at: null,
        ended_at: null,
        reason: null,
        status: 'closed',
      }],
      offset: 0, limit: 20, total: 1,
    })
    const getAdminLeaseAuditTimeline = vi.fn().mockRejectedValue(new Error('offline'))
    const listLogs = vi.fn()
    const api = { ...apiWith(listLogs), listCollaborationAudit, getAdminLeaseAuditTimeline }
    const wrapper = mount(AdminAudit, { props: { api, user: admin } })
    await flushPromises()
    const panel = wrapper.get('[data-testid="collaboration-audit"]')
    expect(panel.text()).toContain('首次接入 未记录')
    expect(panel.text()).toContain('结束原因未记录')
    expect(panel.text()).toContain('原目标未记录')
    await panel.get('[name="owner"]').setValue(' 甲 ')
    await panel.get('[name="guest"]').setValue('乙')
    await panel.get('[name="asset"]').setValue('VM 1234')
    await panel.get('[name="status"]').setValue('closed')
    await panel.get('[name="invited_from"]').setValue('2026-12-22')
    await panel.get('[name="invited_to"]').setValue('2026-12-21')
    await panel.get('form').trigger('submit')
    expect(panel.text()).toContain('结束日期不能早于开始日期')
    expect(listCollaborationAudit).toHaveBeenCalledTimes(1)
    await panel.get('[name="invited_to"]').setValue('2026-12-22')
    await panel.get('form').trigger('submit')
    await flushPromises()
    expect(listCollaborationAudit).toHaveBeenLastCalledWith(expect.objectContaining({
      owner: '甲', guest: '乙', status: 'closed', asset: 'VM 1234',
      invited_from: new Date(2026, 11, 22).toISOString(),
      invited_to: new Date(2026, 11, 23).toISOString(),
    }))
    const applied = window.location.search
    await panel.get('[data-testid="collaboration-lease"]').trigger('click')
    await flushPromises()
    expect(getAdminLeaseAuditTimeline).toHaveBeenCalledExactlyOnceWith(leaseId, { offset: 0, limit: 20 })
    const back = wrapper.get('[data-testid="lease-audit-return"]')
    expect(back.text()).toBe('返回协作记录')
    await back.trigger('click')
    await flushPromises()
    expect(window.location.search).toBe(applied)
    expect(wrapper.get<HTMLInputElement>('[name="guest"]').element.value).toBe('乙')
    expect(listLogs).not.toHaveBeenCalled()
    const calls = listCollaborationAudit.mock.calls.length
    await wrapper.setProps({ user: operator })
    await flushPromises()
    expect(wrapper.text()).not.toContain('协作乙')
    expect(listCollaborationAudit).toHaveBeenCalledTimes(calls)
    wrapper.unmount()
  })

  it.each(['current', 'history'])('routes hospital keywords and IDs separately for %s leases', async (view) => {
    window.history.replaceState({}, '', '/admin/audit?view=' + view + '&offset=20&hospital_id=示例医院')
    const listAdminWorkspaceLeases = vi.fn().mockResolvedValue({ items: [], total: 0, offset: 0, limit: 20 })
    const wrapper = mount(AdminAudit, {
      props: { api: { ...apiWith(vi.fn()), listAdminWorkspaceLeases }, user: admin },
    })
    await flushPromises()
    const form = wrapper.get('[data-testid="lease-audit-filters"]')
    const hospital = form.get('[data-testid="lease-picker-hospital"]')
    expect(listAdminWorkspaceLeases.mock.lastCall?.[0].hospital_name).toBe('示例医院')
    expect(listAdminWorkspaceLeases.mock.lastCall?.[0].hospital_id).toBeUndefined()
    await hospital.setValue('  示例市第二  ')
    await form.trigger('submit')
    await flushPromises()
    expect(listAdminWorkspaceLeases.mock.lastCall?.[0]).toMatchObject({
      scope: view, offset: 0, hospital_name: '示例市第二',
    })
    expect(new URLSearchParams(location.search).has('hospital_id')).toBe(false)
    const uuid = 'aaaaaaaa-0000-0000-0000-000000000001'
    await hospital.setValue(uuid)
    await form.trigger('submit')
    await flushPromises()
    expect(listAdminWorkspaceLeases.mock.lastCall?.[0].hospital_id).toBe(uuid)
    expect(listAdminWorkspaceLeases.mock.lastCall?.[0].hospital_name).toBeUndefined()
    wrapper.unmount()
  })

  it('links choices, clears dependent selections and applies the date preset', async () => {
    window.history.replaceState({}, '', '/admin/audit?view=history')
    const listAdminWorkspaceLeases = vi.fn().mockResolvedValue({items:[],total:0,limit:20,offset:0})
    const hospital = '10000000-0000-4000-8000-000000000001'
    const environment = '10000000-0000-4000-8000-000000000002'
    const listLeaseOptions = vi.fn(async ({kind}: {kind:string}) => ({
      items: kind === 'hospital' ? [
        {value: '10000000-0000-4000-8000-000000000003', label:'示例医院', detail:'A'},
        {value: hospital,label:'示例医院',detail:'B'},
      ] : kind === 'environment' ? [{value: environment,label:'生产环境',detail:'示例医院'}]
        : [{value:'103',label:'VM 103',detail:'示例资产'}],
      has_more:false,
    }))
    const wrapper = mount(AdminAudit,{props:{api:{...apiWith(vi.fn()),listAdminWorkspaceLeases,listLeaseOptions},user:admin}})
    await flushPromises()
    const pick = (name:string) => wrapper.get('[data-testid="lease-picker-'+name+'"]')
    for(const kind of ['hospital','environment','asset']){
      await pick(kind).trigger('focus')
      await flushPromises()
      const items = wrapper.findAll('[role="option"]')
      await items[items.length-1]!.trigger('click')
    }
    expect(listLeaseOptions.mock.lastCall?.[0]).toMatchObject({kind:'asset',hospital_id:hospital,remote_environment_id:environment})
    await wrapper.get('[data-testid="lease-period"]').setValue('最近7天')
    await wrapper.get('[data-testid="lease-audit-filters"]').trigger('submit')
    await flushPromises()
    const query = listAdminWorkspaceLeases.mock.lastCall?.[0]
    expect(query).toMatchObject({scope:'history',hospital_id:hospital,remote_environment_id:environment,asset:'VM 103'})
    expect(new Date(query.started_to).getTime()-new Date(query.started_from).getTime()).toBe(7*86400000)
    await pick('hospital').setValue('其他')
    expect((pick('environment').element as HTMLInputElement).value).toBe('')
    expect((pick('asset').element as HTMLInputElement).value).toBe('')
    wrapper.unmount()
  })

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

  it('keeps audit page changes within the API offset limit and retains the applied filter', async () => {
    window.history.replaceState({}, '', '/admin/audit?action=LEASE_ACQUIRED&offset=100001')
    const listAdminAuditLogs = vi.fn<AdminPlatformApi['listAdminAuditLogs']>(async ({ offset = 0 } = {}) => ({
      items: [], offset, limit: 20, total: 100_040,
    }))
    const wrapper = mount(AdminAudit, { props: { api: apiWith(listAdminAuditLogs), user: admin } })
    await flushPromises()
    expect(listAdminAuditLogs).toHaveBeenLastCalledWith(expect.objectContaining({ offset: 0 }))

    window.history.replaceState({}, '', '/admin/audit?action=LEASE_ACQUIRED&offset=100000')
    window.dispatchEvent(new PopStateEvent('popstate'))
    await flushPromises()
    const buttons = wrapper.get('nav[aria-label="审计记录分页"]').findAll('button')
    expect(buttons[1]!.element.disabled).toBe(true)
    await buttons[0]!.trigger('click')
    await flushPromises()
    expect(listAdminAuditLogs).toHaveBeenLastCalledWith(
      expect.objectContaining({ offset: 99_980, action: 'LEASE_ACQUIRED', limit: 20 }),
    )
    expect(new URLSearchParams(window.location.search).get('offset')).toBe('99980')
    wrapper.unmount()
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

  it('shows the recorded grant subject and hospital after revocation', async () => {
    window.history.replaceState({}, '', '/admin/audit?view=operation')
    const wrapper = mount(AdminAudit, {
      props: {
        api: apiWith(
          vi.fn().mockResolvedValue({
            items: [{
              id: 'audit-grant-test',
              actor_user_id: 'admin-test',
              actor_name: '测试管理员',
              action: 'HOSPITAL_ACCESS_GRANT_REVOKED',
              object_type: 'HOSPITAL_ACCESS_GRANT',
              object_id: 'grant-test',
              result: 'SUCCESS',
              occurred_at: '2026-11-25T08:00:00Z',
              access_change: {
                user_id: null,
                group_id: 'group-test',
                hospital_id: 'hospital-test',
                enabled_before: null,
                enabled_after: null,
                starts_at: null,
                expires_at: '2026-12-25T08:00:00Z',
              },
              change_summary: { provider_data: 'internal raw value' },
            }],
            offset: 0,
            limit: 20,
            total: 1,
          }),
        ),
        user: admin,
      },
    })
    await flushPromises()
    expect(wrapper.text()).toContain('撤销医院授权')
    await wrapper.get('.audit-detail-button').trigger('click')
    const details = wrapper.get('.audit-record-detail')
    expect(details.text()).toContain('group-test')
    expect(details.text()).toContain('hospital-test')
    expect(details.text()).toContain('授权到期时间')
    expect(details.text()).not.toContain('internal raw value')
    wrapper.unmount()
  })

  it('identifies both principals and the shared operation in a handoff', async () => {
    window.history.replaceState({}, '', '/admin/audit?view=operation')
    const wrapper = mount(AdminAudit, {
      props: {
        api: apiWith(vi.fn().mockResolvedValue({
          items: [{
            id: 'transfer-audit', actor_name: '示例管理员', actor_user_id: 'admin',
            action: 'HOSPITAL_ACCESS_GRANT_TRANSFERRED', object_type: 'HOSPITAL_ACCESS_GRANT',
            object_id: 'old-rule', occurred_at: '2026-12-04T02:00:00Z', result: 'SUCCESS',
            access_operation_id: 'scope-operation',
            access_change: {
              hospital_id: 'demo-hospital', from_group_id: 'source-group', to_user_id: 'target-user',
              source_grant_id: 'old-rule', target_grant_id: 'new-rule',
            },
          }], offset: 0, limit: 20, total: 1,
        })),
        user: admin,
      },
    })
    await flushPromises()
    expect(wrapper.text()).toContain('变更医院授权对象')
    await wrapper.get('.audit-detail-button').trigger('click')
    const detail = wrapper.get('.audit-record-detail').text()
    for (const value of ['scope-operation', 'source-group', 'target-user', 'old-rule', 'new-rule']) {
      expect(detail).toContain(value)
    }
    wrapper.unmount()
  })

  it('shows before and after grant validity in a reschedule audit record', async () => {
    window.history.replaceState({}, '', '/admin/audit?view=operation')
    const wrapper = mount(AdminAudit, {
      props: {
        api: apiWith(vi.fn().mockResolvedValue({
          items: [{
            id: 'audit-reschedule-test',
            actor_user_id: 'admin-test',
            actor_name: '测试管理员',
            action: 'HOSPITAL_ACCESS_GRANT_RESCHEDULED',
            object_type: 'HOSPITAL_ACCESS_GRANT',
            object_id: 'grant-test',
            result: 'SUCCESS',
            occurred_at: '2026-12-02T08:00:00Z',
            access_change: {
              user_id: 'user-test',
              group_id: null,
              hospital_id: 'hospital-test',
              enabled_before: null,
              enabled_after: null,
              before_starts_at: null,
              before_expires_at: null,
              starts_at: null,
              expires_at: '2026-12-25T08:00:00Z',
            },
          }],
          offset: 0,
          limit: 20,
          total: 1,
        })),
        user: admin,
      },
    })
    await flushPromises()
    expect(wrapper.text()).toContain('修改医院授权有效期')
    await wrapper.get('.audit-detail-button').trigger('click')
    const detail = wrapper.get('.audit-record-detail').text()
    expect(detail).toContain('原到期时间')
    expect(detail).toContain('长期有效')
    expect(detail).toContain('修改后到期时间')
    expect(detail).toContain('2026')
    wrapper.unmount()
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

  it('explains ambiguous domain results in administrator login details', async () => {
    const list = vi.fn().mockResolvedValue({
      items: [{
        id: 'directory-login', action: 'AUTH_LOGIN', result: 'FAILURE', object_type: 'AUTHENTICATION',
        actor_user_id: null, actor_name: null, object_id: null, object_name: null, auth_method: 'LDAP',
        reason_code: 'AMBIGUOUS', occurred_at: '2026-12-22T00:00:01Z',
      }], total: 1, offset: 0, limit: 20,
    })
    const wrapper = mount(AdminAudit, {
      props: { api: apiWith(list), user: admin },
    })
    await wrapper.get('[data-testid="audit-view-login"]').trigger('click')
    await flushPromises()
    await wrapper.get('.audit-detail-button').trigger('click')
    expect(wrapper.text()).toContain('匹配到多个域账号')
    expect(wrapper.text()).toContain('AMBIGUOUS')
    wrapper.unmount()
  })

  it('switches log categories while a previous request is pending and applies date shortcuts', async () => {
    let finishPrevious!: (value: AdminAuditLogPage) => void
    const previous = new Promise<AdminAuditLogPage>((resolve) => {
      finishPrevious = resolve
    })
    const loginRecord = {
      id: 'identified-login',
      action: 'AUTH_LOGIN_FAILED',
      object_type: 'LOCAL_USER',
      object_id: 'user-redacted',
      actor_name: '脱敏运维',
      actor_user_id: 'user-redacted',
      object_name: '脱敏账号',
      auth_method: 'LOCAL',
      reason_code: 'PASSWORD_MISMATCH',
      result: 'FAILURE',
      occurred_at: '2026-08-11T00:00:01Z',
    } as const
    const listAdminAuditLogs = vi
      .fn()
      .mockReturnValueOnce(previous)
      .mockResolvedValue({
        items: [loginRecord],
        offset: 0,
        limit: 20,
        total: 1,
      })
    const wrapper = mount(AdminAudit, {
      props: { api: apiWith(listAdminAuditLogs), user: admin },
    })

    await wrapper.get('[data-testid="audit-view-login"]').trigger('click')
    await flushPromises()
    expect(listAdminAuditLogs).toHaveBeenLastCalledWith(
      expect.objectContaining({ category: 'LOGIN' }),
    )
    expect(wrapper.text()).toContain('脱敏账号')
    await wrapper.get('.audit-detail-button').trigger('click')
    expect(wrapper.text()).toContain('本地账号')
    expect(wrapper.text()).toContain('PASSWORD_MISMATCH')

    finishPrevious({
      items: [{ ...loginRecord, object_name: '上一分类结果' }],
      offset: 0,
      limit: 20,
      total: 1,
    })
    await flushPromises()
    expect(wrapper.text()).not.toContain('上一分类结果')
    await wrapper.findAll('.audit-shortcuts button')[1]!.trigger('click')
    await flushPromises()
    expect(listAdminAuditLogs).toHaveBeenLastCalledWith(
      expect.objectContaining({
        category: 'LOGIN',
        occurred_from: expect.any(String),
        occurred_to: expect.any(String),
        offset: 0,
      }),
    )
    expect(new URLSearchParams(window.location.search).get('view')).toBe(
      'login',
    )
    wrapper.unmount()
  })

  it('keeps historical filters across timeline navigation and ignores an older lease response', async () => {
    const lease: AdminWorkspaceLease = {
      lease_id: 'lease-first',
      workspace_instance_id: 'asset-redacted',
      remote_environment_id: 'environment-redacted',
      hospital_id: 'hospital-redacted',
      user_id: 'operator-redacted',
      user_name: '原使用者',
      hospital_name: '脱敏医院',
      remote_environment_name: '远程环境',
      vm_name: null,
      current_business_name: '新绑定资产',
      binding_history_state: 'UNKNOWN',
      status: 'RELEASED',
      started_at: '2026-08-11T00:00:00Z',
      expected_end_at: '2026-08-11T01:00:00Z',
      last_activity_at: null,
      released_at: '2026-08-11T00:30:00Z',
      occupied_seconds: 1800,
      current_occupancy: false,
      consistency: 'CONSISTENT',
      proxmox: null,
    }
    const second = {
      ...lease,
      lease_id: 'lease-second',
      allocated_asset: null,
      binding_history_state: 'RECORDED' as const,
      historical_binding: {
        proxmox_vm_id: 117,
        proxmox_node: 'never-rendered',
        guacamole_connection_id: 'never-rendered',
      },
    }
    const detail: AdminLeaseAuditPage = {
      lease: { ...second, historical_binding: { proxmox_vm_id: 117 } },
      items: [
        {
          key: 'safe-transfer',
          category: 'FILE_TRANSFER',
          action: 'FILE_TRANSFER_CANCELLED',
          outcome: 'CANCELLED',
          occurred_at: '2026-08-11T00:15:00Z',
          actor_name: '实际发起人',
          subject_name: null,
          direction: 'DOWNLOAD',
          byte_count: 20,
          reason_code: null,
        },
      ],
      offset: 0,
      limit: 20,
      total: 1,
    }
    let finishFirst!: (value: AdminLeaseAuditPage) => void
    const first = new Promise<AdminLeaseAuditPage>((resolve) => {
      finishFirst = resolve
    })
    const getAdminLeaseAuditTimeline = vi
      .fn()
      .mockReturnValueOnce(first)
      .mockResolvedValueOnce(detail)
    const listAdminWorkspaceLeases = vi
      .fn()
      .mockResolvedValue({
        items: [lease, second],
        offset: 0,
        limit: 20,
        total: 2,
      })
    window.history.replaceState(
      {},
      '',
      '/admin/audit?view=history&status=RELEASED',
    )
    const wrapper = mount(AdminAudit, {
      props: {
        api: {
          ...apiWith(vi.fn()),
          listAdminWorkspaceLeases,
          getAdminLeaseAuditTimeline,
        },
        user: admin,
      },
    })
    await flushPromises()
    expect(wrapper.text()).toContain('原目标未记录')
    expect(wrapper.text()).not.toContain('新绑定资产')
    expect(listAdminWorkspaceLeases).toHaveBeenLastCalledWith(
      expect.objectContaining({ scope: 'history', status: 'RELEASED' }),
    )
    await wrapper
      .get('[data-testid="open-lease-audit-timeline"]')
      .trigger('click')
    expect(
      new URLSearchParams(window.location.search).get('audit_lease_id'),
    ).toBe('lease-first')
    await wrapper.get('[data-testid="lease-audit-return"]').trigger('click')
    await flushPromises()
    expect(window.location.search).toBe('?view=history&status=RELEASED')
    await wrapper
      .findAll('[data-testid="open-lease-audit-timeline"]')[1]!
      .trigger('click')
    await flushPromises()
    expect(
      wrapper.get('[data-testid="lease-audit-timeline"]').text(),
    ).toContain('VM 117')
    const event = wrapper.get('[data-testid="lease-audit-event"]').text()
    for (const text of ['文件中转已取消', '下载', '实际发起人', '20 字节'])
      expect(event).toContain(text)
    finishFirst({ ...detail, lease })
    await flushPromises()
    expect(
      wrapper.get('[data-testid="lease-audit-timeline"]').text(),
    ).not.toContain('lease-first')
    expect(wrapper.find('[data-testid="audit-view-login"]').exists()).toBe(true)
    wrapper.unmount()
  })

  it('keeps the allocated asset for each historical lease in the list and timeline', async () => {
    const first: AdminWorkspaceLease = {
      lease_id: 'lease-before-rebind',
      workspace_instance_id: 'same-business-asset',
      remote_environment_id: 'environment-redacted',
      hospital_id: 'hospital-redacted',
      user_id: 'operator-redacted',
      user_name: '测试运维',
      hospital_name: '测试医院',
      remote_environment_name: '测试环境',
      vm_name: null,
      current_business_name: '当前资产名称',
      allocated_asset: { proxmox_vm_id: 911, vm_name: '原分配资产' },
      binding_history_state: 'RECORDED',
      historical_binding: {
        proxmox_vm_id: 900,
        proxmox_node: 'synthetic-node',
        guacamole_connection_id: null,
      },
      status: 'RELEASED',
      started_at: '2026-08-11T00:00:00Z',
      expected_end_at: '2026-08-11T01:00:00Z',
      last_activity_at: null,
      released_at: '2026-08-11T00:30:00Z',
      occupied_seconds: 1800,
      current_occupancy: false,
      consistency: 'CONSISTENT',
      proxmox: null,
    }
    const second: AdminWorkspaceLease = {
      ...first,
      lease_id: 'lease-after-rebind',
      allocated_asset: { proxmox_vm_id: 912, vm_name: '换绑后分配资产' },
      binding_history_state: 'UNKNOWN',
      historical_binding: null,
      started_at: '2026-08-11T02:00:00Z',
      expected_end_at: '2026-08-11T03:00:00Z',
      released_at: '2026-08-11T02:30:00Z',
    }
    const wrapper = mount(AdminAudit, {
      props: {
        api: {
          ...apiWith(vi.fn()),
          listAdminWorkspaceLeases: vi.fn().mockResolvedValue({
            items: [second, first], offset: 0, limit: 20, total: 2,
          }),
          getAdminLeaseAuditTimeline: vi.fn(async (leaseId: string) => ({
            lease: leaseId === first.lease_id ? first : second,
            items: [], offset: 0, limit: 20, total: 0,
          })),
        },
        user: admin,
      },
    })

    await wrapper.get('[data-testid="audit-view-history"]').trigger('click')
    await flushPromises()
    const cells = wrapper.findAll('td[data-label="工作空间资产"]')
    expect(cells.map((cell) => cell.text())).toEqual([
      '换绑后分配资产 · VM 912',
      '原分配资产 · VM 911',
    ])

    for (const [index, label] of [
      '换绑后分配资产 · VM 912',
      '原分配资产 · VM 911',
    ].entries()) {
      await wrapper.findAll('[data-testid="open-lease-audit-timeline"]')[index]!.trigger('click')
      await flushPromises()
      const timeline = wrapper.get('[data-testid="lease-audit-timeline"]')
      expect(timeline.text()).toContain(label)
      expect(timeline.text()).not.toMatch(/当前资产名称|VM 900/)
      await wrapper.get('[data-testid="lease-audit-return"]').trigger('click')
      await flushPromises()
    }
    wrapper.unmount()
  })

  it('opens the selected transfer lease and restores the applied file filters and page', async () => {
    const lease: AdminWorkspaceLease = {
      lease_id: '20000000-0000-0000-0000-000000000002',
      workspace_instance_id: 'asset-redacted',
      remote_environment_id: 'environment-redacted',
      hospital_id: 'hospital-redacted',
      user_id: 'operator-redacted',
      user_name: '原使用者',
      hospital_name: '脱敏医院',
      remote_environment_name: '远程环境',
      vm_name: null,
      status: 'RELEASED',
      started_at: '2026-08-11T00:00:00Z',
      expected_end_at: '2026-08-11T01:00:00Z',
      last_activity_at: null,
      released_at: '2026-08-11T00:30:00Z',
      occupied_seconds: 1800,
      current_occupancy: false,
      consistency: 'CONSISTENT',
      proxmox: null,
    }
    const listAdminAuditLogs = vi.fn().mockResolvedValue({ items: [], offset: 0, limit: 20, total: 0 })
    const listAdminFileTransferAudit = vi.fn(async (query?: AdminFileTransferAuditQuery) => ({
      items: [{
        id: 'transfer-redacted',
        lease_id: query?.offset ? lease.lease_id : '10000000-0000-0000-0000-000000000001',
        hospital_name: lease.hospital_name,
        environment_name: lease.remote_environment_name,
        operator_name: '实际发起人',
        direction: 'DOWNLOAD' as const,
        status: 'CANCELLED' as const,
        byte_count: 20,
        started_at: lease.started_at,
        finished_at: lease.released_at,
        reason_code: 'TRANSFER_CANCELLED',
      }],
      offset: query?.offset ?? 0,
      limit: 20,
      total: 21,
    }))
    const getAdminLeaseAuditTimeline = vi.fn().mockResolvedValue({ lease, items: [], offset: 0, limit: 20, total: 0 })
    const wrapper = mount(AdminAudit, {
      props: {
        api: { ...apiWith(listAdminAuditLogs), listAdminFileTransferAudit, getAdminLeaseAuditTimeline },
        user: admin,
      },
    })
    await flushPromises()
    await wrapper.get('[data-testid="audit-view-files"]').trigger('click')
    await flushPromises()
    expect(wrapper.get('[data-testid="file-transfer-audit"]').text()).toContain('已取消')
    await wrapper.get('[data-testid="file-transfer-audit-hospital"]').setValue('脱敏')
    await wrapper.get('[data-testid="file-transfer-audit-status"]').setValue('CANCELLED')
    await wrapper.get('[data-testid="file-transfer-audit"] form').trigger('submit')
    await flushPromises()
    await wrapper.get('[data-testid="file-transfer-audit-next"]').trigger('click')
    await flushPromises()
    expect(wrapper.get('[data-testid="file-transfer-audit"]').text()).toContain('第 2 页')
    const appliedSearch = window.location.search
    expect(new URLSearchParams(appliedSearch).get('offset')).toBe('20')
    const link = wrapper.get('[data-testid="file-transfer-audit-lease"]')
    expect(link.attributes('data-lease-id')).toBe(lease.lease_id)
    await link.trigger('click')
    await flushPromises()
    expect(getAdminLeaseAuditTimeline).toHaveBeenCalledExactlyOnceWith(lease.lease_id, { offset: 0, limit: 20 })
    const back = wrapper.get('[data-testid="lease-audit-return"]')
    expect(back.text()).toBe('返回文件传输')
    await back.trigger('click')
    await flushPromises()
    expect(window.location.search).toBe(appliedSearch)
    expect(listAdminFileTransferAudit).toHaveBeenLastCalledWith(expect.objectContaining({
      hospital_name: '脱敏', status: 'CANCELLED', offset: 20,
    }))
    expect(new URLSearchParams(window.location.search).has('hospital_name')).toBe(false)
    expect(listAdminAuditLogs).toHaveBeenCalledOnce()
    expect(wrapper.get('[data-testid="file-transfer-audit"]').text()).toContain('第 2 页')

    await wrapper.get('[data-testid="file-transfer-audit-lease"]').trigger('click')
    window.history.back()
    await vi.waitFor(() => {
      expect(window.location.search).toBe(appliedSearch)
      expect(wrapper.get('[data-testid="file-transfer-audit"]').text()).toContain('第 2 页')
    })
    wrapper.unmount()
  })

  it('restores the selected task, its filters, and its page after viewing the exact lease', async () => {
    const leaseId = '20000000-0000-0000-0000-000000000002'
    const applied = new URLSearchParams({
      view: 'tasks',
      task_kind: 'LEASE_RELEASE',
      task_target_id: leaseId,
      task_result: 'REQUESTED',
      task_from: '2026-11-24T00:00:00.000Z',
      task_offset: '20',
    })
    window.history.replaceState({}, '', `/admin/audit?${applied}`)
    const listAdminAuditLogs = vi.fn()
    const listAdminTaskAudit = vi.fn(async (query: AdminTaskAuditQuery) => ({
      items: [{
        id: 'synthetic-expiry-request',
        kind: 'LEASE_RELEASE' as const,
        action: 'LEASE_EXPIRY_RELEASE_REQUESTED',
        result: 'REQUESTED' as const,
        occurred_at: '2026-11-25T01:00:00Z',
        finished_at: null,
        target_id: leaseId,
        target_name: '测试远程环境',
        reason_code: 'lease_expired',
      }],
      offset: query.offset ?? 0,
      limit: 20,
      total: 21,
    }))
    const getAdminLeaseAuditTimeline = vi.fn().mockRejectedValue(new Error('readback failed'))
    const wrapper = mount(AdminAudit, {
      props: {
        api: { ...apiWith(listAdminAuditLogs), listAdminTaskAudit, getAdminLeaseAuditTimeline },
        user: admin,
      },
    })
    await flushPromises()
    const tab = wrapper.get('[data-testid="audit-view-tasks"]')
    expect(tab.attributes('aria-current')).toBe('page')
    expect(wrapper.get('[data-testid="task-audit"]').text()).toContain('第 2 页')
    expect(wrapper.text()).toContain('到期回收请求')
    await wrapper.get('[data-testid="task-audit-target"]').trigger('click')
    await flushPromises()
    expect(getAdminLeaseAuditTimeline).toHaveBeenCalledExactlyOnceWith(leaseId, { offset: 0, limit: 20 })
    expect(new URLSearchParams(window.location.search).get('audit_lease_id')).toBe(leaseId)
    const back = wrapper.get('[data-testid="lease-audit-return"]')
    expect(back.text()).toBe('返回后台任务记录')
    await back.trigger('click')
    await flushPromises()
    expect(window.location.search).toBe(`?${applied}`)
    expect(listAdminTaskAudit).toHaveBeenLastCalledWith(expect.objectContaining({
      kind: 'LEASE_RELEASE',
      target_id: leaseId,
      result: 'REQUESTED',
      occurred_from: '2026-11-24T00:00:00.000Z',
      offset: 20,
    }))
    expect(listAdminAuditLogs).not.toHaveBeenCalled()
    wrapper.unmount()
  })
})
