import { flushPromises, mount } from '@vue/test-utils'
import { describe, expect, it, vi } from 'vitest'
import type {
  AccessPageQuery,
  NamedGrantRuleDetail,
  NamedGrantRuleInput,
  NamedGrantRulePreview,
} from '@/api/admin'
import { ApiError, type CurrentUser } from '@/api/platform'
import AccessManagement from './AccessManagement.vue'
import type { ManagementClient } from './accessQueries'

const admin: CurrentUser = {
  id: 'qa-admin',
  name: '示例管理员',
  role: 'ADMIN',
  status: 'ACTIVE',
}
const all = Array.from({ length: 132 }, (_, i) => ({
  id: 'hospital-' + (i + 1),
  name: '示例医院' + (i + 1),
  external_hospital_id: 'TEST-' + (i + 1),
}))
const dates = {
  starts_at: '2026-11-01T09:10:11.123456Z',
  expires_at: '2031-04-01T08:09:55.654321Z',
}
function fixture(count = 30) {
  const rule: NamedGrantRuleDetail = {
    id: 'stable-rule',
    name: '华东日常运维',
    group_id: 'east',
    user_id: null,
    subject_name: '示例华东组',
    hospital_count: count,
    hospitals: all.slice(0, count),
    revision_token: 'baseline',
    ...dates,
  }
  function differences(input: NamedGrantRuleInput): NamedGrantRulePreview {
    const previous = new Set(
      input.rule_id ? rule.hospitals.map((h) => h.id) : [],
    )
    const chosen = new Set(input.hospital_ids)
    return {
      rule_id: input.rule_id ?? null,
      as_of: '2026-12-04T01:00:00Z',
      preview_token: 'sample-token',
      added: all.filter((h) => chosen.has(h.id) && !previous.has(h.id)),
      retained: all.filter((h) => chosen.has(h.id) && previous.has(h.id)),
      removed: all.filter((h) => !chosen.has(h.id) && previous.has(h.id)),
      impact: [],
    }
  }
  const api = {
    listGrantRules: vi.fn(async () => ({
      items: [{ ...rule }],
      total: 1,
      limit: 20,
      offset: 0,
    })),
    getGrantRule: vi.fn(async () => ({
      ...rule,
      hospitals: [...rule.hospitals],
    })),
    listHospitals: vi.fn(async (query: AccessPageQuery & { q?: string }) => {
      const offset = query.offset ?? 0,
        limit = query.limit ?? 20
      const filtered = all.filter((h) => !query.q || h.name.includes(query.q))
      return {
        items: filtered.slice(offset, offset + limit),
        offset,
        limit,
        total: filtered.length,
      }
    }),
    listAccessGroups: vi.fn(async () => ({
      items: [{ id: 'east', name: '示例华东组', enabled: true }],
      limit: 20,
      offset: 0,
      total: 1,
    })),
    listAccessUsers: vi.fn(async () => ({
      items: [
        {
          id: 'sam',
          name: '示例同事',
          username: 'sam.demo',
          auth_provider: 'LDAP',
        },
      ],
      limit: 20,
      offset: 0,
      total: 1,
    })),
    previewGrantRule: vi.fn(async (input: NamedGrantRuleInput) =>
      differences(input),
    ),
    applyGrantRule: vi.fn(async (input: NamedGrantRuleInput) => {
      rule.name = input.name
      rule.user_id = input.subject.user_id ?? null
      rule.group_id = input.subject.group_id ?? null
      rule.subject_name = rule.group_id ? '示例华东组' : '示例同事'
      rule.hospitals = all.filter((h) => input.hospital_ids.includes(h.id))
      rule.hospital_count = rule.hospitals.length
      return { rule_id: rule.id, changed: true }
    }),
  }
  const mountPage = (user: CurrentUser = admin) =>
    mount(AccessManagement, {
      props: { api: api as unknown as ManagementClient, user },
    })
  return { rule, api, mountPage, differences }
}

describe('named grant rule management', () => {
  it('shows thirty hospitals as one rule and loads the actual hospital names on demand', async () => {
    const { mountPage, api } = fixture()
    const w = mountPage()
    await flushPromises()
    expect(w.findAll('[data-testid="named-rule-row"]')).toHaveLength(1)
    expect(w.get('[data-testid="named-rule-row"]').text()).toContain(
      '30 家医院',
    )
    expect(w.text()).not.toContain('示例医院1')
    expect(api.getGrantRule).not.toHaveBeenCalled()
    await w.get('[data-testid="named-rule-detail"]').trigger('click')
    await flushPromises()
    expect(
      w.get('[data-testid="named-rule-hospitals"]').findAll('li'),
    ).toHaveLength(30)
    w.unmount()
  })

  it('edits the same rule across hospital pages, changes its principal and retains original timestamp precision', async () => {
    const { mountPage, api, rule } = fixture()
    const w = mountPage()
    await flushPromises()
    await w.get('[data-testid="named-rule-edit"]').trigger('click')
    await flushPromises()
    await w.get('[data-testid="rule-name"]').setValue('研发临时支援')
    await w.get('[data-testid="rule-subject-kind"]').setValue('user')
    await flushPromises()
    await w
      .get('[data-testid="rule-subject-picker"] .access-picker-results button')
      .trigger('click')
    const picker = w.get('[data-testid="rule-hospital-picker"]')
    await picker.findAll('input[type="checkbox"]')[0].setValue(false)
    const next = picker.findAll('button').find((b) => b.text() === '下一页')!
    await next.trigger('click')
    await flushPromises()
    await picker.findAll('input[type="checkbox"]')[10].setValue(true)
    await picker.get('input[type="search"]').setValue('示例医院31')
    await picker.get('form').trigger('submit')
    await flushPromises()
    expect(
      picker.get<HTMLInputElement>('input[type="checkbox"]').element.checked,
    ).toBe(true)

    await w.get('[data-testid="rule-preview"]').trigger('click')
    await flushPromises()
    const expectedIds = all.slice(1, 31).map((h) => h.id)
    expect(api.previewGrantRule).toHaveBeenLastCalledWith(
      {
        name: '研发临时支援',
        rule_id: rule.id,
        expected_revision: 'baseline',
        subject: { user_id: 'sam' },
        hospital_ids: expectedIds,
        ...dates,
      },
      expect.any(AbortSignal),
    )
    expect(w.get('[data-testid="rule-review"]').text()).toContain(
      '新增 1 家，移除 1 家，保留 29 家',
    )
    expect(api.applyGrantRule).not.toHaveBeenCalled()
    await w.get('[data-testid="rule-confirm"]').trigger('click')
    await flushPromises()
    expect(api.applyGrantRule).toHaveBeenCalledTimes(1)
    expect(api.getGrantRule).toHaveBeenCalledTimes(2)
    expect(w.get('[data-testid="named-rule-hospitals"]').text()).toContain(
      '示例医院31',
    )
    expect(w.findAll('[data-testid="named-rule-row"]')).toHaveLength(1)
    w.unmount()
  })

  it('can preview a large historical rule when only the name changes and refuses a stale confirmation', async () => {
    const { mountPage, api, rule } = fixture(130)
    const w = mountPage()
    await flushPromises()
    await w.get('[data-testid="named-rule-edit"]').trigger('click')
    await flushPromises()
    await w.get('[data-testid="rule-name"]').setValue('新规则名称')
    await w.get('[data-testid="rule-preview"]').trigger('click')
    await flushPromises()
    expect(w.get('[data-testid="rule-review"]').text()).toContain('保留 130 家')
    api.applyGrantRule.mockRejectedValueOnce(
      new ApiError(409, 'GRANT_RULE_PREVIEW_STALE', 'changed'),
    )
    await w.get('[data-testid="rule-confirm"]').trigger('click')
    await flushPromises()
    expect(w.find('[data-testid="rule-confirm"]').exists()).toBe(false)
    expect(
      w.get('[data-testid="rule-preview"]').attributes('disabled'),
    ).toBeDefined()
    expect(
      w.get<HTMLInputElement>('[data-testid="rule-name"]').element.value,
    ).toBe('新规则名称')
    rule.name = '另一位管理员的名称'
    rule.revision_token = 'current-version'
    await w.get('[role="alert"] button').trigger('click')
    await flushPromises()
    expect(
      w.get<HTMLInputElement>('[data-testid="rule-name"]').element.value,
    ).toBe(rule.name)
    expect(api.applyGrantRule).toHaveBeenCalledTimes(1)
    w.unmount()
  })

  it('shows a conflicting owner and does not allow a superseded hospital preview to be confirmed', async () => {
    const { mountPage, api, differences } = fixture()
    const w = mountPage()
    await flushPromises()
    await w.get('[data-testid="named-rule-create"]').trigger('click')
    await flushPromises()
    await w.get('[data-testid="rule-name"]').setValue('巡检组例行使用')
    await w
      .get('[data-testid="rule-subject-picker"] .access-picker-results button')
      .trigger('click')
    const boxes = w
      .get('[data-testid="rule-hospital-picker"]')
      .findAll('input[type="checkbox"]')
    await boxes[0].setValue(true)
    let settle!: (row: NamedGrantRulePreview) => void
    let pending!: NamedGrantRuleInput
    api.previewGrantRule.mockImplementationOnce((input) => {
      pending = input
      return new Promise((done) => {
        settle = done
      })
    })
    await w.get('[data-testid="rule-preview"]').trigger('click')
    await boxes[1].setValue(true)
    settle(differences(pending))
    await flushPromises()
    expect(w.find('[data-testid="rule-confirm"]').exists()).toBe(false)
    api.previewGrantRule.mockRejectedValueOnce(
      new ApiError(409, 'GRANT_RULE_HOSPITAL_CONFLICT', 'conflict', [
        {
          hospital_id: all[0].id,
          hospital_name: all[0].name,
          rule_name: '已有巡检规则',
        },
      ]),
    )
    await w.get('[data-testid="rule-preview"]').trigger('click')
    await flushPromises()
    expect(w.get('[role="alert"]').text()).toContain('示例医院1 · 已有巡检规则')
    expect(api.applyGrantRule).not.toHaveBeenCalled()
    w.unmount()
  })

  it('leaves named rules behind the administrator permission boundary', async () => {
    const { mountPage, api } = fixture()
    const w = mountPage({ ...admin, role: 'OPERATOR' })
    await flushPromises()
    expect(w.text()).toContain('无权查看访问授权')
    expect(api.listGrantRules).not.toHaveBeenCalled()
    w.unmount()
  })
})
