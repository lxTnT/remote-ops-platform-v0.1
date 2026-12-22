<script setup lang="ts">
import { computed, onBeforeUnmount, reactive, ref, watch } from 'vue'

import type {
  AdminPlatformApi,
  CollaborationAuditPage,
  CollaborationAuditQuery,
  CollaborationAuditStatus,
} from '@/api/admin'
import { safeErrorMessage, type CurrentUser } from '@/api/platform'
import { formatApiDateTime, localCalendarRange } from '@/dateTime'
import AccessPagination from './AccessPagination.vue'
import StatePanel from './StatePanel.vue'

const props = defineProps<{
  api: Pick<AdminPlatformApi, 'listCollaborationAudit'>
  user: CurrentUser
  queryString: string
}>()
const emit = defineEmits<{
  open: [leaseId: string]
  search: [params: URLSearchParams]
}>()

const fields = {
  owner: ['发起人', '姓名或登录账号'],
  guest: ['协作者', '姓名或登录账号'],
  hospital_name: ['医院', '医院名称或编号'],
  environment_name: ['环境', '环境名称'],
  asset: ['实际分配资产', 'VM 编号或资产名称'],
} as const
const statuses: Record<CollaborationAuditStatus, string> = {
  invited: '待接受',
  declined: '已拒绝',
  expired: '邀请已过期',
  preparing: '准备中',
  active: '协作已启用',
  switching: '切换中',
  left: '协作者已离开',
  stopping: '结束中',
  closed: '已结束',
  unknown: '待确认',
}
const reasons: Record<string, string> = {
  declined: '受邀人拒绝',
  invitation_expired: '邀请已过期',
  prepare_rejected: '协作准备被拒绝',
  guest_left: '协作者主动退出',
  guest_removed: '管理员移除协作者',
  guest_invalidated: '协作者身份失效',
  owner_absent: '发起人离线超时',
  owner_ended: '发起人请求结束',
  lease_expired: '租约到期',
  forced_release: '管理员回收租约',
  lease_release: '释放租约',
  access_revoked: '医院访问授权失效',
}
const filters = reactive({
  owner: '', guest: '', hospital_name: '', environment_name: '', asset: '',
  status: '', invited_from: '', invited_to: '',
})
const canView = computed(() => props.user.role === 'ADMIN' &&
  props.user.status === 'ACTIVE' && !props.user.password_change_required)
const loading = ref(false)
const page = ref<CollaborationAuditPage>()
const filterError = ref('')
const error = ref('')
let generation = 0

function readQuery(params: URLSearchParams): CollaborationAuditQuery | string {
  const offset = Number(params.get('offset') ?? '0')
  const status = params.get('status') || undefined
  if (status && !Object.hasOwn(statuses, status)) return '请选择有效的协作状态。'
  const range = localCalendarRange(params.get('invited_from') || '', params.get('invited_to') || '')
  if (!range) return '请输入有效的邀请日期范围，结束日期不能早于开始日期。'
  const query: CollaborationAuditQuery = {
    offset: Number.isSafeInteger(offset) && offset >= 0 && offset <= 100_000 ? offset : 0,
    limit: 20,
    status: status as CollaborationAuditStatus | undefined,
    invited_from: range.endedAtFrom,
    invited_to: range.endedAtBefore,
  }
  for (const key of Object.keys(fields) as (keyof typeof fields)[]) {
    const text = params.get(key)?.trim()
    if (text && text.length > 255) return `${fields[key][0]}最多可输入 255 个字符。`
    if (text) query[key] = text
  }
  return query
}

async function load() {
  const request = ++generation
  page.value = undefined
  error.value = ''
  filterError.value = ''
  loading.value = false
  if (!canView.value) return
  const params = new URLSearchParams(props.queryString)
  for (const key of Object.keys(filters) as (keyof typeof filters)[]) {
    filters[key] = params.get(key) ?? ''
  }
  const query = readQuery(params)
  if (typeof query === 'string') {
    filterError.value = query
    return
  }
  if (!props.api.listCollaborationAudit) {
    error.value = '协作记录暂不可用。'
    return
  }
  loading.value = true
  try {
    const result = await props.api.listCollaborationAudit(query)
    if (request === generation) page.value = result
  } catch (cause) {
    if (request === generation) error.value = safeErrorMessage(cause, '请稍后重试。')
  } finally {
    if (request === generation) loading.value = false
  }
}

function search(clear = false) {
  const params = new URLSearchParams({ view: 'collaborations' })
  if (!clear) {
    for (const [name, value] of Object.entries(filters)) {
      if (value.trim()) params.set(name, value.trim())
    }
  }
  const query = readQuery(params)
  if (typeof query === 'string') {
    filterError.value = query
    return
  }
  if (params.toString() === props.queryString) void load()
  else emit('search', params)
}

function changePage(offset: number) {
  const params = new URLSearchParams(props.queryString)
  if (offset) params.set('offset', String(offset))
  else params.delete('offset')
  emit('search', params)
}

watch(() => [props.api, props.user.id, canView.value, props.queryString], load,
  { immediate: true, flush: 'sync' })
onBeforeUnmount(() => { generation++ })
</script>

<template>
  <section v-if="canView" aria-labelledby="collaboration-audit-title" data-testid="collaboration-audit">
    <div class="section-heading">
      <h2 id="collaboration-audit-title">协作记录</h2>
      <button type="button" class="secondary-button" :disabled="loading" @click="load">刷新</button>
    </div>
    <form class="toolbar dashboard-filters" @submit.prevent="search()">
      <label v-for="([label, hint], key) in fields" :key="key" class="control-field">
        {{ label }}
        <input v-model="filters[key]" :name="key" maxlength="255" :placeholder="hint">
      </label>
      <label class="control-field">协作状态
        <select v-model="filters.status" name="status">
          <option value="">全部状态</option>
          <option v-for="(label, key) in statuses" :key="key" :value="key">{{ label }}</option>
        </select>
      </label>
      <label class="control-field">邀请日期从
        <input v-model="filters.invited_from" name="invited_from" type="date">
      </label>
      <label class="control-field">邀请日期至
        <input v-model="filters.invited_to" name="invited_to" type="date">
      </label>
      <div class="form-actions filter-actions">
        <button class="secondary-button" type="button" @click="search(true)">清空筛选</button>
        <button class="primary-button" type="submit">查询</button>
      </div>
    </form>
    <p v-if="filterError" role="alert" class="form-error">{{ filterError }}</p>
    <StatePanel v-if="loading" loading title="正在查询协作记录" :heading-level="3" />
    <StatePanel
      v-else-if="error"
      title="协作记录查询失败"
      variant="error"
      :heading-level="3"
      :message="error"
      action-label="重试"
      @retry="load"
    />
    <template v-else-if="page">
      <StatePanel
        v-if="!page.items.length"
        :title="page.total ? '当前页没有协作记录' : '暂无协作记录'"
        :message="page.total ? '请返回上一页。' : '没有符合当前筛选条件的协作邀请。'"
        :heading-level="3"
      />
      <template v-else>
        <p class="muted">每条记录对应一次邀请。接受邀请或协作就绪不代表协作者已进入桌面。</p>
        <div class="table-wrap">
          <table class="responsive-table" aria-label="协作记录列表">
            <thead>
              <tr>
                <th scope="col">发起人 / 协作者</th>
                <th scope="col">医院 / 环境（当前名称）</th>
                <th scope="col">实际分配资产</th>
                <th scope="col">邀请与接入</th>
                <th scope="col">状态与结束原因</th>
                <th scope="col">原租约</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="item in page.items" :key="item.id">
                <td data-label="参与人">
                  {{ item.owner_name || '未记录' }}
                  <small>协作者 {{ item.guest_name || '未记录' }}</small>
                </td>
                <td data-label="医院 / 环境">
                  {{ item.hospital_name || '未记录' }}
                  <small>{{ item.environment_name || '未记录' }}</small>
                </td>
                <td data-label="实际分配资产">
                  <template v-if="item.vm_id != null">
                    VM {{ item.vm_id }}
                    <small v-if="item.vm_name">{{ item.vm_name }}</small>
                  </template>
                  <template v-else>原目标未记录</template>
                </td>
                <td data-label="邀请与接入">
                  邀请 {{ formatApiDateTime(item.invited_at) }}
                  <small v-if="item.accepted_at">接受 {{ formatApiDateTime(item.accepted_at) }}</small>
                  <small v-if="item.activated_at">就绪 {{ formatApiDateTime(item.activated_at) }}</small>
                  <small>首次接入 {{ item.joined_at ? formatApiDateTime(item.joined_at) : '未记录' }}</small>
                </td>
                <td data-label="状态与结束原因">
                  <span class="status-pill">{{ statuses[item.status] ?? '待确认' }}</span>
                  <small v-if="item.ended_at">结束 {{ formatApiDateTime(item.ended_at) }}</small>
                  <small v-else-if="['closed', 'declined', 'left', 'expired'].includes(item.status)">结束时间未记录</small>
                  <small v-if="item.reason && Object.hasOwn(reasons, item.reason)">{{ reasons[item.reason] }}</small>
                  <small v-else-if="['closed', 'declined', 'left', 'expired'].includes(item.status)">结束原因未记录</small>
                </td>
                <td data-label="原租约">
                  <button
                    type="button"
                    class="ghost-button compact-button"
                    data-testid="collaboration-lease"
                    @click="emit('open', item.lease_id)"
                  >
                    查看时间线
                  </button>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </template>
      <AccessPagination
        always
        recover-stale-page
        show-page-number
        label="协作记录分页"
        :offset="page.offset"
        :limit="page.limit"
        :total="page.total"
        :disabled="loading"
        @update:offset="changePage"
      />
    </template>
  </section>
</template>

<style scoped>
td { overflow-wrap: anywhere; }
td small { display: block; margin-top: 0.3rem; color: var(--fe-text-secondary); }
</style>
