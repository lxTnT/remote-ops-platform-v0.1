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

export interface VmPowerAsset {
  enabled: boolean
  effective_status: 'ACTIVE' | 'DISABLED' | 'PENDING' | 'REVIEW'
  effective_reason:
    | 'WORKER_OR_TARGET_UNAVAILABLE' | 'TARGET_BINDING_CHANGED'
    | 'DEDICATED_SCOPE_REQUIRED' | 'AWAITING_WORKER' | 'POWER_REVIEW_REQUIRED' | null
  phase:
    'ONLINE' | 'IDLE' | 'STOPPING' | 'PARKED' | 'STARTING' | 'READY' | 'REVIEW'
  revision: number
  worker_available: boolean
  target_allowed: boolean
  idle_due_at: string | null
  last_error: string | null
}

export interface SettingsApi {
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
    input: { enabled: boolean; revision: number },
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
