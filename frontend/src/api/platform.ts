import type { SettingsApi } from './settings'
import type { SnapshotApi } from './snapshots'
import type {
  AccessManagementApi,
  AdminAuditLogPage,
  CollaborationAuditPage,
  AdminFileTransferAuditFilters,
  AdminFileTransferAuditPage,
  AdminTaskAuditPage,
  AdminLeaseAuditPage,
  LeaseOptionPage,
  AdminPlatformApi,
  AdminReleaseRecovery,
  AdminWorkspaceLeasePage,
  AdminWorkspaceOccupancyTrend,
  AdminWorkspaceSummary,
  AdminAttention,
  OpsHealthSummary,
} from './admin'
import { createUuid } from '@/uuid'
import type { DesktopHandoff } from '@/desktopTab'

export type UserRole = 'ADMIN' | 'OPERATOR'
export type UserStatus = 'ACTIVE' | 'DISABLED'

export type DirectoryRemoteStatus =
  'UNCONFIGURED' | 'CONFIGURING' | 'ENABLED' | 'PAUSED'

export type SyncRunStatus =
  'RUNNING' | 'SUCCEEDED' | 'PARTIAL' | 'SOURCE_UNAVAILABLE' | 'FAILED'

export type RemoteEnvironmentStatus =
  'CONFIGURING' | 'ENABLED' | 'MAINTENANCE' | 'DISABLED'
export type RemoteEnvironmentComputedState =
  'READY' | 'UNAVAILABLE' | 'CONFIGURATION_ERROR' | 'DISABLED' | 'AVAILABLE'
export type RemoteEnvironmentStatusCategory =
  | 'AVAILABLE'
  | 'CONFIGURATION_ERROR'
  | 'REUSE_PENDING'
  | 'STALE_STATUS'
  | 'OCCUPIED'
  | 'MAINTENANCE'
  | 'DISABLED'
  | 'UNKNOWN'

export type AvailabilitySummaryState =
  | 'WAKEABLE'
  | 'DISABLED'
  | 'CONFIGURATION_ERROR'
  | 'BUSY_OR_BLOCKED'
  | 'AVAILABLE'
  | 'CHECK_FAILED'
  | 'PENDING_UPDATE'
  | 'NOT_RUNNING'

export interface AppliedSummaryQuery {
  summary_state: AvailabilitySummaryState | null
  summary_sort: 'CAPACITY' | null
}

const APPLIED_SUMMARY_STATES: readonly AvailabilitySummaryState[] = [
  'DISABLED',
  'CONFIGURATION_ERROR',
  'BUSY_OR_BLOCKED',
  'AVAILABLE',
  'WAKEABLE',
  'CHECK_FAILED',
  'PENDING_UPDATE',
  'NOT_RUNNING',
]

export function isAppliedSummaryQuery(
  value: unknown,
): value is AppliedSummaryQuery {
  if (value === null || typeof value !== 'object' || Array.isArray(value)) {
    return false
  }

  const prototype = Object.getPrototypeOf(value)
  if (prototype !== Object.prototype && prototype !== null) return false

  const record = value as Record<string, unknown>
  const keys = Object.keys(record)
  if (
    keys.length !== 2 ||
    !keys.includes('summary_state') ||
    !keys.includes('summary_sort')
  ) {
    return false
  }

  const summaryState = record.summary_state
  const summarySort = record.summary_sort
  const validSummaryState =
    summaryState === null ||
    (typeof summaryState === 'string' &&
      APPLIED_SUMMARY_STATES.includes(summaryState as AvailabilitySummaryState))
  const validSummarySort = summarySort === null || summarySort === 'CAPACITY'

  return validSummaryState && validSummarySort
}

export type AvailabilityObservationState =
  'CHECK_FAILED' | 'PENDING_UPDATE' | 'FRESH_RUNNING' | 'NOT_RUNNING' | 'MIXED'

export type AvailabilityCapacityState = 'EXACT' | 'UNKNOWN' | 'PARTIAL'

export type EnvironmentType =
  'PRODUCTION' | 'TEST' | 'DISASTER_RECOVERY' | 'OTHER'
export type WorkspacePolicy = 'DEDICATED' | 'POOL'
export type WorkspaceReuseStatus = 'READY' | 'CLEANUP_REQUIRED' | 'BLOCKED'
export type WorkspaceInstanceStatus =
  | 'PROVISIONING'
  | 'AVAILABLE'
  | 'LEASED'
  | 'IN_USE'
  | 'DISCONNECTED'
  | 'RELEASING'
  | 'MAINTENANCE'
  | 'OFFLINE'
  | 'ERROR'
export type WorkspaceLeaseStatus =
  | 'LEASED'
  | 'IN_USE'
  | 'DISCONNECTED'
  | 'RELEASING'
  | 'RELEASED'
  | 'EXPIRED'
  | 'FORCE_RELEASED'
export type WorkspaceLeaseDisplayStatus = WorkspaceLeaseStatus | 'UNKNOWN'
export type LeaseScope = 'current' | 'history' | 'all'
export interface LeaseListFilters {
  status?: WorkspaceLeaseStatus
  ended_from?: string
  ended_to?: string
  ended_at_from?: string
  ended_at_before?: string
}
export type GuacamoleLaunchStatus =
  'PENDING' | 'CONNECTED' | 'FAILED' | 'EXPIRED'
export type FileTransferPolicyLabel =
  'NO_FILE' | 'UPLOAD_ONLY' | 'DOWNLOAD_ONLY' | 'BOTH'

export interface ApiFreshness {
  server_time: string
  data_updated_at: string | null
  last_successful_refresh_at: string
}

export type ApiCollection<T> = T[] & {
  freshness?: ApiFreshness
  total?: number
  offset?: number
  limit?: number
}

interface ApiCollectionEnvelope<T> {
  items: T[]
  freshness: ApiFreshness
  total?: number
  offset?: number
  limit?: number
}

function normalizeApiCollection<T>(
  payload: T[] | ApiCollectionEnvelope<T>,
): ApiCollection<T> {
  if (Array.isArray(payload)) return payload as ApiCollection<T>
  const items = payload.items as ApiCollection<T>
  items.freshness = payload.freshness
  items.total = payload.total
  items.offset = payload.offset
  items.limit = payload.limit
  return items
}

export interface CurrentUser {
  id: string
  name: string
  role: UserRole
  status: UserStatus
  auth_provider?: 'LOCAL' | 'FEISHU' | 'LDAP' | null
  password_change_required?: boolean
  access_pending?: boolean
}

export interface LocalUser {
  id: string
  username: string
  name: string
  role: UserRole
  status: UserStatus
  password_change_required: boolean
  failed_attempts: number
  locked_until: string | null
  auth_provider?: 'LOCAL' | 'LDAP'
}

export interface AccessUser extends LocalUser {
  access_pending: boolean
}

export interface AccessUserQuery {
  q?: string
  pendingOnly?: boolean
  activeOperatorsOnly?: boolean
  userId?: string
  offset?: number
  limit?: number
}

export interface AccessUserPage {
  items: AccessUser[]
  total: number
  offset: number
  limit: number
}

export interface AuthMethods {
  local_enabled: boolean
  ldap_enabled: boolean
  ldap_configured: boolean
  ldap_direct_bind?: boolean
}

export interface DirectoryUser {
  directory_id: string
  object_guid: string
  login_name: string
  name: string
  active: boolean
}

export interface CreateLocalUserInput {
  username: string
  name: string
  password: string
  role: UserRole
}

export interface UpdateLocalUserInput {
  name?: string
  role?: UserRole
  status?: UserStatus
}

export interface Hospital {
  id: string
  external_hospital_id: string
  feishu_record_id: string | null
  name: string
  source_status: string
  enabled: boolean
  remote_status: DirectoryRemoteStatus
  source_updated_at: string | null
  last_synced_at: string | null
}

export interface RemoteEnvironment {
  id: string
  hospital_id?: string
  name: string
  environment_type: EnvironmentType
  vpn_vendor: string | null
  vpn_auth_type: string | null
  access_vpn_entry?: string | null
  bastion_name?: string | null
  access_bastion_url?: string | null
  /** Legacy private fields are never used as access instructions. */
  vpn_entry?: string | null
  bastion_url?: string | null
  workspace_policy: WorkspacePolicy
  workspace_pool_id?: string | null
  asset_list_enabled?: boolean
  asset_ids?: string[] | null
  activation_error_code?: string | null
  status: RemoteEnvironmentStatus
  instructions: string | null
  file_upload_enabled?: boolean
  file_download_enabled?: boolean
  vpn_entry_configured?: boolean | null
  bastion_configured?: boolean | null
  computed_state?: RemoteEnvironmentComputedState
  status_category?: RemoteEnvironmentStatusCategory
  requestable?: boolean
  availability_error_code?: string | null
  availability_message?: string | null
  freshness?: ApiFreshness
  evaluation?: RemoteEnvironmentEvaluation | null
  occupancy?: WorkspaceOccupancy | null
  availability_summary?: AvailabilitySummary | null
}

export type RemoteEnvironmentCollection = ApiCollection<RemoteEnvironment> & {
  applied_summary_query?: AppliedSummaryQuery | null
}

interface RemoteEnvironmentCollectionEnvelope extends ApiCollectionEnvelope<RemoteEnvironment> {
  applied_summary_query?: unknown
}

function normalizeRemoteEnvironmentCollection(
  payload: RemoteEnvironment[] | RemoteEnvironmentCollectionEnvelope,
): RemoteEnvironmentCollection {
  const environments = normalizeApiCollection(
    payload,
  ) as RemoteEnvironmentCollection
  const appliedSummaryQuery = Array.isArray(payload)
    ? null
    : payload.applied_summary_query
  environments.applied_summary_query = isAppliedSummaryQuery(
    appliedSummaryQuery,
  )
    ? appliedSummaryQuery
    : null
  return environments
}

export interface AvailabilitySummary {
  schema_version: 1
  state: AvailabilitySummaryState
  observation_state: AvailabilityObservationState
  reason_codes: string[]
  capacity_confirmed_available: number
  capacity_wakeable?: number
  capacity_unknown: number
  capacity_unavailable: number
  capacity_total: number
  capacity_state: AvailabilityCapacityState
  last_success_at: string | null
  last_attempt_at: string | null
}

export interface WorkspaceOccupancy {
  state:
    'AVAILABLE' | 'SELF' | 'OCCUPIED' | 'RELEASING' | 'CAPACITY' | 'UNKNOWN'
  display_name: string | null
  is_self: boolean
  phase: string | null
  started_at: string | null
  expected_end_at: string | null
  observed_at: string
  capacity_total: number | null
  capacity_available: number | null
  pool_details?: WorkspacePoolOccupancyDetails | null
}

export interface WorkspacePoolOccupancyDetails {
  occupants: Array<{
    display_name: string | null
    is_self: boolean
    status: 'LEASED' | 'IN_USE' | 'DISCONNECTED' | 'RELEASING'
    expected_end_at?: string | null
  }>
  unavailable: Array<{
    reason: 'OFFLINE' | 'MAINTENANCE' | 'REUSE_PENDING' | 'OCCUPIED' | 'UNKNOWN' | 'UNAVAILABLE'
    count: number
  }>
}

export interface WorkspaceResourceCheck {
  key: string
  passed: boolean
  reason_code: string | null
}

export interface WorkspaceResourceMemberEvaluation {
  instance_id: string
  workspace_name?: string | null
  safe: boolean
  reason_codes: string[]
}

export interface RemoteEnvironmentEvaluation {
  computed_state: Exclude<RemoteEnvironmentComputedState, 'AVAILABLE'>
  requestable: boolean
  reason_codes: string[]
  checks: WorkspaceResourceCheck[]
  members: WorkspaceResourceMemberEvaluation[]
  member_count: number
  safe_member_count: number
}

export interface WorkspaceInstance {
  id: string
  pool_id: string | null
  dedicated_environment_id: string | null
  assignment_type: 'POOL' | 'DEDICATED'
  vm_name: string
  status: WorkspaceInstanceStatus
  reuse_status: WorkspaceReuseStatus
  reuse_verified_at: string | null
  last_heartbeat_at: string | null
  compatibility_configured: boolean
  proxmox_configured: boolean
  vm_ip_configured: boolean
  guacamole_configured: boolean
  proxmox_status: string | null
  proxmox_status_reason: string | null
  proxmox_last_synced_at: string | null
  proxmox_last_error_at: string | null
  proxmox_last_error_code: string | null
  freshness?: ApiFreshness
}

export type WorkspaceInstanceCompatibilityMarker =
  'MATCHED' | 'MISMATCHED' | 'UNCONFIGURED'

export interface AssetActivity {
  observed_at: string
  hospital_count: number
  occupied: boolean
  occupant_name: string | null
  expected_release_at: string | null
  last_used_at: string | null
  idle_since: string | null
  idle_due_at: string | null
  wakeable: boolean
  unavailable: boolean
  unavailable_reason: string | null
  connection_update_status?: ResourceOnboardingStatus | null
  connection_update_reason?: string | null
  power_issue: string | null
  power_phase: string | null
}

export interface AssetNetwork {
  mode: 'AUTO' | 'MANUAL'
  state: string
  ipv4: string | null
  subnet?: string | null
  observed_at: string | null
  revision: number
  failures: number
  agent_enabled: boolean | null
  reason: string | null
}

export interface WorkspaceInstanceAdmin extends WorkspaceInstance {
  network?: AssetNetwork | null
  activity?: AssetActivity
  vm_power_enabled?: boolean
  vm_power_revision?: number
  asset_is_unassigned?: boolean
  linked_environment_ids?: string[]
  workspace_instance_id: string
  proxmox_node: string
  proxmox_vm_id: number
  vm_ip: string | null
  guacamole_connection_id: string | null
  compatibility_key: string | null
  compatibility_marker: WorkspaceInstanceCompatibilityMarker
  /** Present when the backend can prove this instance came from FE-013D. */
  onboarding_origin?: 'RESOURCE_ONBOARDING' | null
  /** Server-side gate for the dedicated credential-correction flow. */
  credential_update_available?: boolean
  /** True when current lease/session facts block credential correction. */
  active_facts?: boolean
  collaboration_enabled?: boolean
  /** Source marker retained for a subsequent credential-only operation. */
  pve_selection_marker?: string | null
}

export interface RemoteEnvironmentOption {
  id: string
  name: string
  hospital_id: string
  hospital_name?: string
  status: RemoteEnvironmentStatus
  workspace_policy: WorkspacePolicy
}

export interface RemoteEnvironmentOptionPage {
  items: RemoteEnvironmentOption[]
  total: number
  offset: number
  limit: number
}

export interface WorkspacePool {
  id: string
  name: string
  pool_type: 'SHARED'
  enabled: boolean
  compatibility_configured: boolean
  /** Opaque server-side configuration token used to bind a registration. */
  pool_config_version?: string
  member_count: number
  ready_member_count: number
}

export interface WorkspacePoolCreateInput {
  name: string
  pool_type?: 'SHARED'
  /** Write-only compatibility input; never rendered back by the API. */
  compatibility_key?: string | null
}

export interface WorkspacePoolPatchInput {
  name?: string
  compatibility_key?: string | null
  enabled?: boolean
  /** Fill an old empty pool only while it still has no members. */
  fill_missing_compatibility?: boolean
}

export interface WorkspaceInstanceCreateInput {
  vm_power_enabled?: boolean
  pve_selection_marker: string
  rdp_source_version_marker: string
  pool_id?: string | null
  dedicated_environment_id?: string | null
  proxmox_node: string
  proxmox_vm_id: number
  vm_name: string
  compatibility_key?: string | null
  pool_config_version?: string | null
  vm_ip?: string | null
  guacamole_connection_id: string
  status?: WorkspaceInstanceStatus
}

export type WorkspaceInstancePatchInput = Partial<
  Omit<
    WorkspaceInstanceCreateInput,
    | 'pool_id'
    | 'dedicated_environment_id'
    | 'pve_selection_marker'
    | 'rdp_source_version_marker'
  >
> & {
  pool_id?: string | null
  dedicated_environment_id?: string | null
  collaboration_enabled?: boolean
  vm_power_revision?: number
}

export interface WorkspaceReuseVerificationInput {
  idempotency_key: string
  confirmed: true
}

export interface WorkspaceBinding {
  proxmox_node: string
  proxmox_vm_id: number
  guacamole_connection_id: string | null
  pool_id: string | null
  dedicated_environment_id: string | null
  compatibility_key: string | null
  vm_name: string
  registration_source_marker: string | null
  observation_binding_revision: number
}

export interface WorkspaceBindingRecord {
  id: string
  actor_user_id: string | null
  actor_name: string | null
  occurred_at: string
  reason: 'RESOURCE_REPLACEMENT'
  before: WorkspaceBinding
  after: WorkspaceBinding
}

export interface WorkspaceBindingHistory {
  items: WorkspaceBindingRecord[]
  offset: number
  limit: number
  total: number
}

export interface WorkspaceRebindOption {
  proxmox_node: string
  proxmox_vm_id: number
  vm_name: string
  guacamole_connection_id: string
  pve_selection_marker: string
}

export interface WorkspaceRebindOptions {
  current: WorkspaceInstanceAdmin
  expected_binding_marker: string | null
  source_version_marker: string | null
  availability: 'AVAILABLE' | 'UNAVAILABLE'
  reason: string | null
  items: WorkspaceRebindOption[]
  total: number
  offset: number
  limit: number
}

export interface WorkspaceRebindInput {
  idempotency_key: string
  expected_binding_marker: string
  rdp_source_version_marker: string
  pve_selection_marker: string
  proxmox_node: string
  proxmox_vm_id: number
  guacamole_connection_id: string
}

export interface WorkspaceRebindResult {
  current: WorkspaceInstanceAdmin
  record: WorkspaceBindingRecord
  idempotent_replay: boolean
}

export interface RegistrationVm {
  node: string
  vm_id: number
  name: string
  status: string
  selection_marker: string
}
export interface RegistrationVmPage {
  availability: string
  reason: string | null
  snapshot_at: string
  total: number
  offset: number
  limit: number
  items: RegistrationVm[]
}
export interface RegistrationRdpOption {
  connection_id: string
  display_label: string
  protocol: 'rdp'
  compatibility_marker: string
  source_version_marker: string
}
export interface RegistrationRdpOptions {
  availability: string
  reason: string | null
  source_version_marker: string | null
  asset_resolution?: 'REGISTERED' | 'USE_APPROVED' | 'NEW_CONNECTION' | 'BLOCKED'
  asset_resolution_reason?: string | null
  registered_instance_id?: string | null
  items: RegistrationRdpOption[]
}

export type ResourceOnboardingMode = 'CREATE' | 'CREDENTIAL_UPDATE'
export type ResourceOnboardingStatus =
  | 'AWAITING_INPUT'
  | 'QUEUED'
  | 'WAITING_FOR_IDLE'
  | 'APPLYING'
  | 'REGISTERING'
  | 'COMPLETED'
  | 'FAILED'
  | 'NEEDS_ATTENTION'
export type ResourceOnboardingStage =
  | 'AWAITING_INPUT'
  | 'ACCEPTED'
  | 'WAITING_FOR_IDLE'
  | 'PREPARING'
  | 'STAGING'
  | 'APPLYING_CATALOG'
  | 'VERIFYING_JAVA'
  | 'ACTIVATING'
  | 'REGISTERING'
  | 'REGISTERED'
  | 'ENDING_MAINTENANCE'
  | 'COMPLETED'
  | 'FAILED'
  | 'NEEDS_ATTENTION'

export type ResourceOnboardingUsernameAction = 'KEEP' | 'SET'
export type ResourceOnboardingDomainAction = 'KEEP' | 'SET' | 'CLEAR'

export type ResourceOnboardingCertificatePolicy =
  'STRICT' | 'COMPANY_TEST_VM_EXCEPTION'

export const COMPANY_TEST_RDP_CERTIFICATE_EXCEPTION_APPROVAL =
  'COMPANY-TEST-RDP-EXCEPTION-20261020'

export interface ResourceOnboardingCapabilities {
  ready?: boolean
  available: boolean
  available_modes?: ResourceOnboardingMode[]
  modes: ResourceOnboardingMode[]
  reason_code: string | null
  certificate_policy?: ResourceOnboardingCertificatePolicy | string | null
  certificate_exception_approval?: string | null
  rpc_version?: number
}

/**
 * Resolve the policy that the UI is allowed to describe to an administrator.
 *
 * Older services omit the policy fields and therefore retain the strict
 * default. A claimed company exception is only effective when the capability
 * response is available and carries the fixed, non-secret approval reference.
 * Returning null keeps unavailable or malformed responses from advertising an
 * exception.
 */
export function getEffectiveResourceOnboardingCertificatePolicy(
  capabilities: ResourceOnboardingCapabilities | null | undefined,
): ResourceOnboardingCertificatePolicy | null {
  if (!capabilities?.available) return null
  if (
    capabilities.reason_code !== null &&
    capabilities.reason_code !== undefined
  ) {
    return null
  }
  if (capabilities.certificate_policy !== 'COMPANY_TEST_VM_EXCEPTION') {
    return 'STRICT'
  }
  return capabilities.certificate_exception_approval ===
    COMPANY_TEST_RDP_CERTIFICATE_EXCEPTION_APPROVAL
    ? 'COMPANY_TEST_VM_EXCEPTION'
    : null
}

export interface ResourceOnboardingAssignment {
  pool_id: string | null
  dedicated_environment_id: string | null
}

export interface ResourceOnboardingOperation {
  backend_reachable?: boolean | null
  id: string
  operation_key: string
  mode: ResourceOnboardingMode
  proxmox_node: string
  proxmox_vm_id: number
  pve_selection_marker?: string
  pool_id: string | null
  dedicated_environment_id: string | null
  instance_id: string | null
  retry_of: string | null
  status: ResourceOnboardingStatus
  stage: ResourceOnboardingStage
  reason_code: string
  credentials_received: boolean
  result_instance_id: string | null
  last_host_sequence?: number
  created_at?: string
  updated_at?: string
}

export interface ResourceOnboardingOperationPage {
  items: ResourceOnboardingOperation[]
  total: number
  offset: number
  limit: number
}

export interface AssetOperation {
  id: string
  instance_id: string | null
  kind: ResourceOnboardingMode | 'REBIND' | 'IMPORT'
  occurred_at: string
  actor_name: string | null
  vm_id: number | null
  previous_vm_id: number | null
  status: ResourceOnboardingStatus
  reason_code: string | null
}

export type AssetOperationStatus = ResourceOnboardingStatus | 'ISSUES'

export interface AssetOperationPage {
  items: AssetOperation[]
  offset: number
  limit: number
  total: number
}

export interface ResourceOnboardingCreateCredentials {
  hostname: string
  port: number
  username: string
  password: string
  domain: string | null
}

export interface AssetConnection {
  instance_id: string
  editable: boolean
  reason_code: string | null
  occupant_name: string | null
  hostname: string | null
  port: number | null
  username: string | null
  domain: string | null
  revision: string | null
}

export interface ResourceOnboardingUpdateCredentials {
  revision: string
  hostname?: string
  port?: number
  password?: string
  username_action: ResourceOnboardingUsernameAction
  username?: string
  domain_action: ResourceOnboardingDomainAction
  domain?: string
}

export interface ResourceOnboardingCreateInput {
  vm_power_enabled?: boolean
  operation_key: string
  mode: 'CREATE'
  proxmox_node: string
  proxmox_vm_id: number
  pve_selection_marker: string
  pool_id?: string | null
  dedicated_environment_id?: string | null
  compatibility_key?: string | null
  pool_config_version?: string | null
  credentials: ResourceOnboardingCreateCredentials
}

export interface ResourceOnboardingUpdateInput {
  operation_key: string
  mode: 'CREDENTIAL_UPDATE'
  instance_id: string
  retry_of?: string | null
  credentials: ResourceOnboardingUpdateCredentials
}

export type ResourceOnboardingOperationInput =
  ResourceOnboardingCreateInput | ResourceOnboardingUpdateInput

export interface WorkspaceLease {
  id: string
  workspace_instance_id: string | null
  remote_environment_id: string | null
  user_id: string
  hospital_access_revoked?: boolean
  status: WorkspaceLeaseDisplayStatus
  reason: string | null
  ticket_no: string | null
  started_at: string
  expected_end_at: string
  workspace_policy?: WorkspacePolicy | null
  last_activity_at: string | null
  released_at: string | null
  release_reason: string | null
  /** Set while a user disconnect command is waiting for its witness event. */
  disconnect_requested_at?: string | null
  version: number
  hospital_id?: string | null
  hospital_name?: string | null
  environment_name?: string | null
  workspace_name?: string | null
  workspace_name_scope?: 'CURRENT_BUSINESS_NAME'
  binding_history_state?: 'RECORDED' | 'UNKNOWN'
  file_upload_enabled?: boolean
  file_download_enabled?: boolean
  file_transfer_label?: FileTransferPolicyLabel
  file_transfer_available?: boolean
  file_transfer_reason_code?: string | null
  file_transfer_drive_path?: string | null
  collaboration_available?: boolean
}

export type CollaborationRole = 'owner' | 'guest'

export interface CollaborationSession {
  presence?: 'owner' | 'both' | 'away' | 'left' | null
  owner_remaining_ms?: number | null
  id: string
  lease_id: string
  role: CollaborationRole
  state: string
  epoch: number
  writer: CollaborationRole | null
  input_mode?: 'shared'
  owner_display_name: string
  guest_display_name: string
  invitation_expires_at?: string | null
  capabilities: {
    connect: boolean
    transfer: boolean
    reclaim: boolean
    leave: boolean
    end: boolean
  }
}

export interface CollaborationInvitation {
  id: string
  lease_id: string
  owner_display_name: string
  hospital_name?: string | null
  environment_name?: string | null
  expires_at: string
}

export interface CollaborationOperation {
  operation_id: string
  collaboration: CollaborationSession
  handoff_path?: '/guacamole/' | null
}

export interface CollaborationRecipient {
  user_id: string
  display_name: string
  account_hint: string
}

export interface CollaborationApi {
  pendingInvitationCount?(signal: AbortSignal): Promise<{ pending_count: number }>
  status(): Promise<{
    enabled: boolean
    invitations: CollaborationInvitation[]
    collaborations: CollaborationSession[]
  }>
  pairingCode(): Promise<{ code: string; expires_at: string }>
  searchRecipients(leaseId: string, query: string): Promise<{
    recipients: CollaborationRecipient[]
  }>
  confirmRecipient(leaseId: string, code: string): Promise<{
    confirmation_id: string
    display_name: string
    expires_at: string
  }>
  invite(leaseId: string, confirmationId: string, key: string): Promise<CollaborationOperation>
  inviteRecipient(leaseId: string, userId: string, key: string): Promise<CollaborationOperation>
  accept(invitationId: string, key: string): Promise<CollaborationOperation>
  decline(invitationId: string, key: string): Promise<{ declined: true }>
  connect(id: string, epoch: number, key: string): Promise<CollaborationOperation>
  leave(id: string, key: string): Promise<CollaborationOperation>
  end(id: string, release: boolean, key: string): Promise<CollaborationOperation>
}

export interface FileTransferSettings {
  kill_switch_enabled: boolean
  state_version: number
  state_available: boolean
  updated_by: string | null
  updated_by_name: string
  updated_at: string | null
  active_transfer_count: number
  freshness: ApiFreshness
}

export interface WorkspaceLeasePage {
  items: WorkspaceLease[]
  wake_requests?: WorkspaceWakeRequest[]
  offset: number
  limit: number
  total: number
  freshness?: ApiFreshness
}

export interface WorkspaceWakeRequest {
  request_id: string
  remote_environment_id: string
  environment_name?: string | null
  state: 'STARTING' | 'CHECK_REQUIRED' | 'FAILED'
  stage?: 'QUEUED' | 'RECLAIMING' | 'STARTING' | 'WAIT_AGENT' | 'WAIT_DHCP' | 'WAIT_RDP' | 'SWITCHING' | null
  network_reason?: string | null
  switched?: boolean
  reason?: string | null
  ahead?: number | null
  deadline_at?: string | null
  cancellable?: boolean
}

export interface LeaseAcquireInput {
  duration_minutes: number
  idempotency_key: string
  reason: string
  ticket_no?: string | null
}

export interface LeaseRenewInput {
  duration_minutes: number
  idempotency_key: string
  expected_end_at?: string | null
}

export interface LeaseDisconnectInput {
  idempotency_key: string
}

export interface GuacamoleLaunch {
  lease_id: string
  workspace_instance_id: string
  launch_reference: string
  status: GuacamoleLaunchStatus
  expires_at: string
}

export interface HospitalDetailsResponse extends Hospital {
  remote_environments?: RemoteEnvironment[]
  freshness?: ApiFreshness
}

export interface SyncRun {
  id: string
  provider: string
  trigger: string
  status: SyncRunStatus
  started_at: string
  finished_at: string | null
  records_read: number
  records_created: number
  records_updated: number
  records_deactivated: number
  records_failed: number
  error_code: string | null
  freshness?: ApiFreshness
}

export interface SyncError {
  id: string
  sync_run_id: string
  feishu_record_id: string | null
  external_hospital_id: string | null
  field_name: string | null
  error_code: string
  message: string
  created_at: string
}

export type ProxmoxRefreshState =
  | 'RUNNING'
  | 'WAITING'
  | 'DEGRADED'
  | 'PROTECTED'
  | 'STOPPED'
  | 'DRAINING'
  | 'DRAIN_BLOCKED'
  | 'UNAVAILABLE'

export type ProxmoxRefreshReason =
  | 'STATE_INCONSISTENT'
  | 'TIME_INVALID'
  | 'DRAIN_IN_PROGRESS'
  | 'DRAIN_TIMEOUT'
  | 'OPERATIONS_OR_PROTECTION_STOPPED'
  | 'TIME_BLOCK'
  | 'CIRCUIT_OPEN'
  | 'NO_RUNTIME_REPORT'
  | 'HEARTBEAT_STALE'
  | 'REPORT_VERSION_UNSUPPORTED'
  | 'CAPABILITY_DISABLED'
  | 'REFRESH_FAILED'
  | 'METRICS_UNAVAILABLE'
  | 'SNAPSHOT_STALE'
  | 'NO_ELIGIBLE_TARGET'
  | 'WAITING_SCHEDULE'
  | 'NONE'

export interface ProxmoxRefreshStatus {
  schema_version: 1
  server_time: string
  state: ProxmoxRefreshState
  reason_code: ProxmoxRefreshReason
  admission_enabled: boolean
  capability_reported: boolean | null
  report_at: string | null
  report_fresh: boolean
  last_success_at: string | null
  eligible_count: number | null
  stale_count: number | null
  pending_present: boolean
  claim_active: boolean
  target_seconds: 300
  snapshot_ttl_seconds: 900
}

const PROXMOX_REFRESH_STATUS_KEYS = [
  'schema_version',
  'server_time',
  'state',
  'reason_code',
  'admission_enabled',
  'capability_reported',
  'report_at',
  'report_fresh',
  'last_success_at',
  'eligible_count',
  'stale_count',
  'pending_present',
  'claim_active',
  'target_seconds',
  'snapshot_ttl_seconds',
] as const

const PROXMOX_REFRESH_STATES: readonly ProxmoxRefreshState[] = [
  'RUNNING',
  'WAITING',
  'DEGRADED',
  'PROTECTED',
  'STOPPED',
  'DRAINING',
  'DRAIN_BLOCKED',
  'UNAVAILABLE',
]

const PROXMOX_REFRESH_REASONS: readonly ProxmoxRefreshReason[] = [
  'STATE_INCONSISTENT',
  'TIME_INVALID',
  'DRAIN_IN_PROGRESS',
  'DRAIN_TIMEOUT',
  'OPERATIONS_OR_PROTECTION_STOPPED',
  'TIME_BLOCK',
  'CIRCUIT_OPEN',
  'NO_RUNTIME_REPORT',
  'HEARTBEAT_STALE',
  'REPORT_VERSION_UNSUPPORTED',
  'CAPABILITY_DISABLED',
  'REFRESH_FAILED',
  'METRICS_UNAVAILABLE',
  'SNAPSHOT_STALE',
  'NO_ELIGIBLE_TARGET',
  'WAITING_SCHEDULE',
  'NONE',
]

const UTC_TIMESTAMP_PATTERN =
  /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|\+00:00)$/

function isUtcTimestamp(value: unknown): value is string {
  return (
    typeof value === 'string' &&
    UTC_TIMESTAMP_PATTERN.test(value) &&
    !Number.isNaN(Date.parse(value))
  )
}

function isNullableUtcTimestamp(value: unknown): value is string | null {
  return value === null || isUtcTimestamp(value)
}

function isNullableNonNegativeInteger(value: unknown): value is number | null {
  return (
    value === null ||
    (typeof value === 'number' && Number.isInteger(value) && value >= 0)
  )
}

export function isProxmoxRefreshStatus(
  value: unknown,
): value is ProxmoxRefreshStatus {
  if (value === null || typeof value !== 'object' || Array.isArray(value)) {
    return false
  }
  const record = value as Record<string, unknown>
  if (
    Object.keys(record).length !== PROXMOX_REFRESH_STATUS_KEYS.length ||
    PROXMOX_REFRESH_STATUS_KEYS.some((key) => !Object.hasOwn(record, key))
  ) {
    return false
  }
  return (
    record.schema_version === 1 &&
    isUtcTimestamp(record.server_time) &&
    typeof record.state === 'string' &&
    PROXMOX_REFRESH_STATES.includes(record.state as ProxmoxRefreshState) &&
    typeof record.reason_code === 'string' &&
    PROXMOX_REFRESH_REASONS.includes(
      record.reason_code as ProxmoxRefreshReason,
    ) &&
    typeof record.admission_enabled === 'boolean' &&
    (record.capability_reported === null ||
      typeof record.capability_reported === 'boolean') &&
    isNullableUtcTimestamp(record.report_at) &&
    typeof record.report_fresh === 'boolean' &&
    isNullableUtcTimestamp(record.last_success_at) &&
    isNullableNonNegativeInteger(record.eligible_count) &&
    isNullableNonNegativeInteger(record.stale_count) &&
    (record.eligible_count === null ||
      record.stale_count === null ||
      record.stale_count <= record.eligible_count) &&
    typeof record.pending_present === 'boolean' &&
    typeof record.claim_active === 'boolean' &&
    record.target_seconds === 300 &&
    record.snapshot_ttl_seconds === 900
  )
}

export interface HospitalQuery {
  q?: string
  remoteStatus?: DirectoryRemoteStatus
  enabled?: boolean
  hospitalIds?: string[]
  offset?: number
  limit?: number
}

export interface HospitalPage {
  items: Hospital[]
  offset: number
  limit: number
  total: number
  freshness?: ApiFreshness
}

export interface RemoteEnvironmentInput {
  hospital_id: string
  name: string
  environment_type: EnvironmentType
  vpn_vendor: string | null
  vpn_auth_type: string | null
  access_vpn_entry?: string | null
  bastion_name?: string | null
  access_bastion_url?: string | null
  /** Legacy private fields are never used as access instructions. */
  vpn_entry?: string | null
  bastion_url?: string | null
  workspace_policy: WorkspacePolicy
  workspace_pool_id?: string | null
  asset_ids?: string[]
  confirm_asset_cleanup?: boolean
  status: RemoteEnvironmentStatus
  instructions: string | null
  file_upload_enabled?: boolean
  file_download_enabled?: boolean
}

/** Fields accepted by the partial update endpoint. The hospital relationship
 * is immutable and is identified by the resource URL, not by the PATCH body.
 */
export type RemoteEnvironmentPatchInput = Omit<
  RemoteEnvironmentInput,
  'hospital_id'
>

export class ApiError extends Error {
  readonly status: number
  readonly code: string
  readonly details: unknown

  constructor(
    status: number,
    code: string,
    message: string,
    details?: unknown,
  ) {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.code = code
    this.details = details ?? null
  }
}

// Production is served behind the same-origin Nginx ingress.  An explicit
// VITE_API_BASE_URL remains available for local development, but the default
// must stay relative so cookies and CSRF Origin checks use the approved origin.
const apiBaseUrl = import.meta.env.VITE_API_BASE_URL ?? ''
let sessionExpiredHandler: (() => void) | null = null
let accessPendingHandler: (() => void) | null = null

export function setSessionExpiredHandler(handler: (() => void) | null): void {
  sessionExpiredHandler = handler
}

export function setAccessPendingHandler(handler: (() => void) | null): void {
  accessPendingHandler = handler
}

function pathWithQuery(
  path: string,
  query: Record<string, string | number | boolean | string[] | undefined>,
) {
  const params = new URLSearchParams()
  Object.entries(query).forEach(([key, value]) => {
    if (Array.isArray(value)) {
      value.forEach((item) => {
        if (item !== '') params.append(key, item)
      })
    } else if (value !== undefined && value !== '') {
      params.set(key, String(value))
    }
  })
  const suffix = params.toString()
  return `${path}${suffix ? `?${suffix}` : ''}`
}

type PrivateSearch = { path: string; filters: object }

function searchBody(path: string, filters: object): PrivateSearch {
  return {
    path: `${path}/search`,
    filters: Object.fromEntries(Object.entries(filters).filter(([, value]) => value !== '')),
  }
}

async function readJson(response: Response): Promise<unknown> {
  try {
    return await response.json()
  } catch {
    return null
  }
}

async function requestResponse(
  target: string | PrivateSearch,
  init: RequestInit = {},
): Promise<Response> {
  const path = typeof target === 'string' ? target : target.path
  if (typeof target !== 'string') {
    init = {
      ...init,
      method: 'POST',
      body: JSON.stringify(target.filters),
      cache: 'no-store',
      referrerPolicy: 'no-referrer',
      redirect: 'error',
    }
  }
  const response = await fetch(`${apiBaseUrl}${path}`, {
    ...init,
    credentials: 'include',
    headers: {
      Accept: 'application/json',
      ...(init.body ? { 'Content-Type': 'application/json' } : {}),
      ...init.headers,
    },
  })

  if (!response.ok) {
    const payload = await readJson(response)
    if (response.status === 401 && !init.signal?.aborted) sessionExpiredHandler?.()
    const error = payload as {
      error?: { code?: string; message?: string; details?: unknown }
    } | null
    if (
      response.status === 403 &&
      error?.error?.code === 'ACCESS_PENDING' &&
      !init.signal?.aborted
    ) {
      accessPendingHandler?.()
    }
    throw new ApiError(
      response.status,
      error?.error?.code ?? 'HTTP_ERROR',
      error?.error?.message ?? `请求失败（${response.status}）`,
      error?.error?.details,
    )
  }
  return response
}

async function request<T>(path: string | PrivateSearch, init: RequestInit = {}): Promise<T> {
  return (await readJson(await requestResponse(path, init))) as T
}

function fileTransferAuditParams(query: AdminFileTransferAuditFilters) {
  return {
    started_from: query.started_from,
    started_to: query.started_to,
    hospital_name: query.hospital_name,
    operator_name: query.operator_name,
    direction: query.direction,
    status: query.status,
    lease_id: query.lease_id,
  }
}

function collaborationLeasePath(leaseId: string): string {
  return `/api/v1/leases/${encodeURIComponent(leaseId)}/collaboration`
}

function collaborationPath(id: string): string {
  return `/api/v1/collaborations/${encodeURIComponent(id)}`
}

function collaborationPost<T>(path: string, body: object, key?: string): Promise<T> {
  return request<T>(path, {
    method: 'POST',
    body: JSON.stringify(body),
    headers: key ? { 'Idempotency-Key': key } : undefined,
  })
}

async function requestBrowserRedirect(
  path: string,
  init: RequestInit,
): Promise<void> {
  const response = await fetch(path, {
    ...init,
    credentials: 'include',
    redirect: 'manual',
    headers: {
      Accept: 'application/json',
      ...(init.body ? { 'Content-Type': 'application/json' } : {}),
      ...init.headers,
    },
  })
  // Same-origin fetch exposes the 303; some browsers expose an opaque
  // redirect (status 0) for a manual redirect. Both mean the Gateway has
  // set its HttpOnly cookie and the caller may navigate to the fixed path.
  if (response.status === 303 || response.status === 0) return
  let payload: unknown
  try {
    payload = await response.json()
  } catch {
    payload = null
  }
  const error = payload as {
    error?: { code?: string; message?: string }
  } | null
  throw new ApiError(
    response.status,
    error?.error?.code ?? 'BROWSER_HANDOFF_FAILED',
    error?.error?.message ?? '远程工作空间入口暂时不可用',
  )
}

export interface PlatformApi extends SettingsApi, SnapshotApi {
  collaboration?: CollaborationApi
  getAuthMethods?(): Promise<AuthMethods>
  loginDomain?(username: string, password: string): Promise<CurrentUser>
  lookupDirectoryUser?(username: string): Promise<DirectoryUser>
  approveDirectoryUser?(input: {
    directory_id: string
    object_guid: string
    name: string
    role: UserRole
  }): Promise<LocalUser>
  getCurrentUser(): Promise<CurrentUser>
  loginLocal(username: string, password: string): Promise<CurrentUser>
  logout(): Promise<void>
  changePassword(currentPassword: string, newPassword: string): Promise<void>
  listLocalUsers(signal?: AbortSignal): Promise<LocalUser[]>
  listAccessUsers?(query: AccessUserQuery, signal?: AbortSignal): Promise<AccessUserPage>
  createLocalUser(input: CreateLocalUserInput): Promise<LocalUser>
  updateLocalUser(id: string, input: UpdateLocalUserInput): Promise<LocalUser>
  resetLocalUserPassword(id: string, newPassword: string): Promise<LocalUser>
  unlockLocalUser(id: string): Promise<LocalUser>
  listHospitals(query: HospitalQuery, signal?: AbortSignal): Promise<HospitalPage>
  getHospital(id: string): Promise<HospitalDetailsResponse>
  listSyncRuns(offset?: number, limit?: number): Promise<ApiCollection<SyncRun>>
  getSyncRun?(runId: string): Promise<SyncRun>
  listSyncErrors(
    runId?: string,
    offset?: number,
    limit?: number,
  ): Promise<SyncError[]>
  triggerSync(): Promise<{ run: SyncRun }>
  getProxmoxRefreshStatus(): Promise<ProxmoxRefreshStatus>
  createRemoteEnvironment(
    input: RemoteEnvironmentInput,
  ): Promise<RemoteEnvironment>
  updateRemoteEnvironment(
    id: string,
    input: RemoteEnvironmentPatchInput,
  ): Promise<RemoteEnvironment>
  listRemoteEnvironments?(query?: {
    hospitalId?: string
    name?: string
    status?: RemoteEnvironmentStatus
    summary_state?: AvailabilitySummaryState
    summary_sort?: 'CAPACITY'
    offset?: number
    limit?: number
  }): Promise<RemoteEnvironmentCollection>
  listRemoteEnvironmentOptions?(query?: {
    name?: string
    ids?: string[]
    offset?: number
    limit?: number
  }): Promise<RemoteEnvironmentOptionPage>
  listWorkspacePools?(query?: {
    enabled?: boolean
    offset?: number
    limit?: number
  }): Promise<ApiCollection<WorkspacePool>>
  listWindowsAssets?(): Promise<{ items: WorkspaceInstanceAdmin[]; inventory_pool_id: string }>
  discoverAssetNetwork?(node: string, vmId: number, signal?: AbortSignal): Promise<AssetNetwork>
  checkAssetNetwork?(id: string, signal?: AbortSignal): Promise<AssetNetwork>
  updateAssetNetwork?(id: string, input: Pick<AssetNetwork, 'mode' | 'revision'>): Promise<AssetNetwork>
  listAssetOperations?(query: {
    status?: AssetOperationStatus
    instanceId?: string
    offset: number
    limit: number
  }): Promise<AssetOperationPage>
  prepareWindowsAssetInventory?(): Promise<WorkspacePool>
  createWorkspacePool?(input: WorkspacePoolCreateInput): Promise<WorkspacePool>
  updateWorkspacePool?(
    id: string,
    input: WorkspacePoolPatchInput,
  ): Promise<WorkspacePool>
  listWorkspaceInstances(query?: {
    status?: WorkspaceInstanceStatus
    poolId?: string
    dedicatedEnvironmentId?: string
    offset?: number
    limit?: number
  }): Promise<ApiCollection<WorkspaceInstance>>
  listAdminWorkspaceInstances?(query?: {
    status?: WorkspaceInstanceStatus
    poolId?: string
    dedicatedEnvironmentId?: string
    offset?: number
    limit?: number
  }): Promise<ApiCollection<WorkspaceInstanceAdmin>>
  getAdminWorkspaceInstance?(id: string): Promise<WorkspaceInstanceAdmin>
  listRegistrationVms?(offset?: number): Promise<RegistrationVmPage>
  listRegistrationRdpOptions?(
    node: string,
    vmId: number,
  ): Promise<RegistrationRdpOptions>
  getResourceOnboardingCapabilities?(): Promise<ResourceOnboardingCapabilities>
  getAssetConnection?(instanceId: string): Promise<AssetConnection>
  listResourceOnboardingOperations?(query?: {
    offset?: number
    limit?: number
    instanceId?: string
  }): Promise<ResourceOnboardingOperationPage>
  createResourceOnboardingOperation?(
    input: ResourceOnboardingOperationInput,
  ): Promise<ResourceOnboardingOperation>
  getResourceOnboardingOperation?(
    id: string,
  ): Promise<ResourceOnboardingOperation>
  confirmResourceOnboardingOperation?(
    id: string,
  ): Promise<ResourceOnboardingOperation>
  resolveResourceOnboardingInput?(id: string): Promise<ResourceOnboardingOperation>
  createWorkspaceInstance?(
    input: WorkspaceInstanceCreateInput,
  ): Promise<WorkspaceInstanceAdmin>
  updateWorkspaceInstance?(
    id: string,
    input: WorkspaceInstancePatchInput,
  ): Promise<WorkspaceInstanceAdmin>
  getWorkspaceRebindOptions?(
    id: string,
    query?: { offset?: number; limit?: number },
  ): Promise<WorkspaceRebindOptions>
  rebindWorkspaceInstance?(
    id: string,
    input: WorkspaceRebindInput,
  ): Promise<WorkspaceRebindResult>
  getWorkspaceBindingHistory?(
    id: string,
    query?: { offset?: number; limit?: number },
  ): Promise<WorkspaceBindingHistory>
  refreshWorkspaceInstance?(id: string): Promise<WorkspaceInstanceAdmin>
  verifyWorkspaceReuse?(
    id: string,
    input: WorkspaceReuseVerificationInput,
  ): Promise<WorkspaceInstanceAdmin>
  acquireLease(
    environmentId: string,
    input: LeaseAcquireInput,
  ): Promise<WorkspaceLease | WorkspaceWakeRequest>
  cancelWakeRequest?(requestId: string, signal?: AbortSignal): Promise<{ cancelled: boolean }>
  listMyLeases(
    offset?: number,
    limit?: number,
    scope?: LeaseScope,
    filters?: LeaseListFilters,
    signal?: AbortSignal,
  ): Promise<WorkspaceLeasePage>
  renewLease(leaseId: string, input: LeaseRenewInput): Promise<WorkspaceLease>
  disconnectLease(
    leaseId: string,
    input: LeaseDisconnectInput,
  ): Promise<WorkspaceLease>
  releaseLease(leaseId: string): Promise<WorkspaceLease>
  launchLease(leaseId: string, idempotencyKey: string): Promise<GuacamoleLaunch>
  redeemBrowserLaunch(
    launchReference: string,
    redeemAttemptId?: string,
  ): Promise<void>
  reconnectBrowserSession(attemptId?: string): Promise<void>
  openBrowserHandoff(leaseId: string, target: DesktopHandoff): Window | null
}

const adminAccessGroupsPath = '/api/v1/admin/access-groups'
const adminHospitalGrantsPath = '/api/v1/admin/hospital-grants'

function snapshotPath(instanceId: string): string {
  return `/api/v1/admin/workspace-instances/${encodeURIComponent(instanceId)}/snapshots`
}

function adminAccessGroupPath(groupId: string): string {
  return `${adminAccessGroupsPath}/${encodeURIComponent(groupId)}`
}

export const platformApi: PlatformApi & AdminPlatformApi & AccessManagementApi = {
  getHttpsSettings: (signal) =>
    request('/api/v1/admin/settings/https', { signal, cache: 'no-store', redirect: 'error' }),
  downloadWindowsCaPackage: async (revision, fingerprint, signal) => {
    const response = await requestResponse('/api/v1/admin/settings/https/windows-package', {
      signal, cache: 'no-store', redirect: 'error',
      headers: { Accept: 'application/zip', 'If-Match': `"${revision}.${fingerprint}"` },
    })
    if (response.status !== 200 || response.headers.get('Content-Type') !== 'application/zip')
      throw new ApiError(response.status, 'HTTPS_UNAVAILABLE', '证书安装包格式错误。')
    return response.blob()
  },
  changeHttpsSettings: ({ action, ...payload }, signal) =>
    request(`/api/v1/admin/settings/https/${action}`, {
      method: 'POST', body: JSON.stringify(payload), signal, cache: 'no-store', redirect: 'error',
    }),
  getWorkspaceDurationPolicy: (signal) =>
    request('/api/v1/workspace-duration-policy', { signal, cache: 'no-store' }),
  updateWorkspaceDurationPolicy: (input, signal) =>
    request('/api/v1/admin/workspace-duration-policy', { method: 'PUT', body: JSON.stringify(input), signal }),
  getFeishuSyncSchedule: (signal) =>
    request('/api/v1/admin/settings/feishu-sync', { signal, cache: 'no-store' }),
  getIntegrationSettings: (signal) =>
    request('/api/v1/admin/settings/integrations', { signal, cache: 'no-store' }),
  testDirectoryConnection: (signal) =>
    request('/api/v1/admin/ldap/connection-test', { method: 'POST', signal, cache: 'no-store' }),
  getVmSnapshots: (id, signal) =>
    request(snapshotPath(id), { signal, cache: 'no-store' }),
  createVmSnapshot: (id, input, signal) =>
    request(snapshotPath(id), { method: 'POST', body: JSON.stringify(input), signal }),
  restoreVmSnapshot: (id, snapshotId, input, signal) =>
    request(`${snapshotPath(id)}/${encodeURIComponent(snapshotId)}/restore`, {
      method: 'POST', body: JSON.stringify(input), signal,
    }),
  getVmPowerPolicy: (signal) =>
    request('/api/v1/admin/settings/vm-power', { signal, cache: 'no-store' }),
  getVmCapacity: (signal) =>
    request('/api/v1/admin/settings/vm-capacity', { signal, cache: 'no-store' }),
  updateVmCapacity: (input, signal) =>
    request('/api/v1/admin/settings/vm-capacity', {
      method: 'PUT', body: JSON.stringify(input), signal,
    }),
  updateVmPowerPolicy: (input, signal) =>
    request('/api/v1/admin/settings/vm-power', { method: 'PUT', body: JSON.stringify(input), signal }),
  getVmPowerAsset: (id, signal) =>
    request(`/api/v1/admin/workspace-instances/${encodeURIComponent(id)}/vm-power`, { signal, cache: 'no-store' }),
  updateVmPowerAsset: (id, input, signal) =>
    request(`/api/v1/admin/workspace-instances/${encodeURIComponent(id)}/vm-power`, {
      method: 'PUT', body: JSON.stringify(input), signal,
    }),
  updateFeishuSyncSchedule: (input, signal) =>
    request('/api/v1/admin/settings/feishu-sync', { method: 'PATCH', body: JSON.stringify(input), signal }),
  requestFeishuSync: (input, signal) =>
    request('/api/v1/admin/settings/feishu-sync/requests', { method: 'POST', body: JSON.stringify(input), signal }),
  collaboration: {
    pendingInvitationCount: (signal) =>
      request('/api/v1/me/collaborations/pending-count', { signal, cache: 'no-store' }),
    status: () => request('/api/v1/me/collaborations', { cache: 'no-store' }),
    pairingCode: () => collaborationPost('/api/v1/collaboration/pairing-codes', {}),
    searchRecipients: (leaseId, query) =>
      request(searchBody(`${collaborationLeasePath(leaseId)}/recipients`, { q: query })),
    confirmRecipient: (leaseId, code) =>
      collaborationPost(`${collaborationLeasePath(leaseId)}/recipient-confirmations`, { code }),
    invite: (leaseId, confirmationId, key) =>
      collaborationPost(`${collaborationLeasePath(leaseId)}/invitations`, {
        confirmation_id: confirmationId,
      }, key),
    inviteRecipient: (leaseId, userId, key) =>
      collaborationPost(`${collaborationLeasePath(leaseId)}/invitations`, {
        recipient_user_id: userId,
      }, key),
    accept: (invitationId, key) =>
      collaborationPost(`/api/v1/collaboration/invitations/${encodeURIComponent(invitationId)}/accept`, {}, key),
    decline: (invitationId, key) =>
      collaborationPost(`/api/v1/collaboration/invitations/${encodeURIComponent(invitationId)}/decline`, {}, key),
    connect: (id, epoch, key) =>
      collaborationPost(`${collaborationPath(id)}/connections`, { expected_epoch: epoch }, key),
    leave: (id, key) => collaborationPost(`${collaborationPath(id)}/leave`, {}, key),
    end: (id, release, key) => collaborationPost(`${collaborationPath(id)}/end`, { release }, key),
  },
  getAuthMethods: () => request<AuthMethods>('/api/v1/auth/methods'),
  loginDomain: async (username, password) => {
    const result = await request<{ authenticated: boolean; user: CurrentUser }>(
      '/api/v1/auth/ldap/login',
      {
        method: 'POST',
        body: JSON.stringify({ username, password }),
      },
    )
    return result.user
  },
  lookupDirectoryUser: (username) =>
    request<DirectoryUser>('/api/v1/admin/ldap/lookup', {
      method: 'POST',
      body: JSON.stringify({ username }),
    }),
  approveDirectoryUser: (input) =>
    request<LocalUser>('/api/v1/admin/ldap/users', {
      method: 'POST',
      body: JSON.stringify(input),
    }),
  getCurrentUser: () => request<CurrentUser>('/api/v1/auth/me', { cache: 'no-store' }),

  loginLocal: async (username, password) => {
    const result = await request<{ authenticated: boolean; user: CurrentUser }>(
      '/api/v1/auth/local/login',
      {
        method: 'POST',
        body: JSON.stringify({ username, password }),
      },
    )
    return result.user
  },

  logout: async () => {
    await request<{ logged_out: boolean }>('/api/v1/auth/logout', {
      method: 'POST',
    })
  },

  changePassword: async (currentPassword, newPassword) => {
    await request<{ changed: boolean }>('/api/v1/auth/local/change-password', {
      method: 'POST',
      body: JSON.stringify({
        current_password: currentPassword,
        new_password: newPassword,
      }),
    })
  },

  listLocalUsers: async (signal) => {
    const result = await request<{ items: LocalUser[] }>('/api/v1/users', { signal })
    return result.items
  },

  listAccessUsers: (query, signal) =>
    request<AccessUserPage>(searchBody('/api/v1/admin/access-users', {
      q: query.q,
      pending_only: query.pendingOnly,
      active_operators_only: query.activeOperatorsOnly,
      user_id: query.userId,
      offset: query.offset,
      limit: query.limit,
    }), { signal }),

  createLocalUser: (input) =>
    request<LocalUser>('/api/v1/users', {
      method: 'POST',
      body: JSON.stringify(input),
    }),

  updateLocalUser: (id, input) =>
    request<LocalUser>(`/api/v1/users/${encodeURIComponent(id)}`, {
      method: 'PATCH',
      body: JSON.stringify(input),
    }),

  resetLocalUserPassword: (id, newPassword) =>
    request<LocalUser>(
      `/api/v1/users/${encodeURIComponent(id)}/reset-password`,
      {
        method: 'POST',
        body: JSON.stringify({ new_password: newPassword }),
      },
    ),

  unlockLocalUser: (id) =>
    request<LocalUser>(`/api/v1/users/${encodeURIComponent(id)}/unlock`, {
      method: 'POST',
    }),

  listHospitals: async (query, signal) => {
    const offset = query.offset ?? 0
    const limit = query.limit ?? 20
    if (query.hospitalIds?.length === 0) return { items: [], offset, limit, total: 0 }
    return request<HospitalPage>(
      searchBody('/api/v1/hospitals', {
        q: query.q,
        remote_status: query.remoteStatus,
        enabled: query.enabled,
        hospital_id: query.hospitalIds,
        offset,
        limit,
      }),
      { signal },
    )
  },

  getHospital: (id) =>
    request<HospitalDetailsResponse>(
      `/api/v1/hospitals/${encodeURIComponent(id)}`,
    ),

  listSyncRuns: (offset = 0, limit = 20) =>
    request<SyncRun[] | ApiCollectionEnvelope<SyncRun>>(
      pathWithQuery('/api/v1/sync/runs', {
        offset,
        limit,
        include_freshness: true,
      }),
    ).then(normalizeApiCollection),

  getSyncRun: (runId) =>
    request<SyncRun>(`/api/v1/sync/runs/${encodeURIComponent(runId)}`),

  listSyncErrors: (runId, offset = 0, limit = 20) =>
    request<SyncError[]>(
      pathWithQuery('/api/v1/sync/errors', {
        run_id: runId,
        offset,
        limit,
      }),
    ),

  triggerSync: () =>
    request<{ run: SyncRun }>('/api/v1/sync/feishu', { method: 'POST' }),

  getProxmoxRefreshStatus: async () => {
    const payload = await request<unknown>(
      '/api/v1/admin/proxmox-refresh/status',
      { method: 'GET' },
    )
    if (!isProxmoxRefreshStatus(payload)) {
      throw new ApiError(
        502,
        'INVALID_PVE_REFRESH_STATUS',
        '无法确认 PVE 自动刷新状态',
      )
    }
    return payload
  },

  createRemoteEnvironment: (input) =>
    request<RemoteEnvironment>('/api/v1/remote-environments', {
      method: 'POST',
      body: JSON.stringify(input),
    }),

  updateRemoteEnvironment: (id, input) =>
    request<RemoteEnvironment>(
      `/api/v1/remote-environments/${encodeURIComponent(id)}`,
      {
        method: 'PATCH',
        body: JSON.stringify(input),
      },
    ),

  listRemoteEnvironments: (query = {}) =>
    request<RemoteEnvironment[] | RemoteEnvironmentCollectionEnvelope>(
      searchBody('/api/v1/remote-environments', {
        hospital_id: query.hospitalId,
        name: query.name,
        status: query.status,
        summary_state: query.summary_state,
        summary_sort: query.summary_sort,
        offset: query.offset ?? 0,
        limit: query.limit ?? 100,
        include_freshness: true,
      }),
    ).then(normalizeRemoteEnvironmentCollection),

  listRemoteEnvironmentOptions: (query = {}) =>
    request<RemoteEnvironmentOptionPage>(
      searchBody('/api/v1/admin/remote-environment-options', {
        name: query.name,
        ids: query.ids,
        offset: query.offset ?? 0,
        limit: query.limit ?? 20,
      }),
    ),

  listWorkspacePools: (query = {}) =>
    request<WorkspacePool[] | ApiCollectionEnvelope<WorkspacePool>>(
      pathWithQuery('/api/v1/workspace-pools', {
        enabled: query.enabled,
        offset: query.offset ?? 0,
        limit: query.limit ?? 100,
        include_freshness: true,
      }),
    ).then(normalizeApiCollection),

  listWindowsAssets: () =>
    request<{ items: WorkspaceInstanceAdmin[]; inventory_pool_id: string }>(
      '/api/v1/admin/windows-assets',
      { cache: 'no-store' },
    ),
  discoverAssetNetwork: (node, vmId, signal) =>
    request<AssetNetwork>(
      pathWithQuery('/api/v1/admin/workspace-network/discover', { node, vm_id: vmId }),
      { signal, cache: 'no-store' },
    ),
  checkAssetNetwork: (id, signal) =>
    request<AssetNetwork>(
      `/api/v1/admin/workspace-instances/${encodeURIComponent(id)}/network/check`,
      { method: 'POST', signal, cache: 'no-store' },
    ),
  updateAssetNetwork: (id, input) =>
    request<AssetNetwork>(
      `/api/v1/admin/workspace-instances/${encodeURIComponent(id)}/network`,
      { method: 'PUT', body: JSON.stringify({ mode: input.mode, revision: input.revision }), cache: 'no-store' },
    ),
  listAssetOperations: (query) =>
    request<AssetOperationPage>(
      pathWithQuery('/api/v1/admin/windows-assets/operations', {
        status: query.status,
        instance_id: query.instanceId,
        offset: query.offset,
        limit: query.limit,
      }),
      { cache: 'no-store' },
    ),

  prepareWindowsAssetInventory: () =>
    request<WorkspacePool>('/api/v1/admin/windows-assets/inventory', { method: 'POST' }),

  createWorkspacePool: (input) =>
    request<WorkspacePool>('/api/v1/workspace-pools', {
      method: 'POST',
      body: JSON.stringify({
        ...input,
        pool_type: input.pool_type ?? 'SHARED',
      }),
    }),

  updateWorkspacePool: (id, input) =>
    request<WorkspacePool>(
      `/api/v1/workspace-pools/${encodeURIComponent(id)}`,
      {
        method: 'PATCH',
        body: JSON.stringify(input),
      },
    ),

  listWorkspaceInstances: (query = {}) =>
    request<WorkspaceInstance[] | ApiCollectionEnvelope<WorkspaceInstance>>(
      pathWithQuery('/api/v1/workspace-instances', {
        status: query.status,
        pool_id: query.poolId,
        dedicated_environment_id: query.dedicatedEnvironmentId,
        offset: query.offset ?? 0,
        limit: query.limit ?? 100,
        include_freshness: true,
      }),
    ).then(normalizeApiCollection),

  listAdminWorkspaceInstances: (query = {}) =>
    request<
      WorkspaceInstanceAdmin[] | ApiCollectionEnvelope<WorkspaceInstanceAdmin>
    >(
      pathWithQuery('/api/v1/admin/workspace-instances', {
        status: query.status,
        pool_id: query.poolId,
        dedicated_environment_id: query.dedicatedEnvironmentId,
        offset: query.offset ?? 0,
        limit: query.limit ?? 100,
        include_freshness: true,
      }),
    ).then(normalizeApiCollection),

  getAdminWorkspaceInstance: (id) =>
    request<WorkspaceInstanceAdmin>(
      `/api/v1/admin/workspace-instances/${encodeURIComponent(id)}`,
    ),

  listRegistrationVms: (offset = 0) =>
    request<RegistrationVmPage>(
      pathWithQuery('/api/v1/admin/workspace-registration/pve-instances', {
        offset,
        limit: 100,
      }),
    ),
  listRegistrationRdpOptions: (node, vmId) =>
    request<RegistrationRdpOptions>(
      searchBody('/api/v1/admin/workspace-registration/rdp-options', {
        proxmox_node: node,
        proxmox_vm_id: vmId,
      }),
    ),
  getResourceOnboardingCapabilities: () =>
    request<ResourceOnboardingCapabilities>(
      '/api/v1/admin/resource-onboarding/capabilities',
    ),
  getAssetConnection: (instanceId) =>
    request<AssetConnection>(
      `/api/v1/admin/resource-onboarding/instances/${encodeURIComponent(instanceId)}/connection`,
      { cache: 'no-store' },
    ),
  listResourceOnboardingOperations: (query = {}) =>
    request<ResourceOnboardingOperation[] | ResourceOnboardingOperationPage>(
      pathWithQuery('/api/v1/admin/resource-onboarding/operations', {
        offset: query.offset ?? 0,
        limit: query.limit ?? 100,
        instance_id: query.instanceId,
      }),
    ).then((payload) =>
      Array.isArray(payload)
        ? {
            items: payload,
            total: payload.length,
            offset: query.offset ?? 0,
            limit: query.limit ?? 100,
          }
        : payload,
    ),
  createResourceOnboardingOperation: (input) =>
    request<ResourceOnboardingOperation>(
      '/api/v1/admin/resource-onboarding/operations',
      { method: 'POST', body: JSON.stringify(input) },
    ),
  getResourceOnboardingOperation: (id) =>
    request<ResourceOnboardingOperation>(
      `/api/v1/admin/resource-onboarding/operations/${encodeURIComponent(id)}`,
    ),
  resolveResourceOnboardingInput: (id) =>
    request<ResourceOnboardingOperation>(
      `/api/v1/admin/resource-onboarding/operations/${encodeURIComponent(id)}/resolve-input`,
      { method: 'POST', body: JSON.stringify({}) },
    ),
  confirmResourceOnboardingOperation: (id) =>
    request<ResourceOnboardingOperation>(
      `/api/v1/admin/resource-onboarding/operations/${encodeURIComponent(id)}/confirm`,
      { method: 'POST', body: JSON.stringify({}) },
    ),
  createWorkspaceInstance: (input) =>
    request<WorkspaceInstanceAdmin>('/api/v1/workspace-instances', {
      method: 'POST',
      body: JSON.stringify(input),
    }),

  updateWorkspaceInstance: (id, input) =>
    request<WorkspaceInstanceAdmin>(
      `/api/v1/workspace-instances/${encodeURIComponent(id)}`,
      { method: 'PATCH', body: JSON.stringify(input) },
    ),

  refreshWorkspaceInstance: (id) =>
    request<WorkspaceInstanceAdmin>(
      `/api/v1/workspace-instances/${encodeURIComponent(id)}/proxmox-refresh`,
      { method: 'POST' },
    ),

  getWorkspaceRebindOptions: (id, query = {}) =>
    request<WorkspaceRebindOptions>(
      pathWithQuery(
        `/api/v1/admin/workspace-instances/${encodeURIComponent(id)}/rebind-options`,
        query,
      ),
    ),
  rebindWorkspaceInstance: (id, input) =>
    request<WorkspaceRebindResult>(
      `/api/v1/admin/workspace-instances/${encodeURIComponent(id)}/rebindings`,
      {
        method: 'POST',
        body: JSON.stringify(input),
      },
    ),
  getWorkspaceBindingHistory: (id, query = {}) =>
    request<WorkspaceBindingHistory>(
      pathWithQuery(
        `/api/v1/admin/workspace-instances/${encodeURIComponent(id)}/binding-history`,
        query,
      ),
    ),

  verifyWorkspaceReuse: (id, input) =>
    request<WorkspaceInstanceAdmin>(
      `/api/v1/workspace-instances/${encodeURIComponent(id)}/reuse-verifications`,
      { method: 'POST', body: JSON.stringify(input) },
    ),

  acquireLease: (environmentId, input) =>
    request<WorkspaceLease | WorkspaceWakeRequest>(
      `/api/v1/remote-environments/${encodeURIComponent(environmentId)}/leases`,
      { method: 'POST', body: JSON.stringify(input) },
    ),

  cancelWakeRequest: (requestId, signal) =>
    request(`/api/v1/workspace-wake-requests/${encodeURIComponent(requestId)}/cancel`, {
      method: 'POST', signal,
    }),
  listMyLeases: (
    offset = 0,
    limit = 50,
    scope?: LeaseScope,
    filters?: LeaseListFilters,
    signal?: AbortSignal,
  ) =>
    request<WorkspaceLeasePage>(
      pathWithQuery('/api/v1/leases/mine', {
        offset,
        limit,
        scope,
        ...filters,
      }),
      { signal, cache: 'no-store' },
    ),

  renewLease: (leaseId, input) =>
    request<WorkspaceLease>(
      `/api/v1/leases/${encodeURIComponent(leaseId)}/renew`,
      { method: 'POST', body: JSON.stringify(input) },
    ),

  disconnectLease: (leaseId, input) =>
    request<WorkspaceLease>(
      `/api/v1/leases/${encodeURIComponent(leaseId)}/disconnect`,
      { method: 'POST', body: JSON.stringify(input) },
    ),

  releaseLease: (leaseId) =>
    request<WorkspaceLease>(
      `/api/v1/leases/${encodeURIComponent(leaseId)}/release`,
      { method: 'POST', body: JSON.stringify({}) },
    ),

  launchLease: (leaseId, idempotencyKey) =>
    request<GuacamoleLaunch>(
      `/api/v1/leases/${encodeURIComponent(leaseId)}/launch`,
      {
        method: 'POST',
        body: JSON.stringify({ idempotency_key: idempotencyKey }),
      },
    ),

  redeemBrowserLaunch: (launchReference, redeemAttemptId = createUuid()) =>
    requestBrowserRedirect('/v1/browser/redeem', {
      method: 'POST',
      body: JSON.stringify({
        launch_reference: launchReference,
        redeem_attempt_id: redeemAttemptId,
      }),
    }),

  reconnectBrowserSession: (attemptId = createUuid()) =>
    requestBrowserRedirect('/v1/browser/sessions/reconnect', {
      method: 'POST',
      body: JSON.stringify({ reconnect_attempt_id: attemptId }),
    }),

  listAccessGroups: (query = {}, signal) =>
    request(searchBody(adminAccessGroupsPath, { ...query }), { signal }),

  createAccessGroup: (input, signal) =>
    request(adminAccessGroupsPath, {
      method: 'POST',
      body: JSON.stringify(input),
      signal,
    }),

  updateAccessGroup: (groupId, input, signal) =>
    request(adminAccessGroupPath(groupId), {
      method: 'PATCH',
      body: JSON.stringify(input),
      signal,
    }),

  listAccessGroupMembers: (groupId, query = {}, signal) =>
    request(
      pathWithQuery(`${adminAccessGroupPath(groupId)}/members`, { ...query }),
      { signal },
    ),

  addAccessGroupMember: (groupId, userId, signal) =>
    request(`${adminAccessGroupPath(groupId)}/members/${encodeURIComponent(userId)}`, {
      method: 'PUT',
      signal,
    }),

  removeAccessGroupMember: (groupId, userId, signal) =>
    request(`${adminAccessGroupPath(groupId)}/members/${encodeURIComponent(userId)}`, {
      method: 'DELETE',
      signal,
    }),

  listHospitalGrants: (query = {}, signal) =>
    request(pathWithQuery(adminHospitalGrantsPath, { ...query }), { signal }),

  listGrantRules: (query = {}, signal) =>
    request(searchBody('/api/v1/admin/grant-rules', { ...query }), { signal }),
  getGrantRule: (id, signal) =>
    request(`/api/v1/admin/grant-rules/${encodeURIComponent(id)}`, { signal, cache: 'no-store' }),
  previewGrantRule: (input, signal) =>
    request('/api/v1/admin/grant-rules/preview', { method: 'POST', body: JSON.stringify(input), signal }),
  applyGrantRule: (input, signal) =>
    request('/api/v1/admin/grant-rules/apply', { method: 'POST', body: JSON.stringify(input), signal }),

  previewHospitalGrantScope: (input, signal) =>
    request(`${adminHospitalGrantsPath}/scope-preview`, { method: 'POST', body: JSON.stringify(input), signal }),

  applyHospitalGrantScope: (input, signal) =>
    request(`${adminHospitalGrantsPath}/scope-apply`, { method: 'POST', body: JSON.stringify(input), signal }),

  createHospitalGrant: (input, signal) =>
    request(adminHospitalGrantsPath, {
      method: 'POST',
      body: JSON.stringify(input),
      signal,
    }),

  previewHospitalGrants: (input, signal) =>
    request(`${adminHospitalGrantsPath}/batch-preview`, {
      method: 'POST',
      body: JSON.stringify(input),
      signal,
    }),

  createHospitalGrants: (input, signal) =>
    request(`${adminHospitalGrantsPath}/batch`, {
      method: 'POST',
      body: JSON.stringify(input),
      signal,
    }),

  previewHospitalGrantChange: (grantId, input, signal) =>
    request(`${adminHospitalGrantsPath}/${encodeURIComponent(grantId)}/change-preview`, {
      method: 'POST',
      body: JSON.stringify(input),
      signal,
    }),

  changeHospitalGrant: (grantId, input, signal) =>
    request(`${adminHospitalGrantsPath}/${encodeURIComponent(grantId)}/change`, {
      method: 'POST',
      body: JSON.stringify(input),
      signal,
    }),

  previewAccessGroupJoin: (groupId, userId, signal) =>
    request(
      pathWithQuery(`${adminAccessGroupPath(groupId)}/join-preview`, { user_id: userId }),
      { signal },
    ),

  revokeHospitalGrant: (grantId, signal) =>
    request(`${adminHospitalGrantsPath}/${encodeURIComponent(grantId)}`, {
      method: 'DELETE',
      signal,
    }),

  previewHospitalAccess: (userId, query = {}, signal) =>
    request(
      pathWithQuery(
        `/api/v1/admin/users/${encodeURIComponent(userId)}/hospital-access-preview`,
        { ...query },
      ),
      { signal },
    ),

  diagnoseHospitalAccess: (userId, query = {}, signal) =>
    request(
      pathWithQuery(`/api/v1/admin/users/${encodeURIComponent(userId)}/hospital-access-diagnostics`, { ...query }),
      { signal },
    ),

  getOpsHealth: () => request<OpsHealthSummary>('/api/v1/admin/ops-health'),
  getAdminAttention: (signal) =>
    request<AdminAttention>('/api/v1/admin/ops-health/attention', { signal, cache: 'no-store' }),

  getAdminWorkspaceSummary: () =>
    request<AdminWorkspaceSummary>('/api/v1/admin/workspaces/summary'),

  getAdminWorkspaceOccupancyTrend: (days, signal) =>
    request<AdminWorkspaceOccupancyTrend>(
      pathWithQuery('/api/v1/admin/workspaces/occupancy-trend', { days }),
      { signal },
    ),

  getFileTransferSettings: () =>
    request<FileTransferSettings>('/api/v1/file-transfer/settings'),

  updateFileTransferSettings: (input) =>
    request<FileTransferSettings>('/api/v1/file-transfer/settings', {
      method: 'PATCH',
      body: JSON.stringify(input),
    }),

  listLeaseOptions: (query, signal) =>
    request<LeaseOptionPage>(searchBody('/api/v1/admin/workspace-lease-options', { ...query }), { signal }),
  listAdminWorkspaceLeases: (query = {}, signal) =>
    request<AdminWorkspaceLeasePage>(
      searchBody('/api/v1/admin/workspace-leases', {
        lease_id: query.lease_id,
        status: query.status,
        user_id: query.user_id,
        hospital_id: query.hospital_id,
        hospital_name: query.hospital_name,
        user_name: query.user_name,
        environment_name: query.environment_name,
        asset: query.asset,
        remote_environment_id: query.remote_environment_id,
        workspace_instance_id: query.workspace_instance_id,
        started_from: query.started_from,
        started_to: query.started_to,
        occupied_on: query.occupied_on,
        current_only: query.current_only,
        scope: query.scope,
        sort: query.sort,
        offset: query.offset ?? 0,
        limit: query.limit ?? 20,
      }),
      { signal },
    ),

  listAdminAuditLogs: (query = {}) =>
    request<AdminAuditLogPage>(
      searchBody('/api/v1/admin/audit-logs', {
        keyword: query.keyword,
        sort: query.sort,
        category: query.category,
        actor_user_id: query.actor_user_id,
        action: query.action,
        result: query.result,
        object_type: query.object_type,
        object_id: query.object_id,
        occurred_from: query.occurred_from,
        occurred_to: query.occurred_to,
        offset: query.offset ?? 0,
        limit: query.limit ?? 20,
      }),
    ),

  listAdminFileTransferAudit: (query = {}) =>
    request<AdminFileTransferAuditPage>(
      searchBody('/api/v1/admin/file-transfer-audit', {
        ...fileTransferAuditParams(query),
        offset: query.offset ?? 0,
        limit: query.limit ?? 20,
      }),
    ),

  exportAdminFileTransferAudit: async (query, signal) => {
    const response = await requestResponse(
      searchBody(
        '/api/v1/admin/file-transfer-audit/export',
        fileTransferAuditParams(query),
      ),
      {
        method: 'POST',
        headers: { Accept: 'text/csv' },
        cache: 'no-store',
        redirect: 'error',
        signal,
      },
    )
    const mediaType = response.headers
      .get('Content-Type')
      ?.split(';')[0]
      ?.trim()
      .toLowerCase()
    if (mediaType !== 'text/csv') {
      throw new ApiError(
        response.status,
        'AUDIT_EXPORT_FORMAT_INVALID',
        '文件传输审计导出格式错误。',
      )
    }
    return response.blob()
  },

  listCollaborationAudit: (query) =>
    request<CollaborationAuditPage>(
      searchBody('/api/v1/admin/collaboration-audit', { ...query }),
      { cache: 'no-store' },
    ),

  listAdminTaskAudit: (query) =>
    request<AdminTaskAuditPage>(
      pathWithQuery('/api/v1/admin/task-audit', {
        kind: query.kind,
        target_id: query.target_id,
        occurred_from: query.occurred_from,
        occurred_to: query.occurred_to,
        result: query.result,
        offset: query.offset ?? 0,
        limit: query.limit ?? 20,
      }),
    ),

  getAdminLeaseAuditTimeline: (leaseId, query = {}) =>
    request<AdminLeaseAuditPage>(
      pathWithQuery(`/api/v1/admin/workspace-leases/${encodeURIComponent(leaseId)}/audit-timeline`, {
        offset: query.offset ?? 0,
        limit: query.limit ?? 20,
      }),
    ),

  forceReleaseLease: (leaseId, input) =>
    request<WorkspaceLease>(
      `/api/v1/leases/${encodeURIComponent(leaseId)}/force-release`,
      { method: 'POST', body: JSON.stringify(input) },
    ),

  removeCollaborationGuest: (leaseId, collaborationId) =>
    request<{ removed: true }>(
      `/api/v1/admin/workspace-leases/${encodeURIComponent(leaseId)}/collaborations/${encodeURIComponent(collaborationId)}/remove-guest`,
      { method: 'POST' },
    ),

  getReleaseRecovery: (leaseId) =>
    request<AdminReleaseRecovery>(
      `/api/v1/admin/workspace-leases/${encodeURIComponent(leaseId)}/release-recovery`,
    ),

  recheckReleaseRecovery: (leaseId) =>
    request<AdminReleaseRecovery>(
      `/api/v1/admin/workspace-leases/${encodeURIComponent(leaseId)}/release-recovery/recheck`,
      { method: 'POST' },
    ),

  retryReleaseRecovery: (leaseId, input) =>
    request<AdminReleaseRecovery>(
      `/api/v1/admin/workspace-leases/${encodeURIComponent(leaseId)}/release-recovery/retry`,
      { method: 'POST', body: JSON.stringify(input) },
    ),

  openBrowserHandoff: (leaseId, target) => target.open('/v1/browser/handoff', { leaseId }),
}

export function isAuthenticationError(error: unknown): boolean {
  return (
    error instanceof ApiError &&
    (error.status === 401 || error.code === 'AUTHENTICATION_REQUIRED')
  )
}

export function isPermissionError(error: unknown): boolean {
  return (
    error instanceof ApiError &&
    (error.status === 403 || error.code === 'FORBIDDEN')
  )
}

export function isDisabledUserError(error: unknown): boolean {
  return error instanceof ApiError && error.code === 'AUTH_USER_DISABLED'
}

/**
 * Convert unexpected client/server failures to a stable user-facing category.
 * Raw Error.message values may contain URLs, credentials, provider details or
 * internal identifiers and must never be rendered by a product page.
 */
export function safeErrorMessage(error: unknown, fallback: string): string {
  if (!(error instanceof ApiError)) return fallback
  if (error.status === 401) return '登录状态已失效，请重新登录。'
  if (error.status === 403) return '当前账号无权执行此操作。'
  if (error.status === 404) return '请求的资源不存在或已不可用。'
  if (error.code === 'POWER_POLICY_CONFLICT') return '配置已变更或观测已过期，请重新载入后核对。'
  if (error.code === 'POWER_ENROLLMENT_REQUIRED') return '请先确认此资产的托管条件。'
  if (error.code === 'POWER_TARGET_BUSY') return '资产尚未空闲或有任务未结束，暂时不能纳管。'
  if (error.code === 'POWER_SCOPE_CHANGED') return '托管范围或虚拟机身份已变化，请刷新并核对资产。'
  if (error.code === 'POWER_QUEUE_CONFLICT') return '申请状态已变化，请在“我的会话”核对是否已取得租约。'
  if (error.status === 409) return '当前状态发生变化，请刷新后重试。'
  if (error.status === 422) return '提交的信息不符合要求，请检查后重试。'
  if (error.status === 429) return '请求过于频繁，请稍后重试。'
  if (error.status >= 500) return '远程运维服务暂时不可用，请稍后重试。'
  return fallback
}

export function getLoginUrl(): string {
  return `${apiBaseUrl}/api/v1/auth/feishu/login`
}
