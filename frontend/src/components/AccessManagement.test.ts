import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'
import type {
  AccessGroup,
  AccessGroupMember,
  AccessPage,
  HospitalGrantBatch,
  HospitalGrantBatchCommitInput,
  HospitalGrantBatchInput,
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
const extraHospital: Hospital = {
  ...hospital,
  id: 'extra-hospital',
  name: '第二家医院',
  external_hospital_id: 'H2',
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
  function batchItems(
    input: HospitalGrantBatchInput,
    commit: boolean,
  ): HospitalGrantBatch {
    return {
      items: input.hospital_ids.map((id) => {
        const existing =
          id === hospital.id && (input.group_id === group.id || direct)
        return {
          hospital_id: id,
          hospital_name:
            id === hospital.id ? hospital.name : extraHospital.name,
          disposition: existing ? 'EXISTS' : commit ? 'CREATED' : 'CREATE',
          grant_id: existing ? groupRule.id : commit ? 'direct' : null,
          starts_at: existing ? groupRule.starts_at : (input.starts_at ?? null),
          expires_at: existing
            ? '2035-05-13T12:00:00Z'
            : (input.expires_at ?? null),
          effective_now: true,
          hospital_ready: id === hospital.id,
        }
      }),
    }
  }
  return {
    listHospitals: vi
      .fn<ManagementClient['listHospitals']>()
      .mockResolvedValue(page([hospital])),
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
            (rule) =>
              (!query?.user_id || rule.user_id === query.user_id) &&
              (!query?.group_id || rule.group_id === query.group_id) &&
              (!query?.hospital_id || rule.hospital_id === query.hospital_id),
          ),
        )
      },
    ),
    createHospitalGrant: vi.fn(async (input: HospitalGrantInput) => {
      direct = true
      return { ...groupRule, ...input, id: 'direct' }
    }),
    previewHospitalGrants: vi.fn(async (input: HospitalGrantBatchInput) =>
      batchItems(input, false),
    ),
    createHospitalGrants: vi.fn(async (input: HospitalGrantBatchCommitInput) => {
      const batch = batchItems(input, true)
      if (
        input.user_id === operator.id &&
        input.hospital_ids.includes(hospital.id)
      )
        direct = true
      return batch
    }),
    previewAccessGroupJoin: vi.fn(async () => ({
      group_enabled: true,
      already_member: member,
      configured_hospital_total: 1,
      current_visible_total: member || direct ? 1 : 0,
      projected_visible_total: 1,
      added_visible_total: member || direct ? 0 : 1,
    })),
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
    expect(button(w, '加入已有用户组').attributes('aria-pressed')).toBe('true')
    await button(w, group.name).trigger('click')
    await flushPromises()
    expect(w.get('[data-testid="join-group-preview"]').text()).toContain(
      '预计新增可见 1 家',
    )
    await button(w, '确认加入').trigger('click')
    await flushPromises()
    expect(w.text()).toContain('保存后当前可见 1 家医院')
    await button(w, '单独授权医院').trigger('click')
    await flushPromises()
    await picker(w, '授权医院').get('input[type=checkbox]').setValue(true)
    await w.get('[data-testid="hospital-grant-form"]').trigger('submit')
    await flushPromises()
    expect(api.createHospitalGrants).not.toHaveBeenCalled()
    await button(w, '确认批量授权').trigger('click')
    await flushPromises()
    expect(api.createHospitalGrants).toHaveBeenCalledWith(
      {
        user_id: operator.id,
        hospital_ids: [hospital.id],
        expected_existing_grants: {},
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
  it('retains selections across pages and search and distinguishes new, existing, and not ready', async () => {
    const api = mockApi()
    api.listHospitals.mockImplementation(async (query) => {
      const offset = query?.offset ?? 0
      return query?.q
        ? page([hospital])
        : { ...page([offset ? extraHospital : hospital]), offset, total: 21 }
    })
    const w = mount(AccessManagement, {
      props: { api, user: admin, groupId: group.id },
    })
    await flushPromises()
    const hospitals = w.get('[data-testid="grant-hospital-picker"]')
    await hospitals.get('input[type=checkbox]').setValue(true)
    await button(w, '下一页').trigger('click')
    await flushPromises()
    await hospitals.get('input[type=checkbox]').setValue(true)
    await hospitals.get('input[type=search]').setValue('示例')
    await hospitals.get('form').trigger('submit')
    await flushPromises()
    expect(hospitals.text()).toContain('已选 2 家医院')
    expect(hospitals.findAll('input[type=checkbox]')).toHaveLength(1)
    expect(
      hospitals.get<HTMLInputElement>('input[type=checkbox]').element.checked,
    ).toBe(true)
    await w.get('[data-testid="hospital-grant-form"]').trigger('submit')
    await flushPromises()
    const preview = w.get('[data-testid="batch-grant-preview"]')
    expect(preview.text()).toContain('已授权（保留原有效期）')
    expect(preview.text()).toContain('待新增')
    expect(preview.text()).toContain('医院未就绪，暂不可见')
    expect(preview.text()).toContain('2035')
    await button(w, '确认批量授权').trigger('click')
    await flushPromises()
    expect(api.createHospitalGrants).toHaveBeenCalledTimes(1)
    expect(api.createHospitalGrants).toHaveBeenCalledWith(
      {
        group_id: group.id,
        hospital_ids: [hospital.id, extraHospital.id],
        expected_existing_grants: { [hospital.id]: groupRule.id },
        starts_at: null,
        expires_at: null,
      },
      expect.any(AbortSignal),
    )
    const result = w.get('[data-testid="batch-grant-result"]')
    expect(result.text()).toContain('已新增 1 家，已有授权 1 家，1 家尚未就绪')
    expect(result.text()).toContain('2035')
    expect(w.find('[data-testid="batch-grant-preview"]').exists()).toBe(false)
    w.unmount()
  })
  it('invalidates a delayed preview when its effective date changes', async () => {
    const api = mockApi()
    let settle!: (result: HospitalGrantBatch) => void
    api.listHospitals.mockResolvedValue(page([extraHospital]))
    api.previewHospitalGrants.mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          settle = resolve
        }),
    )
    const w = mount(AccessManagement, {
      props: { api, user: admin, groupId: group.id },
    })
    await flushPromises()
    await picker(w, '授权医院').get('input[type=checkbox]').setValue(true)
    const form = w.get('[data-testid="hospital-grant-form"]')
    await form.trigger('submit')
    await form.get('input[type=datetime-local]').setValue('2035-05-13T12:00')
    const fresh = await mockApi().previewHospitalGrants({
      group_id: group.id,
      hospital_ids: [extraHospital.id],
    })
    settle(fresh)
    await flushPromises()
    expect(w.find('[data-testid="batch-grant-preview"]').exists()).toBe(false)
    expect(api.createHospitalGrants).not.toHaveBeenCalled()
    await form.trigger('submit')
    await flushPromises()
    expect(button(w, '确认批量授权').element.disabled).toBe(false)
    w.unmount()
  })
  it('retains the selection but requires another preview if an existing grant changed', async () => {
    const api = mockApi()
    api.listHospitals.mockResolvedValue(page([extraHospital]))
    api.createHospitalGrants.mockRejectedValueOnce(
      new ApiError(409, 'HOSPITAL_ACCESS_BATCH_PREVIEW_STALE', 'Changed after preview'),
    )
    const w = mount(AccessManagement, {
      props: { api, user: admin, groupId: group.id },
    })
    await flushPromises()
    const hospitals = picker(w, '授权医院')
    await hospitals.get('input[type=checkbox]').setValue(true)
    await w.get('[data-testid="hospital-grant-form"]').trigger('submit')
    await flushPromises()
    await button(w, '确认批量授权').trigger('click')
    await flushPromises()
    expect(
      hospitals.get<HTMLInputElement>('input[type=checkbox]').element.checked,
    ).toBe(true)
    expect(w.find('[data-testid="batch-grant-preview"]').exists()).toBe(false)
    expect(w.find('[data-testid="batch-grant-result"]').exists()).toBe(false)
    expect(w.text()).toContain('预览后已有授权发生变化，本批尚未保存。请重新预览。')
    expect(api.createHospitalGrant).not.toHaveBeenCalled()
    w.unmount()
  })
  it('suppresses completion of a prior subject write after navigation', async () => {
    const api = mockApi()
    api.listHospitals.mockResolvedValue(page([extraHospital]))
    let settle!: (value: HospitalGrantBatch) => void
    api.createHospitalGrants.mockImplementationOnce(
      () =>
        new Promise((r) => {
          settle = r
        }),
    )
    const w = mount(AccessManagement, {
      props: { api, user: admin, groupId: group.id },
    })
    await flushPromises()
    await picker(w, '授权医院').get('input[type=checkbox]').setValue(true)
    await w.get('[data-testid="hospital-grant-form"]').trigger('submit')
    await flushPromises()
    const confirm = button(w, '确认批量授权')
    const repeated = confirm.trigger('click')
    await confirm.trigger('click')
    await repeated
    expect(api.createHospitalGrants).toHaveBeenCalledTimes(1)
    await w.setProps({ groupId: undefined, userId: operator.id })
    settle(
      await mockApi().createHospitalGrants({
        group_id: group.id,
        hospital_ids: [extraHospital.id],
        expected_existing_grants: {},
      }),
    )
    await flushPromises()
    expect(w.text()).toContain(operator.username)
    expect(w.find('[data-testid="batch-grant-result"]').exists()).toBe(false)
    w.unmount()
  })
  it('does not combine the hospital view with a pinned subject or retain its filter', async () => {
    const api = mockApi()
    const w = mount(AccessManagement, {
      props: { api, user: admin, userId: operator.id },
    })
    await flushPromises()
    await button(w, '按医院查授权规则').trigger('click')
    await flushPromises()
    await button(w, '示例医院（H1）').trigger('click')
    await flushPromises()
    expect(api.listHospitalGrants).toHaveBeenLastCalledWith(
      {
        user_id: undefined,
        group_id: undefined,
        hospital_id: hospital.id,
        offset: 0,
        limit: 20,
      },
      expect.any(AbortSignal),
    )
    expect(w.text()).toContain('用户组 · 团队 A')
    await button(w, '按对象办理').trigger('click')
    await flushPromises()
    expect(w.text()).toContain(operator.username)
    expect(api.listHospitalGrants).toHaveBeenLastCalledWith(
      expect.objectContaining({ user_id: operator.id, hospital_id: undefined }),
      expect.any(AbortSignal),
    )
    api.listHospitalGrants.mockClear()
    await button(w, '按医院查授权规则').trigger('click')
    await flushPromises()
    expect(api.listHospitalGrants).not.toHaveBeenCalled()
    w.unmount()
  })
  it('distinguishes same-named operators and shows the effect of joining a stopped group', async () => {
    const api = mockApi()
    const otherOperator = {
      ...operator,
      id: 'other',
      username: 'ops.local',
      auth_provider: 'LOCAL',
    }
    const stoppedGroup = {
      ...group,
      id: 'stopped',
      name: '已停用团队',
      enabled: false,
    }
    api.listAccessUsers.mockResolvedValue(page([operator, otherOperator]))
    api.listAccessGroups.mockResolvedValue({
      ...page([stoppedGroup]),
      enforced: true,
    })
    api.previewAccessGroupJoin.mockResolvedValue({
      group_enabled: false,
      already_member: false,
      configured_hospital_total: 2,
      current_visible_total: 0,
      projected_visible_total: 0,
      added_visible_total: 0,
    })
    const w = mount(AccessManagement, { props: { api, user: admin } })
    await flushPromises()
    await w.get('select').setValue('user')
    await flushPromises()
    expect(w.text()).toContain('样例运维（ops.local · 本地账号）')
    await button(w, '样例运维（ops.demo · 域账号）').trigger('click')
    await flushPromises()
    await button(w, '已停用团队（已停用）').trigger('click')
    await flushPromises()
    expect(api.previewAccessGroupJoin).toHaveBeenCalledWith(
      stoppedGroup.id,
      operator.id,
      expect.any(AbortSignal),
    )
    const preview = w.get('[data-testid="join-group-preview"]')
    expect(preview.text()).toContain('预计新增可见 0 家')
    expect(preview.text()).toContain('用户组已停用，当前不会增加医院访问范围')
    expect(api.addAccessGroupMember).not.toHaveBeenCalled()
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
