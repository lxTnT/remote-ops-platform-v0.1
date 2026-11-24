import type {
  ApiFreshness,
  FileTransferSettings,
  WorkspaceBinding,
  WorkspaceLeaseStatus,
} from './platform'

export type AdminSnapshotState = 'FRESH' | 'STALE' | 'MISSING' | 'ERROR'
export type AdminConsistency =
  | 'CONSISTENT'
  | 'ORPHAN_ACTIVE_LEASE'
  | 'INSTANCE_STATUS_MISMATCH'
  | 'ORPHAN_ACTIVE_SESSION'

export interface AdminWorkspaceSummary {
  workspace_total: number
  available_count: number
  occupied_count: number
  maintenance_count: number
  offline_count: number
  error_count: number
  abnormal_count: number
  snapshot_stale_count: number
  active_lease_count: number
  freshness?: ApiFreshness
}

export interface AdminSnapshot {
  state: AdminSnapshotState
  status: string | null
  last_synced_at: string | null
  last_error_at: string | null
  error_code: string | null
}

export interface AdminWorkspaceLease {
  lease_id: string
  workspace_instance_id: string
  remote_environment_id: string
  hospital_id: string
  user_id: string
  user_name: string
  hospital_name: string
  remote_environment_name: string
  vm_name: string | null
  current_business_name?: string
  binding_history_state?: 'RECORDED' | 'UNKNOWN'
  historical_binding?: Pick<
    WorkspaceBinding,
    'proxmox_node' | 'proxmox_vm_id' | 'guacamole_connection_id'
  > | null
  status: WorkspaceLeaseStatus
  started_at: string
  expected_end_at: string
  last_activity_at: string | null
  released_at: string | null
  occupied_seconds: number
  current_occupancy: boolean
  release_delivery_status?: string | null
  release_error_code?: string | null
  consistency: AdminConsistency
  proxmox: AdminSnapshot | null
}

export interface AdminWorkspaceLeaseQuery {
  lease_id?: string
  status?: WorkspaceLeaseStatus
  user_id?: string
  hospital_id?: string
  remote_environment_id?: string
  workspace_instance_id?: string
  started_from?: string
  started_to?: string
  current_only?: boolean
  scope?: 'current' | 'history'
  offset?: number
  limit?: number
}

export interface AdminWorkspaceLeasePage {
  items: AdminWorkspaceLease[]
  offset: number
  limit: number
  total: number
  freshness?: ApiFreshness
}

export type AdminReleaseDeliveryStatus =
  'FAILED' | 'REVOKE_PENDING' | 'WAITING_FOR_DISCONNECT' | 'READY_TO_COMPLETE'

export type AdminReleaseBlocker =
  | 'REVOKE_DEAD_LETTER'
  | 'REVOKE_PENDING'
  | 'REVOKE_NOT_QUEUED'
  | 'ACTIVE_SESSION'
  | 'EXTERNAL_SESSION_FACT'

export interface AdminReleaseRecovery {
  lease_status: WorkspaceLeaseStatus
  release_delivery_status: AdminReleaseDeliveryStatus | null
  blocker_reason: AdminReleaseBlocker | null
  required_count: number
  succeeded_count: number
  pending_count: number
  failed_count: number
  rearmed_count: number
  idempotent_replay: boolean
}

export interface AdminAuditLog {
  id: string
  actor_user_id: string | null
  actor_name: string | null
  action: string
  object_type: string
  object_id: string | null
  result: string
  occurred_at: string
  object_name?: string | null
  auth_method?: 'LOCAL' | 'LDAP' | 'FEISHU' | null
  reason_code?: string | null
  detail_fields?: string[]
}

export type AdminAuditCategory = 'LOGIN' | 'PASSWORD' | 'OPERATION'

export interface AdminAuditLogQuery {
  category?: AdminAuditCategory
  actor_user_id?: string
  action?: string
  result?: string
  object_type?: string
  object_id?: string
  occurred_from?: string
  occurred_to?: string
  offset?: number
  limit?: number
}

export interface AdminAuditLogPage {
  items: AdminAuditLog[]
  offset: number
  limit: number
  total: number
}

export interface AdminLeaseAuditEvent {
  key: string
  category: 'LEASE' | 'RDP' | 'COLLABORATION' | 'FILE_TRANSFER'
  action: string
  outcome:
    | 'SUCCESS'
    | 'FAILURE'
    | 'DENIED'
    | 'CANCELLED'
    | 'PENDING'
    | 'RECORDED'
    | 'UNKNOWN'
  occurred_at: string
  actor_name: string | null
  subject_name: string | null
  direction: 'UPLOAD' | 'DOWNLOAD' | null
  byte_count: number | null
  reason_code: string | null
}

export interface AdminLeaseAuditPage {
  lease: Omit<AdminWorkspaceLease, 'historical_binding'> & {
    historical_binding?: Pick<WorkspaceBinding, 'proxmox_vm_id'> | null
  }
  items: AdminLeaseAuditEvent[]
  offset: number
  limit: number
  total: number
}

export interface AdminPlatformApi {
  getAdminWorkspaceSummary(): Promise<AdminWorkspaceSummary>
  listAdminWorkspaceLeases(
    query?: AdminWorkspaceLeaseQuery,
  ): Promise<AdminWorkspaceLeasePage>
  listAdminAuditLogs(query?: AdminAuditLogQuery): Promise<AdminAuditLogPage>
  getAdminLeaseAuditTimeline?(
    leaseId: string,
    query?: { offset?: number; limit?: number },
  ): Promise<AdminLeaseAuditPage>
  forceReleaseLease(
    leaseId: string,
    input: { reason: string; confirmed: true },
  ): Promise<unknown>
  getReleaseRecovery?(leaseId: string): Promise<AdminReleaseRecovery>
  retryReleaseRecovery?(
    leaseId: string,
    input: { idempotency_key: string },
  ): Promise<AdminReleaseRecovery>
  getFileTransferSettings?(): Promise<FileTransferSettings>
  updateFileTransferSettings?(input: {
    kill_switch_enabled: boolean
  }): Promise<FileTransferSettings>
}
