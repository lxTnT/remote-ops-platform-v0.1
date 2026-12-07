import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { type CurrentUser, type Hospital, platformApi } from '@/api/platform'
import { parseRoute } from '@/router'

import HospitalDirectory from './HospitalDirectory.vue'

const admin: CurrentUser = {
  id: 'admin-A',
  name: '测试管理员',
  role: 'ADMIN',
  status: 'ACTIVE',
}
const items: Hospital[] = [81, 82].map((number) => ({
  id: `00000000-0000-4000-8000-${String(number).padStart(12, '0')}`,
  name: '合成医院' + number,
  external_hospital_id: 'H-' + number,
  feishu_record_id: null,
  remote_status: 'ENABLED',
  source_status: 'ACTIVE',
  enabled: true,
  source_updated_at: null,
  last_synced_at: null,
}))

function directoryApi() {
  return {
    ...platformApi,
    listHospitals: vi
      .fn()
      .mockResolvedValue({ items, offset: 80, limit: 20, total: 101 }),
    listMyLeases: vi
      .fn()
      .mockResolvedValue({ items: [], total: 0, offset: 0, limit: 20 }),
  }
}

enableAutoUnmount(afterEach)
afterEach(() => {
  vi.restoreAllMocks()
  window.localStorage.clear()
  window.history.replaceState({}, '', '/')
})

describe('hospital directory administrator layout', () => {
  it('shares the current page, filters, favorite state, and order across layouts without a query', async () => {
    window.history.replaceState(
      {},
      '',
      '/?q=合成&remote_status=ENABLED&offset=80',
    )
    const api = directoryApi()
    const wrapper = mount(HospitalDirectory, { props: { api, user: admin } })
    await flushPromises()
    const location = window.location.href
    const menu = wrapper.get('[aria-label="目录显示方式"]')
    const tableRows = wrapper.findAll('.directory-table tbody tr')
    expect(tableRows.map((row) => row.get('th').text())).toEqual(
      items.map((item) => item.name + ' ' + item.external_hospital_id),
    )
    expect(tableRows[0]!.text()).toContain('已接入')
    expect(tableRows[0]!.text()).toContain('暂无记录')
    expect(tableRows[0]!.text()).toContain('启用')
    const favorite = '[data-testid="hospital-favorite-toggle"]'
    await tableRows[1]!.get(favorite).trigger('click')
    const page = wrapper.get('nav[aria-label="医院目录分页"]').text()
    await menu.findAll('button')[1]!.trigger('click')
    expect(wrapper.findAll('.hospital-card h2').map((el) => el.text())).toEqual(
      items.map((item) => item.name),
    )
    expect(
      wrapper
        .findAll('.hospital-card')[1]!
        .get(favorite)
        .attributes('aria-label'),
    ).toBe(`取消收藏 ${items[1]!.name}`)
    expect(wrapper.get('nav[aria-label="医院目录分页"]').text()).toBe(page)
    await menu.findAll('button')[0]!.trigger('click')
    expect(
      wrapper
        .findAll('.directory-table tbody tr')[1]!
        .get(favorite)
        .attributes('aria-pressed'),
    ).toBe('true')
    expect(window.location.href).toBe(location)
    expect(api.listHospitals).toHaveBeenCalledOnce()
  })

  it('keeps the card actions independent and restores focus when the administrator dismisses its menu', async () => {
    window.history.replaceState({}, '', '/?offset=80')
    const wrapper = mount(HospitalDirectory, {
      props: { api: directoryApi(), user: admin },
      attachTo: document.body,
    })
    await flushPromises()
    await wrapper.findAll('[aria-label="目录显示方式"] button')[1]!.trigger('click')
    const card = wrapper.findAll('.hospital-card')[1]!
    const menu = card.get<HTMLDetailsElement>('details')
    const trigger = menu.get<HTMLElement>('summary')
    const configuration = menu.get<HTMLElement>('[data-testid="configure-directory-hospital"]')
    expect(trigger.attributes('aria-label')).toBe(`${items[1]!.name} 的更多操作`)
    expect(configuration.attributes('href')).toContain(`hospital_id=${items[1]!.id}`)
    await card.get('[data-testid="hospital-favorite-toggle"]').trigger('click')
    expect(window.location.pathname).toBe('/')

    menu.element.open = true
    await menu.trigger('toggle')
    configuration.element.focus()
    await configuration.trigger('keydown', { key: 'Escape' })
    expect(menu.element.open).toBe(false)
    expect(document.activeElement).toBe(trigger.element)

    menu.element.open = true
    await menu.trigger('toggle')
    await configuration.trigger('click')
    expect(menu.element.open).toBe(false)
    expect(parseRoute()).toEqual({ name: 'admin-resources', initialHospitalId: items[1]!.id })
  })

  it('opens the selected hospital configuration and restores the original directory URL on browser Back', async () => {
    window.history.replaceState({}, '', '/?offset=80')
    const api = directoryApi()
    const wrapper = mount(HospitalDirectory, { props: { api, user: admin } })
    await flushPromises()
    const directoryUrl = window.location.href
    await wrapper
      .findAll('[data-testid="configure-directory-hospital"]')[1]!
      .trigger('click')
    expect(parseRoute()).toEqual({
      name: 'admin-resources',
      initialHospitalId: items[1]!.id,
    })
    wrapper.unmount()
    const returned = new Promise((resolve) =>
      window.addEventListener('popstate', resolve, { once: true }),
    )
    window.history.back()
    await returned
    expect(window.location.href).toBe(directoryUrl)
    mount(HospitalDirectory, { props: { api, user: admin } })
    await flushPromises()
    expect(api.listHospitals).toHaveBeenLastCalledWith(
      expect.objectContaining({ offset: 80 }),
      expect.any(AbortSignal),
    )
  })

  it('persists preferences for the same administrator and isolates other administrators and operators', async () => {
    const api = directoryApi()
    let wrapper = mount(HospitalDirectory, { props: { api, user: admin } })
    await flushPromises()
    await wrapper
      .findAll('[aria-label="目录显示方式"] button')[1]!
      .trigger('click')
    wrapper.unmount()
    wrapper = mount(HospitalDirectory, { props: { api, user: admin } })
    await flushPromises()
    expect(wrapper.find('.hospital-card').exists()).toBe(true)
    await wrapper.setProps({ user: { ...admin, id: 'admin-B' } })
    await flushPromises()
    expect(wrapper.find('.directory-table').exists()).toBe(true)
    await wrapper.setProps({ user: { ...admin, role: 'OPERATOR' } })
    await flushPromises()
    expect(wrapper.find('.hospital-card').exists()).toBe(true)
    expect(wrapper.find('[aria-label="目录显示方式"]').exists()).toBe(false)
    expect(
      wrapper.find('[data-testid="configure-directory-hospital"]').exists(),
    ).toBe(false)
  })

  it('keeps layout controls usable with unavailable browser storage', async () => {
    vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => {
      throw new Error('unavailable')
    })
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new Error('unavailable')
    })
    const wrapper = mount(HospitalDirectory, {
      props: { api: directoryApi(), user: admin },
    })
    await flushPromises()
    expect(wrapper.find('.directory-table').exists()).toBe(true)
    await wrapper
      .findAll('[aria-label="目录显示方式"] button')[1]!
      .trigger('click')
    expect(wrapper.find('.hospital-card').exists()).toBe(true)
  })
})
