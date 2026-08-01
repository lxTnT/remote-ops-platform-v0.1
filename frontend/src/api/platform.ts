export type UserRole = 'ADMIN' | 'OPERATOR'
export type UserStatus = 'ACTIVE' | 'DISABLED'

export type DirectoryRemoteStatus =
  'UNCONFIGURED' | 'CONFIGURING' | 'ENABLED' | 'PAUSED'

export type SyncRunStatus =
  'RUNNING' | 'SUCCEEDED' | 'PARTIAL' | 'SOURCE_UNAVAILABLE' | 'FAILED'

export type RemoteEnvironmentStatus =
  'CONFIGURING' | 'ENABLED' | 'MAINTENANCE' | 'DISABLED'

export type EnvironmentType =
  'PRODUCTION' | 'TEST' | 'DISASTER_RECOVERY' | 'OTHER'
export type WorkspacePolicy = 'DEDICATED' | 'POOL'

export interface CurrentUser {
  id: string
  name: string
  role: UserRole
  status: UserStatus
  auth_provider?: 'LOCAL' | 'FEISHU' | 'LDAP' | null
  password_change_required?: boolean
}

export interface Hospital {
  id: string
  external_hospital_id: string
  feishu_record_id: string | null
  name: string
  region: string | null
  source_status: string
  enabled: boolean
  remote_status: DirectoryRemoteStatus
  source_updated_at: string | null
  last_synced_at: string | null
}

export interface RemoteEnvironment {
  id: string
  name: string
  environment_type: EnvironmentType
  vpn_vendor: string | null
  vpn_auth_type: string | null
  /** Future backend contract fields; values are never rendered as raw URLs. */
  vpn_entry?: string | null
  bastion_url?: string | null
  workspace_policy: WorkspacePolicy
  status: RemoteEnvironmentStatus
  instructions: string | null
  vpn_entry_configured?: boolean | null
  bastion_configured?: boolean | null
  credential_configured?: boolean | null
}

export interface HospitalDetailsResponse extends Hospital {
  remote_environments?: RemoteEnvironment[]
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

export interface HospitalQuery {
  q?: string
  remoteStatus?: DirectoryRemoteStatus
  enabled?: boolean
  offset?: number
  limit?: number
}

export interface RemoteEnvironmentInput {
  hospital_id: string
  name: string
  environment_type: EnvironmentType
  vpn_vendor: string | null
  vpn_auth_type: string | null
  /** Accepted only after the backend remote-environment contract is available. */
  vpn_entry?: string | null
  bastion_url?: string | null
  workspace_policy: WorkspacePolicy
  status: RemoteEnvironmentStatus
  instructions: string | null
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

  constructor(status: number, code: string, message: string) {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.code = code
  }
}

const apiBaseUrl = import.meta.env.VITE_API_BASE_URL ?? 'http://127.0.0.1:8000'
let sessionExpiredHandler: (() => void) | null = null

export function setSessionExpiredHandler(handler: (() => void) | null): void {
  sessionExpiredHandler = handler
}

function pathWithQuery(
  path: string,
  query: Record<string, string | number | boolean | undefined>,
) {
  const params = new URLSearchParams()
  Object.entries(query).forEach(([key, value]) => {
    if (value !== undefined && value !== '') params.set(key, String(value))
  })
  const suffix = params.toString()
  return `${apiBaseUrl}${path}${suffix ? `?${suffix}` : ''}`
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const response = await fetch(`${apiBaseUrl}${path}`, {
    ...init,
    credentials: 'include',
    headers: {
      Accept: 'application/json',
      ...(init.body ? { 'Content-Type': 'application/json' } : {}),
      ...init.headers,
    },
  })

  let payload: unknown
  try {
    payload = await response.json()
  } catch {
    payload = null
  }

  if (!response.ok) {
    if (response.status === 401) sessionExpiredHandler?.()
    const error = payload as {
      error?: { code?: string; message?: string }
    } | null
    throw new ApiError(
      response.status,
      error?.error?.code ?? 'HTTP_ERROR',
      error?.error?.message ?? `请求失败（${response.status}）`,
    )
  }
  return payload as T
}

export interface PlatformApi {
  getCurrentUser(): Promise<CurrentUser>
  loginLocal(username: string, password: string): Promise<CurrentUser>
  changePassword(currentPassword: string, newPassword: string): Promise<void>
  listHospitals(query: HospitalQuery): Promise<Hospital[]>
  getHospital(id: string): Promise<HospitalDetailsResponse>
  listSyncRuns(offset?: number, limit?: number): Promise<SyncRun[]>
  listSyncErrors(runId?: string, offset?: number, limit?: number): Promise<SyncError[]>
  triggerSync(): Promise<{ run: SyncRun }>
  createRemoteEnvironment(
    input: RemoteEnvironmentInput,
  ): Promise<RemoteEnvironment>
  updateRemoteEnvironment(
    id: string,
    input: RemoteEnvironmentPatchInput,
  ): Promise<RemoteEnvironment>
}

export const platformApi: PlatformApi = {
  getCurrentUser: () => request<CurrentUser>('/api/v1/auth/me'),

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

  changePassword: async (currentPassword, newPassword) => {
    await request<{ changed: boolean }>('/api/v1/auth/local/change-password', {
      method: 'POST',
      body: JSON.stringify({
        current_password: currentPassword,
        new_password: newPassword,
      }),
    })
  },

  listHospitals: (query) =>
    request<Hospital[]>(
      pathWithQuery('/api/v1/hospitals', {
        q: query.q,
        remote_status: query.remoteStatus,
        enabled: query.enabled,
        offset: query.offset ?? 0,
        limit: query.limit ?? 20,
      }),
    ),

  getHospital: (id) =>
    request<HospitalDetailsResponse>(
      `/api/v1/hospitals/${encodeURIComponent(id)}`,
    ),

  listSyncRuns: (offset = 0, limit = 20) =>
    request<SyncRun[]>(pathWithQuery('/api/v1/sync/runs', { offset, limit })),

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

export function getLoginUrl(): string {
  return `${apiBaseUrl}/api/v1/auth/feishu/login`
}
