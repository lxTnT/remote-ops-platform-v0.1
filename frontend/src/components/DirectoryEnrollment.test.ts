import { mount, flushPromises } from '@vue/test-utils'
import { describe, expect, it, vi } from 'vitest'
import { ApiError, type PlatformApi } from '@/api/platform'
import DirectoryEnrollment from './DirectoryEnrollment.vue'

function fixture() {
  const subject = {
    directory_id: 'synthetic-directory',
    object_guid: 'synthetic-guid',
    login_name: 'Alice@synthetic.invalid',
    name: 'Synthetic employee',
    active: true,
  }
  const api = {
    getAuthMethods: vi
      .fn()
      .mockResolvedValue({
        local_enabled: true,
        ldap_enabled: true,
        ldap_configured: true,
      }),
    lookupDirectoryUser: vi.fn().mockResolvedValue(subject),
    approveDirectoryUser: vi
      .fn()
      .mockResolvedValue({ id: 'new-synthetic-user' }),
  }
  return { api, subject }
}

describe('individual domain user enrollment', () => {
  it('guides direct-bind employees to first login without an administrator directory search', async () => {
    const { api } = fixture()
    api.getAuthMethods.mockResolvedValue({
      ldap_enabled: true, ldap_configured: true, ldap_direct_bind: true,
    })
    const wrapper = mount(DirectoryEnrollment, { props: { api: api as unknown as PlatformApi } })
    await flushPromises()
    expect(wrapper.text()).toContain('首次使用域账号登录')
    expect(wrapper.find('form').exists()).toBe(false)
    expect(api.lookupDirectoryUser).not.toHaveBeenCalled()
    wrapper.unmount()
  })
  it('asks for a full sign-in name when a directory lookup is ambiguous', async () => {
    const { api } = fixture()
    api.lookupDirectoryUser.mockRejectedValue(new ApiError(409, 'DIRECTORY_USER_AMBIGUOUS', 'Ambiguous'))
    const wrapper = mount(DirectoryEnrollment, { props: { api: api as unknown as PlatformApi } })
    await flushPromises()
    await wrapper.get('input').setValue('Alice')
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(wrapper.get('[role=alert]').text()).toContain('完整域登录名')
    expect(wrapper.findAll('form')).toHaveLength(1)
    wrapper.unmount()
  })
  it('looks up one identity, defaults to operator, and sends only identity plus explicit platform fields', async () => {
    const { api, subject } = fixture()
    const wrapper = mount(DirectoryEnrollment, {
      props: { api: api as unknown as PlatformApi },
    })
    await flushPromises()
    await wrapper.get('input').setValue('Alice')
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(api.lookupDirectoryUser).toHaveBeenCalledExactlyOnceWith('Alice')
    expect(wrapper.text()).toContain(subject.login_name)
    expect(wrapper.text()).not.toContain(subject.directory_id)
    expect(wrapper.find('input[type="password"]').exists()).toBe(false)
    expect(wrapper.get('select').element.value).toBe('OPERATOR')
    await wrapper.findAll('form')[1]!.trigger('submit')
    await flushPromises()
    expect(api.approveDirectoryUser).toHaveBeenCalledExactlyOnceWith({
      directory_id: subject.directory_id,
      object_guid: subject.object_guid,
      name: subject.name,
      role: 'OPERATOR',
    })
    expect(wrapper.emitted('created')).toHaveLength(1)
    wrapper.unmount()
  })

  it('cannot approve a disabled directory subject', async () => {
    const { api, subject } = fixture()
    api.lookupDirectoryUser.mockResolvedValue({ ...subject, active: false })
    const wrapper = mount(DirectoryEnrollment, {
      props: { api: api as unknown as PlatformApi },
    })
    await flushPromises()
    await wrapper.get('input').setValue('Alice')
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(wrapper.text()).toContain('不能开通')
    expect(
      wrapper.get('button.primary-button').attributes('disabled'),
    ).toBeDefined()
    await wrapper.findAll('form')[1]!.trigger('submit')
    expect(api.approveDirectoryUser).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('ignores a lookup after unmount and prevents duplicate submits', async () => {
    const { api, subject } = fixture()
    let resolve!: (value: typeof subject) => void
    api.lookupDirectoryUser.mockImplementation(
      () =>
        new Promise((r) => {
          resolve = r
        }),
    )
    const wrapper = mount(DirectoryEnrollment, {
      props: { api: api as unknown as PlatformApi },
    })
    await flushPromises()
    await wrapper.get('input').setValue('Alice')
    await wrapper.get('form').trigger('submit')
    await wrapper.get('form').trigger('submit')
    expect(api.lookupDirectoryUser).toHaveBeenCalledTimes(1)
    expect(wrapper.get('input').attributes('disabled')).toBeDefined()
    wrapper.unmount()
    resolve(subject)
    await flushPromises()
    expect(wrapper.emitted('created')).toBeUndefined()
    expect(api.approveDirectoryUser).not.toHaveBeenCalled()
  })
})
