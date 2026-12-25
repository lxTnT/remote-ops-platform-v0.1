import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'

import { manualChapters } from '@/userManualContent'
import UserManual from './UserManual.vue'

describe('UserManual', () => {
  it('opens the requested chapter and provides an illustrated guide', async () => {
    const wrapper = mount(UserManual, { props: { audience: 'ADMIN' } })
    expect(wrapper.get('article').attributes('data-chapter-id')).toBe('windows-assets')
    expect(wrapper.get('article img').attributes('alt')).toBeTruthy()
    expect(wrapper.get('[aria-current="location"]').attributes('href')).toBe('/help?chapter=windows-assets')

    await wrapper.setProps({ chapterId: 'request-workspace' })
    expect(wrapper.get('article').attributes('data-chapter-id')).toBe('request-workspace')
    expect(wrapper.findAll('article ol li').length).toBeGreaterThan(1)
  })

  it('uses the visible operator guide when sent an administrator link', () => {
    const wrapper = mount(UserManual, {
      props: { audience: 'OPERATOR', chapterId: 'windows-assets' },
    })
    expect(wrapper.get('article').attributes('data-chapter-id')).toBe('sign-in')
    expect(wrapper.find('a[href="/help?chapter=windows-assets"]').exists()).toBe(false)
  })

  it('filters by keywords and restores visible chapters after clearing the search', async () => {
    const wrapper = mount(UserManual, { props: { audience: 'OPERATOR' } })
    const search = wrapper.get('input[type="search"]')
    await search.setValue('RDP')
    expect(wrapper.find('a[href="/help?chapter=request-workspace"]').exists()).toBe(true)

    await search.setValue('不存在的章节123abc')
    expect(wrapper.text()).toContain('没有找到相关章节')
    expect(wrapper.find('article').exists()).toBe(false)
    expect(wrapper.get('[role="status"]').text()).toContain('0')

    await wrapper.get('button').trigger('click')
    expect(wrapper.get('article').attributes('data-chapter-id')).toBe('sign-in')
  })

  it.each([
    ['登录', 'sign-in'],
    ['申请工作空间', 'request-workspace'],
    ['释放', 'session-lifecycle'],
    ['协作', 'collaboration'],
    ['文件中转', 'file-transfer'],
    ['报障', 'operator-troubleshooting'],
    ['Windows 资产', 'windows-assets'],
    ['配置医院远程访问', 'hospital-environment'],
    ['授权管理', 'hospital-access'],
    ['释放异常', 'release-recovery'],
    ['访问与证书', 'https-settings'],
    ['审计中心', 'audit-sessions'],
  ] as const)('finds the %s core guide', async (query, chapterId) => {
    const wrapper = mount(UserManual, { props: { audience: 'ADMIN' } })
    await wrapper.get('input[type="search"]').setValue(query)
    const links = wrapper.findAll('.manual-chapter-link')
    expect(links.map((link) => link.attributes('href'))).toContain(
      `/help?chapter=${chapterId}`,
    )
    wrapper.unmount()
  })

  it('keeps every chapter searchable by its title and core keywords', () => {
    for (const chapter of manualChapters) {
      expect(chapter.keywords.length).toBeGreaterThan(0)
      expect(chapter.keywords).toContain(chapter.title)
      expect(chapter.steps.length).toBeGreaterThan(0)
    }
  })
})
