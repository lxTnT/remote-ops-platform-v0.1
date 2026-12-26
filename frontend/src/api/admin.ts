import type {
  ApiFreshness,
  FileTransferSettings,
  ProxmoxRefreshState,
  SyncRunStatus,
  UserRole,
  UserStatus,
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

export interface AdminWorkspaceOccupancyTrend {
  as_of: string
  days: { date: string; peak_occupied: number }[]
}

export interface AdminAttention {
  network?: number
  unavailable: number
  operations: number
  power: number
  release_timeouts: number
}

export interface OpsHealthSummary {
  server_time: string
  sync: {
    state: SyncRunStatus | 'UNKNOWN'
    run_id: string | null
    started_at: string | null
    finished_at: string | null
    last_success_at: string | null
    reason_code: string | null
  }
  pve: {
    state: ProxmoxRefreshState
    reason_code: string | null
    last_success_at: string | null
    missing_count: number
    stale_count: number
    error_count: number
    items: {
      asset_id: string
      vm_name: string
      vm_id: number
      state: Exclude<AdminSnapshotState, 'FRESH'>
      observed_at: string | null
    }[]
  }
  releases: {
    total: number
    items: {
      lease_id: string
      vm_name: string | null
      environment_name: string
      status: Exclude<AdminReleaseDeliveryStatus, 'READY_TO_COMPLETE'>
      reason_code: string | null
      since: string | null
    }[]
  }
  transfer: {
    enabled: boolean
    kill_switch_enabled: boolean | null
    active_count: number
    capacity_status: 'OK' | 'BLOCKED' | 'UNKNOWN' | 'DISABLED'
    reason_code: string | null
  }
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
  collaboration_guest?: { collaboration_id: string; display_name: string } | null
  hospital_name: string
  remote_environment_name: string
  vm_name: string | null
  current_business_name?: string
  allocated_asset?: { proxmox_vm_id: number; vm_name: string } | null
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

export type LeaseField = 'user' | 'hospital' | 'environment' | 'asset'
export interface LeaseOption {
  value: string
  label: string
  detail: string
}
export interface LeaseOptionPage {
  items: LeaseOption[]
  has_more: boolean
}
export type LeaseOptionQuery = Pick<AdminWorkspaceLeaseQuery,
  'user_id' | 'hospital_id' | 'hospital_name' | 'remote_environment_id' | 'environment_name' | 'offset'
> & { kind: LeaseField; scope: 'current' | 'history'; q?: string }

export interface AdminWorkspaceLeaseQuery {
  user_name?: string
  environment_name?: string
  asset?: string
  lease_id?: string
  status?: WorkspaceLeaseStatus
  user_id?: string
  hospital_id?: string
  hospital_name?: string
  remote_environment_id?: string
  workspace_instance_id?: string
  started_from?: string
  started_to?: string
  occupied_on?: string
  current_only?: boolean
  scope?: 'current' | 'history'
  sort?: 'due_asc' | 'due_desc'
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
  | 'COLLABORATION_CLOSE_PENDING'
  | 'COLLABORATION_FINALIZING'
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

export type CollaborationAuditStatus =
  | 'invited' | 'expired' | 'declined' | 'preparing' | 'active' | 'switching'
  | 'left' | 'stopping' | 'closed' | 'unknown'

export interface CollaborationAuditQuery {
  owner?: string
  guest?: string
  hospital_name?: string
  environment_name?: string
  asset?: string
  invited_from?: string
  invited_to?: string
  status?: CollaborationAuditStatus
  offset: number
  limit: number
}

export interface CollaborationAuditPage {
  items: {
    id: string
    lease_id: string
    owner_name: string | null
    guest_name: string | null
    hospital_name: string | null
    environment_name: string | null
    vm_id: number | null
    vm_name: string | null
    invited_at: string
    accepted_at: string | null
    activated_at: string | null
    joined_at: string | null
    ended_at: string | null
    status: CollaborationAuditStatus
    reason: string | null
  }[]
  offset: number
  limit: number
  total: number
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
  login_ref?: string | null
  reason_code?: string | null
  detail_fields?: string[]
  access_operation_id?: string | null
  rule_change?: {
    before: GrantRuleAuditState | null
    after: GrantRuleAuditState
    added_hospital_ids: string[]
    removed_hospital_ids: string[]
  } | null
  access_change?: {
    user_id: string | null
    group_id: string | null
    hospital_id: string | null
    enabled_before: boolean | null
    enabled_after: boolean | null
    starts_at: string | null
    expires_at: string | null
    before_starts_at?: string | null
    before_expires_at?: string | null
    from_user_id?: string | null
    from_group_id?: string | null
    to_user_id?: string | null
    to_group_id?: string | null
    source_grant_id?: string
    target_grant_id?: string
  } | null
}

export type AdminAuditCategory = 'LOGIN' | 'PASSWORD' | 'OPERATION'

type GrantRuleAuditState = {
  name: string
  user_id: string | null
  group_id: string | null
  starts_at: string | null
  expires_at: string | null
}

export interface AdminAuditLogQuery {
  keyword?: string
  sort?: 'newest' | 'oldest'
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
  result_counts?: Record<string, number>
  items: AdminAuditLog[]
  offset: number
  limit: number
  total: number
}

export type AdminFileTransferDirection = 'UPLOAD' | 'DOWNLOAD'
export type AdminFileTransferStatus = 'STARTED' | 'COMPLETED' | 'FAILED' | 'CANCELLED'

export interface AdminFileTransferAuditFilters {
  started_from?: string
  started_to?: string
  hospital_name?: string
  operator_name?: string
  direction?: AdminFileTransferDirection
  status?: AdminFileTransferStatus
  lease_id?: string
}

export interface AdminFileTransferAuditQuery extends AdminFileTransferAuditFilters {
  offset?: number
  limit?: number
}

export interface AdminFileTransferAuditExportQuery extends AdminFileTransferAuditFilters {
  started_from: string
  started_to: string
}

export interface AdminFileTransferAuditPage {
  items: {
    id: string
    lease_id: string
    hospital_name: string
    environment_name: string
    operator_name: string | null
    direction: AdminFileTransferDirection
    status: AdminFileTransferStatus
    byte_count: number | null
    started_at: string
    finished_at: string | null
    reason_code: string | null
  }[]
  offset: number
  limit: number
  total: number
}

export type AdminTaskAuditKind = 'FEISHU_SYNC' | 'PVE_REFRESH' | 'LEASE_RELEASE'
export type AdminTaskAuditResult =
  | 'RUNNING'
  | 'SUCCEEDED'
  | 'FAILED'
  | 'PARTIAL'
  | 'UNAVAILABLE'
  | 'REQUESTED'
  | 'DISCARDED'
  | 'UNKNOWN'

export interface AdminTaskAuditQuery {
  kind: AdminTaskAuditKind
  target_id?: string
  occurred_from?: string
  occurred_to?: string
  result?: AdminTaskAuditResult
  offset?: number
  limit?: number
}

export interface AdminTaskAuditRecord {
  id: string
  kind: AdminTaskAuditKind
  action: string
  result: AdminTaskAuditResult
  occurred_at: string
  finished_at: string | null
  target_id: string | null
  target_name: string | null
  reason_code: string | null
}

export interface AdminTaskAuditPage {
  items: AdminTaskAuditRecord[]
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

export interface AccessPageQuery {
  offset?: number
  limit?: number
}

export interface AccessPage<T> {
  items: T[]
  total: number
  offset: number
  limit: number
}

export interface AccessGroup {
  id: string
  name: string
  description: string | null
  enabled: boolean
  member_count: number
}

export interface AccessGroupMember {
  id: string
  name: string
  role: UserRole
  status: UserStatus
  username?: string | null
  auth_provider?: string | null
}

export interface HospitalAccessGrant {
  id: string
  hospital_id: string
  hospital_name: string
  user_id: string | null
  group_id: string | null
  starts_at: string | null
  expires_at: string | null
  principal_name?: string | null
  principal_username?: string | null
  principal_provider?: string | null
  effective_now?: boolean
  hospital_ready?: boolean
}

type HospitalGrantSubject =
  | { user_id: string; group_id?: never }
  | { group_id: string; user_id?: never }

export type HospitalGrantInput = Pick<HospitalAccessGrant, 'hospital_id'> &
  HospitalGrantSubject &
  Partial<Pick<HospitalAccessGrant, 'starts_at' | 'expires_at'>>

export type HospitalGrantBatchInput = HospitalGrantSubject & {
  hospital_ids: string[]
} & Partial<Pick<HospitalAccessGrant, 'starts_at' | 'expires_at'>>

export type HospitalGrantBatchCommitInput = HospitalGrantBatchInput & {
  expected_existing_grants: Record<string, string>
  expected_existing_windows?: Record<string, HospitalGrantWindow>
}

export type HospitalGrantWindow = Pick<HospitalAccessGrant, 'starts_at' | 'expires_at'>

export type HospitalScopeSubject = HospitalGrantSubject
export type GrantRuleHospital = { id: string; name: string }
export interface NamedGrantRule extends HospitalGrantWindow {
  id: string
  name: string
  user_id: string | null
  group_id: string | null
  subject_name: string
  hospital_count: number
}
export interface NamedGrantRuleDetail extends NamedGrantRule {
  revision_token: string
  hospitals: GrantRuleHospital[]
}
export interface NamedGrantRuleInput extends HospitalGrantWindow {
  rule_id?: string
  expected_revision?: string
  name: string
  subject: HospitalScopeSubject
  hospital_ids: string[]
}
export interface NamedGrantRulePreview {
  rule_id: string | null
  as_of: string
  preview_token: string
  added: GrantRuleHospital[]
  removed: GrantRuleHospital[]
  retained: GrantRuleHospital[]
  impact: HospitalScopePreview['impact']
}

export type HospitalScopeInput =
  | ({
      kind: 'SCOPE'
      subject: HospitalScopeSubject
      add_hospital_ids: string[]
      remove_grant_ids: string[]
    } & HospitalGrantWindow)
  | {
      kind: 'TRANSFER'
      source_grant_id: string
      target: HospitalScopeSubject
      conflict_policy?: 'KEEP_TARGET' | 'USE_SOURCE'
    }
export type HospitalScopeCommitInput = HospitalScopeInput & { preview_token: string }
export interface HospitalScopePreview {
  requires_choice: boolean
  preview_token: string
  as_of: string
  rows: (HospitalGrantWindow & {
    hospital_id: string
    hospital_name: string
    disposition: 'ADD' | 'REMOVE' | 'KEEP' | 'UPDATE'
    grant_id: string | null
    user_id: string | null
    group_id: string | null
  })[]
  conflict: { source_window: HospitalGrantWindow; target_window: HospitalGrantWindow } | null
  impact: (Pick<HospitalGrantChangePreview, 'gained' | 'lost' | 'retained' | 'affected_active_leases' | 'affected_active_collaborations'> & {
    hospital_id: string
    hospital_name: string
  })[]
}

export type HospitalGrantChangeInput =
  | ({ action: 'RESCHEDULE' } & HospitalGrantWindow)
  | { action: 'REVOKE'; starts_at?: never; expires_at?: never }

export type HospitalGrantChangeCommitInput = HospitalGrantChangeInput & {
  preview_token: string
}

export interface HospitalGrantChangePerson {
  user_id: string
  name: string
  username: string | null
}

export interface HospitalGrantChangePreview {
  grant_id: string
  hospital_id: string
  hospital_name: string
  action: HospitalGrantChangeInput['action']
  previous: HospitalGrantWindow
  proposed: HospitalGrantWindow | null
  as_of: string
  preview_token: string
  lost: HospitalGrantChangePerson[]
  retained: HospitalGrantChangePerson[]
  gained: HospitalGrantChangePerson[]
  future_effects: { at: string; lost: HospitalGrantChangePerson[] }[]
  affected_active_leases: number
  affected_active_collaborations: number
}

export interface HospitalGrantBatch {
  items: {
    hospital_id: string
    hospital_name: string
    disposition: 'CREATE' | 'CREATED' | 'EXISTS'
    grant_id: string | null
    starts_at: string | null
    expires_at: string | null
    effective_now: boolean
    hospital_ready: boolean
  }[]
}

export interface AccessGroupJoinPreview {
  group_enabled: boolean
  already_member: boolean
  configured_hospital_total: number
  current_visible_total: number
  projected_visible_total: number
  added_visible_total: number
}

export interface HospitalGrantQuery extends AccessPageQuery {
  user_id?: string
  group_id?: string
  hospital_id?: string
}

export interface HospitalAccessPreview extends AccessPage<{
  hospital_id: string
  hospital_name: string
  hospital_enabled: boolean
  direct: boolean
  groups: { id: string; name: string }[]
}> {
  user_id: string
  global_admin: boolean
}

export interface AccessManagementApi {
  listGrantRules?(query?: AccessPageQuery & { q?: string }, signal?: AbortSignal): Promise<AccessPage<NamedGrantRule>>
  getGrantRule?(id: string, signal?: AbortSignal): Promise<NamedGrantRuleDetail>
  previewGrantRule?(input: NamedGrantRuleInput, signal?: AbortSignal): Promise<NamedGrantRulePreview>
  applyGrantRule?(input: NamedGrantRuleInput & { preview_token: string }, signal?: AbortSignal): Promise<{ rule_id: string; changed: boolean }>
  previewHospitalGrantScope?(input: HospitalScopeInput, signal?: AbortSignal): Promise<HospitalScopePreview>
  applyHospitalGrantScope?(input: HospitalScopeCommitInput, signal?: AbortSignal): Promise<{ changed: boolean; operation_id: string | null }>
  listAccessGroups(
    query?: AccessPageQuery & { q?: string; group_id?: string },
    signal?: AbortSignal,
  ): Promise<AccessPage<AccessGroup> & { enforced?: boolean }>
  createAccessGroup(
    input: { name: string; description?: string | null },
    signal?: AbortSignal,
  ): Promise<AccessGroup>
  updateAccessGroup(
    groupId: string,
    input: Partial<Pick<AccessGroup, 'name' | 'description' | 'enabled'>>,
    signal?: AbortSignal,
  ): Promise<AccessGroup>
  listAccessGroupMembers(
    groupId: string,
    query?: AccessPageQuery,
    signal?: AbortSignal,
  ): Promise<AccessPage<AccessGroupMember>>
  addAccessGroupMember(
    groupId: string,
    userId: string,
    signal?: AbortSignal,
  ): Promise<{ changed: boolean }>
  removeAccessGroupMember(
    groupId: string,
    userId: string,
    signal?: AbortSignal,
  ): Promise<{ changed: boolean }>
  listHospitalGrants(
    query?: HospitalGrantQuery,
    signal?: AbortSignal,
  ): Promise<AccessPage<HospitalAccessGrant>>
  createHospitalGrant(
    input: HospitalGrantInput,
    signal?: AbortSignal,
  ): Promise<HospitalAccessGrant>
  previewHospitalGrants?(
    input: HospitalGrantBatchInput,
    signal?: AbortSignal,
  ): Promise<HospitalGrantBatch>
  createHospitalGrants?(
    input: HospitalGrantBatchCommitInput,
    signal?: AbortSignal,
  ): Promise<HospitalGrantBatch>
  previewHospitalGrantChange?(
    grantId: string,
    input: HospitalGrantChangeInput,
    signal?: AbortSignal,
  ): Promise<HospitalGrantChangePreview>
  changeHospitalGrant?(
    grantId: string,
    input: HospitalGrantChangeCommitInput,
    signal?: AbortSignal,
  ): Promise<{ changed: boolean }>
  previewAccessGroupJoin?(
    groupId: string,
    userId: string,
    signal?: AbortSignal,
  ): Promise<AccessGroupJoinPreview>
  revokeHospitalGrant(
    grantId: string,
    signal?: AbortSignal,
  ): Promise<{ changed: boolean }>
  previewHospitalAccess(
    userId: string,
    query?: AccessPageQuery,
    signal?: AbortSignal,
  ): Promise<HospitalAccessPreview>
  diagnoseHospitalAccess(
    userId: string,
    query?: AccessPageQuery,
    signal?: AbortSignal,
  ): Promise<HospitalAccessDiagnostics>
}

export interface HospitalAccessDiagnostics extends AccessPage<{
  hospital_id: string
  hospital_name: string
  visible: boolean
  reason_codes: string[]
  sources: {
    grant_id: string
    group_id: string | null
    group_name: string | null
    status: 'ACTIVE' | 'GROUP_DISABLED' | 'NOT_STARTED' | 'EXPIRED'
    starts_at: string | null
    expires_at: string | null
  }[]
}> {
  user_id: string
  global_admin: boolean
  user_enabled: boolean
  enforced: boolean
  access_pending: boolean
  visible_total: number
}

export interface AdminPlatformApi {
  getAdminWorkspaceSummary(): Promise<AdminWorkspaceSummary>
  getOpsHealth?(): Promise<OpsHealthSummary>
  getAdminAttention?(signal: AbortSignal): Promise<AdminAttention>
  getAdminWorkspaceOccupancyTrend?(
    days: 7 | 30,
    signal?: AbortSignal,
  ): Promise<AdminWorkspaceOccupancyTrend>
  listLeaseOptions?(query: LeaseOptionQuery, signal?: AbortSignal): Promise<LeaseOptionPage>
  listAdminWorkspaceLeases(
    query?: AdminWorkspaceLeaseQuery,
    signal?: AbortSignal,
  ): Promise<AdminWorkspaceLeasePage>
  listAdminAuditLogs(query?: AdminAuditLogQuery): Promise<AdminAuditLogPage>
  listCollaborationAudit?(query: CollaborationAuditQuery): Promise<CollaborationAuditPage>
  listAdminFileTransferAudit?(
    query?: AdminFileTransferAuditQuery,
  ): Promise<AdminFileTransferAuditPage>
  exportAdminFileTransferAudit?(
    query: AdminFileTransferAuditExportQuery,
    signal?: AbortSignal,
  ): Promise<Blob>
  listAdminTaskAudit?(query: AdminTaskAuditQuery): Promise<AdminTaskAuditPage>
  getAdminLeaseAuditTimeline?(
    leaseId: string,
    query?: { offset?: number; limit?: number },
  ): Promise<AdminLeaseAuditPage>
  forceReleaseLease(
    leaseId: string,
    input: { reason: string; confirmed: true },
  ): Promise<unknown>
  getReleaseRecovery?(leaseId: string): Promise<AdminReleaseRecovery>
  removeCollaborationGuest?(leaseId: string, collaborationId: string): Promise<{ removed: true }>
  recheckReleaseRecovery?(leaseId: string): Promise<AdminReleaseRecovery>
  retryReleaseRecovery?(
    leaseId: string,
    input: { idempotency_key: string },
  ): Promise<AdminReleaseRecovery>
  getFileTransferSettings?(): Promise<FileTransferSettings>
  updateFileTransferSettings?(input: {
    kill_switch_enabled: boolean
  }): Promise<FileTransferSettings>
}
