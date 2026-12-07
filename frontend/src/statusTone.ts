import type {
  AvailabilitySummaryState,
  DirectoryRemoteStatus,
  RemoteEnvironmentComputedState,
  RemoteEnvironmentStatus,
  RemoteEnvironmentStatusCategory,
  SyncRunStatus,
  UserStatus,
  WorkspaceInstanceStatus,
  WorkspaceLeaseDisplayStatus,
  WorkspaceReuseStatus,
} from '@/api/platform'

type StatusTone = 'success' | 'info' | 'warning' | 'danger' | 'neutral'

type CoreStatus =
  | AvailabilitySummaryState
  | DirectoryRemoteStatus
  | RemoteEnvironmentComputedState
  | RemoteEnvironmentStatus
  | RemoteEnvironmentStatusCategory
  | SyncRunStatus
  | UserStatus
  | WorkspaceInstanceStatus
  | WorkspaceLeaseDisplayStatus
  | WorkspaceReuseStatus

const statusTones = {
  ACTIVE: 'success',
  AVAILABLE: 'success',
  BUSY_OR_BLOCKED: 'warning',
  BLOCKED: 'warning',
  CHECK_FAILED: 'danger',
  CLEANUP_REQUIRED: 'warning',
  CONFIGURATION_ERROR: 'danger',
  CONFIGURING: 'warning',
  DISABLED: 'neutral',
  DISCONNECTED: 'info',
  ENABLED: 'success',
  ERROR: 'danger',
  EXPIRED: 'neutral',
  FAILED: 'danger',
  FORCE_RELEASED: 'danger',
  IN_USE: 'success',
  LEASED: 'info',
  MAINTENANCE: 'warning',
  NOT_RUNNING: 'neutral',
  OCCUPIED: 'info',
  OFFLINE: 'neutral',
  PARTIAL: 'warning',
  PAUSED: 'warning',
  PENDING_UPDATE: 'warning',
  PROVISIONING: 'warning',
  READY: 'success',
  RELEASED: 'neutral',
  RELEASING: 'warning',
  REUSE_PENDING: 'warning',
  RUNNING: 'info',
  SOURCE_UNAVAILABLE: 'warning',
  STALE_STATUS: 'warning',
  SUCCEEDED: 'success',
  UNAVAILABLE: 'neutral',
  UNCONFIGURED: 'neutral',
  UNKNOWN: 'warning',
  WAKEABLE: 'info',
} as const satisfies Record<CoreStatus, StatusTone>

export function statusTone(status?: string | null): `tone-${StatusTone}` {
  const key = status?.toUpperCase()
  const tone = key && Object.hasOwn(statusTones, key)
    ? statusTones[key as CoreStatus]
    : 'neutral'
  return `tone-${tone}`
}
