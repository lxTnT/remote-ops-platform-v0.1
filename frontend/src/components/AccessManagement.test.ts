import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'
import type {
  AccessGroup,
  AccessGroupMember,
  AccessPage,
  HospitalGrantInput,
  HospitalAccessGrant,
  HospitalAccessDiagnostics,
} from '@/api/admin'
import {
  ApiError,
  type AccessUser,
  type CurrentUser,
  type Hospital,
} from '@/api/platform'
import { parseRoute } from '@/router'
import AccessManagement from './AccessManagement.vue'
import type { ManagementClient } from './accessQueries'

const admin: CurrentUser = {
  id: 'admin',
  name: '管理员',
  status: 'ACTIVE',
  role: 'ADMIN',
}
const operator: AccessUser = {
  id: 'operator',
  name: '样例运维',
  username: 'ops.demo',
  auth_provider: 'LDAP',
  role: 'OPERATOR',
  status: 'ACTIVE',
  failed_attempts: 0,
  locked_until: null,
  password_change_required: false,
  access_pending: true,
}
const group: AccessGroup = {
  id: 'team',
  name: '团队 A',
  description: null,
  enabled: true,
  member_count: 0,
}
const hospital: Hospital = {
  id: 'hospital',
  name: '示例医院',
  external_hospital_id: 'H1',
  feishu_record_id: 'r1',
  source_status: 'ACTIVE',
  enabled: true,
  remote_status: 'ENABLED',
  source_updated_at: null,
  last_synced_at: null,
}
const groupRule: HospitalAccessGrant = {
  id: 'gr',
  group_id: group.id,
  user_id: null,
  hospital_id: hospital.id,
  hospital_name: hospital.name,
  principal_name: group.name,
  starts_at: null,
  expires_at: null,
  effective_now: true,
  hospital_ready: true,
}
const page = <T>(items: T[]): AccessPage<T> => ({
  items,
  offset: 0,
  limit: 20,
  total: items.length,
})
function mockApi() {
  let member = false
  let direct = false
  return {
    listHospitals: vi.fn().mockResolvedValue(page([hospital])),
    listAccessUsers: vi.fn().mockResolvedValue(page([operator])),
    listAccessGroups: vi
      .fn()
      .mockResolvedValue({ ...page([group]), enforced: true }),
    createAccessGroup: vi.fn().mockResolvedValue(group),
    updateAccessGroup: vi.fn().mockResolvedValue(group),
    listAccessGroupMembers: vi.fn(async () =>
      page<AccessGroupMember>(member ? [operator] : []),
    ),
    addAccessGroupMember: vi.fn(async () => {
      member = true
      return { changed: true }
    }),
    removeAccessGroupMember: vi.fn(async () => {
      member = false
      return { changed: true }
    }),
    listHospitalGrants: vi.fn<ManagementClient['listHospitalGrants']>(
      async (query) => {
        const grants = [groupRule]
        if (direct)
          grants.push({
            ...groupRule,
            id: 'direct',
            group_id: null,
            user_id: operator.id,
            principal_name: operator.name,
          })
        return page(
          grants.filter(
            (rule) => !query?.user_id || rule.user_id === query.user_id,
          ),
        )
      },
    ),
    createHospitalGrant: vi.fn(async (input: HospitalGrantInput) => {
      direct = true
      return { ...groupRule, ...input, id: 'direct' }
    }),
    revokeHospitalGrant: vi.fn(async () => {
      direct = false
      return { changed: true }
    }),
    previewHospitalAccess: vi.fn(),
    diagnoseHospitalAccess: vi.fn<ManagementClient['diagnoseHospitalAccess']>(
      async () => {
        const sources: HospitalAccessDiagnostics['items'][number]['sources'] =
          []
        if (direct)
          sources.push({
            grant_id: 'direct',
            group_id: null,
            group_name: null,
            status: 'ACTIVE',
            starts_at: null,
            expires_at: null,
          })
        if (member)
          sources.push({
            grant_id: 'gr',
            group_id: group.id,
            group_name: group.name,
            status: 'ACTIVE',
            starts_at: null,
            expires_at: null,
          })
        return {
          ...page(
            sources.length
              ? [
                  {
                    hospital_id: hospital.id,
                    hospital_name: hospital.name,
                    visible: true,
                    reason_codes: [],
                    sources,
                  },
                ]
              : [],
          ),
          global_admin: false,
          user_id: operator.id,
          user_enabled: true,
          enforced: true,
          access_pending: !sources.length,
          visible_total: sources.length ? 1 : 0,
        }
      },
    ),
  } satisfies ManagementClient
}
function button(wrapper: VueWrapper, name: string) {
  const match = wrapper.findAll('button').find((b) => b.text() === name)
  if (!match) throw new Error('Missing button ' + name)
  return match
}
function picker(wrapper: VueWrapper, label: string) {
  const element = wrapper
    .findAll('.access-picker')
    .find((p) => p.text().includes('搜索' + label))
  if (!element) throw new Error('Missing picker ' + label)
  return element
}
afterEach(() => vi.restoreAllMocks())
describe('Hospital access management', () => {
  it('requires an active administrator before loading any data', async () => {
    const api = mockApi()
    const w = mount(AccessManagement, { props: { api, user: operator } })
    await flushPromises()
    expect(w.text()).toContain('无权查看访问授权')
    expect(api.listAccessGroups).not.toHaveBeenCalled()
    await w.setProps({ user: { ...admin, status: 'DISABLED' } })
    expect(api.listHospitalGrants).not.toHaveBeenCalled()
    w.unmount()
  })
  it('adds a newcomer once to the configured group and reads back actual visible hospitals', async () => {
    const api = mockApi()
    window.history.replaceState({}, '', '/admin/groups')
    const w = mount(AccessManagement, {
      props: { api, user: admin, module: 'groups' },
    })
    await flushPromises()
    await button(w, '管理').trigger('click')
    await flushPromises()
    const find = picker(w, '成员')
    await find.get('input').setValue('ops.demo')
    await find.get('form').trigger('submit')
    await flushPromises()
    expect(api.listAccessUsers).toHaveBeenLastCalledWith(
      { q: 'ops.demo', offset: 0, limit: 20, activeOperatorsOnly: true },
      expect.any(AbortSignal),
    )
    await find.get('select').setValue(operator.id)
    await button(w, '添加成员').trigger('click')
    await flushPromises()
    expect(api.addAccessGroupMember).toHaveBeenCalledOnce()
    expect(api.addAccessGroupMember).toHaveBeenCalledWith(
      group.id,
      operator.id,
      expect.any(AbortSignal),
    )
    expect(api.createHospitalGrant).not.toHaveBeenCalled()
    expect(w.get('[data-testid="access-diagnostics"]').text()).toContain(
      '当前可见 1 家医院',
    )
    expect(w.get('[data-testid="access-diagnostics"]').text()).toContain(
      group.name,
    )
    expect(w.get('.access-members').text()).toContain(operator.username)
    await button(w, '管理本组医院').trigger('click')
    expect(parseRoute()).toEqual({ name: 'admin-access', groupId: group.id })
    w.unmount()
  })
  it('uses a pinned user for join, direct grant, diagnosis and remaining sources after revoke', async () => {
    const api = mockApi()
    const w = mount(AccessManagement, {
      props: { api, user: admin, module: 'grants', userId: operator.id },
    })
    await flushPromises()
    expect(w.text()).toContain(operator.username)
    await button(w, '加入已有用户组').trigger('click')
    await flushPromises()
    await picker(w, '加入的用户组').get('select').setValue(group.id)
    await flushPromises()
    expect(w.text()).toContain('已生效，医院已就绪')
    await button(w, '确认加入').trigger('click')
    await flushPromises()
    await button(w, '单独授权医院').trigger('click')
    await flushPromises()
    await picker(w, '授权医院').get('select').setValue(hospital.id)
    await w.get('[data-testid="hospital-grant-form"]').trigger('submit')
    await flushPromises()
    expect(api.createHospitalGrant).toHaveBeenCalledWith(
      {
        user_id: operator.id,
        hospital_id: hospital.id,
        starts_at: null,
        expires_at: null,
      },
      expect.any(AbortSignal),
    )
    expect(w.get('[data-testid="access-diagnostics"]').text()).toContain(
      '个人授权',
    )
    vi.spyOn(window, 'confirm').mockReturnValue(true)
    await button(w, '撤销').trigger('click')
    await flushPromises()
    expect(w.text()).toContain('已撤销该授权来源')
    expect(w.get('[data-testid="access-diagnostics"]').text()).toContain(
      group.name,
    )
    expect(w.get('[data-testid="access-diagnostics"]').text()).not.toContain(
      '个人授权',
    )
    w.unmount()
  })
  it('preserves duplicate grant input and locates the matching existing rule', async () => {
    const api = mockApi()
    api.createHospitalGrant.mockRejectedValueOnce(
      new ApiError(409, 'HOSPITAL_ACCESS_GRANT_CONFLICT', 'unsafe details'),
    )
    const w = mount(AccessManagement, {
      props: { api, user: admin, groupId: group.id },
    })
    await flushPromises()
    await picker(w, '授权医院').get('select').setValue(hospital.id)
    await w.get('[data-testid="hospital-grant-form"]').trigger('submit')
    await flushPromises()
    expect(w.text()).toContain('该医院的授权记录已存在')
    expect(picker(w, '授权医院').get('select').element.value).toBe(hospital.id)
    expect(api.listHospitalGrants).toHaveBeenLastCalledWith(
      expect.objectContaining({ group_id: group.id, hospital_id: hospital.id }),
      expect.any(AbortSignal),
    )
    expect(w.text()).not.toContain('unsafe details')
    w.unmount()
  })
  it('suppresses completion of a prior subject write after navigation', async () => {
    const api = mockApi()
    let settle!: () => void
    api.createHospitalGrant.mockImplementationOnce(async (input) => {
      await new Promise<void>((r) => {
        settle = r
      })
      return { ...groupRule, ...input, id: 'g' }
    })
    const w = mount(AccessManagement, {
      props: { api, user: admin, groupId: group.id },
    })
    await flushPromises()
    await picker(w, '授权医院').get('select').setValue(hospital.id)
    await w.get('[data-testid="hospital-grant-form"]').trigger('submit')
    await w.setProps({ groupId: undefined, userId: operator.id })
    settle()
    await flushPromises()
    expect(w.text()).toContain(operator.username)
    expect(w.text()).not.toContain('医院授权已保存')
    w.unmount()
  })
  it('clears protected details on 403 and on actor change', async () => {
    const api = mockApi()
    let settle!: (r: HospitalAccessDiagnostics) => void
    api.diagnoseHospitalAccess.mockImplementationOnce(
      () =>
        new Promise((r) => {
          settle = r
        }),
    )
    const w = mount(AccessManagement, {
      props: { api, user: admin, userId: operator.id },
    })
    await flushPromises()
    const signal = api.diagnoseHospitalAccess.mock.calls[0][2]
    await w.setProps({ user: operator })
    expect(signal?.aborted).toBe(true)
    settle({
      ...page([]),
      user_id: operator.id,
      user_enabled: true,
      enforced: true,
      global_admin: false,
      access_pending: false,
      visible_total: 99,
    })
    await flushPromises()
    expect(w.text()).not.toContain('99')
    api.listAccessUsers.mockRejectedValueOnce(
      new ApiError(403, 'FORBIDDEN', 'sensitive reason'),
    )
    await w.setProps({ user: admin })
    await flushPromises()
    expect(w.text()).toContain('无权查看访问授权')
    expect(w.text()).not.toContain('sensitive reason')
    w.unmount()
  })
})
