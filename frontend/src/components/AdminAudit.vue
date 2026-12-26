<script setup lang="ts">
/* eslint-disable vue/html-indent, vue/html-self-closing */
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'

import { safeErrorMessage } from '@/api/platform'
import type {
  AdminAuditCategory,
  AdminAuditLog,
  AdminPlatformApi,
} from '@/api/admin'
import type { CurrentUser, LocalUser, PlatformApi } from '@/api/platform'
import { formatApiDateTime } from '@/dateTime'
import { readFilters, writeFilters } from '@/privateFilters'
import { navigateToDashboardPreservingSearch, type AuditView } from '@/router'
import { auditViewGroups } from '@/routeMetadata'
import AccessPagination from './AccessPagination.vue'
import AuditLeasePanel from './AuditLeasePanel.vue'
import CollaborationAuditPanel from './CollaborationAuditPanel.vue'
import FileTransferAuditPanel from './FileTransferAuditPanel.vue'
import StatePanel from './StatePanel.vue'
import TaskAuditPanel from './TaskAuditPanel.vue'

const props = defineProps<{
  api: AdminPlatformApi &
    Pick<PlatformApi, 'listLocalUsers'> &
    Partial<Pick<PlatformApi, 'listHospitals'>>
  user: CurrentUser
}>()
const pageSize = 20
const maxOffset = 100_000
const offset = ref(0)
const logs = ref<AdminAuditLog[]>([])
const total = ref(0)
const keyword = ref('')
const sort = ref<'newest' | 'oldest'>('newest')
const resultCounts = ref<Record<string, number>>({})
const state = ref<'loading' | 'ready' | 'error' | 'forbidden'>('loading')
const errorMessage = ref('')
const action = ref('')
const result = ref('')
const objectType = ref('')
const actorUserId = ref('')
const objectId = ref('')
const occurredFrom = ref('')
const occurredTo = ref('')
const users = ref<LocalUser[]>([])
const filterError = ref('')
const refreshing = ref(false)
const requestInFlight = ref(false)
const auditView = ref<AuditView>('all')
const timelineLeaseId = ref('')
const auditSearch = ref('')
const hasAppliedFilters = computed(() => {
  const params = new URLSearchParams(auditSearch.value)
  return ['keyword', 'action', 'result', 'object_type', 'actor_user_id', 'object_id', 'occurred_from', 'occurred_to']
    .some((key) => Boolean(params.get(key)))
})
const sessionScope = computed(() => {
  const view = auditView.value
  return view === 'current' || view === 'history' ? view : undefined
})
const showLeasePanel = computed(
  () => !!sessionScope.value || !!timelineLeaseId.value,
)
const showFilePanel = computed(() => auditView.value === 'files' && !showLeasePanel.value)
const showTaskPanel = computed(() => auditView.value === 'tasks' && !showLeasePanel.value)
const showCollaborationPanel = computed(() => auditView.value === 'collaborations' && !showLeasePanel.value)
const showLogPanel = computed(() =>
  !showLeasePanel.value && !showFilePanel.value && !showTaskPanel.value && !showCollaborationPanel.value,
)
const canViewAudit = computed(
  () => props.user.role === 'ADMIN' && props.user.status === 'ACTIVE' && !props.user.password_change_required,
)
const logCategories: Partial<Record<AuditView, AdminAuditCategory>> = {
  login: 'LOGIN',
  password: 'PASSWORD',
  operation: 'OPERATION',
}
const expandedLogId = ref('')
const copyNotice = ref('')
let loadGeneration = 0

const actionLabels = {
  LEASE_ACQUIRED: '申请工作空间',
  LEASE_RELEASED: '释放工作空间',
  LEASE_FORCE_RELEASE_REQUESTED: '发起强制释放',
  LEASE_FORCE_RELEASED: '强制释放完成',
  GUACAMOLE_SESSION_CONNECTED: '远程桌面已连接',
  GUACAMOLE_SESSION_DISCONNECTED: '远程桌面已断开',
  FEISHU_HOSPITAL_SYNC: '医院目录同步',
} as const
type AuditAction = keyof typeof actionLabels
const classifiedActions: Record<string, string> = {
  ACCESS_DENIED: '拒绝未授权访问',
  ACCESS_UNAVAILABLE: '访问的资源不可用',
  AUTH_LOGIN_STARTED: '发起登录',
  AUTH_LOGIN: '登录',
  AUTH_LOGIN_FAILED: '登录失败',
  AUTH_LOGOUT: '退出登录',
  AUTH_PASSWORD_CHANGED: '修改密码',
  USER_PASSWORD_RESET: '重置密码',
  USER_CREATED: '创建用户',
  USER_UPDATED: '更新用户',
  USER_UNLOCKED: '解锁用户',
  LDAP_USER_APPROVED: '开通域账号',
  AUTH_USER_SELF_ENROLLED: '域账号首次自助开通',
  LDAP_SESSIONS_REVOKED: '撤销域账号登录会话',
  ACCESS_GROUP_CREATED: '创建用户组',
  HOSPITAL_ACCESS_BASELINE_IMPORTED: '导入原有运维医院范围',
  ACCESS_GROUP_UPDATED: '更新用户组',
  ACCESS_GROUP_MEMBER_ADDED: '添加组成员',
  ACCESS_GROUP_MEMBER_REMOVED: '移除组成员',
  HOSPITAL_ACCESS_GRANT_CREATED: '新增医院授权',
  HOSPITAL_ACCESS_GRANT_REVOKED: '撤销医院授权',
  HOSPITAL_ACCESS_GRANT_RESCHEDULED: '修改医院授权有效期',
  HOSPITAL_ACCESS_GRANT_TRANSFERRED: '变更医院授权对象',
  HOSPITAL_GRANT_RULE_CREATED: '新建医院授权规则',
  HOSPITAL_GRANT_RULE_UPDATED: '编辑医院授权规则',
  REMOTE_ENVIRONMENT_CREATED: '创建远程环境',
  REMOTE_ENVIRONMENT_UPDATED: '更新远程环境',
  WORKSPACE_INSTANCE_CREATED: '登记工作空间资产',
  WORKSPACE_INSTANCE_UPDATED: '更新工作空间资产',
  WORKSPACE_INSTANCE_REBOUND: '重新绑定工作空间资产',
  VM_NETWORK_MODE_CHANGED: '调整资产地址获取方式',
  VM_NETWORK_CHECK: '检测资产网络',
  VM_NETWORK_ADDRESS_CHANGED: '资产网络地址变化',
  VM_NETWORK_STATUS_CHANGED: '资产网络状态变化',
  VM_NETWORK_PREPARATION_FAILED: '工作空间网络准备失败',
  VM_NETWORK_ALTERNATE_SELECTED: '切换工作空间备选资产',
  VM_NETWORK_RECOVERED: '资产网络恢复',
  WORKSPACE_REUSE_VERIFIED: '确认资产可复用',
  WORKSPACE_POOL_CREATED: '创建工作空间池',
  WORKSPACE_POOL_UPDATED: '更新工作空间池',
  RESOURCE_ONBOARDING_CREDENTIALS_REGISTERED: '更新 Windows 连接配置',
  RESOURCE_ONBOARDING_UPDATE_FAILED: 'Windows 连接配置更新失败',
  LEASE_ACQUIRE_FAILED: '申请工作空间失败',
  LEASE_RELEASE_RETRY_REQUESTED: '请求重试释放',
  FILE_TRANSFER_KILL_SWITCH_UPDATED: '更新文件中转紧急开关',
  FILE_TRANSFER_AUDIT_EXPORTED: '导出文件传输审计',
  FEISHU_SYNC_INTERVAL_UPDATED: '调整飞书同步周期',
  WORKSPACE_DURATION_POLICY_UPDATED: '更新工作空间时长策略',
  HTTPS_DRAFT: '保存访问与证书草稿',
  HTTPS_CHECK: '核验 HTTPS 入口与证书',
  HTTPS_DISCARD: '撤销访问与证书草稿',
  HTTPS_RESTORE: '从历史证书恢复草稿',
  HTTPS_APPLY: '申请应用访问与证书配置',
  FEISHU_SYNC_REQUESTED: '请求飞书同步',
}
const loginActionCodes = [
  'AUTH_LOGIN_STARTED',
  'AUTH_LOGIN',
  'AUTH_LOGIN_FAILED',
  'AUTH_LOGOUT',
]
const passwordActionCodes = ['AUTH_PASSWORD_CHANGED', 'USER_PASSWORD_RESET']
const actionOptions = computed(() => {
  if (auditView.value === 'login') return loginActionCodes
  if (auditView.value === 'password') return passwordActionCodes
  if (auditView.value === 'operation') {
    return [
      ...Object.keys(classifiedActions).filter(
        (code) =>
          !loginActionCodes.includes(code) &&
          !passwordActionCodes.includes(code),
      ),
      'LEASE_FORCE_RELEASE_REQUESTED',
      'LEASE_FORCE_RELEASED',
    ]
  }
  return Object.keys(actionLabels)
})
const resultLabels: Record<string, string> = {
  SUCCESS: '成功',
  FAILURE: '失败',
  DISCARDED: '未采用',
  DENIED: '拒绝',
  CANCELLED: '已取消',
  PENDING: '处理中',
  RECORDED: '已记录',
  UNKNOWN: '结果待确认',
}
const authLabels = { LOCAL: '本地账号', LDAP: '域账号', FEISHU: '飞书' }
const directoryReasons: Record<string, string> = {
  AMBIGUOUS: '匹配到多个域账号，请核对完整域登录名及目录范围',
  ACCOUNT_DISABLED: '域账号已禁用',
  ACCOUNT_LOCKED: '域账号已锁定',
  ACCOUNT_EXPIRED: '域账号已到期',
  PASSWORD_EXPIRED: '域账号密码已过期',
  PASSWORD_MUST_CHANGE: '域账号需要先更新密码',
  INVALID_CREDENTIALS: '域账号或密码校验未通过',
  IDENTITY_CHANGED: '当前域身份与原登记身份不一致',
  NOT_FOUND: '在配置范围内未找到对应的域账号',
  UNAVAILABLE: '目录服务暂不可用，具体阶段未确认',
  LIMITED: '平台已限制本次登录，请稍后再试',
  DIRECTORY_CONNECT_FAILED: '无法连接域控，请检查网络和传输配置',
  DIRECTORY_BIND_FAILED: '域控未完成认证请求',
  DIRECTORY_IDENTITY_FAILED: '无法核对域或登录身份',
  DIRECTORY_PROFILE_FAILED: '无法读取员工目录信息',
}

const objectTypeLabels: Record<string, string> = {
  ADMIN_RESOURCE: '管理员资源',
  VM_SNAPSHOT: '虚拟机快照',
  COLLABORATION: '协作',
  HTTPS_SETTINGS: '访问与证书',
  WORKSPACE_LEASE: '工作空间租约',
  WORKSPACE_INSTANCE: '工作空间实例',
  REMOTE_ENVIRONMENT: '远程环境',
  HOSPITAL: '医院',
  LOCAL_USER: '本地用户',
  USER: '用户',
  AUTHENTICATION: '登录认证',
  WORKSPACE_POOL: '共享池',
  ACCESS_GROUP: '用户组',
  HOSPITAL_ACCESS_GRANT: '医院授权',
  HOSPITAL_GRANT_RULE: '医院授权规则',
  FILE_TRANSFER_AUDIT: '文件传输审计',
  FEISHU_SYNC_SCHEDULE: '飞书同步计划',
  WORKSPACE_DURATION_POLICY: '工作空间时长策略',
  FEISHU_SYNC_REQUEST: '飞书同步请求',
}

function actionLabel(value: string): string {
  return Object.hasOwn(actionLabels, value)
    ? actionLabels[value as AuditAction]
    : Object.hasOwn(classifiedActions, value)
      ? classifiedActions[value]
      : '其他管理动作'
}

function resultLabel(log: AdminAuditLog): string {
  if (log.result === 'SUCCESS') {
    if (log.action === 'AUTH_LOGIN_STARTED') return '已发起'
    if (log.action.endsWith('_REQUESTED')) return '请求已记录'
  }
  return Object.hasOwn(resultLabels, log.result)
    ? resultLabels[log.result]
    : '结果待确认'
}

async function copyAction(actionCode: string): Promise<void> {
  const generation = loadGeneration
  let notice: string
  try {
    await navigator.clipboard.writeText(actionCode)
    notice = '已复制动作码。'
  } catch {
    notice = '无法使用剪贴板，请选择动作码后手动复制。'
  }
  if (loadGeneration === generation) copyNotice.value = notice
}

function objectTypeLabel(value: string): string {
  return objectTypeLabels[value] ?? '其他对象'
}

function formatDate(value: string): string {
  return formatApiDateTime(value)
}

function accessChangeDetails(log: AdminAuditLog): [string, string][] {
  if (log.rule_change) {
    const rule = log.rule_change
    const details: [string, string][] = []
    if (log.access_operation_id) details.push(['变更操作编号', log.access_operation_id])
    for (const [label, item] of [['原', rule.before], ['保存后', rule.after]] as const) {
      if (!item) continue
      details.push(
        [label + '规则名称', item.name],
        [label + '授权对象', item.group_id ? '用户组 · ' + item.group_id : '个人 · ' + item.user_id],
        [label + '有效期', (item.starts_at ? formatDate(item.starts_at) : '立即生效') + ' 至 ' +
          (item.expires_at ? formatDate(item.expires_at) : '长期有效')],
      )
    }
    details.push(['新增医院', rule.added_hospital_ids.join('、') || '无'], ['移除医院', rule.removed_hospital_ids.join('、') || '无'])
    return details
  }
  const change = log.access_change
  if (!change) return []
  const details: [string, string | null][] = [
    ['变更操作编号', log.access_operation_id ?? null],
    ['用户编号', change.user_id],
    ['用户组编号', change.group_id],
    ['医院编号', change.hospital_id],
    ['原组状态', change.enabled_before == null ? null : change.enabled_before ? '启用' : '停用'],
    ['变更后组状态', change.enabled_after == null ? null : change.enabled_after ? '启用' : '停用'],
  ]
  if (log.action === 'HOSPITAL_ACCESS_GRANT_TRANSFERRED') {
    details.push(
      ['原用户编号', change.from_user_id ?? null],
      ['原用户组编号', change.from_group_id ?? null],
      ['新用户编号', change.to_user_id ?? null],
      ['新用户组编号', change.to_group_id ?? null],
      ['原授权编号', change.source_grant_id ?? null],
      ['目标授权编号', change.target_grant_id ?? null],
    )
  }
  if (
    log.action === 'HOSPITAL_ACCESS_GRANT_RESCHEDULED' &&
    change.before_starts_at !== undefined &&
    change.before_expires_at !== undefined
  ) {
    details.push(
      ['原生效时间', change.before_starts_at ? formatDate(change.before_starts_at) : '立即生效'],
      ['原到期时间', change.before_expires_at ? formatDate(change.before_expires_at) : '长期有效'],
      ['修改后生效时间', change.starts_at ? formatDate(change.starts_at) : '立即生效'],
      ['修改后到期时间', change.expires_at ? formatDate(change.expires_at) : '长期有效'],
    )
  } else {
    details.push(
      ['授权生效时间', change.starts_at ? formatDate(change.starts_at) : null],
      ['授权到期时间', change.expires_at ? formatDate(change.expires_at) : null],
    )
  }
  return details.filter((entry): entry is [string, string] => entry[1] != null)
}

function readUrlState(): void {
  if (typeof window === 'undefined') return
  const params = readFilters(props.user.id)
  auditSearch.value = params.toString()
  const view = params.get('view')
  auditView.value =
    auditViewGroups.flatMap((group) => [...group.items]).find((item) => item.id === view)?.id ?? 'all'
  timelineLeaseId.value = params.get('audit_lease_id') ?? ''
  action.value = params.get('action') ?? ''
  keyword.value = params.get('keyword') ?? ''
  sort.value = params.get('sort') === 'oldest' ? 'oldest' : 'newest'
  result.value = params.get('result') ?? ''
  objectType.value = params.get('object_type') ?? ''
  actorUserId.value = params.get('actor_user_id') ?? ''
  objectId.value = params.get('object_id') ?? ''
  occurredFrom.value = params.get('occurred_from') ?? ''
  occurredTo.value = params.get('occurred_to') ?? ''
  const parsedOffset = Number.parseInt(params.get('offset') ?? '0', 10)
  offset.value =
    Number.isSafeInteger(parsedOffset) && parsedOffset >= 0 && parsedOffset <= maxOffset
      ? parsedOffset : 0
}

function writeUrlState(nextOffset: number): void {
  if (typeof window === 'undefined') return
  const params = new URLSearchParams()
  if (auditView.value !== 'all') params.set('view', auditView.value)
  const values: Record<string, string> = {
    keyword: keyword.value.trim(),
    sort: sort.value === 'oldest' ? 'oldest' : '',
    action: action.value.trim(),
    result: result.value,
    object_type: objectType.value.trim(),
    actor_user_id: actorUserId.value,
    object_id: objectId.value.trim(),
    occurred_from: occurredFrom.value,
    occurred_to: occurredTo.value,
  }
  Object.entries(values).forEach(([key, value]) => {
    if (value) params.set(key, value)
  })
  if (nextOffset > 0) params.set('offset', String(nextOffset))
  const search = params.toString()
  auditSearch.value = search
  writeFilters(window.location.pathname, params, props.user.id, true)
}

async function load(requestedOffset = offset.value) {
  if (!canViewAudit.value) {
    state.value = 'forbidden'
    return
  }
  if (requestInFlight.value || !showLogPanel.value) return
  const generation = ++loadGeneration
  const userId = props.user.id
  const api = props.api
  const stillCurrent = () =>
    generation === loadGeneration &&
    props.user.id === userId &&
    api === props.api && canViewAudit.value
  requestInFlight.value = true
  const hasVisibleLogs = logs.value.length > 0
  if (!hasVisibleLogs) state.value = 'loading'
  else refreshing.value = true
  errorMessage.value = ''
  try {
    const [page, userItems] = await Promise.all([
      props.api.listAdminAuditLogs({
        keyword: keyword.value.trim() || undefined,
        sort: sort.value,
        category: logCategories[auditView.value],
        action: action.value.trim() || undefined,
        result: result.value || undefined,
        object_type: objectType.value.trim() || undefined,
        actor_user_id: actorUserId.value.trim() || undefined,
        object_id: objectId.value.trim() || undefined,
        occurred_from: occurredFrom.value
          ? new Date(occurredFrom.value).toISOString()
          : undefined,
        occurred_to: occurredTo.value
          ? new Date(occurredTo.value).toISOString()
          : undefined,
        offset: requestedOffset,
        limit: pageSize,
      }),
      users.value.length
        ? Promise.resolve(users.value)
        : props.api.listLocalUsers().catch(() => []),
    ])
    if (!stillCurrent()) return
    offset.value = page.offset
    total.value = page.total
    resultCounts.value = page.result_counts ?? {}
    logs.value = page.items
    users.value = userItems
    state.value = 'ready'
  } catch (error) {
    if (!stillCurrent()) return
    const message = safeErrorMessage(error, '审计查询失败')
    if (!hasVisibleLogs) {
      state.value = 'error'
      errorMessage.value = message
    } else {
      filterError.value = message
    }
  } finally {
    if (stillCurrent()) {
      refreshing.value = false
      requestInFlight.value = false
    }
  }
}

function localDateInput(value: Date): string {
  const localValue = new Date(
    value.getTime() - value.getTimezoneOffset() * 60_000,
  )
  return localValue.toISOString().slice(0, 16)
}

function selectTimeRange(days: number): void {
  const start = new Date()
  start.setHours(0, 0, 0, 0)
  const end = new Date(start)
  end.setDate(end.getDate() + 1)
  start.setDate(start.getDate() - days + 1)
  occurredFrom.value = localDateInput(start)
  occurredTo.value = localDateInput(end)
  search()
}

function search() {
  if (requestInFlight.value) return
  if (
    occurredFrom.value &&
    occurredTo.value &&
    new Date(occurredTo.value).getTime() <
      new Date(occurredFrom.value).getTime()
  ) {
    filterError.value = '结束时间不能早于开始时间。'
    return
  }
  filterError.value = ''
  writeUrlState(0)
  void load(0)
}

function changePage(next: number) {
  if (requestInFlight.value || next === offset.value || next < 0 || next > maxOffset) return
  if (next > 0 && next >= total.value) return
  readUrlState()
  writeUrlState(next)
  void load(next)
}

function clearFilters(): void {
  if (requestInFlight.value) return
  keyword.value = ''
  sort.value = 'newest'
  action.value = ''
  result.value = ''
  objectType.value = ''
  actorUserId.value = ''
  objectId.value = ''
  occurredFrom.value = ''
  occurredTo.value = ''
  filterError.value = ''
  writeUrlState(0)
  void load(0)
}

function handlePopState() {
  if (window.location.pathname.replace(/\/+$/, '') !== '/admin/audit') return
  if (!canViewAudit.value) {
    loadGeneration += 1
    state.value = 'forbidden'
    return
  }
  const priorView = auditView.value
  const wasLeasePanel = showLeasePanel.value
  readUrlState()
  loadGeneration += 1
  requestInFlight.value = false
  refreshing.value = false
  filterError.value = ''
  expandedLogId.value = ''
  copyNotice.value = ''
  if (wasLeasePanel || priorView !== auditView.value) logs.value = []
  if (showLogPanel.value) void load(offset.value)
}

function applySearch(params: URLSearchParams): void {
  writeFilters('/admin/audit', params, props.user.id, true)
  window.dispatchEvent(new PopStateEvent('popstate'))
}

function openView(view: AuditView): void {
  if (view === auditView.value && !timelineLeaseId.value) return
  applySearch(new URLSearchParams(view === 'all' ? {} : { view }))
}

function openLeaseTimeline(leaseId: string): void {
  const params = new URLSearchParams(auditSearch.value)
  params.set('audit_lease_id', leaseId)
  applySearch(params)
}

function closeLeaseTimeline(): void {
  if (typeof window.history.state?.dashboardSearch === 'string') {
    navigateToDashboardPreservingSearch()
    return
  }
  const params = new URLSearchParams(auditSearch.value)
  params.delete('audit_lease_id')
  applySearch(params)
}

onMounted(() => {
  handlePopState()
  window.addEventListener('popstate', handlePopState)
})
watch(
  () => [props.api, props.user.id, canViewAudit.value] as const,
  () => {
    logs.value = []
    users.value = []
    total.value = 0
    state.value = 'loading'
    handlePopState()
  },
  { flush: 'sync' },
)
onBeforeUnmount(() => {
  loadGeneration += 1
  window.removeEventListener('popstate', handlePopState)
})
</script>

<template>
  <StatePanel
    v-if="!canViewAudit || state === 'forbidden'"
    variant="forbidden"
    title="无权查看审计记录"
    message="仅管理员可以查询脱敏审计记录。请联系平台管理员开通所需权限。"
  />
  <section v-else class="content-section" aria-labelledby="admin-audit-title">
    <div class="section-heading">
      <div>
        <h1 id="admin-audit-title">审计中心</h1>
      </div>
      <button
        v-if="showLogPanel && state === 'ready'"
        class="ghost-button"
        type="button"
        :disabled="requestInFlight"
        @click="readUrlState(); load()"
      >
        {{ refreshing ? '刷新中…' : '刷新' }}
      </button>
    </div>
    <nav class="audit-navigation" aria-label="审计分类">
      <div
        v-for="group in auditViewGroups"
        :key="group.label"
        class="audit-navigation-group"
      >
        <strong>{{ group.label }}</strong>
        <div class="audit-view-actions tabs-bar">
          <button
            v-for="view in group.items"
            :key="view.id"
            type="button"
            class="ghost-button audit-nav-link"
            :aria-current="view.id === auditView ? 'page' : undefined"
            :data-testid="`audit-view-${view.id}`"
            @click="openView(view.id)"
          >
            {{ view.label }}
          </button>
        </div>
      </div>
    </nav>
    <AuditLeasePanel
      v-if="showLeasePanel"
      :api="api"
      :user="user"
      :scope="sessionScope ?? 'history'"
      :query-string="auditSearch"
      :lease-id="timelineLeaseId"
      :return-label="auditView === 'collaborations' ? '返回协作记录' : auditView === 'files' ? '返回文件传输' : auditView === 'tasks' ? '返回后台任务记录' : sessionScope ? '返回会话记录' : '返回上一页'"
      @open="openLeaseTimeline"
      @back="closeLeaseTimeline"
      @search="applySearch"
    />
    <CollaborationAuditPanel
      v-else-if="showCollaborationPanel"
      :api="api"
      :user="user"
      :query-string="auditSearch"
      @open="openLeaseTimeline"
      @search="applySearch"
    />
    <FileTransferAuditPanel
      v-else-if="showFilePanel"
      :api="api"
      :user="user"
      :query-string="auditSearch"
      @open="openLeaseTimeline"
      @search="applySearch"
    />
    <TaskAuditPanel
      v-else-if="showTaskPanel"
      :api="api"
      :user="user"
      :query-string="auditSearch"
      @open="openLeaseTimeline"
      @search="applySearch"
    />
    <StatePanel
      v-else-if="state === 'loading'"
      loading
      title="正在查询审计记录"
      message="正在读取服务端分页结果。"
    />
    <StatePanel
      v-else-if="state === 'error'"
      title="审计查询失败"
      severity="error"
      :message="errorMessage"
      action-label="重试"
      @retry="load()"
    />
    <template v-else>
      <p v-if="filterError" class="form-error" role="alert">
        {{ filterError }}
      </p>
      <form class="toolbar dashboard-filters" @submit.prevent="search">
        <div
          class="form-actions filter-actions audit-shortcuts"
          role="group"
          aria-label="常用时间"
        >
          <button
            v-for="range in [
              { days: 1, label: '今天' },
              { days: 7, label: '近 7 天' },
              { days: 30, label: '近 30 天' },
            ]"
            :key="range.days"
            type="button"
            class="secondary-button compact-button"
            :disabled="requestInFlight"
            @click="selectTimeRange(range.days)"
          >
            {{ range.label }}
          </button>
        </div>
        <label class="control-field">
          <span>关键词</span>
          <input
            v-model="keyword"
            data-testid="audit-keyword"
            maxlength="320"
            placeholder="姓名、账号、对象名称或动作码"
          />
        </label>
        <label class="control-field">
          <span>时间排序</span>
          <select v-model="sort" data-testid="audit-sort">
            <option value="newest">最新在前</option>
            <option value="oldest">最早在前</option>
          </select>
        </label>
        <label class="control-field">
          <span>动作</span>
          <input
            v-model="action"
            maxlength="128"
            data-testid="audit-action-filter"
            list="audit-action-options"
            placeholder="全部动作或输入完整动作名"
          />
          <datalist id="audit-action-options">
            <option v-for="item in actionOptions" :key="item" :value="item">
              {{ actionLabel(item) }}
            </option>
          </datalist>
        </label>
        <label class="control-field">
          <span>结果</span>
          <select v-model="result">
            <option value="">全部</option>
            <option value="SUCCESS">成功</option>
            <option value="FAILURE">失败</option>
            <option value="DISCARDED">未采用</option>
          </select>
        </label>
        <label class="control-field">
          <span>对象类型</span>
          <input
            v-model="objectType"
            maxlength="128"
            placeholder="例如 WORKSPACE_LEASE"
          />
        </label>
        <label class="control-field">
          <span>操作者</span>
          <select v-model="actorUserId" data-testid="audit-actor-filter">
            <option value="">全部用户</option>
            <option v-for="item in users" :key="item.id" :value="item.id">
              {{ item.name }}（{{ item.username }}）
            </option>
          </select>
        </label>
        <label class="control-field">
          <span>对象 ID</span>
          <input
            v-model="objectId"
            maxlength="64"
            placeholder="对象 ID"
          />
        </label>
        <label class="control-field">
          <span>开始时间</span>
          <input v-model="occurredFrom" type="datetime-local" />
        </label>
        <label class="control-field">
          <span>结束时间</span>
          <input v-model="occurredTo" type="datetime-local" />
        </label>
        <div class="form-actions filter-actions">
          <button
            class="secondary-button"
            type="button"
            :disabled="requestInFlight"
            @click="clearFilters"
          >
            清空筛选
          </button>
          <button
            class="primary-button"
            type="submit"
            :disabled="requestInFlight"
          >
            查询
          </button>
        </div>
      </form>
      <div class="audit-counts" role="status" aria-label="筛选结果统计">
        <strong>共 {{ total }} 条</strong>
        <span v-for="(count, code) in resultCounts" :key="code">
          {{ Object.hasOwn(resultLabels, code) ? resultLabels[code] : '其他' }} {{ count }}
        </span>
      </div>
      <StatePanel
        v-if="logs.length === 0"
        title="暂无审计记录"
        message="当前筛选条件没有匹配结果。"
        :action-label="hasAppliedFilters ? '清空筛选' : undefined"
        :action-disabled="requestInFlight"
        @retry="clearFilters"
      />
      <div v-else class="table-wrap audit-table">
        <table class="responsive-table" role="table" aria-label="审计日志">
          <thead>
            <tr>
              <th scope="col" class="table-numeric">时间</th>
              <th scope="col">操作者</th>
              <th scope="col">动作</th>
              <th scope="col">对象类型</th>
              <th scope="col">对象（当前名称）</th>
              <th scope="col">结果</th>
            </tr>
          </thead>
          <tbody>
            <template v-for="log in logs" :key="log.id">
              <tr>
                <td class="table-numeric" data-label="时间">{{ formatDate(log.occurred_at) }}</td>
                <td data-label="操作者">{{ log.actor_name || '未记录' }}</td>
                <td data-label="动作">
                  {{ actionLabel(log.action) }}
                  <small
                    v-if="
                      !Object.hasOwn(actionLabels, log.action) &&
                      !Object.hasOwn(classifiedActions, log.action)
                    "
                    class="status-code"
                  >
                    {{ log.action }}
                  </small>
                </td>
                <td data-label="对象类型">
                  {{ objectTypeLabel(log.object_type) }}
                  <small
                    v-if="!Object.hasOwn(objectTypeLabels, log.object_type)"
                    class="status-code"
                  >
                    {{ log.object_type }}
                  </small>
                </td>
                <td data-label="对象名称">{{ log.object_name || log.object_id || '—' }}</td>
                <td data-label="结果">
                  <span
                    :class="[
                      'status-pill',
                      log.result === 'SUCCESS'
                        ? 'audit-success'
                        : ['FAILURE', 'DENIED'].includes(log.result)
                          ? 'audit-failure'
                          : 'audit-discarded',
                    ]"
                  >
                    {{ resultLabel(log) }}
                  </span>
                  <small v-if="log.result === 'DISCARDED'" class="status-code">
                    DISCARDED
                  </small>
                  <button
                    type="button"
                    class="ghost-button compact-button audit-detail-button"
                    :aria-expanded="expandedLogId === log.id"
                    :aria-controls="`audit-record-${log.id}`"
                    @click="
                      expandedLogId = expandedLogId === log.id ? '' : log.id
                    "
                  >
                    详情
                  </button>
                </td>
              </tr>
              <tr
                v-if="expandedLogId === log.id"
                :id="`audit-record-${log.id}`"
                class="audit-detail-row"
              >
                <td colspan="6" class="audit-record-detail">
                  <dl class="compact-details">
                    <div>
                      <dt>动作码</dt>
                      <dd><code>{{ log.action }}</code></dd>
                    </div>
                    <div>
                      <dt>对象类型码</dt>
                      <dd><code>{{ log.object_type }}</code></dd>
                    </div>
                    <div>
                      <dt>对象编号</dt>
                      <dd>{{ log.object_id || '未记录' }}</dd>
                    </div>
                    <div>
                      <dt>结果码</dt>
                      <dd>{{ log.result }}</dd>
                    </div>
                    <div v-if="auditView === 'login'">
                      <dt>登录方式</dt>
                      <dd>
                        {{
                          log.auth_method
                            ? authLabels[log.auth_method]
                            : '未记录'
                        }}
                      </dd>
                    </div>
                    <div v-if="log.login_ref && /^[a-f0-9]{24}$/.test(log.login_ref)">
                      <dt>失败尝试关联码</dt>
                      <dd>{{ log.login_ref }}</dd>
                    </div>
                    <div v-if="auditView === 'login' || log.reason_code">
                      <dt>原因</dt>
                      <dd>
                        <template v-if="log.auth_method === 'LDAP' && log.reason_code && directoryReasons[log.reason_code]">
                          {{ directoryReasons[log.reason_code] }}
                          <small class="status-code">{{ log.reason_code }}</small>
                        </template>
                        <template v-else>{{ log.reason_code ?? '未记录' }}</template>
                      </dd>
                    </div>
                    <div
                      v-if="
                        auditView === 'operation' || log.detail_fields?.length
                      "
                    >
                      <dt>变更字段</dt>
                      <dd>{{ log.detail_fields?.join('、') || '未记录' }}</dd>
                    </div>
                    <div v-for="[label, value] in accessChangeDetails(log)" :key="label">
                      <dt>{{ label }}</dt>
                      <dd>{{ value }}</dd>
                    </div>
                  </dl>
                  <div class="form-actions">
                    <button
                      class="secondary-button"
                      type="button"
                      @click="copyAction(log.action)"
                    >
                      复制动作码
                    </button>
                    <button
                      v-if="
                        log.object_type === 'WORKSPACE_LEASE' && log.object_id
                      "
                      class="secondary-button"
                      type="button"
                      data-testid="open-lease-audit-timeline"
                      @click="openLeaseTimeline(log.object_id)"
                    >
                      查看租约详情
                    </button>
                  </div>
                  <p v-if="copyNotice" role="status">{{ copyNotice }}</p>
                </td>
              </tr>
            </template>
          </tbody>
        </table>
      </div>
      <AccessPagination
        always
        show-page-number
        recover-stale-page
        label="审计记录分页"
        :offset="offset"
        :limit="pageSize"
        :total="total"
        :disabled="requestInFlight"
        @update:offset="changePage"
      />
    </template>
  </section>
</template>

<style scoped>
.audit-counts {
  display: flex;
  flex-wrap: wrap;
  gap: var(--space-3);
  margin-block: var(--space-3);
  font-variant-numeric: tabular-nums;
  color: var(--fe-muted);
}
.audit-navigation,
.audit-view-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}
.audit-navigation {
  gap: var(--space-3) var(--space-6);
  margin-bottom: var(--space-5);
  padding-block: var(--space-2);
  border-bottom: 1px solid var(--fe-border);
}
.audit-navigation-group {
  display: grid;
  min-width: 0;
  align-content: start;
  gap: 8px;
}
.audit-navigation-group strong {
  color: var(--fe-muted);
  font-size: 0.75rem;
}
.audit-nav-link {
  white-space: nowrap;
}
.dashboard-filters > .audit-shortcuts {
  grid-column: 1 / -1;
  justify-content: flex-start;
  margin-top: 0;
}
.audit-table :is(th, td) {
  white-space: normal;
  overflow-wrap: anywhere;
  vertical-align: top;
}
@media (width > 640px) {
  .audit-table table {
    table-layout: fixed;
    min-width: 560px;
  }
  .audit-table th:last-child {
    width: 96px;
  }
}
@media (max-width: 640px) {
  .audit-table tr:has(+ .audit-detail-row) {
    border-bottom: 0;
  }
  .audit-table .audit-detail-row {
    padding-block-start: 0;
  }
  .audit-table .audit-record-detail {
    padding: var(--space-3);
  }
}
.audit-detail-button {
  display: block;
  margin-top: 6px;
}
.audit-record-detail {
  background-color: var(--fe-surface-soft);
}
.audit-discarded {
  background-color: #f1f5f9;
  border: 1px solid #cbd5e1;
  color: #475569;
}
</style>
