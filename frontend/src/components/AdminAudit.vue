<script setup lang="ts">
/* eslint-disable vue/html-indent, vue/html-closing-bracket-newline, vue/html-self-closing, vue/multiline-html-element-content-newline */
import { onBeforeUnmount, onMounted, ref } from 'vue'

import { safeErrorMessage } from '@/api/platform'
import type { AdminAuditLog, AdminPlatformApi } from '@/api/admin'
import type { CurrentUser, LocalUser, PlatformApi } from '@/api/platform'
import { formatApiDateTime } from '@/dateTime'
import StatePanel from './StatePanel.vue'

const props = defineProps<{
  api: AdminPlatformApi & Pick<PlatformApi, 'listLocalUsers'>
  user: CurrentUser
}>()
const pageSize = 20
const offset = ref(0)
const logs = ref<AdminAuditLog[]>([])
const total = ref(0)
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
const pendingPopState = ref(false)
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
const actionOptions = Object.keys(actionLabels) as AuditAction[]

const objectTypeLabels: Record<string, string> = {
  WORKSPACE_LEASE: '工作空间租约',
  WORKSPACE_INSTANCE: '工作空间实例',
  REMOTE_ENVIRONMENT: '远程环境',
  HOSPITAL: '医院',
  LOCAL_USER: '本地用户',
}

function actionLabel(value: string): string {
  return value in actionLabels
    ? actionLabels[value as AuditAction]
    : '其他管理动作'
}

function objectTypeLabel(value: string): string {
  return objectTypeLabels[value] ?? '其他对象'
}

function formatDate(value: string): string {
  return formatApiDateTime(value)
}

function readUrlState(): void {
  if (typeof window === 'undefined') return
  const params = new URLSearchParams(window.location.search)
  action.value = params.get('action') ?? ''
  result.value = params.get('result') ?? ''
  objectType.value = params.get('object_type') ?? ''
  actorUserId.value = params.get('actor_user_id') ?? ''
  objectId.value = params.get('object_id') ?? ''
  occurredFrom.value = params.get('occurred_from') ?? ''
  occurredTo.value = params.get('occurred_to') ?? ''
  const parsedOffset = Number.parseInt(params.get('offset') ?? '0', 10)
  offset.value =
    Number.isFinite(parsedOffset) && parsedOffset >= 0 ? parsedOffset : 0
}

function writeUrlState(nextOffset: number): void {
  if (typeof window === 'undefined') return
  const params = new URLSearchParams()
  const values: Record<string, string> = {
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
  window.history.pushState(
    {},
    '',
    `${window.location.pathname}${search ? `?${search}` : ''}`,
  )
}

async function load(requestedOffset = offset.value) {
  if (props.user.role !== 'ADMIN') {
    state.value = 'forbidden'
    return
  }
  if (requestInFlight.value) return
  requestInFlight.value = true
  const hasVisibleLogs = logs.value.length > 0
  if (!hasVisibleLogs) state.value = 'loading'
  else refreshing.value = true
  errorMessage.value = ''
  try {
    const [page, userItems] = await Promise.all([
      props.api.listAdminAuditLogs({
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
        : props.api.listLocalUsers(),
    ])
    offset.value = page.offset
    total.value = page.total
    logs.value = page.items
    users.value = userItems
    state.value = 'ready'
  } catch (error) {
    const message = safeErrorMessage(error, '审计查询失败')
    if (!hasVisibleLogs) {
      state.value = 'error'
      errorMessage.value = message
    } else {
      filterError.value = message
    }
  } finally {
    refreshing.value = false
    requestInFlight.value = false
    if (pendingPopState.value) {
      pendingPopState.value = false
      readUrlState()
      void load(offset.value)
    }
  }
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

function changePage(delta: number) {
  if (requestInFlight.value) return
  const next = Math.max(0, offset.value + delta * pageSize)
  if (next >= total.value && total.value > 0) return
  writeUrlState(next)
  void load(next)
}

function clearFilters(): void {
  if (requestInFlight.value) return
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
  if (requestInFlight.value) {
    pendingPopState.value = true
    return
  }
  readUrlState()
  void load(offset.value)
}

onMounted(() => {
  readUrlState()
  void load(offset.value)
  window.addEventListener('popstate', handlePopState)
})
onBeforeUnmount(() => window.removeEventListener('popstate', handlePopState))
</script>

<template>
  <StatePanel
    v-if="user.role !== 'ADMIN' || state === 'forbidden'"
    title="无权查看审计记录"
    message="仅管理员可以查询脱敏审计记录。"
  />
  <StatePanel
    v-else-if="state === 'loading'"
    title="正在查询审计记录"
    message="正在读取服务端分页结果。"
  />
  <StatePanel
    v-else-if="state === 'error'"
    title="审计查询失败"
    :message="errorMessage"
    action-label="重试"
    @retry="load"
  />
  <section v-else class="content-section" aria-labelledby="admin-audit-title">
    <div class="section-heading">
      <div>
        <p class="eyebrow">管理员</p>
        <h1 id="admin-audit-title">审计查询</h1>
        <p class="muted">
          仅展示操作者、动作、对象和结果；请求体、来源地址及敏感摘要不会返回。
        </p>
      </div>
      <button
        class="secondary-button"
        type="button"
        :disabled="requestInFlight"
        @click="() => load()"
      >
        {{ refreshing ? '刷新中…' : '刷新' }}
      </button>
    </div>
    <p v-if="filterError" class="form-error" role="alert">
      {{ filterError }}
    </p>
    <form class="toolbar dashboard-filters" @submit.prevent="search">
      <label
        >动作<input
          v-model="action"
          data-testid="audit-action-filter"
          list="audit-action-options"
          placeholder="全部动作或输入完整动作名"
        />
        <datalist id="audit-action-options">
          <option v-for="item in actionOptions" :key="item" :value="item" />
        </datalist>
      </label>
      <label
        >结果<select v-model="result">
          <option value="">全部</option>
          <option value="SUCCESS">成功</option>
          <option value="FAILURE">失败</option>
        </select></label
      >
      <label
        >对象类型<input
          v-model="objectType"
          maxlength="128"
          placeholder="例如 WORKSPACE_LEASE"
      /></label>
      <label
        >操作者<select v-model="actorUserId" data-testid="audit-actor-filter">
          <option value="">全部用户</option>
          <option v-for="item in users" :key="item.id" :value="item.id">
            {{ item.name }}（{{ item.username }}）
          </option>
        </select></label
      >
      <label
        >对象 ID<input
          v-model="objectId"
          maxlength="64"
          placeholder="对象 ID"
        />
      </label>
      <label
        >开始时间<input v-model="occurredFrom" type="datetime-local"
      /></label>
      <label
        >结束时间<input v-model="occurredTo" type="datetime-local"
      /></label>
      <button
        class="secondary-button"
        type="button"
        :disabled="requestInFlight"
        @click="clearFilters"
      >
        清空筛选
      </button>
      <button class="primary-button" type="submit" :disabled="requestInFlight">
        查询
      </button>
    </form>
    <StatePanel
      v-if="logs.length === 0"
      title="暂无审计记录"
      message="当前筛选条件没有匹配结果。"
    />
    <div v-else class="table-wrap">
      <table>
        <thead>
          <tr>
            <th>时间</th>
            <th>操作者</th>
            <th>动作</th>
            <th>对象类型</th>
            <th>对象</th>
            <th>结果</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="log in logs" :key="log.id">
            <td>{{ formatDate(log.occurred_at) }}</td>
            <td>{{ log.actor_name || '系统' }}</td>
            <td>
              <span>{{ actionLabel(log.action) }}</span>
              <small class="status-code">{{ log.action }}</small>
            </td>
            <td>
              <span>{{ objectTypeLabel(log.object_type) }}</span>
              <small class="status-code">{{ log.object_type }}</small>
            </td>
            <td>{{ log.object_id || '—' }}</td>
            <td>
              <span
                :class="[
                  'status-pill',
                  log.result === 'SUCCESS'
                    ? 'audit-success'
                    : log.result === 'DISCARDED'
                      ? 'audit-discarded'
                      : 'audit-failure',
                ]"
              >
                {{
                  log.result === 'SUCCESS'
                    ? '成功'
                    : log.result === 'DISCARDED'
                      ? '未采用'
                      : '失败'
                }}
              </span>
              <small v-if="log.result === 'DISCARDED'" class="status-code">
                DISCARDED
              </small>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
    <nav class="pagination" aria-label="审计记录分页">
      <span
        >共 {{ total }} 条，第
        {{ total ? Math.floor(offset / pageSize) + 1 : 0 }} 页</span
      >
      <div>
        <button
          class="secondary-button"
          type="button"
          :disabled="offset === 0 || requestInFlight"
          @click="changePage(-1)"
        >
          上一页</button
        ><button
          class="secondary-button"
          type="button"
          :disabled="offset + pageSize >= total || requestInFlight"
          @click="changePage(1)"
        >
          下一页
        </button>
      </div>
    </nav>
  </section>
</template>

<style scoped>
.audit-discarded {
  background-color: #f1f5f9;
  border: 1px solid #cbd5e1;
  color: #475569;
}
</style>
