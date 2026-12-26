import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'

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
    ['OPERATOR', '保存密码', 'sign-in'],
    ['OPERATOR', '安装证书', 'browser-trust'],
    ['OPERATOR', '证书安装包 ZIP', 'browser-trust'],
    ['OPERATOR', '申请工作空间', 'request-workspace'],
    ['OPERATOR', '等待网络地址分配', 'request-workspace'],
    ['OPERATOR', '常用医院', 'request-workspace'],
    ['OPERATOR', '释放', 'session-lifecycle'],
    ['OPERATOR', '配对码', 'collaboration'],
    ['OPERATOR', '剪贴板', 'file-transfer'],
    ['OPERATOR', '上传 下载', 'file-transfer'],
    ['OPERATOR', '报障', 'operator-troubleshooting'],
    ['ADMIN', '编辑连接', 'windows-assets'],
    ['ADMIN', 'Guest Agent DHCP', 'windows-assets'],
    ['ADMIN', '资产网络异常', 'release-recovery'],
    ['ADMIN', '自动启停', 'windows-assets'],
    ['ADMIN', '恢复快照', 'vm-snapshots'],
    ['ADMIN', '配置医院远程访问', 'hospital-environment'],
    ['ADMIN', '重置密码', 'account-management'],
    ['ADMIN', '用户组 添加成员', 'account-management'],
    ['ADMIN', '批量授权', 'hospital-access'],
    ['ADMIN', '释放异常', 'release-recovery'],
    ['ADMIN', '飞书同步', 'platform-health'],
    ['ADMIN', '容量保护', 'platform-health'],
    ['ADMIN', '访问与证书', 'https-settings'],
    ['ADMIN', '下载 Windows 证书安装包', 'https-settings'],
    ['ADMIN', '历史租约', 'audit-sessions'],
  ] as const)('%s finds the guide for %s', async (audience, query, chapterId) => {
    const wrapper = mount(UserManual, { props: { audience } })
    await wrapper.get('input[type="search"]').setValue(query)
    const links = wrapper.findAll('.manual-chapter-link')
    expect(links.map((link) => link.attributes('href'))).toContain(
      `/help?chapter=${chapterId}`,
    )
    wrapper.unmount()
  })

  it('excludes admin-only operations from operator search', async () => {
    const wrapper = mount(UserManual, { props: { audience: 'OPERATOR' } })
    await wrapper.get('input[type="search"]').setValue('重置密码')
    expect(wrapper.text()).toContain('没有找到相关章节')
    wrapper.unmount()
  })
})
