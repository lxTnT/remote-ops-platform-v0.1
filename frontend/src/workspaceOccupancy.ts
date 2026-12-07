import type { RemoteEnvironment } from '@/api/platform'

export type WorkspaceOccupancyReadback =
  | { status: 'loading' | 'unknown' }
  | { status: 'ready'; environment: RemoteEnvironment }

function isCount(value: unknown): value is number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= 0
}

export function workspaceAssetCapacity(environment: RemoteEnvironment, current: boolean) {
  const summary = environment.availability_summary
  const occupancy = environment.asset_list_enabled ? environment.occupancy : undefined
  const total = summary?.capacity_total ?? occupancy?.capacity_total
  const available = summary?.capacity_confirmed_available ?? occupancy?.capacity_available
  const wakeable = summary?.capacity_wakeable ?? 0
  const configured = isCount(total) ? `${total} 台` : '待确认'
  const unknown = { available: '待确认', configured, empty: false }
  if (!current || !isCount(total) || !isCount(available) || !isCount(wakeable) ||
      available + wakeable > total) return unknown

  if (wakeable > 0) {
    return {
      available: `${available + wakeable} 台（${available} 台可立即连接，${wakeable} 台需启动）`,
      configured,
      empty: false,
    }
  }
  if (summary?.capacity_state === 'EXACT' || (!summary && occupancy?.state === 'CAPACITY')) {
    return { available: `${available} 台`, configured, empty: available === 0 }
  }
  if (summary?.capacity_state === 'PARTIAL' && available > 0) {
    return { available: `至少 ${available} 台`, configured, empty: false }
  }
  return unknown
}

export function blockedPoolDetails(environment: RemoteEnvironment) {
  const occupancy = environment.occupancy
  return environment.status === 'ENABLED' &&
    (environment.asset_list_enabled === true || environment.workspace_policy === 'POOL') &&
    environment.requestable === false &&
    occupancy?.state === 'CAPACITY' &&
    occupancy.capacity_available === 0
    ? occupancy.pool_details
    : null
}
