import { describe, expect, it, vi } from 'vitest'

import { ApiError, type PlatformApi, type WorkspaceLease } from '@/api/platform'
import { DesktopHandoffUnavailable, type DesktopHandoff } from '@/desktopTab'
import {
  clearEnterOperationKey,
  clearWorkspaceState,
  closeHandoffWindow,
  enterWorkspace,
  getHandoffLeaseIds,
  getOrCreateEnterOperationKey,
  getRememberedLeaseId,
  rememberActiveLease,
  rememberHandoffWindow,
  workspaceErrorMessage,
} from './workspaceFlow'

describe('workspaceErrorMessage', () => {
  it('redacts unknown Error details into a stable user category', () => {
    expect(workspaceErrorMessage(new Error('private upstream detail'))).toBe(
      '远程工作空间操作失败，请稍后重试。',
    )
  })

  it('redacts unknown API errors according to status', () => {
    expect(
      workspaceErrorMessage(
        new ApiError(409, 'UNMAPPED_INTERNAL_CODE', 'private server detail'),
      ),
    ).toBe('当前工作空间状态发生变化，请刷新后重试。')
  })

  it('maps disconnect lifecycle conflicts to stable recovery guidance', () => {
    expect(
      workspaceErrorMessage(
        new ApiError(
          409,
          'LEASE_DISCONNECT_IN_PROGRESS',
          'private upstream detail',
        ),
      ),
    ).toBe('远程桌面正在断开，请稍后刷新状态。')
  })

  it('creates a UUID-shaped stable key for Gateway reconnect retries', () => {
    sessionStorage.clear()
    clearEnterOperationKey('lease-redacted')
    const first = getOrCreateEnterOperationKey('lease-redacted')
    const second = getOrCreateEnterOperationKey('lease-redacted')
    expect(first).toBe(second)
    expect(first).toMatch(
      /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i,
    )
    expect(sessionStorage.length).toBe(0)
    clearEnterOperationKey('lease-redacted')
  })

  it('clears the in-memory operation key after a successful disconnected relaunch', async () => {
    const leaseId = 'lease-success-redacted'
    clearEnterOperationKey(leaseId)
    const operationKey = getOrCreateEnterOperationKey(leaseId)
    const api = {
      launchLease: async () => ({
        lease_id: leaseId,
        workspace_instance_id: 'workspace-redacted',
        launch_reference: 'opaque-launch-redacted',
        status: 'PENDING',
        expires_at: '2026-08-11T05:00:00Z',
      }),
      redeemBrowserLaunch: async () => undefined,
      openBrowserHandoff: () => undefined,
    } as unknown as PlatformApi
    const lease = {
      id: leaseId,
      status: 'DISCONNECTED',
    } as WorkspaceLease

    const target: DesktopHandoff = { isAvailable: () => true, open: () => null, cancel: () => undefined }
    await enterWorkspace(api, lease, operationKey, target)

    expect(getOrCreateEnterOperationKey(leaseId)).not.toBe(operationKey)
    clearEnterOperationKey(leaseId)
  })

  it('keeps the launch operation and skips redemption after the reserved tab is gone', async () => {
    const leaseId = 'lease-exit-before-redeem'
    const operationKey = getOrCreateEnterOperationKey(leaseId)
    let available = true
    const api = {
      launchLease: vi.fn(async () => {
        available = false
        return { status: 'PENDING', launch_reference: 'opaque-reference' }
      }),
      redeemBrowserLaunch: vi.fn(),
      openBrowserHandoff: vi.fn(),
    } as unknown as PlatformApi
    const lease = { id: leaseId, status: 'LEASED' } as WorkspaceLease
    const target: DesktopHandoff = { isAvailable: () => available, open: () => null, cancel: () => undefined }

    await expect(enterWorkspace(api, lease, operationKey, target)).rejects.toBeInstanceOf(DesktopHandoffUnavailable)
    expect(api.launchLease).toHaveBeenCalledWith(leaseId, operationKey)
    expect(api.redeemBrowserLaunch).not.toHaveBeenCalled()
    expect(api.openBrowserHandoff).not.toHaveBeenCalled()
    expect(getOrCreateEnterOperationKey(leaseId)).toBe(operationKey)
    clearWorkspaceState()
  })

  it.each(['redeemBrowserLaunch', 'reconnectBrowserSession', 'launchLease'] as const)(
    'keeps the original operation when the failure comes from %s without a terminal launch confirmation',
    async (origin) => {
      const leaseId = 'lease-uncertain-operation'
      const operationKey = getOrCreateEnterOperationKey(leaseId)
      const error = origin === 'launchLease'
        ? new TypeError('Network request failed')
        : new ApiError(409, 'GUACAMOLE_LAUNCH_EXPIRED', 'Expired Gateway credential')
      const api = {
        launchLease: vi.fn().mockResolvedValue({ status: 'PENDING', launch_reference: 'opaque-reference' }),
        redeemBrowserLaunch: vi.fn().mockResolvedValue(undefined),
        reconnectBrowserSession: vi.fn().mockResolvedValue(undefined),
        openBrowserHandoff: vi.fn(),
        [origin]: vi.fn().mockRejectedValue(error),
      } as unknown as PlatformApi
      const lease = { id: leaseId, status: origin === 'reconnectBrowserSession' ? 'IN_USE' : 'LEASED' } as WorkspaceLease
      const target: DesktopHandoff = { isAvailable: () => true, open: () => null, cancel: () => undefined }
      await expect(enterWorkspace(api, lease, operationKey, target)).rejects.toBe(error)
      expect(getOrCreateEnterOperationKey(leaseId)).toBe(operationKey)
      clearWorkspaceState()
    },
  )

  it('clears all workspace state at an authenticated user boundary', () => {
    rememberActiveLease('lease-user-a')
    const priorKey = getOrCreateEnterOperationKey('lease-user-a')

    clearWorkspaceState()

    expect(getRememberedLeaseId()).toBeNull()
    expect(getOrCreateEnterOperationKey('lease-user-a')).not.toBe(priorKey)
    clearWorkspaceState()
  })

  it('shares a handoff window across detail and sessions components', () => {
    const handoff = { closed: false, close: vi.fn() } as unknown as Window
    rememberHandoffWindow('lease-shared-redacted', handoff)

    expect(getHandoffLeaseIds()).toEqual(['lease-shared-redacted'])
    closeHandoffWindow('lease-shared-redacted')
    expect(handoff.close).toHaveBeenCalledOnce()
    expect(getHandoffLeaseIds()).toEqual([])
  })
})
