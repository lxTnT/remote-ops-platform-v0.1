import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'

import type {
  AccessGroup,
  AccessGroupMember,
  AccessManagementApi,
  AccessPage,
  HospitalAccessGrant,
  HospitalAccessPreview,
  HospitalGrantInput,
} from '@/api/admin'
import {
  ApiError,
  type CurrentUser,
  type Hospital,
  type LocalUser,
  type PlatformApi,
} from '@/api/platform'

import AccessManagement from './AccessManagement.vue'

const admin: CurrentUser = {
  id: 'admin-test',
  name: '测试管理员',
  role: 'ADMIN',
  status: 'ACTIVE',
}
const operator: LocalUser = {
  id: 'operator-test',
  username: 'test-operator',
  name: '测试运维',
  role: 'OPERATOR',
  status: 'ACTIVE',
  failed_attempts: 0,
  locked_until: null,
  password_change_required: false,
  auth_provider: 'LDAP',
}
const group: AccessGroup = {
  id: 'group-test',
  name: '浙南运维',
  description: null,
  enabled: true,
  member_count: 0,
}
const hospital: Hospital = {
  id: 'hospital-test',
  external_hospital_id: 'test',
  feishu_record_id: 'record-test',
  name: '测试医院',
  source_status: 'ACTIVE',
  enabled: true,
  remote_status: 'ENABLED',
  source_updated_at: null,
  last_synced_at: null,
}

function page<T>(items: T[]): AccessPage<T> {
  return { items, offset: 0, limit: 20, total: items.length }
}

function previewPage(
  items: HospitalAccessPreview['items'],
): HospitalAccessPreview {
  return { ...page(items), global_admin: false, user_id: operator.id }
}

function baseApi() {
  const groups: AccessGroup[] = []
  const members: AccessGroupMember[] = []
  const grants: HospitalAccessGrant[] = []
  return {
    listLocalUsers: vi.fn().mockResolvedValue([operator]),
    listHospitals: vi.fn().mockResolvedValue(page([hospital])),
    listAccessGroups: vi.fn(async () => ({
      ...page(
        groups.map((item) => ({ ...item, member_count: members.length })),
      ),
      limit: 100,
    })),
    createAccessGroup: vi.fn(async () => {
      groups.push(group)
      return group
    }),
    updateAccessGroup: vi.fn(async (_id, input: Partial<AccessGroup>) => {
      Object.assign(groups[0], input)
      return groups[0]
    }),
    listAccessGroupMembers: vi.fn(async () => page([...members])),
    addAccessGroupMember: vi.fn(async () => {
      members.push(operator)
      return { changed: true }
    }),
    removeAccessGroupMember: vi.fn(async () => {
      members.pop()
      return { changed: true }
    }),
    listHospitalGrants: vi.fn(async () => page([...grants])),
    createHospitalGrant: vi.fn(async (input: HospitalGrantInput) => {
      const item = {
        id: 'grant-test',
        hospital_id: input.hospital_id,
        hospital_name: hospital.name,
        user_id: input.user_id ?? null,
        group_id: input.group_id ?? null,
        starts_at: input.starts_at ?? null,
        expires_at: input.expires_at ?? null,
      }
      grants.push(item)
      return item
    }),
    revokeHospitalGrant: vi.fn(async () => {
      grants.pop()
      return { changed: true }
    }),
    previewHospitalAccess: vi.fn<AccessManagementApi['previewHospitalAccess']>(
      async () =>
        previewPage(
          grants.length
            ? [
                {
                  hospital_id: hospital.id,
                  hospital_name: hospital.name,
                  hospital_enabled: true,
                  groups: [group],
                  direct: false,
                },
              ]
            : [],
        ),
    ),
  } satisfies AccessManagementApi &
    Pick<PlatformApi, 'listHospitals' | 'listLocalUsers'>
}

afterEach(() => vi.restoreAllMocks())

describe('AccessManagement', () => {
  it('blocks operators and inactive administrators without loading management data', async () => {
    const api = baseApi()
    const wrapper = mount(AccessManagement, { props: { api, user: operator } })
    await flushPromises()

    expect(wrapper.text()).toContain('无权查看访问授权')
    expect(api.listLocalUsers).not.toHaveBeenCalled()
    await wrapper.setProps({ user: { ...admin, status: 'DISABLED' } })
    expect(wrapper.text()).toContain('无权查看访问授权')
    expect(api.listAccessGroups).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('configures group membership and a hospital grant, then previews and revokes it', async () => {
    const api = baseApi()
    const wrapper = mount(AccessManagement, { props: { api, user: admin } })
    await flushPromises()
    expect(wrapper.text()).toContain('当前配置用于预览，尚未应用到实际访问。')
    const groupForm = wrapper.get('[data-testid="access-group-form"]')
    await groupForm.get('input').setValue(group.name)
    await groupForm.trigger('submit')
    await flushPromises()
    expect(wrapper.text()).toContain('用户组已创建')

    const memberForm = wrapper.get('[data-testid="access-member-form"]')
    await memberForm.get('select').setValue(operator.id)
    await memberForm.trigger('submit')
    await flushPromises()
    expect(api.addAccessGroupMember).toHaveBeenCalledWith(
      group.id,
      operator.id,
      expect.any(AbortSignal),
    )
    expect(wrapper.text()).toContain('移除成员')

    await wrapper
      .get('[aria-label="访问授权栏目"] button:nth-child(2)')
      .trigger('click')
    await flushPromises()
    await wrapper.get('input[type="search"]').setValue(hospital.name)
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(api.listHospitals).toHaveBeenLastCalledWith(
      { q: hospital.name, offset: 0, limit: 20 },
      expect.any(AbortSignal),
    )
    await wrapper.get('.hospital-picker button').trigger('click')
    const grantForm = wrapper.get('[data-testid="hospital-grant-form"]')
    await grantForm.get('select[required]').setValue(group.id)
    await grantForm.trigger('submit')
    await flushPromises()
    expect(api.createHospitalGrant).toHaveBeenCalledWith(
      {
        group_id: group.id,
        hospital_id: hospital.id,
        starts_at: null,
        expires_at: null,
      },
      expect.any(AbortSignal),
    )

    await wrapper
      .get('[aria-label="访问授权栏目"] button:nth-child(3)')
      .trigger('click')
    await wrapper.get('[data-testid="preview-user"]').setValue(operator.id)
    await flushPromises()
    expect(wrapper.get('tbody').text()).toContain(hospital.name)
    expect(wrapper.get('tbody').text()).toContain(group.name)

    await wrapper
      .get('[aria-label="访问授权栏目"] button:nth-child(2)')
      .trigger('click')
    await flushPromises()
    vi.spyOn(window, 'confirm').mockReturnValue(true)
    await wrapper.get('tbody button').trigger('click')
    await flushPromises()
    expect(api.revokeHospitalGrant).toHaveBeenCalledWith(
      'grant-test',
      expect.any(AbortSignal),
    )
    expect(wrapper.text()).toContain('暂无授权配置')
    wrapper.unmount()
  })

  it('drops a stale preview on account change and redacts backend errors', async () => {
    const api = baseApi()
    let settle!: (result: HospitalAccessPreview) => void
    api.previewHospitalAccess.mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          settle = resolve
        }),
    )
    const wrapper = mount(AccessManagement, { props: { api, user: admin } })
    await flushPromises()
    await wrapper
      .get('[aria-label="访问授权栏目"] button:nth-child(3)')
      .trigger('click')
    await wrapper.get('[data-testid="preview-user"]').setValue(operator.id)
    const oldSignal = api.previewHospitalAccess.mock.calls[0][2]
    await wrapper.setProps({ user: operator })
    expect(oldSignal?.aborted).toBe(true)
    settle(
      previewPage([
        {
          hospital_id: hospital.id,
          hospital_name: hospital.name,
          hospital_enabled: true,
          direct: true,
          groups: [],
        },
      ]),
    )
    await flushPromises()
    expect(wrapper.text()).not.toContain(hospital.name)

    api.listLocalUsers.mockRejectedValueOnce(
      new ApiError(403, 'FORBIDDEN', 'provider secret details'),
    )
    await wrapper.setProps({ user: admin })
    await flushPromises()
    expect(wrapper.text()).toContain('无权查看访问授权')
    expect(wrapper.text()).not.toContain('provider secret details')
    wrapper.unmount()
  })
})
