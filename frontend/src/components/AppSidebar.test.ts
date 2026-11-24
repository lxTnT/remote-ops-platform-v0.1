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
  it('shows only the two operator task entries and marks the selected route', () => {
    const wrapper = mount(AppSidebar, {
      props: { user: operator, routeName: 'sessions' },
    })

    expect(wrapper.text()).toContain('医院目录')
    expect(wrapper.text()).toContain('我的会话')
    expect(wrapper.text()).not.toContain('同步状态')
    expect(wrapper.text()).not.toContain('用户管理')
    expect(wrapper.text()).not.toContain('系统健康总览')
    expect(wrapper.get('[aria-current="page"]').text()).toContain('我的会话')
    expect(wrapper.findAll('.sidebar-group')).toHaveLength(1)
  })

  it('groups every existing administrator route and navigates without changing route contracts', async () => {
    const navigate = vi.fn()
    const wrapper = mount(AppSidebar, {
      props: { user: admin, routeName: 'admin-dashboard', navigate },
    })

    expect(wrapper.findAll('.sidebar-group')).toHaveLength(3)
    expect(wrapper.text()).toContain('运维管理')
    expect(wrapper.text()).toContain('系统管理')
    expect(wrapper.text()).toContain('工作空间看板')
    expect(wrapper.get('[aria-current="page"]').text()).toContain(
      '工作空间看板',
    )

    await wrapper.get('button[data-route="admin-audit"]').trigger('click')
    expect(navigate).toHaveBeenCalledWith({ name: 'admin-audit' })
    await wrapper.get('button[data-route="admin-ops-health"]').trigger('click')
    expect(navigate).toHaveBeenCalledWith({ name: 'admin-ops-health' })
  })

  it('keeps the directory route selected while viewing a hospital detail', () => {
    const wrapper = mount(AppSidebar, {
      props: { user: operator, routeName: 'hospital' },
    })

    expect(wrapper.get('[aria-current="page"]').attributes('data-route')).toBe(
      'directory',
    )
  })
})
