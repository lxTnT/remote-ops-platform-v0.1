import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'
import StatePanel from './StatePanel.vue'

describe('StatePanel', () => {
  it('retains compatible error and loading props and distinguishes a permission action', async () => {
    const wrapper = mount(StatePanel, { props: { title: '示例状态', severity: 'error', headingLevel: 3 } })
    expect(wrapper.get('[role="alert"]').classes()).toContain('state-panel-error')
    expect(wrapper.get('h3').text()).toBe('示例状态')
    await wrapper.setProps({ variant: 'forbidden', actionLabel: '重试' })
    expect(wrapper.get('[role="status"]').classes()).toContain('state-panel-forbidden')
    expect(wrapper.get('button').text()).toBe('重新检查权限')
    await wrapper.get('button').trigger('click')
    expect(wrapper.emitted('retry')).toHaveLength(1)
    await wrapper.setProps({ variant: undefined, severity: undefined, loading: true })
    expect(wrapper.get('[role="status"]').attributes('aria-busy')).toBe('true')
    expect(wrapper.get('progress').attributes('aria-label')).toBe('示例状态')
    wrapper.unmount()
  })
})
