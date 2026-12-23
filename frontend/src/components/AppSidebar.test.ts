import { mount } from '@vue/test-utils'
import { describe, expect, it, vi } from 'vitest'

import AppSidebar from './AppSidebar.vue'

const operator = {
  id: 'operator-redacted',
  name: '脱敏运维',
  role: 'OPERATOR' as const,
  status: 'ACTIVE' as const,
}

const admin = {
  id: 'admin-redacted',
  name: '脱敏管理员',
  role: 'ADMIN' as const,
  status: 'ACTIVE' as const,
}

describe('AppSidebar', () => {
  it('shows the operator dashboard and task entries, and marks the selected route', async () => {
    const navigate = vi.fn()
    const wrapper = mount(AppSidebar, {
      props: { user: operator, route: { name: 'sessions' }, navigate },
    })

    expect(wrapper.text()).toContain('平台概览')
    expect(wrapper.text()).toContain('医院目录')
    expect(wrapper.text()).toContain('我的会话')
    expect(wrapper.text()).not.toContain('同步状态')
    expect(wrapper.text()).not.toContain('用户管理')
    expect(wrapper.text()).not.toContain('系统健康')
    expect(wrapper.find('[data-testid="sidebar-audit"]').exists()).toBe(false)
    expect(wrapper.get('[aria-current="page"]').text()).toContain('我的会话')
    expect(wrapper.findAll('.sidebar-group')).toHaveLength(1)
    const dashboardLink = wrapper.get('a[data-route="dashboard"]')
    expect(dashboardLink.attributes('href')).toBe('/dashboard')
    await dashboardLink.trigger('click')
    expect(navigate).toHaveBeenCalledWith({ name: 'dashboard' })
    await wrapper.setProps({ route: { name: 'dashboard' } })
    expect(wrapper.get('[aria-current="page"]').text()).toBe('平台概览')
  })

  it('groups every existing administrator route and navigates without changing route contracts', async () => {
    const navigate = vi.fn()
    const wrapper = mount(AppSidebar, {
      props: { user: admin, route: { name: 'admin-dashboard' }, navigate },
    })

    expect(wrapper.findAll('.sidebar-group').map((group) => group.get('.sidebar-group-label, summary').text())).toEqual([
      '核心工作', '运维管理', '审计中心', '系统管理', '用户与权限',
    ])
    expect(wrapper.text()).toContain('用户与权限')
    await wrapper.get('a[data-route="admin-groups"]').trigger('click')
    expect(navigate).toHaveBeenCalledWith({ name: 'admin-groups' })
    expect(wrapper.text()).toContain('运维管理')
    expect(wrapper.text()).toContain('系统管理')
    expect(wrapper.text()).toContain('会话与占用')
    expect(wrapper.get('[aria-current="page"]').text()).toContain(
      '会话与占用',
    )

    const audit = wrapper.get('[data-testid="sidebar-audit"]')
    expect(audit.get('summary').text()).toBe('审计中心')
    expect(audit.findAll('h3').map((heading) => heading.text())).toEqual([
      '会话审计', '日志审计', '任务审计',
    ])
    await audit.get('a[data-audit-view="collaborations"]').trigger('click')
    expect(navigate).toHaveBeenCalledWith({ name: 'admin-audit', auditView: 'collaborations' })
    await audit.get('a[data-audit-view="files"]').trigger('click')
    expect(navigate).toHaveBeenCalledWith({ name: 'admin-audit', auditView: 'files' })
    await wrapper.setProps({ route: { name: 'admin-audit', auditView: 'files', leaseTimelineId: 'lease-ref' } })
    expect(audit.get('[aria-current="page"]').text()).toBe('文件传输')
    expect(audit.attributes('open')).toBeDefined()
    await wrapper.get('a[data-route="admin-ops-health"]').trigger('click')
    expect(navigate).toHaveBeenCalledWith({ name: 'admin-ops-health' })
  })

  it('keeps the directory route selected while viewing a hospital detail', () => {
    const wrapper = mount(AppSidebar, {
      props: { user: operator, route: { name: 'hospital', id: 'hospital-ref' } },
    })

    expect(wrapper.get('[aria-current="page"]').attributes('data-route')).toBe(
      'directory',
    )
  })

  it('uses a positive count only for an active operator and opens the invitation area', async () => {
    const navigate = vi.fn()
    const wrapper = mount(AppSidebar, {
      props: { user: operator, route: { name: 'directory' }, pendingInvitationCount: 2, navigate },
    })
    const sessionsLink = wrapper.get('[data-route="sessions"]')
    expect(sessionsLink.attributes('aria-label')).toBe('我的会话，2 条待处理协作邀请')
    expect(sessionsLink.attributes('href')).toBe('/sessions?section=invitations')
    expect(sessionsLink.get('[data-testid="collaboration-invite-badge"]').text()).toBe('2')
    await sessionsLink.trigger('click')
    expect(navigate).toHaveBeenLastCalledWith({ name: 'sessions', showInvitations: true })

    await wrapper.setProps({ user: { ...operator, status: 'DISABLED' } })
    expect(sessionsLink.find('[data-testid="collaboration-invite-badge"]').exists()).toBe(false)
    expect(sessionsLink.attributes('aria-label')).toBeUndefined()
    await sessionsLink.trigger('click')
    expect(navigate).toHaveBeenLastCalledWith({ name: 'sessions' })

    await wrapper.setProps({ user: admin })
    expect(sessionsLink.find('[data-testid="collaboration-invite-badge"]').exists()).toBe(false)
    await wrapper.setProps({ user: operator, pendingInvitationCount: null })
    expect(sessionsLink.find('[data-testid="collaboration-invite-badge"]').exists()).toBe(false)
  })
})
