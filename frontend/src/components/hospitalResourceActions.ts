import type {
  RemoteEnvironment,
  RemoteEnvironmentEvaluation,
  WorkspacePool,
  WorkspaceResourceMemberEvaluation,
} from '@/api/platform'

export interface HospitalResourceContext {
  hospitalId: string
  environmentId?: string
  poolId?: string
}

export interface HospitalResourceAction extends HospitalResourceContext {
  kind: 'register' | 'new-pool' | 'pool' | 'instance'
  instanceId?: string
}

interface ResourceBlocker {
  message: string
  action?: Pick<HospitalResourceAction, 'kind' | 'instanceId'>
  actionLabel?: string
}

const reasons: Record<string, string> = {
  CATALOG_OPTION_SOURCE_UNAVAILABLE: '受控连接来源待核对',
  WORKSPACE_ASSIGNMENT_INVALID: '工作空间归属配置异常',
  WORKSPACE_POOL_INVALID: '共享池配置待核对',
  WORKSPACE_POOL_DISABLED: '共享池尚未启用',
  WORKSPACE_POOL_COMPATIBILITY_UNAVAILABLE: '共享池兼容性尚未配置',
  INSTANCE_ASSIGNMENT_INVALID: '工作空间归属不匹配',
  INSTANCE_PROXMOX_CONFIGURATION_INCOMPLETE: 'VM 运行配置不完整',
  INSTANCE_GUACAMOLE_MAPPING_INCOMPLETE: 'RDP 连接映射不完整',
  INSTANCE_COMPATIBILITY_MISMATCH: 'VM 与共享池兼容性不匹配',
  INSTANCE_REUSE_NOT_READY: '工作空间待复用复核',
  INSTANCE_SNAPSHOT_OPERATION: '资产有待完成的快照操作，暂时无法申请',
  INSTANCE_NOT_AVAILABLE: '工作空间当前不可分配',
  INSTANCE_OFFLINE: '工作空间处于离线状态',
  INSTANCE_ACTIVE_FACTS: '工作空间仍有活动租约或会话',
  INSTANCE_PROXMOX_NOT_RUNNING: 'VM 当前未运行',
  INSTANCE_PROXMOX_STALE: 'VM 运行状态已过期',
  INSTANCE_PROXMOX_ERROR: 'VM 运行状态读取失败',
  RESOURCE_STATUS_UNAVAILABLE: '资源状态待确认',
}

function poolBlocker(
  message: string,
  actionLabel = '查看此共享池',
): ResourceBlocker {
  return { message, action: { kind: 'pool' }, actionLabel }
}

function registerBlocker(
  message: string,
  actionLabel: string,
): ResourceBlocker {
  return { message, action: { kind: 'register' }, actionLabel }
}

function memberBlocker(
  member: WorkspaceResourceMemberEvaluation,
): ResourceBlocker | undefined {
  if (member.safe || !member.instance_id) return
  const codes = member.reason_codes
  const label = member.workspace_name ? `${member.workspace_name} · ` : ''
  const refreshReason = [
    'INSTANCE_PROXMOX_STALE',
    'INSTANCE_PROXMOX_ERROR',
  ].find((code) => codes.includes(code))
  const action = { kind: 'instance' as const, instanceId: member.instance_id }
  if (refreshReason) {
    return {
      message: label + reasons[refreshReason],
      action,
      actionLabel: '查看 VM 并刷新状态',
    }
  }
  if (
    codes.includes('INSTANCE_REUSE_NOT_READY') &&
    !codes.includes('INSTANCE_ACTIVE_FACTS')
  ) {
    return {
      message: label + reasons.INSTANCE_REUSE_NOT_READY,
      action,
      actionLabel: '查看 VM 并复核',
    }
  }
  const reason = codes.find((code) => Object.hasOwn(reasons, code))
  if (reason) {
    return { message: label + reasons[reason], action, actionLabel: '查看 VM' }
  }
}

function isStringList(value: unknown): value is string[] {
  return (
    Array.isArray(value) &&
    value.every((item) => typeof item === 'string' && item.length > 0)
  )
}

function confirmedEvaluation(
  evaluation: RemoteEnvironmentEvaluation | null | undefined,
): RemoteEnvironmentEvaluation | undefined {
  if (
    !evaluation ||
    !isStringList(evaluation.reason_codes) ||
    !Array.isArray(evaluation.checks) ||
    evaluation.checks.some(
      (check) =>
        typeof check?.key !== 'string' ||
        !check.key ||
        typeof check.passed !== 'boolean' ||
        (check.reason_code !== null && typeof check.reason_code !== 'string'),
    ) ||
    !Array.isArray(evaluation.members)
  ) {
    return
  }
  const members = evaluation.members
  if (
    evaluation.member_count !== members.length ||
    members.some(
      (item) =>
        typeof item?.instance_id !== 'string' ||
        !item?.instance_id ||
        (item.workspace_name != null &&
          typeof item.workspace_name !== 'string') ||
        !isStringList(item.reason_codes) ||
        typeof item.safe !== 'boolean',
    ) ||
    new Set(members.map((item) => item.instance_id)).size !== members.length ||
    evaluation.safe_member_count !== members.filter((item) => item.safe).length
  )
    return
  return evaluation
}

export function registrationLabel(environment: RemoteEnvironment): string {
  const evaluation = confirmedEvaluation(environment.evaluation)
  if (
    !evaluation ||
    evaluation.reason_codes.includes('WORKSPACE_ASSIGNMENT_INVALID')
  ) {
    return '待确认'
  }
  const { members } = evaluation
  if (!members.length) return '尚未登记'
  return environment.workspace_policy === 'POOL'
    ? `池内已登记 ${members.length} 台`
    : `已登记 ${members.length} 台`
}

export function pendingPoolBlocker(
  pool: WorkspacePool | undefined,
  poolsLoaded: boolean,
): ResourceBlocker {
  if (!poolsLoaded || !pool) return poolBlocker('共享池状态待确认')
  if (!pool.compatibility_configured) {
    return poolBlocker(reasons.WORKSPACE_POOL_COMPATIBILITY_UNAVAILABLE)
  }
  if (pool.member_count === 0) {
    return registerBlocker('共享池尚未登记成员', '登记首台 VM')
  }
  if (pool.ready_member_count === 0) {
    return poolBlocker('共享池暂无已复核的可用成员，请核对池内状态')
  }
  if (!pool.enabled) {
    return poolBlocker(reasons.WORKSPACE_POOL_DISABLED, '查看并启用共享池')
  }
  return poolBlocker('共享池已启用，可返回医院配置选择此池')
}

export function environmentBlocker(
  environment: RemoteEnvironment,
  pool: WorkspacePool | undefined,
  poolsLoaded: boolean,
): ResourceBlocker | undefined {
  const evaluation = confirmedEvaluation(environment.evaluation)
  if (environment.evaluation != null && !evaluation) {
    return { message: '资源状态待确认' }
  }
  const summaryReasons = environment.availability_summary?.reason_codes
  const codes = new Set([
    ...(evaluation?.reason_codes ?? []),
    ...(evaluation?.checks ?? []).flatMap((check) =>
      !check.passed && check.reason_code ? [check.reason_code] : [],
    ),
    ...(isStringList(summaryReasons) ? summaryReasons : []),
  ])
  if (codes.has('HOSPITAL_NOT_AVAILABLE'))
    return { message: '医院主数据不可用' }
  if (codes.has('WORKSPACE_ASSIGNMENT_INVALID')) {
    return { message: reasons.WORKSPACE_ASSIGNMENT_INVALID }
  }

  const members = evaluation?.members
  if (environment.workspace_policy === 'POOL') {
    if (!environment.workspace_pool_id) return { message: '尚未选定共享池' }
    if (!poolsLoaded || !pool) return poolBlocker('共享池状态待确认')
    if (members && pool.member_count !== members.length) {
      return poolBlocker('共享池成员读回不一致，请核对当前配置')
    }
    if (!pool.compatibility_configured || pool.member_count === 0) {
      return pendingPoolBlocker(pool, poolsLoaded)
    }
    if (members?.length === 1) {
      const blocker = memberBlocker(members[0]!)
      if (blocker) return blocker
    }
    if (!pool.enabled) return pendingPoolBlocker(pool, poolsLoaded)
    if (
      !members ||
      environment.availability_summary?.capacity_state === 'UNKNOWN'
    ) {
      return poolBlocker('共享池成员可用状态待确认')
    }
    if (!members.some((member) => member.safe)) {
      const labels = [
        ...new Set(members.flatMap((member) => member.reason_codes)),
      ]
        .filter((code) => Object.hasOwn(reasons, code))
        .map((code) => reasons[code])
      return poolBlocker(
        labels.length
          ? `共享池暂无可申请成员：${labels.join('、')}`
          : '共享池暂无可申请成员，请核对池内状态',
      )
    }
    return
  }

  if (!members) return { message: '专属 VM 登记状态待确认' }
  if (!members.length)
    return registerBlocker('尚未登记专属 VM', '为此环境添加 VM')
  if (members.length === 1) return memberBlocker(members[0]!)
  if (!members.some((member) => member.safe)) {
    return { message: '专属环境暂无可申请 VM，请核对资源状态' }
  }
}
