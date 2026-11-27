export interface VmSnapshot {
  id: string
  purpose: string
  created_at: string
}

export interface VmSnapshotOperation {
  id: string
  snapshot_id: string
  action: 'CREATE' | 'RESTORE'
  state:
    | 'QUEUED'
    | 'ISSUING'
    | 'TRACKING'
    | 'VERIFYING'
    | 'SUCCEEDED'
    | 'FAILED'
    | 'UNKNOWN'
  created_at: string
  finished_at: string | null
  error_code: string | null
}

export interface VmSnapshots {
  can_operate: boolean
  reason_code: string | null
  active_operation_id: string | null
  snapshots: VmSnapshot[]
  operations: VmSnapshotOperation[]
}

export interface SnapshotApi {
  getVmSnapshots?(id: string, signal?: AbortSignal): Promise<VmSnapshots>
  createVmSnapshot?(
    id: string,
    input: { request_id: string; purpose: string },
    signal?: AbortSignal,
  ): Promise<VmSnapshotOperation>
  restoreVmSnapshot?(
    id: string,
    snapshotId: string,
    input: { request_id: string; confirmed: true },
    signal?: AbortSignal,
  ): Promise<VmSnapshotOperation>
}
