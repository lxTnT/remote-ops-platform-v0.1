import { afterEach, describe, expect, it } from 'vitest'

import {
  navigate,
  navigateToDirectoryPreservingSearch,
  parseRoute,
} from './router'

describe('router query context', () => {
  afterEach(() => {
    window.history.replaceState({}, '', '/')
  })

  it('retains directory query state when entering and leaving a hospital detail', () => {
    window.history.replaceState(
      {},
      '',
      '/?q=脱敏医院&remote_status=ENABLED&offset=20',
    )
    const directorySearch = window.location.search
    navigate({ name: 'hospital', id: 'hospital-redacted' })

    expect(window.location.pathname).toBe('/hospitals/hospital-redacted')
    expect(window.history.state.directorySearch).toBe(directorySearch)

    navigateToDirectoryPreservingSearch()
    expect(window.location.pathname).toBe('/')
    expect(new URLSearchParams(window.location.search).get('q')).toBe(
      '脱敏医院',
    )
    expect(
      new URLSearchParams(window.location.search).get('remote_status'),
    ).toBe('ENABLED')
    expect(new URLSearchParams(window.location.search).get('offset')).toBe('20')
  })

  it('exposes the administrator resource route without a legacy admin alias', () => {
    expect(parseRoute('/admin/resources')).toEqual({ name: 'admin-resources' })
    navigate({ name: 'admin-resources' })
    expect(window.location.pathname).toBe('/admin/resources')
  })

  it('keeps the preselected hospital when history navigation updates the route', () => {
    navigate({
      name: 'admin-resources',
      initialHospitalId: 'hospital-redacted-42',
    })

    expect(window.location.pathname).toBe('/admin/resources')
    expect(window.location.search).toBe('?hospital_id=hospital-redacted-42')
    expect(parseRoute()).toEqual({
      name: 'admin-resources',
      initialHospitalId: 'hospital-redacted-42',
    })
  })
})
