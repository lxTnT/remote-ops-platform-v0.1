<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'

import type {
  AdminLeaseAuditEvent,
  AdminLeaseAuditPage,
  AdminPlatformApi,
  AdminWorkspaceLeasePage,
} from '@/api/admin'
import { safeErrorMessage } from '@/api/platform'
import type {
  CurrentUser,
  Hospital,
  LocalUser,
  PlatformApi,
  WorkspaceLeaseStatus,
} from '@/api/platform'
import { formatApiDateTime } from '@/dateTime'
import AccessPagination from './AccessPagination.vue'
import StatePanel from './StatePanel.vue'

const props = defineProps<{
  api: AdminPlatformApi &
    Pick<PlatformApi, 'listLocalUsers'> &
    Partial<Pick<PlatformApi, 'listHospitals'>>
  user: CurrentUser
  scope: 'current' | 'history'
  queryString: string
  leaseId: string
  returnLabel: string
}>()
const emit = defineEmits<{
  open: [leaseId: string]
  back: []
  search: [params: URLSearchParams]
}>()

const pageSize = 20
const maxOffset = 100_000
const leasePage = ref<AdminWorkspaceLeasePage | null>(null)
const timelinePage = ref<AdminLeaseAuditPage | null>(null)
const loading = ref(false)
const error = ref('')
const filterError = ref('')
const clipboardStatus = ref('')
const users = ref<LocalUser[]>([])
const hospitals = ref<Hospital[]>([])
let optionsLoadedFor = ''
let generation = 0

const statusLabels: Record<WorkspaceLeaseStatus, string> = {
  LEASED: '已占用，未连接',
  IN_USE: '已连接',
  DISCONNECTED: '已断开，可重连',
  RELEASING: '释放中',
  RELEASED: '已释放',
  EXPIRED: '已到期',
  FORCE_RELEASED: '管理员已释放',
}
const eventCategories: Record<AdminLeaseAuditEvent['category'], string> = {
  LEASE: '租约',
  RDP: '远程桌面',
  COLLABORATION: '协作',
  FILE_TRANSFER: '文件中转',
}
const outcomes: Record<AdminLeaseAuditEvent['outcome'], string> = {
  SUCCESS: '成功',
  FAILURE: '失败',
  DENIED: '拒绝',
  CANCELLED: '已取消',
  PENDING: '处理中',
  RECORDED: '已记录',
  UNKNOWN: '结果待确认',
}
const eventActions: Record<string, string> = {
  LEASE_ACQUIRED: '取得租约',
  LEASE_MARKED_IN_USE: '标记工作空间占用',
  LEASE_RENEWED: '续用租约',
  LEASE_RENEW_FAILED: '续用失败',
  LEASE_DISCONNECT_REQUESTED: '请求断开连接',
  LEASE_DISCONNECT_FAILED: '断开失败',
  LEASE_DISCONNECTED: '已断开连接',
  LEASE_RELEASE_REQUESTED: '请求释放租约',
  LEASE_FORCE_RELEASE_REQUESTED: '管理员请求释放',
  LEASE_EXPIRY_RELEASE_REQUESTED: '到期释放请求',
  LEASE_HOSPITAL_ACCESS_RELEASE_REQUESTED: '医院访问授权失效，已请求释放',
  LEASE_RELEASE_RETRY_REQUESTED: '请求重试释放',
  LEASE_RELEASE_FAILED: '释放失败',
  LEASE_NO_SESSION_RELEASED: '释放未连接的租约',
  LEASE_RELEASED: '租约已释放',
  LEASE_FORCE_RELEASED: '管理员已释放租约',
  LEASE_EXPIRED: '租约已到期',
  GUACAMOLE_LAUNCH_CREATED: '发起远程桌面连接',
  GUACAMOLE_LAUNCH_RETRIED: '重试远程桌面连接',
  GUACAMOLE_LAUNCH_FAILED: '远程桌面连接失败',
  GUACAMOLE_LAUNCH_REJECTED: '远程桌面连接被拒绝',
  GUACAMOLE_SESSION_CONNECTED: '远程桌面已连接',
  GUACAMOLE_SESSION_DISCONNECTED: '远程桌面已断开',
  COLLABORATION_INVITED: '发出协作邀请',
  COLLABORATION_ACCEPT: '接受协作邀请',
  COLLABORATION_GRANT: '授予协作操作权',
  COLLABORATION_ACTIVATED: '协作已启用',
  COLLABORATION_LEAVE: '请求退出协作',
  COLLABORATION_PREPARE_REJECTED: '协作准备被拒绝',
  COLLABORATION_STOP_REQUESTED: '请求结束协作',
  COLLABORATION_ENDED: '协作已结束',
  COLLABORATION_CLOSE_WITNESSED: '确认协作断开',
  COLLABORATION_CLOSED: '协作已关闭',
  FILE_TRANSFER_START: '开始文件中转',
  FILE_TRANSFER_COMPLETED: '文件中转完成',
  FILE_TRANSFER_FAILED: '文件中转失败',
  FILE_TRANSFER_CANCELLED: '文件中转已取消',
}

function assetLabel(lease: AdminLeaseAuditPage['lease']): string {
  if (lease.allocated_asset) {
    const { proxmox_vm_id, vm_name } = lease.allocated_asset
    const vmNumber = `VM ${proxmox_vm_id}`
    return vm_name ? `${vm_name} · ${vmNumber}` : vmNumber
  }
  if (
    lease.current_occupancy &&
    lease.consistency !== 'ORPHAN_ACTIVE_SESSION'
  ) {
    return lease.vm_name || '工作空间名称未记录'
  }
  if (lease.binding_history_state === 'RECORDED' && lease.historical_binding) {
    return `VM ${lease.historical_binding.proxmox_vm_id}`
  }
  return '原目标未记录'
}

function formatDate(value: string | null): string {
  return value ? formatApiDateTime(value) : '未记录'
}

const filters = ref({
  user_id: '',
  hospital_name: '',
  remote_environment_id: '',
  workspace_instance_id: '',
  status: '',
  started_from: '',
  started_to: '',
})
const hasAppliedFilters = computed(() => {
  const params = new URLSearchParams(props.queryString)
  return Boolean(params.get('hospital_id')) || Object.keys(filters.value).some((key) => Boolean(params.get(key)))
})

// Older links also stored free-form hospital names in hospital_id.
function hospitalInput(params: URLSearchParams): string {
  return params.get('hospital_name')?.trim() || params.get('hospital_id')?.trim() || ''
}

function hospitalKey(value: string) {
  return /^(?:[0-9a-f]{32}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})$/i.test(value)
    ? 'hospital_id'
    : 'hospital_name'
}

function readFilters(params: URLSearchParams): void {
  for (const key of Object.keys(
    filters.value,
  ) as (keyof typeof filters.value)[]) {
    filters.value[key] = key === 'hospital_name' ? hospitalInput(params) : params.get(key) ?? ''
  }
}

function submitFilters(): void {
  const from = filters.value.started_from
    ? new Date(filters.value.started_from)
    : null
  const to = filters.value.started_to
    ? new Date(filters.value.started_to)
    : null
  if (
    (from && !Number.isFinite(from.getTime())) ||
    (to && !Number.isFinite(to.getTime()))
  ) {
    filterError.value = '请输入有效时间。'
    return
  }
  if (from && to && from.getTime() > to.getTime()) {
    filterError.value = '结束时间不能早于开始时间。'
    return
  }
  const params = new URLSearchParams({ view: props.scope })
  for (const [key, value] of Object.entries(filters.value)) {
    const text = value.trim()
    if (text) params.set(key === 'hospital_name' ? hospitalKey(text) : key, text)
  }
  filterError.value = ''
  emit('search', params)
}

function pageOffset(params: URLSearchParams): number {
  const value = Number(params.get('offset') ?? 0)
  return Number.isSafeInteger(value) && value >= 0 && value <= maxOffset ? value : 0
}

function changeLeasePage(offset: number): void {
  const page = leasePage.value
  if (!page || loading.value) return
  if (offset === page.offset || offset < 0 || offset > maxOffset || (offset > 0 && offset >= page.total)) return
  const params = new URLSearchParams(props.queryString)
  if (offset) params.set('offset', String(offset))
  else params.delete('offset')
  emit('search', params)
}

function resetFilters(): void {
  filterError.value = ''
  emit('search', new URLSearchParams({ view: props.scope }))
}

async function loadTimeline(offset = 0): Promise<void> {
  if (props.user.role !== 'ADMIN') return
  const leaseId = props.leaseId
  const lookup = props.api.getAdminLeaseAuditTimeline
  if (!leaseId || !lookup) {
    error.value = '租约详情暂不可用。'
    return
  }
  const current = ++generation
  loading.value = true
  error.value = ''
  clipboardStatus.value = ''
  try {
    const page = await lookup(leaseId, { offset, limit: pageSize })
    if (current !== generation) return
    if (page.lease.lease_id !== leaseId) {
      error.value = '返回结果与当前租约不一致，请重试。'
      timelinePage.value = null
    } else {
      timelinePage.value = page
    }
  } catch (cause) {
    if (current === generation)
      error.value = safeErrorMessage(cause, '租约详情读取失败，请重试。')
  } finally {
    if (current === generation) loading.value = false
  }
}

async function loadLeasePage(): Promise<void> {
  if (props.user.role !== 'ADMIN') return
  const current = ++generation
  const userId = props.user.id
  const params = new URLSearchParams(props.queryString)
  const field = (name: string) => params.get(name) || undefined
  loading.value = true
  error.value = ''
  if (optionsLoadedFor !== userId) {
    optionsLoadedFor = userId
    users.value = []
    hospitals.value = []
    // Filter options do not decide whether the audit records can be loaded.
    void props.api
      .listLocalUsers()
      .then((items) => {
        if (optionsLoadedFor === userId) users.value = items
      })
      .catch(() => undefined)
    void props.api
      .listHospitals?.({ limit: 100, offset: 0 })
      .then((page) => {
        if (optionsLoadedFor === userId) hospitals.value = page.items
      })
      .catch(() => undefined)
  }
  try {
    const status = field('status')
    const hospital = hospitalInput(params)
    const page = await props.api.listAdminWorkspaceLeases({
      scope: props.scope,
      offset: pageOffset(params),
      limit: pageSize,
      user_id: field('user_id'),
      ...(hospital ? { [hospitalKey(hospital)]: hospital } : {}),
      remote_environment_id: field('remote_environment_id'),
      workspace_instance_id: field('workspace_instance_id'),
      status:
        status && Object.hasOwn(statusLabels, status)
          ? (status as WorkspaceLeaseStatus)
          : undefined,
      started_from: field('started_from')
        ? new Date(field('started_from')!).toISOString()
        : undefined,
      started_to: field('started_to')
        ? new Date(field('started_to')!).toISOString()
        : undefined,
    })
    if (current === generation) leasePage.value = page
  } catch (cause) {
    if (current === generation)
      error.value = safeErrorMessage(cause, '会话记录读取失败，请重试。')
  } finally {
    if (current === generation) loading.value = false
  }
}

function changeTimelinePage(offset: number): void {
  const page = timelinePage.value
  if (!page || loading.value) return
  if (offset === page.offset || offset < 0 || offset > maxOffset || (offset > 0 && offset >= page.total)) return
  void loadTimeline(offset)
}

async function copyCode(code: string): Promise<void> {
  const current = generation
  let message: string
  try {
    await navigator.clipboard.writeText(code)
    message = '已复制技术码。'
  } catch {
    message = '无法使用剪贴板，请选择技术码后手动复制。'
  }
  if (current === generation) clipboardStatus.value = message
}

watch(
  () =>
    [
      props.scope,
      props.queryString,
      props.leaseId,
      props.user.id,
      props.user.role,
    ] as const,
  () => {
    generation += 1
    loading.value = false
    leasePage.value = null
    timelinePage.value = null
    clipboardStatus.value = ''
    filterError.value = ''
    if (props.leaseId) void loadTimeline()
    else {
      readFilters(new URLSearchParams(props.queryString))
      void loadLeasePage()
    }
  },
  { immediate: true },
)
onBeforeUnmount(() => {
  generation += 1
  optionsLoadedFor = ''
})
</script>

<template>
  <section
    v-if="leaseId"
    data-testid="lease-audit-timeline"
    aria-labelledby="lease-audit-title"
  >
    <div class="section-heading">
      <h2 id="lease-audit-title">租约详情</h2>
      <button
        class="secondary-button"
        type="button"
        data-testid="lease-audit-return"
        @click="emit('back')"
      >
        {{ returnLabel }}
      </button>
    </div>
    <StatePanel
      v-if="error"
      title="租约详情读取失败"
      severity="error"
      :heading-level="3"
      :message="error"
      action-label="重试"
      @retry="loadTimeline(timelinePage?.offset)"
    />
    <StatePanel v-else-if="loading && !timelinePage" loading :heading-level="3" title="正在读取租约详情" />
    <template v-else-if="timelinePage">
      <dl class="compact-details lease-summary">
        <div>
          <dt>租约编号</dt>
          <dd>{{ timelinePage.lease.lease_id }}</dd>
        </div>
        <div>
          <dt>医院 / 环境</dt>
          <dd>
            {{ timelinePage.lease.hospital_name }} /
            {{ timelinePage.lease.remote_environment_name }}
          </dd>
        </div>
        <div>
          <dt>工作空间资产</dt>
          <dd>{{ assetLabel(timelinePage.lease) }}</dd>
        </div>
        <div>
          <dt>使用人</dt>
          <dd>{{ timelinePage.lease.user_name }}</dd>
        </div>
        <div>
          <dt>租约状态</dt>
          <dd>
            {{ statusLabels[timelinePage.lease.status] ?? '状态待确认'
            }}<span
              v-if="timelinePage.lease.consistency === 'ORPHAN_ACTIVE_SESSION'"
            >
              · 仍有连接待处置</span>
          </dd>
        </div>
        <div>
          <dt>开始时间</dt>
          <dd>{{ formatDate(timelinePage.lease.started_at) }}</dd>
        </div>
        <div>
          <dt>预计结束</dt>
          <dd>{{ formatDate(timelinePage.lease.expected_end_at) }}</dd>
        </div>
        <div>
          <dt>释放时间</dt>
          <dd>{{ formatDate(timelinePage.lease.released_at) }}</dd>
        </div>
      </dl>
      <h3>租约时间线</h3>
      <StatePanel
        v-if="!timelinePage.items.length"
        title="暂无事件记录"
        :heading-level="4"
        :message="timelinePage.offset > 0 ? '当前页没有事件，请返回上一页。' : '当前租约没有可关联的事件记录。'"
      />
      <ol
        v-else
        class="lease-audit-events"
        data-testid="lease-audit-events"
        :aria-busy="loading"
      >
        <li
          v-for="event in timelinePage.items"
          :key="event.key"
          data-testid="lease-audit-event"
        >
          <time :datetime="event.occurred_at">{{
            formatDate(event.occurred_at)
          }}</time>
          <div class="event-label">
            <span class="muted">{{
              eventCategories[event.category] ?? '其他事件'
            }}</span>
            <strong>{{
              Object.hasOwn(eventActions, event.action)
                ? eventActions[event.action]
                : '租约相关事件'
            }}</strong>
            <span
              class="status-pill"
              :class="
                event.outcome === 'SUCCESS'
                  ? 'audit-success'
                  : ['FAILURE', 'DENIED'].includes(event.outcome)
                    ? 'audit-failure'
                    : ''
              "
            >{{ outcomes[event.outcome] ?? '结果待确认' }}</span>
          </div>
          <p
            v-if="event.actor_name || event.subject_name || event.direction"
            class="event-metadata"
          >
            <span v-if="event.actor_name">操作者 {{ event.actor_name }}</span>
            <span v-if="event.subject_name">相关对象 {{ event.subject_name }}</span>
            <span v-if="event.direction">{{
              event.direction === 'UPLOAD' ? '上传' : '下载'
            }}</span>
            <span v-if="event.byte_count !== null">{{ event.byte_count.toLocaleString('zh-CN') }} 字节</span>
          </p>
          <details>
            <summary>技术详情</summary>
            <p class="event-metadata">
              <code>{{ event.action }}</code>
              <code v-if="event.reason_code">{{ event.reason_code }}</code>
            </p>
            <button
              type="button"
              class="secondary-button"
              @click="
                copyCode(
                  event.reason_code
                    ? `${event.action} / ${event.reason_code}`
                    : event.action,
                )
              "
            >
              复制技术码
            </button>
          </details>
        </li>
      </ol>
      <p v-if="clipboardStatus" role="status" class="muted">
        {{ clipboardStatus }}
      </p>
      <AccessPagination
        show-page-number
        recover-stale-page
        label="租约事件分页"
        :offset="timelinePage.offset"
        :limit="pageSize"
        :total="timelinePage.total"
        :disabled="loading"
        @update:offset="changeTimelinePage"
      />
    </template>
  </section>
  <section
    v-else
    data-testid="lease-audit-list"
    aria-labelledby="lease-audit-list-title"
  >
    <div class="section-heading">
      <h2 id="lease-audit-list-title">
        {{ scope === 'current' ? '在线工作空间' : '历史租约' }}
      </h2>
      <button
        class="secondary-button"
        type="button"
        :disabled="loading"
        @click="loadLeasePage()"
      >
        刷新
      </button>
    </div>
    <form
      class="toolbar dashboard-filters"
      data-testid="lease-audit-filters"
      @submit.prevent="submitFilters"
    >
      <label class="control-field">
        使用人
        <select v-model="filters.user_id">
          <option value="">全部用户</option>
          <option
            v-if="
              filters.user_id &&
                !users.some((item) => item.id === filters.user_id)
            "
            :value="filters.user_id"
          >
            所选用户
          </option>
          <option v-for="item in users" :key="item.id" :value="item.id">
            {{ item.name }}（{{ item.username }}）
          </option>
        </select>
      </label>
      <label class="control-field">
        医院
        <input
          v-model="filters.hospital_name"
          list="audit-lease-hospitals"
          placeholder="输入医院名称、关键词或医院 ID"
          maxlength="255"
        >
        <datalist id="audit-lease-hospitals">
          <option v-for="item in hospitals" :key="item.id" :value="item.name" />
        </datalist>
      </label>
      <label class="control-field">环境 ID<input v-model="filters.remote_environment_id" maxlength="64"></label>
      <label class="control-field">资产 ID<input v-model="filters.workspace_instance_id" maxlength="64"></label>
      <label class="control-field">
        租约状态
        <select v-model="filters.status">
          <option value="">全部状态</option>
          <option v-for="(label, key) in statusLabels" :key="key" :value="key">
            {{ label }}
          </option>
        </select>
      </label>
      <label class="control-field">开始时间从<input v-model="filters.started_from" type="datetime-local"></label>
      <label class="control-field">开始时间至<input v-model="filters.started_to" type="datetime-local"></label>
      <div class="form-actions filter-actions">
        <button
          class="secondary-button"
          type="button"
          :disabled="loading"
          @click="resetFilters"
        >
          清空筛选
        </button>
        <button class="primary-button" type="submit" :disabled="loading">
          查询
        </button>
      </div>
    </form>
    <p v-if="filterError" class="form-error" role="alert">{{ filterError }}</p>
    <StatePanel
      v-if="error"
      title="会话记录读取失败"
      severity="error"
      :heading-level="3"
      :message="error"
      action-label="重试"
      @retry="loadLeasePage()"
    />
    <StatePanel v-else-if="loading && !leasePage" loading :heading-level="3" title="正在查询会话记录" />
    <template v-else-if="leasePage">
      <StatePanel
        v-if="!leasePage.items.length"
        title="暂无会话记录"
        message="当前筛选条件没有匹配结果。"
        :heading-level="3"
        :action-label="hasAppliedFilters ? '清空筛选' : undefined"
        :action-disabled="loading"
        @retry="resetFilters"
      />
      <div v-else class="table-wrap lease-audit-table" :aria-busy="loading">
        <table class="responsive-table" role="table" aria-label="会话记录">
          <thead>
            <tr>
              <th scope="col">使用人</th>
              <th scope="col">医院 / 环境</th>
              <th scope="col">工作空间资产</th>
              <th scope="col" class="table-numeric">开始时间</th>
              <th scope="col">租约状态</th>
              <th scope="col">操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="lease in leasePage.items" :key="lease.lease_id">
              <td data-label="使用人">{{ lease.user_name }}</td>
              <td data-label="医院 / 环境">
                {{ lease.hospital_name }} / {{ lease.remote_environment_name }}
              </td>
              <td data-label="工作空间资产">{{ assetLabel(lease) }}</td>
              <td class="table-numeric" data-label="开始时间">{{ formatDate(lease.started_at) }}</td>
              <td data-label="租约状态">
                {{ statusLabels[lease.status] ?? '状态待确认'
                }}<small
                  v-if="lease.consistency === 'ORPHAN_ACTIVE_SESSION'"
                  class="note"
                >仍有连接待处置</small>
              </td>
              <td data-label="操作">
                <button
                  class="ghost-button compact-button"
                  type="button"
                  data-testid="open-lease-audit-timeline"
                  @click="emit('open', lease.lease_id)"
                >
                  查看租约详情
                </button>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <AccessPagination
        always
        show-page-number
        recover-stale-page
        label="会话记录分页"
        :offset="leasePage.offset"
        :limit="pageSize"
        :total="leasePage.total"
        :disabled="loading"
        @update:offset="changeLeasePage"
      />
    </template>
  </section>
</template>

<style scoped>
@media (width > 640px) {
  .lease-audit-table table {
    table-layout: fixed;
    min-width: 580px;
  }
  .lease-audit-table th:last-child {
    width: 136px;
  }
}
.lease-audit-table :is(th, td) {
  white-space: normal;
  overflow-wrap: anywhere;
}
.lease-summary dd,
.lease-audit-events code {
  overflow-wrap: anywhere;
}
.lease-audit-events {
  display: grid;
  gap: 8px;
  list-style: none;
  padding: 0;
}
.lease-audit-events li {
  border-left: 3px solid var(--fe-border);
  padding: 8px 12px;
  background: var(--fe-surface-soft);
}
.event-label,
.event-metadata {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px 14px;
  margin-block: 6px;
}
</style>
