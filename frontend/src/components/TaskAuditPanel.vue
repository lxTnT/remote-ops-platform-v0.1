<script setup lang="ts">
/* eslint-disable vue/html-indent, vue/html-closing-bracket-newline, vue/html-self-closing */
import { computed, onBeforeUnmount, reactive, ref, watch } from 'vue'

import type {
  AdminPlatformApi,
  AdminTaskAuditKind,
  AdminTaskAuditPage,
  AdminTaskAuditQuery,
  AdminTaskAuditRecord,
  AdminTaskAuditResult,
} from '@/api/admin'
import { safeErrorMessage, type CurrentUser } from '@/api/platform'
import { formatApiDateTime } from '@/dateTime'
import { navigate } from '@/router'

import StatePanel from './StatePanel.vue'

const props = defineProps<{
  api: Pick<AdminPlatformApi, 'listAdminTaskAudit'>
  user: CurrentUser
  queryString: string
}>()
const emit = defineEmits<{
  open: [leaseId: string]
  search: [params: URLSearchParams]
}>()

const pageSize = 20
const maxOffset = 100_000
const defaultKind = 'FEISHU_SYNC'
const uuidPattern = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i
const kinds: Record<AdminTaskAuditKind, string> = {
  FEISHU_SYNC: '飞书同步',
  PVE_REFRESH: 'PVE 刷新',
  LEASE_RELEASE: '租约回收与释放',
}
const results: Record<AdminTaskAuditResult, string> = {
  RUNNING: '运行中',
  SUCCEEDED: '成功',
  FAILED: '失败',
  PARTIAL: '部分成功',
  UNAVAILABLE: '来源不可用',
  REQUESTED: '请求已记录',
  DISCARDED: '未采用',
  UNKNOWN: '结果待确认',
}
const actions: Record<string, string> = {
  FEISHU_SYNC: '同步批次',
  PROXMOX_STATUS_REFRESHED: '刷新资产状态',
  PROXMOX_STATUS_REFRESH_FAILED: '刷新资产状态',
  LEASE_EXPIRY_RELEASE_REQUESTED: '到期回收请求',
  LEASE_HOSPITAL_ACCESS_RELEASE_REQUESTED: '医院访问授权失效，已请求释放',
  LEASE_EXPIRED: '到期回收完成',
  LEASE_RELEASE_RETRY_REQUESTED: '释放重试请求',
  LEASE_RELEASE_FAILED: '释放失败',
}
const reasons: Record<string, string> = {
  SYNC_SOURCE_UNAVAILABLE: '无法读取飞书同步来源',
  SYNC_DATABASE_ERROR: '同步数据写入失败',
  SYNC_FAILED: '同步任务未能完成',
  not_configured: 'PVE 未配置',
  unauthorized: 'PVE 认证失败',
  forbidden: 'PVE 拒绝访问',
  not_found: 'PVE 对象不存在',
  timeout: '刷新请求超时',
  tls_error: 'PVE 证书校验失败',
  provider_unavailable: 'PVE 服务不可用',
  malformed_response: 'PVE 响应格式异常',
  abandoned: '刷新已中止',
  SUPERSEDED: '记录已被较新的刷新取代',
  TIME_ANOMALY: '刷新时间异常',
  DEADLINE_EXCEEDED: '刷新超过时限',
  ELIGIBILITY_CHANGED: '资产刷新资格已变化',
  lease_expired: '租约已到期',
  hospital_access_revoked: '医院访问授权已失效',
  LEASE_NOT_FOUND: '租约不存在',
  LEASE_FORBIDDEN: '无权释放此租约',
  LEASE_DISCONNECT_REQUIRED: '需要先断开连接',
  LEASE_RELEASE_REASON_REQUIRED: '缺少释放原因',
  LEASE_STATE_CONFLICT: '租约状态已变化',
  WORKSPACE_NOT_FOUND: '工作空间不存在',
  WORKSPACE_STATE_CONFLICT: '工作空间状态已变化',
  GUACAMOLE_REVOKE_PENDING: '等待撤销远程连接',
  LEASE_DISCONNECT_WITNESS_REQUIRED: '等待确认连接已断开',
  LEASE_SESSIONS_ACTIVE: '远程连接仍在使用',
  FILE_TRANSFER_PENDING: '仍有未结束的文件中转',
}
const targetLabels: Record<AdminTaskAuditKind, string> = {
  FEISHU_SYNC: '批次编号',
  PVE_REFRESH: '资产 ID',
  LEASE_RELEASE: '租约编号',
}
const targetActions: Record<AdminTaskAuditKind, string> = {
  FEISHU_SYNC: '查看同步批次',
  PVE_REFRESH: '查看资产',
  LEASE_RELEASE: '查看租约详情',
}

const filters = reactive({
  task_kind: String(defaultKind),
  task_target_id: '',
  task_result: '',
  task_from: '',
  task_to: '',
})
const page = ref<AdminTaskAuditPage | null>(null)
const loading = ref(false)
const error = ref('')
const filterError = ref('')
const canView = computed(
  () =>
    props.user.role === 'ADMIN' &&
    props.user.status === 'ACTIVE' &&
    !props.user.password_change_required,
)
let generation = 0

function label(
  labels: Readonly<Record<string, string>>,
  value: string,
  fallback: string,
): string {
  return Object.hasOwn(labels, value) ? labels[value] : fallback
}

function localDateTime(value: string): string {
  if (!value) return ''
  const date = new Date(value)
  if (!Number.isFinite(date.getTime())) return ''
  return new Date(date.getTime() - date.getTimezoneOffset() * 60_000)
    .toISOString()
    .slice(0, -1)
}

function readQuery(params: URLSearchParams): AdminTaskAuditQuery | string {
  const kind = params.get('task_kind') ?? defaultKind
  const result = params.get('task_result') || undefined
  if (
    !Object.hasOwn(kinds, kind) ||
    (result && !Object.hasOwn(results, result))
  ) {
    return '请选择有效的任务类型和结果。'
  }
  const targetId = params.get('task_target_id')?.trim() || undefined
  if (targetId && !uuidPattern.test(targetId)) {
    return `请输入有效的${targetLabels[kind as AdminTaskAuditKind]}。`
  }
  const fromValue = params.get('task_from')
  const toValue = params.get('task_to')
  const from = fromValue ? new Date(fromValue) : null
  const to = toValue ? new Date(toValue) : null
  if (
    (from && !Number.isFinite(from.getTime())) ||
    (to && !Number.isFinite(to.getTime()))
  )
    return '请输入有效的开始和结束时间。'
  if (from && to && from.getTime() >= to.getTime())
    return '结束时间须晚于开始时间。'

  const offset = Number(params.get('task_offset') ?? 0)
  return {
    kind: kind as AdminTaskAuditKind,
    target_id: targetId,
    result: result as AdminTaskAuditResult | undefined,
    occurred_from: from?.toISOString(),
    occurred_to: to?.toISOString(),
    offset:
      Number.isSafeInteger(offset) && offset >= 0 && offset <= maxOffset
        ? offset
        : 0,
    limit: pageSize,
  }
}

function readFilters(params: URLSearchParams): void {
  filters.task_kind = params.get('task_kind') ?? defaultKind
  filters.task_target_id = params.get('task_target_id') ?? ''
  filters.task_result = params.get('task_result') ?? ''
  filters.task_from = localDateTime(params.get('task_from') ?? '')
  filters.task_to = localDateTime(params.get('task_to') ?? '')
}

async function load(): Promise<void> {
  const current = ++generation
  page.value = null
  error.value = ''
  filterError.value = ''
  loading.value = false
  if (!canView.value) return

  const api = props.api
  const queryString = props.queryString
  const userId = props.user.id
  const query = readQuery(new URLSearchParams(queryString))
  if (typeof query === 'string') {
    error.value = query
    return
  }
  if (!api.listAdminTaskAudit) {
    error.value = '后台任务审计暂不可用。'
    return
  }
  const isCurrent = () =>
    generation === current &&
    props.api === api &&
    props.queryString === queryString &&
    props.user.id === userId &&
    canView.value
  loading.value = true
  try {
    const data = await api.listAdminTaskAudit(query)
    if (isCurrent()) page.value = data
  } catch (cause) {
    if (isCurrent()) {
      error.value = safeErrorMessage(cause, '后台任务记录读取失败，请重试。')
    }
  } finally {
    if (isCurrent()) loading.value = false
  }
}

function submitSearch(params: URLSearchParams): void {
  if (params.toString() === props.queryString) {
    readFilters(params)
    void load()
  } else {
    emit('search', params)
  }
}

function submitFilters(): void {
  filterError.value = ''
  const params = new URLSearchParams({ view: 'tasks' })
  for (const [key, value] of Object.entries(filters)) {
    if (value.trim()) params.set(key, value.trim())
  }
  const query = readQuery(params)
  if (typeof query === 'string') {
    filterError.value = query
    return
  }
  if (query.occurred_from) params.set('task_from', query.occurred_from)
  if (query.occurred_to) params.set('task_to', query.occurred_to)
  submitSearch(params)
}

function clearFilters(): void {
  const kind = Object.hasOwn(kinds, filters.task_kind)
    ? filters.task_kind
    : defaultKind
  submitSearch(new URLSearchParams({ view: 'tasks', task_kind: kind }))
}

function changeKind(): void {
  filters.task_target_id = ''
  filters.task_result = ''
  submitFilters()
}

function changePage(step: number): void {
  if (!page.value) return
  const { offset, limit, total } = page.value
  const lastOffset = Math.floor(Math.max(0, total - 1) / limit) * limit
  const next =
    step < 0
      ? Math.max(0, Math.min(offset - limit, lastOffset))
      : offset + limit
  if (next === offset || (step > 0 && next >= total) || next > maxOffset) return
  const params = new URLSearchParams(props.queryString)
  if (next) params.set('task_offset', String(next))
  else params.delete('task_offset')
  emit('search', params)
}

function openTarget(item: AdminTaskAuditRecord): void {
  if (!item.target_id) return
  if (item.kind === 'FEISHU_SYNC') {
    navigate({ name: 'sync', initialRunId: item.target_id })
  } else if (item.kind === 'PVE_REFRESH') {
    navigate({ name: 'admin-resources', initialAssetId: item.target_id })
  } else {
    emit('open', item.target_id)
  }
}

watch(
  () => [props.api, props.queryString, props.user.id, canView.value] as const,
  () => {
    readFilters(new URLSearchParams(props.queryString))
    void load()
  },
  { immediate: true, flush: 'sync' },
)
onBeforeUnmount(() => {
  generation += 1
})
</script>

<template>
  <section
    v-if="canView"
    data-testid="task-audit"
    aria-labelledby="task-audit-title"
  >
    <div class="section-heading">
      <h2 id="task-audit-title">后台任务记录</h2>
      <button
        type="button"
        class="secondary-button"
        :disabled="loading"
        @click="load"
      >
        {{ loading ? '读取中…' : '刷新' }}
      </button>
    </div>
    <form class="toolbar control-grid" @submit.prevent="submitFilters">
      <label class="control-field">
        任务类型
        <select
          v-model="filters.task_kind"
          data-testid="task-audit-kind"
          @change="changeKind"
        >
          <option v-for="(text, value) in kinds" :key="value" :value="value">
            {{ text }}
          </option>
        </select>
      </label>
      <label class="control-field">
        结果
        <select v-model="filters.task_result" data-testid="task-audit-result">
          <option value="">全部</option>
          <option v-for="(text, value) in results" :key="value" :value="value">
            {{ text }}
          </option>
        </select>
      </label>
      <label class="control-field">
        开始时间
        <input
          v-model="filters.task_from"
          type="datetime-local"
          step="0.001"
          data-testid="task-audit-from"
        />
      </label>
      <label class="control-field">
        结束时间
        <input
          v-model="filters.task_to"
          type="datetime-local"
          step="0.001"
          data-testid="task-audit-to"
        />
      </label>
      <label class="control-field">
        {{ label(targetLabels, filters.task_kind, '对象编号') }}
        <input
          v-model="filters.task_target_id"
          maxlength="36"
          data-testid="task-audit-target-id"
        />
      </label>
      <div class="form-actions filter-actions">
        <button
          type="button"
          class="secondary-button"
          data-testid="task-audit-clear"
          @click="clearFilters"
        >
          清空筛选
        </button>
        <button
          type="submit"
          class="primary-button"
          data-testid="task-audit-search"
        >
          查询
        </button>
      </div>
    </form>
    <p v-if="filterError" class="form-error" role="alert">{{ filterError }}</p>
    <StatePanel v-if="loading" title="正在查询后台任务记录" />
    <StatePanel
      v-else-if="error"
      title="后台任务查询失败"
      :message="error"
      action-label="重试"
      @retry="load"
    />
    <template v-else-if="page">
      <StatePanel
        v-if="!page.items.length"
        :title="page.total ? '当前页没有任务记录' : '暂无后台任务记录'"
        :message="
          page.total
            ? '记录范围已变化，请返回上一页。'
            : '当前条件没有匹配的已记录事件。'
        "
      />
      <div
        v-else
        class="table-wrap task-audit-table"
        tabindex="0"
        role="region"
        aria-label="后台任务记录"
      >
        <table class="responsive-table" role="table" aria-label="后台任务审计记录">
          <thead>
            <tr>
              <th scope="col" class="table-numeric">记录时间</th>
              <th scope="col">动作</th>
              <th scope="col">结果 / 原因</th>
              <th scope="col">关联对象</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="item in page.items" :key="item.id">
              <td class="table-numeric" data-label="记录时间">
                <span>{{ formatApiDateTime(item.occurred_at) }}</span>
                <small v-if="item.finished_at" class="status-code">
                  结束 {{ formatApiDateTime(item.finished_at) }}
                </small>
              </td>
              <td data-label="动作">{{ label(actions, item.action, '其他任务动作') }}</td>
              <td data-label="结果 / 原因">
                <span
                  :class="[
                    'status-pill',
                    item.result === 'SUCCEEDED'
                      ? 'audit-success'
                      : item.result === 'FAILED'
                        ? 'audit-failure'
                        : '',
                  ]"
                  >{{ label(results, item.result, '结果待确认') }}</span
                >
                <small v-if="item.reason_code" class="status-code">
                  {{
                    label(reasons, item.reason_code, '请查看关联记录确认原因')
                  }}
                </small>
                <small
                  v-else-if="
                    ['FAILED', 'DISCARDED', 'UNAVAILABLE'].includes(item.result)
                  "
                  class="status-code"
                >
                  暂无可显示原因
                </small>
              </td>
              <td data-label="关联对象">
                <template v-if="item.target_id">
                  <span>{{ item.target_name || item.target_id }}</span>
                  <button
                    v-if="item.kind === 'FEISHU_SYNC' || item.target_name"
                    type="button"
                    class="ghost-button compact-button task-target-button"
                    data-testid="task-audit-target"
                    :data-kind="item.kind"
                    :data-target-id="item.target_id"
                    @click="openTarget(item)"
                  >
                    {{ targetActions[item.kind] }}
                  </button>
                  <small v-else class="status-code">关联对象不可用</small>
                </template>
                <span v-else>未记录对象</span>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <nav class="pagination" aria-label="后台任务记录分页">
        <span
          >共 {{ page.total }} 条{{
            page.items.length
              ? `，第 ${Math.floor(page.offset / page.limit) + 1} 页`
              : ''
          }}</span
        >
        <div>
          <button
            type="button"
            class="secondary-button"
            data-testid="task-audit-prev"
            :disabled="page.offset === 0"
            @click="changePage(-1)"
          >
            上一页
          </button>
          <button
            type="button"
            class="secondary-button"
            data-testid="task-audit-next"
            :disabled="
              page.offset + page.limit >= page.total ||
              page.offset + page.limit > maxOffset
            "
            @click="changePage(1)"
          >
            下一页
          </button>
        </div>
      </nav>
    </template>
  </section>
</template>

<style scoped>
@media (width > 640px) {
  .task-audit-table table {
    table-layout: fixed;
    min-width: 600px;
  }
}
.task-audit-table :is(th, td) {
  white-space: normal;
  overflow-wrap: anywhere;
  vertical-align: top;
}
.task-target-button {
  display: block;
  margin-top: 6px;
}
</style>
