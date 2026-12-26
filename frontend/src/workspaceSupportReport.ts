import { ApiError, type WorkspaceLease } from '@/api/platform'

const actionLabels = {
  acquire: '申请工作空间',
  connect: '进入远程桌面',
  reconnect: '重连远程桌面',
  disconnect: '断开远程桌面',
  release: '释放工作空间',
}

type WorkspaceSupportAction = keyof typeof actionLabels

export type WorkspaceSupportReport = Readonly<{
  action: WorkspaceSupportAction
  outcome: 'rejected' | 'unconfirmed'
  observedAt: string
  code: string | null
  leaseId: string | null
}>

const acquireRejectionCodes = new Set([
  'AUTHENTICATION_REQUIRED',
  'AUTH_USER_DISABLED',
  'CATALOG_OPTION_SOURCE_UNAVAILABLE',
  'FORBIDDEN',
  'LEASE_DURATION_INVALID',
  'REMOTE_ENVIRONMENT_DISABLED',
  'REMOTE_ENVIRONMENT_NOT_FOUND',
  'VALIDATION_ERROR',
  'VM_EXTERNAL_STATUS_UNSAFE',
  'VM_OFFLINE',
  'WORKSPACE_BUSY',
  'WORKSPACE_START_FAILED',
  'WORKSPACE_COMPATIBILITY_UNAVAILABLE',
  'WORKSPACE_INCOMPATIBLE',
  'WORKSPACE_POOL_INVALID',
  'WORKSPACE_SESSION_INCONSISTENT',
])

const acquireUnconfirmedCodes = new Set([
  'LEASE_ACQUISITION_IN_PROGRESS',
  'LEASE_IDEMPOTENCY_KEY_REUSED',
  'LEASE_STORAGE_ERROR',
])

const sessionRejectionCodes = new Set([
  'AUTHENTICATION_REQUIRED',
  'AUTH_USER_DISABLED',
  'BROWSER_ORIGIN_FORBIDDEN',
  'FORBIDDEN',
  'GUACAMOLE_NOT_CONFIGURED',
  'LEASE_DISCONNECT_REQUIRED',
  'LEASE_FORBIDDEN',
  'LEASE_NOT_ACTIVE',
  'LEASE_NOT_FOUND',
  'LEASE_SESSION_NOT_ACTIVE',
  'LEASE_STATE_CONFLICT',
  'VALIDATION_ERROR',
])

const sessionUnconfirmedCodes = new Set([
  'BROWSER_HANDOFF_FAILED',
  'CONTROL_API_UNAVAILABLE',
  'GUACAMOLE_LAUNCH_EXPIRED',
  'GUACAMOLE_LAUNCH_FAILED',
  'GUACAMOLE_RETRY_REQUIRED',
  'GUACAMOLE_SESSION_CONFLICT',
  'GUACAMOLE_UNAVAILABLE',
  'LEASE_DISCONNECT_IN_PROGRESS',
  'LEASE_IDEMPOTENCY_KEY_REUSED',
  'LEASE_STORAGE_ERROR',
  'PROXMOX_UNAVAILABLE',
  'RDP_ENDPOINT_UNAVAILABLE',
  'WORKSPACE_SESSION_INCONSISTENT',
])

export function workspaceEntryAction(status: WorkspaceLease['status']): 'connect' | 'reconnect' {
  return status === 'IN_USE' || status === 'DISCONNECTED' ? 'reconnect' : 'connect'
}

export function isWorkspaceLeaseId(value: unknown): value is string {
  return (
    typeof value === 'string' &&
    value.length === 36 &&
    /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(value)
  )
}

export function createWorkspaceSupportReport(
  action: WorkspaceSupportAction,
  error: unknown,
  leaseId?: string,
): WorkspaceSupportReport {
  const rejectionCodes =
    action === 'acquire' ? acquireRejectionCodes : sessionRejectionCodes
  const unconfirmedCodes =
    action === 'acquire' ? acquireUnconfirmedCodes : sessionUnconfirmedCodes
  const errorInfo = error instanceof ApiError ? error : null
  const rejected =
    errorInfo !== null &&
    errorInfo.status >= 400 &&
    errorInfo.status < 500 &&
    errorInfo.status !== 408 &&
    rejectionCodes.has(errorInfo.code)
  const code =
    errorInfo !== null &&
    (rejectionCodes.has(errorInfo.code) || unconfirmedCodes.has(errorInfo.code))
      ? errorInfo.code
      : null

  return {
    action,
    outcome: rejected ? 'rejected' : 'unconfirmed',
    observedAt: new Date().toISOString(),
    code,
    leaseId: action !== 'acquire' && isWorkspaceLeaseId(leaseId) ? leaseId : null,
  }
}

export function formatWorkspaceSupportReport(report: WorkspaceSupportReport): string {
  const lines = [
    `操作阶段：${actionLabels[report.action]}`,
    `时间（UTC）：${report.observedAt}`,
    `处理状态：${report.outcome === 'rejected' ? '请求已拒绝' : '操作结果待确认'}`,
  ]
  if (report.code) lines.push(`错误码：${report.code}`)
  if (report.leaseId) lines.push(`租约编号：${report.leaseId}`)
  return lines.join('\n')
}
