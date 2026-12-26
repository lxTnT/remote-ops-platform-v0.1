import { ApiError, type PlatformApi, type WorkspaceLease } from '@/api/platform'
import { cancelPendingDesktopHandoffs, DesktopHandoffUnavailable, DesktopOperationBusy, type DesktopHandoff } from '@/desktopTab'
import { createUuid } from '@/uuid'

const ACTIVE_LEASE_KEY = 'remote-ops-active-lease-id'
const enterOperationKeys = new Map<string, string>()
const disconnectOperationKeys = new Map<string, string>()
const handoffWindows = new Map<string, Window>()

export function createIdempotencyKey(prefix: string): string {
  return `${prefix}:${createUuid()}`
}

export function rememberActiveLease(leaseId: string): void {
  if (typeof sessionStorage !== 'undefined') {
    sessionStorage.setItem(ACTIVE_LEASE_KEY, leaseId)
  }
}

export function getRememberedLeaseId(): string | null {
  if (typeof sessionStorage === 'undefined') return null
  return sessionStorage.getItem(ACTIVE_LEASE_KEY)
}

export function clearRememberedLease(leaseId?: string): void {
  if (typeof sessionStorage === 'undefined') return
  if (!leaseId || sessionStorage.getItem(ACTIVE_LEASE_KEY) === leaseId) {
    sessionStorage.removeItem(ACTIVE_LEASE_KEY)
  }
}

/**
 * Keep one opaque operation key for a lease until the operation succeeds or
 * the lease is released. This lets a timeout/failed handoff retry the same
 * server-side launch or reconnect intent instead of creating a second one.
 */
export function getOrCreateEnterOperationKey(leaseId: string): string {
  const existing = enterOperationKeys.get(leaseId)
  if (existing) return existing
  // The same UUID is valid as a launch idempotency key and as the Gateway
  // reconnect_attempt_id, so retries can reuse one operation without storing
  // an operation token in browser storage.
  const created = createUuid()
  enterOperationKeys.set(leaseId, created)
  return created
}

export function clearEnterOperationKey(leaseId: string, expectedKey?: string): void {
  if (expectedKey === undefined || enterOperationKeys.get(leaseId) === expectedKey) {
    enterOperationKeys.delete(leaseId)
  }
}

/**
 * Keep a single disconnect intent for a lease while the control request is
 * retried.  The key is deliberately memory-only: it is an idempotency value,
 * not a browser credential, and the server remains the source of truth after
 * a refresh.
 */
export function getOrCreateDisconnectOperationKey(leaseId: string): string {
  const existing = disconnectOperationKeys.get(leaseId)
  if (existing) return existing
  const created = createIdempotencyKey('lease-disconnect')
  disconnectOperationKeys.set(leaseId, created)
  return created
}

export function clearDisconnectOperationKey(leaseId: string): void {
  disconnectOperationKeys.delete(leaseId)
}

/** Clear all non-credential state that must not cross authenticated users. */
export function clearWorkspaceState(): void {
  cancelPendingDesktopHandoffs()
  if (typeof sessionStorage !== 'undefined') {
    sessionStorage.removeItem(ACTIVE_LEASE_KEY)
  }
  enterOperationKeys.clear()
  disconnectOperationKeys.clear()
  handoffWindows.clear()
}

export function rememberHandoffWindow(
  leaseId: string,
  handoff: Window | null | undefined,
): void {
  if (handoff) handoffWindows.set(leaseId, handoff)
}

export function getHandoffLeaseIds(): string[] {
  return [...handoffWindows.keys()]
}

export function closeHandoffWindow(leaseId: string): void {
  const handoff = handoffWindows.get(leaseId)
  if (handoff && !handoff.closed) handoff.close()
  handoffWindows.delete(leaseId)
}

/**
 * Complete the product browser handoff. The launch reference stays in memory
 * for this call only; the Gateway owns all bearer cookies and the browser is
 * redirected to the fixed same-origin handoff path.
 */
export async function enterWorkspace(
  api: PlatformApi,
  lease: WorkspaceLease,
  operationKey: string,
  target: DesktopHandoff,
): Promise<Window | null> {
  if (!target.isAvailable()) throw new DesktopHandoffUnavailable()
  rememberActiveLease(lease.id)
  if (lease.status === 'IN_USE') {
    await api.reconnectBrowserSession(operationKey)
  } else {
    const launch = await api.launchLease(lease.id, operationKey).catch((error: unknown) => {
      // Only the application launch endpoint confirms the old intent ended.
      // An expired Gateway ticket or ambiguous request must retain its key.
      if (error instanceof ApiError && error.status === 409 && error.code === 'GUACAMOLE_LAUNCH_EXPIRED') {
        clearEnterOperationKey(lease.id, operationKey)
      }
      throw error
    })
    if (launch.status === 'EXPIRED') clearEnterOperationKey(lease.id, operationKey)
    if (!target.isAvailable()) throw new DesktopHandoffUnavailable()
    if (launch.status === 'FAILED' || launch.status === 'EXPIRED') {
      throw new ApiError(
        409,
        `GUACAMOLE_LAUNCH_${launch.status}`,
        '远程工作空间入口已过期，请重试',
      )
    }
    await api.redeemBrowserLaunch(launch.launch_reference, operationKey)
  }
  if (!target.isAvailable()) throw new DesktopHandoffUnavailable()
  const handoff = api.openBrowserHandoff(lease.id, target)
  clearEnterOperationKey(lease.id, operationKey)
  rememberHandoffWindow(lease.id, handoff)
  return handoff
}

export function workspaceErrorMessage(error: unknown): string {
  if (error instanceof DesktopOperationBusy) return error.message
  if (error instanceof DesktopHandoffUnavailable) {
    return '远程桌面标签页已关闭或已离开连接页面，请重试连接。'
  }
  if (!(error instanceof ApiError)) {
    return '远程工作空间操作失败，请稍后重试。'
  }
  const messages: Record<string, string> = {
    WORKSPACE_BUSY: '该远程环境当前已被占用，请稍后重试或查看“我的会话”。',
    VM_OFFLINE: '该远程工作空间当前离线，暂时无法申请。',
    VM_EXTERNAL_STATUS_UNSAFE: '工作空间外部状态未通过安全检查，暂时无法申请。',
    WORKSPACE_SESSION_INCONSISTENT:
      '工作空间会话状态需要管理员处理，请勿重复操作。',
    REMOTE_ENVIRONMENT_NOT_FOUND: '远程环境不存在、已停用或当前不可见。',
    REMOTE_ENVIRONMENT_DISABLED: '远程环境已停用，请选择其他环境。',
    LEASE_FORBIDDEN: '当前账号无权操作该会话。',
    LEASE_NOT_ACTIVE: '会话已结束，请重新申请工作空间。',
    LEASE_STATE_CONFLICT: '会话当前状态不支持该操作。',
    LEASE_DISCONNECT_REQUIRED: '远程桌面仍在连接中，请先断开连接后再释放租约。',
    LEASE_DISCONNECT_IN_PROGRESS: '远程桌面正在断开，请稍后刷新状态。',
    LEASE_SESSION_NOT_ACTIVE: '当前没有可断开的远程桌面连接。',
    LEASE_DURATION_INVALID: '预计时长不在允许范围内。',
    LEASE_IDEMPOTENCY_KEY_REUSED: '本次操作参数已变化，请重新发起操作。',
    GUACAMOLE_UNAVAILABLE: '远程桌面服务暂时不可用，请稍后重试。',
    GUACAMOLE_NOT_CONFIGURED: '该工作空间尚未配置远程桌面服务。',
    GUACAMOLE_LAUNCH_EXPIRED: '远程桌面入口已过期，请重试。',
    GUACAMOLE_RETRY_REQUIRED: '上一次连接未完成，请使用原操作重试。',
    GUACAMOLE_SESSION_CONFLICT:
      '浏览器远程会话状态冲突，请返回“我的会话”后重连。',
    BROWSER_ORIGIN_FORBIDDEN: '当前浏览器入口不在受控访问范围内。',
    CONTROL_API_UNAVAILABLE: '远程桌面控制服务暂时不可用，请稍后重试。',
    BROWSER_HANDOFF_FAILED: '远程桌面浏览器交接失败，请稍后重试。',
    PROXMOX_UNAVAILABLE: '工作空间状态暂时无法确认，请稍后重试。',
    RDP_ENDPOINT_UNAVAILABLE: '暂时无法确认工作空间的网络地址。请稍后重试或联系管理员。',
    WORKSPACE_START_FAILED: '工作空间准备未完成，请核对当前会话后重试。',
  }
  return (
    messages[error.code] ??
    (error.status === 401
      ? '登录状态已失效，请重新登录。'
      : error.status === 403
        ? '当前账号无权执行此操作。'
        : error.status === 404
          ? '请求的工作空间不存在或已不可用。'
          : error.status === 409
            ? '当前工作空间状态发生变化，请刷新后重试。'
            : error.status === 422
              ? '提交的信息不符合要求，请检查后重试。'
              : error.status === 429
                ? '请求过于频繁，请稍后重试。'
                : error.status >= 500
                  ? '远程运维服务暂时不可用，请稍后重试。'
                  : '远程工作空间操作失败，请稍后重试。')
  )
}
