import type { WorkspaceLeaseDisplayStatus } from '@/api/platform'

export const leaseStatusLabels = {
  LEASED: '已分配，未连接',
  IN_USE: '使用中',
  DISCONNECTED: '已断开',
  RELEASING: '释放中',
  RELEASED: '已释放',
  EXPIRED: '已过期',
  FORCE_RELEASED: '已被管理员释放',
  UNKNOWN: '状态待确认',
} as const satisfies Record<WorkspaceLeaseDisplayStatus, string>

export function leaseStatusLabel(status: WorkspaceLeaseDisplayStatus): string {
  return Object.hasOwn(leaseStatusLabels, status) ? leaseStatusLabels[status] : leaseStatusLabels.UNKNOWN
}
