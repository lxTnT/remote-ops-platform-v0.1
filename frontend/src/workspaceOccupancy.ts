import type { RemoteEnvironment } from '@/api/platform'

export type WorkspaceOccupancyReadback =
  | { status: 'loading' | 'unknown' }
  | { status: 'ready'; environment: RemoteEnvironment }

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
