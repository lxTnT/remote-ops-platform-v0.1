import { onBeforeUnmount, onMounted, ref, type Ref } from 'vue'

import type { AdminTaskAuditKind } from '@/api/admin'

const auditViews = ['current', 'history', 'collaborations', 'files', 'login', 'password', 'operation', 'all', 'tasks'] as const
export type AuditView = (typeof auditViews)[number]

export type Route =
  | { name: 'directory' }
  | { name: 'dashboard' }
  | { name: 'help'; chapterId?: string }
  | { name: 'hospital'; id: string; initialEnvironmentId?: string }
  | { name: 'sessions'; initialLeaseId?: string; showInvitations?: boolean; showHistory?: boolean }
  | { name: 'sync'; initialRunId?: string }
  | { name: 'admin-users' }
  | { name: 'admin-groups'; groupId?: string }
  | { name: 'admin-access'; userId?: string; groupId?: string }
  | { name: 'admin-dashboard'; initialLeaseId?: string; showTransferSettings?: boolean }
  | { name: 'admin-ops-health'; showLeaseReleases?: boolean }
  | { name: 'admin-settings'; showHttps?: boolean }
  | {
      name: 'admin-audit'
      auditView?: AuditView
      leaseObjectId?: string
      leaseTimelineId?: string
      taskKind?: AdminTaskAuditKind
      taskTargetId?: string
    }
  | {
      name: 'admin-resources'
      initialAssetSection?: 'operations' | 'power' | 'unavailable' | 'network'
      initialHospitalId?: string
      initialEnvironmentId?: string
      initialAssetId?: string
    }

export function parseRoute(
  pathname = `${window.location.pathname}${window.location.search}`,
): Route {
  const [path, queryString = ''] = pathname.split('?', 2)
  const normalized = path.replace(/\/+$/, '') || '/'
  if (normalized === '/dashboard') return { name: 'dashboard' }
  if (normalized === '/help') {
    const chapterId = new URLSearchParams(queryString).get('chapter')
    return chapterId ? { name: 'help', chapterId } : { name: 'help' }
  }
  const hospitalMatch = normalized.match(/^\/hospitals\/([^/]+)$/)
  if (hospitalMatch?.[1]) {
    const id = decodeURIComponent(hospitalMatch[1])
    const initialEnvironmentId = new URLSearchParams(queryString).get(
      'environment_id',
    )
    return initialEnvironmentId
      ? { name: 'hospital', id, initialEnvironmentId }
      : { name: 'hospital', id }
  }
  if (normalized === '/sessions') {
    const params = new URLSearchParams(queryString)
    const initialLeaseId = params.get('lease_id')
    if (initialLeaseId) return { name: 'sessions', initialLeaseId }
    const section = params.get('section')
    if (section === 'invitations') return { name: 'sessions', showInvitations: true }
    if (section === 'history') return { name: 'sessions', showHistory: true }
    return { name: 'sessions' }
  }
  if (normalized === '/admin/sync') {
    const initialRunId = new URLSearchParams(queryString).get('run_id')
    return initialRunId ? { name: 'sync', initialRunId } : { name: 'sync' }
  }
  if (normalized === '/admin/users') return { name: 'admin-users' }
  if (normalized === '/admin/groups' || normalized === '/admin/access') {
    const params = new URLSearchParams(queryString)
    const groupId = params.get('group_id')
    if (normalized === '/admin/groups')
      return groupId ? { name: 'admin-groups', groupId } : { name: 'admin-groups' }
    const userId = params.get('user_id')
    if (userId) return { name: 'admin-access', userId }
    return groupId ? { name: 'admin-access', groupId } : { name: 'admin-access' }
  }
  if (normalized === '/admin/ops-health') {
    return new URLSearchParams(queryString).get('section') === 'release'
      ? { name: 'admin-ops-health', showLeaseReleases: true }
      : { name: 'admin-ops-health' }
  }
  if (normalized === '/admin/settings') {
    return new URLSearchParams(queryString).get('section') === 'https'
      ? { name: 'admin-settings', showHttps: true }
      : { name: 'admin-settings' }
  }
  if (normalized === '/admin/workspaces') {
    const params = new URLSearchParams(queryString)
    const initialLeaseId = params.get('lease_id')
    if (initialLeaseId) return { name: 'admin-dashboard', initialLeaseId }
    return params.get('section') === 'transfer'
      ? { name: 'admin-dashboard', showTransferSettings: true }
      : { name: 'admin-dashboard' }
  }
  if (normalized === '/admin/audit') {
    const params = new URLSearchParams(queryString)
    const auditView = auditViews.find((view) => view === params.get('view'))
    const auditRoute = { name: 'admin-audit' as const }
    const leaseTimelineId = params.get('audit_lease_id')
    if (leaseTimelineId) {
      return auditView ? { ...auditRoute, auditView, leaseTimelineId } : { ...auditRoute, leaseTimelineId }
    }
    const leaseObjectId = params.get('object_id')
    if (params.get('object_type') === 'WORKSPACE_LEASE' && leaseObjectId) {
      return auditView ? { ...auditRoute, auditView, leaseObjectId } : { ...auditRoute, leaseObjectId }
    }
    if (auditView === 'tasks') {
      const kind = params.get('task_kind')
      const taskKind =
        kind === 'PVE_REFRESH' || kind === 'LEASE_RELEASE' ? kind : 'FEISHU_SYNC'
      const taskTargetId = params.get('task_target_id')
      return taskTargetId
        ? { name: 'admin-audit', taskKind, taskTargetId }
        : { name: 'admin-audit', taskKind }
    }
    return auditView ? { ...auditRoute, auditView } : auditRoute
  }
  if (normalized === '/admin/resources') {
    const params = new URLSearchParams(queryString)
    const initialHospitalId = params.get('hospital_id')
    const initialEnvironmentId = params.get('environment_id')
    const initialAssetId = params.get('asset_id')
    if (initialHospitalId) {
      return initialEnvironmentId
        ? { name: 'admin-resources', initialHospitalId, initialEnvironmentId }
        : { name: 'admin-resources', initialHospitalId }
    }
    if (initialAssetId) return { name: 'admin-resources', initialAssetId }
    const section = params.get('section')
    if (section === 'operations' || section === 'power' || section === 'unavailable' || section === 'network') {
      return { name: 'admin-resources', initialAssetSection: section }
    }
    return { name: 'admin-resources' }
  }
  return { name: 'directory' }
}

function auditPath(route: Extract<Route, { name: 'admin-audit' }>): string {
  const search = new URLSearchParams()
  if (route.auditView) search.set('view', route.auditView)
  if (route.leaseTimelineId) {
    search.set('audit_lease_id', route.leaseTimelineId)
  } else if (route.leaseObjectId) {
    search.set('object_type', 'WORKSPACE_LEASE')
    search.set('object_id', route.leaseObjectId)
  } else if (route.taskKind) {
    search.set('view', 'tasks')
    search.set('task_kind', route.taskKind)
    if (route.taskTargetId) search.set('task_target_id', route.taskTargetId)
  }
  return search.size ? `/admin/audit?${search}` : '/admin/audit'
}

function resourcesPath(route: Extract<Route, { name: 'admin-resources' }>): string {
  const search = new URLSearchParams()
  if (route.initialHospitalId) {
    search.set('hospital_id', route.initialHospitalId)
    if (route.initialEnvironmentId) search.set('environment_id', route.initialEnvironmentId)
  } else if (route.initialAssetId) {
    search.set('asset_id', route.initialAssetId)
  } else if (route.initialAssetSection) {
    search.set('section', route.initialAssetSection)
  }
  return search.size ? `/admin/resources?${search}` : '/admin/resources'
}

function dashboardPath(route: Extract<Route, { name: 'admin-dashboard' }>): string {
  if (route.initialLeaseId) {
    return `/admin/workspaces?lease_id=${encodeURIComponent(route.initialLeaseId)}`
  }
  return route.showTransferSettings
    ? '/admin/workspaces?section=transfer'
    : '/admin/workspaces'
}

function accessPath(route: Extract<Route, { name: 'admin-access' | 'admin-groups' }>): string {
  const path = route.name === 'admin-access' ? '/admin/access' : '/admin/groups'
  if (route.name === 'admin-access' && route.userId)
    return `${path}?user_id=${encodeURIComponent(route.userId)}`
  return route.groupId ? `${path}?group_id=${encodeURIComponent(route.groupId)}` : path
}

function sessionsPath(route: Extract<Route, { name: 'sessions' }>): string {
  if (route.initialLeaseId) {
    return `/sessions?lease_id=${encodeURIComponent(route.initialLeaseId)}`
  }
  if (route.showInvitations) return '/sessions?section=invitations'
  return route.showHistory ? '/sessions?section=history' : '/sessions'
}

export function helpPath(chapterId?: string): string {
  return chapterId ? `/help?chapter=${encodeURIComponent(chapterId)}` : '/help'
}

export function routePath(route: Route): string {
  switch (route.name) {
    case 'directory':
      return '/'
    case 'dashboard':
      return '/dashboard'
    case 'help':
      return helpPath(route.chapterId)
    case 'hospital':
      return `/hospitals/${encodeURIComponent(route.id)}${route.initialEnvironmentId ? `?environment_id=${encodeURIComponent(route.initialEnvironmentId)}` : ''}`
    case 'sessions':
      return sessionsPath(route)
    case 'sync':
      return `/admin/sync${route.initialRunId ? `?run_id=${encodeURIComponent(route.initialRunId)}` : ''}`
    case 'admin-users':
      return '/admin/users'
    case 'admin-groups':
    case 'admin-access':
      return accessPath(route)
    case 'admin-dashboard':
      return dashboardPath(route)
    case 'admin-ops-health':
      return route.showLeaseReleases ? '/admin/ops-health?section=release' : '/admin/ops-health'
    case 'admin-settings':
      return route.showHttps ? '/admin/settings?section=https' : '/admin/settings'
    case 'admin-audit':
      return auditPath(route)
    case 'admin-resources':
      return resourcesPath(route)
  }
}

export function navigate(route: Route): void {
  const state =
    route.name === 'hospital' && window.location.pathname === '/'
      ? { directorySearch: window.location.search, directoryFilters: window.history.state?.privateFilters }
      : route.name === 'admin-audit' &&
          route.leaseTimelineId &&
          window.location.pathname === '/admin/workspaces'
        ? { dashboardSearch: window.location.search }
        : {}
  window.history.pushState(state, '', routePath(route))
  window.dispatchEvent(new PopStateEvent('popstate'))
}

export function navigateToDashboardPreservingSearch(): void {
  const stored = window.history.state?.dashboardSearch
  const search = typeof stored === 'string' ? new URLSearchParams(stored) : null
  window.history.pushState(
    {},
    '',
    `/admin/workspaces${search?.size ? `?${search}` : ''}`,
  )
  window.dispatchEvent(new PopStateEvent('popstate'))
}

export function directoryPathWithPreservedSearch(): string {
  const search = window.history.state?.directorySearch
  return typeof search === 'string' && search.startsWith('?') ? `/${search}` : '/'
}

/** Return to the directory while preserving its last query/filter context. */
export function navigateToDirectoryPreservingSearch(): void {
  const key = window.history.state?.directoryFilters
  window.history.pushState(key ? { privateFilters: key } : {}, '', directoryPathWithPreservedSearch())
  window.dispatchEvent(new PopStateEvent('popstate'))
}

export function useRouter(): Ref<Route> {
  const route = ref<Route>(parseRoute())
  const update = () => {
    route.value = parseRoute()
  }
  onMounted(() => window.addEventListener('popstate', update))
  onBeforeUnmount(() => window.removeEventListener('popstate', update))
  return route
}
