import type { SyncRun } from './platform'

export interface WorkspaceDurationPolicy {
  options_minutes: number[]
  default_request_minutes: number
  default_renew_minutes: number
  max_minutes: number
  revision: number
}

export interface FeishuSyncSchedule {
  interval_seconds: number
  revision: number
  next_run_at: string | null
  pending_request_id: string | null
  pending_requested_at: string | null
  latest_run:
    | (Pick<SyncRun, 'id' | 'status' | 'started_at' | 'finished_at'> & {
        trigger: string
        error_code: string | null
      })
    | null
}

export interface IntegrationSettings {
  ldap: {
    enabled: boolean
    configured: boolean
    transport: 'plain' | 'starttls' | null
    self_service_enabled: boolean
    last_verified_at: string | null
  }
  pve: {
    configured: boolean
    control_enabled: boolean | null
    last_success_at: string | null
  }
  feishu: { last_success_at: string | null }
  browser: {
    transport: 'http' | 'https'
    certificate_observed_at: string | null
    certificate_expires_at: string | null
  }
}

export interface VmPowerPolicy {
  idle_minutes: number
  revision: number
}

export type VmPowerMode = 'AUTO' | 'ALWAYS_ON' | 'MANUAL'

export interface VmCapacityPolicy {
  max_running: number
  reserve_gib: number
  reserve_percent: number
  overhead_mib: number
  cpu_pause: number
  cpu_resume: number
  cpu_seconds: number
  storage_pause: number
  storage_resume: number
  pressure_idle_minutes: number
  queue_minutes: number
}

export interface VmCapacityUpdate {
  node: string
  revision: number
  policy: VmCapacityPolicy
}

export interface VmCapacityPoint {
  bucket_at: string
  running: number
  cpu_percent: number
  available_bytes: number
  waiting: number
}

export interface VmCapacityNode extends VmCapacityUpdate {
  sampled_at: string | null
  metrics: {
    running: number
    external_running: number
    total_bytes: number
    available_bytes: number
    reserve_bytes: number
    committed_bytes: number
    slots: number
    cpu_percent: number
    storage_percent: number | null
    reason: string | null
  } | null
  waiting: number
  idle: number
  starting: number
  in_use: number
  history: VmCapacityPoint[]
}

export interface VmPowerAsset {
  enabled: boolean
  mode?: VmPowerMode | null
  enrolled?: boolean
  exclusive?: boolean
  effective_status: 'ACTIVE' | 'DISABLED' | 'PENDING' | 'REVIEW'
  effective_reason:
    | 'WORKER_OR_TARGET_UNAVAILABLE' | 'TARGET_BINDING_CHANGED'
    | 'DEDICATED_SCOPE_REQUIRED' | 'AWAITING_WORKER' | 'POWER_REVIEW_REQUIRED' | 'ASSET_MAINTENANCE' | null
  phase:
    'ONLINE' | 'IDLE' | 'STOPPING' | 'PARKED' | 'DORMANT' | 'STARTING' | 'READY' | 'REVIEW'
  revision: number
  worker_available: boolean
  target_allowed: boolean
  idle_due_at: string | null
  last_error: string | null
}

export interface HttpsEntry {
  version: string
  host: string
  observed_at: string | null
  expires_at: string | null
  issuer: string | null
  subject: string | null
  fingerprint: string | null
  domains: string[]
  dns: 'MATCH' | 'MISMATCH' | 'UNKNOWN' | 'IP'
  checks: string[]
  created_at: string | null
}

export interface HttpsView {
  revision: string
  current: HttpsEntry
  authority: {
    subject: string | null
    issuer: string | null
    observed_at: string | null
    expires_at: string | null
    fingerprint: string | null
    checks: string[]
  }
  draft: HttpsEntry | null
  history: HttpsEntry[]
  presets: string[]
  can_apply: boolean
  block_reason: string | null
  operation: string | null
}

export type HttpsDraft = { host: string; certificate_pem?: string } & (
  | { key_mode: 'CURRENT' }
  | { key_mode: 'UPLOAD'; private_key_pem: string }
  | { key_mode: 'PRESET'; preset: string }
)
export type HttpsChange = { revision: string } & (
  | { action: 'check' | 'discard' }
  | { action: 'restore'; version: string }
  | { action: 'apply'; confirm_host: string }
  | ({ action: 'draft' } & HttpsDraft)
)

export interface SettingsApi {
  getHttpsSettings?(signal?: AbortSignal): Promise<HttpsView>
  downloadWindowsCaPackage?(revision: string, fingerprint: string, signal?: AbortSignal): Promise<Blob>
  changeHttpsSettings?(change: HttpsChange, signal?: AbortSignal): Promise<HttpsView>
  getVmCapacity?(signal?: AbortSignal): Promise<{ nodes: VmCapacityNode[] }>
  updateVmCapacity?(input: VmCapacityUpdate, signal?: AbortSignal): Promise<VmCapacityNode>
  testDirectoryConnection?(signal?: AbortSignal): Promise<{
    status: 'OK' | 'NOT_CONFIGURED' | 'DIRECTORY_IDENTITY_FAILED' | 'DIRECTORY_PROFILE_FAILED' | 'UNAVAILABLE'
  }>
  getVmPowerPolicy?(signal?: AbortSignal): Promise<VmPowerPolicy>
  updateVmPowerPolicy?(
    input: VmPowerPolicy,
    signal?: AbortSignal,
  ): Promise<VmPowerPolicy>
  getVmPowerAsset?(id: string, signal?: AbortSignal): Promise<VmPowerAsset>
  updateVmPowerAsset?(
    id: string,
    input: { enabled: boolean; revision: number; mode: VmPowerMode; exclusive: boolean; confirm_enrollment: boolean },
    signal?: AbortSignal,
  ): Promise<VmPowerAsset>
  getIntegrationSettings?(signal?: AbortSignal): Promise<IntegrationSettings>
  getWorkspaceDurationPolicy?(
    signal?: AbortSignal,
  ): Promise<WorkspaceDurationPolicy>
  updateWorkspaceDurationPolicy?(
    input: WorkspaceDurationPolicy,
    signal?: AbortSignal,
  ): Promise<WorkspaceDurationPolicy>
  getFeishuSyncSchedule?(signal?: AbortSignal): Promise<FeishuSyncSchedule>
  updateFeishuSyncSchedule?(
    input: { interval_seconds: number; expected_revision: number },
    signal?: AbortSignal,
  ): Promise<FeishuSyncSchedule>
  requestFeishuSync?(
    input: { request_id: string },
    signal?: AbortSignal,
  ): Promise<FeishuSyncSchedule>
}
