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

  it('opens the portal dashboard while preserving both existing home and workspace routes', () => {
    expect(parseRoute('/')).toEqual({ name: 'directory' })
    expect(parseRoute('/admin/workspaces')).toEqual({ name: 'admin-dashboard' })
    expect(parseRoute('/dashboard/')).toEqual({ name: 'dashboard' })
    navigate({ name: 'dashboard' })
    expect(window.location.pathname).toBe('/dashboard')
    expect(parseRoute()).toEqual({ name: 'dashboard' })
  })

  it('round trips a manual chapter and supports the manual landing route', () => {
    expect(parseRoute('/help/')).toEqual({ name: 'help' })
    expect(parseRoute('/help?chapter=')).toEqual({ name: 'help' })
    const route = { name: 'help', chapterId: 'sample + chapter' } as const
    navigate(route)
    expect(parseRoute()).toEqual(route)
    navigate({ name: 'help' })
    expect(window.location.search).toBe('')
    expect(window.location.pathname).toBe('/help')
  })

  it('opens the access management route directly and from app navigation', () => {
    expect(parseRoute('/admin/access')).toEqual({ name: 'admin-access' })
    expect(parseRoute('/admin/groups?group_id=group-4')).toEqual({ name: 'admin-groups', groupId: 'group-4' })
    navigate({ name: 'admin-access', userId: 'user-5' })
    expect(parseRoute()).toEqual({ name: 'admin-access', userId: 'user-5' })
    navigate({ name: 'admin-access' })
    expect(window.location.pathname).toBe('/admin/access')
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

  it('round trips an exact environment inside its hospital configuration route', () => {
    const selection = {
      name: 'admin-resources',
      initialHospitalId: 'hospital + a',
      initialEnvironmentId: 'environment/b',
    } as const
    navigate(selection)
    expect(parseRoute()).toEqual(selection)
    expect(parseRoute('/admin/resources?environment_id=orphan')).toEqual({
      name: 'admin-resources',
    })
  })

  it('opens an exact asset without inferring a hospital or environment', () => {
    const selection = { name: 'admin-resources', initialAssetId: 'asset + one' } as const
    navigate(selection)
    expect(parseRoute()).toEqual(selection)
    expect(parseRoute('/admin/resources?hospital_id=other&asset_id=one')).toEqual({
      name: 'admin-resources',
      initialHospitalId: 'other',
    })
  })

  it('keeps the exact lease target on the sessions route', () => {
    navigate({ name: 'sessions', initialLeaseId: 'lease-redacted + id' })
    expect(window.location.pathname).toBe('/sessions')
    expect(parseRoute()).toEqual({
      name: 'sessions',
      initialLeaseId: 'lease-redacted + id',
    })
  })

  it('preserves disjoint invitation, history, and exact lease targets', () => {
    navigate({ name: 'sessions', showInvitations: true })
    expect(window.location.search).toBe('?section=invitations')
    expect(parseRoute()).toEqual({ name: 'sessions', showInvitations: true })

    navigate({ name: 'sessions', showHistory: true })
    expect(window.location.search).toBe('?section=history')
    expect(parseRoute()).toEqual({ name: 'sessions', showHistory: true })
    expect(parseRoute('/sessions?section=invitations&lease_id=lease-exact')).toEqual({
      name: 'sessions', initialLeaseId: 'lease-exact',
    })
  })

  it('round trips each system health destination with its own exact context', () => {
    navigate({ name: 'admin-ops-health' })
    expect(window.location.pathname).toBe('/admin/ops-health')
    expect(parseRoute()).toEqual({ name: 'admin-ops-health' })

    navigate({ name: 'admin-ops-health', showLeaseReleases: true })
    expect(window.location.search).toBe('?section=release')
    expect(parseRoute()).toEqual({ name: 'admin-ops-health', showLeaseReleases: true })

    const sync = { name: 'sync', initialRunId: 'run + one' } as const
    navigate(sync)
    expect(window.location.pathname).toBe('/admin/sync')
    expect(parseRoute()).toEqual(sync)

    const release = { name: 'admin-dashboard', initialLeaseId: 'lease + one' } as const
    navigate(release)
    expect(window.location.pathname).toBe('/admin/workspaces')
    expect(parseRoute()).toEqual(release)

    const transfer = { name: 'admin-dashboard', showTransferSettings: true } as const
    navigate(transfer)
    expect(window.location.search).toBe('?section=transfer')
    expect(parseRoute()).toEqual(transfer)

    navigate({ name: 'admin-dashboard' })
    expect(window.location.search).toBe('')
    expect(parseRoute()).toEqual({ name: 'admin-dashboard' })
  })

  it('navigates to the existing audit route with the exact lease object pair', () => {
    const leaseObjectId = 'aaaaaaaa-1111-2222-3333-444444444444'
    navigate({ name: 'admin-audit', leaseObjectId })
    expect(window.location.pathname).toBe('/admin/audit')
    expect(Object.fromEntries(new URLSearchParams(window.location.search))).toEqual({
      object_type: 'WORKSPACE_LEASE',
      object_id: leaseObjectId,
    })
    expect(parseRoute()).toEqual({ name: 'admin-audit', leaseObjectId })

    navigate({ name: 'admin-audit' })
    expect(parseRoute()).toEqual({ name: 'admin-audit' })
    expect(window.location.search).toBe('')
  })

  it('round trips task audit targets and keeps existing lease audit priority', () => {
    const selection = {
      name: 'admin-audit',
      taskKind: 'PVE_REFRESH',
      taskTargetId: 'asset + one',
    } as const
    navigate(selection)
    expect(window.location.pathname).toBe('/admin/audit')
    const params = new URLSearchParams(window.location.search)
    expect(Object.fromEntries(params)).toEqual({
      view: 'tasks',
      task_kind: 'PVE_REFRESH',
      task_target_id: 'asset + one',
    })
    expect(parseRoute()).toEqual(selection)

    params.set('audit_lease_id', 'exact-lease')
    expect(parseRoute(`/admin/audit?${params}`)).toEqual({
      name: 'admin-audit',
      auditView: 'tasks',
      leaseTimelineId: 'exact-lease',
    })
    expect(parseRoute('/admin/audit?view=tasks')).toEqual({
      name: 'admin-audit',
      taskKind: 'FEISHU_SYNC',
    })
    expect(parseRoute('/admin/audit?task_kind=PVE_REFRESH')).toEqual({
      name: 'admin-audit',
    })
  })

  it('retains the audit sidebar view on a deep link with a lease and pagination', () => {
    navigate({ name: 'admin-audit', auditView: 'files' })
    expect(window.location.search).toBe('?view=files')
    expect(parseRoute()).toEqual({ name: 'admin-audit', auditView: 'files' })
    expect(parseRoute('/admin/audit?view=files&audit_lease_id=lease-ref&offset=20')).toEqual({
      name: 'admin-audit',
      auditView: 'files',
      leaseTimelineId: 'lease-ref',
    })
    expect(parseRoute('/admin/audit?view=unsupported')).toEqual({ name: 'admin-audit' })
  })

  it('carries the exact environment target without losing the return search', () => {
    window.history.replaceState({}, '', '/?q=脱敏医院')
    navigate({
      name: 'hospital',
      id: 'hospital-b',
      initialEnvironmentId: 'environment-b',
    })
    expect(window.location.search).toBe('?environment_id=environment-b')
    expect(parseRoute()).toEqual({
      name: 'hospital',
      id: 'hospital-b',
      initialEnvironmentId: 'environment-b',
    })
    navigateToDirectoryPreservingSearch()
    expect(new URLSearchParams(window.location.search).get('q')).toBe(
      '脱敏医院',
    )
  })
})
