<script setup lang="ts">
import { computed, onBeforeUnmount, reactive, ref, watch } from 'vue'

import type {
  AdminFileTransferAuditPage,
  AdminFileTransferAuditQuery,
  AdminFileTransferDirection,
  AdminFileTransferStatus,
  AdminPlatformApi,
} from '@/api/admin'
import { safeErrorMessage, type CurrentUser } from '@/api/platform'
import { formatApiDateTime } from '@/dateTime'

import StatePanel from './StatePanel.vue'

const props = defineProps<{
  api: Pick<AdminPlatformApi, 'listAdminFileTransferAudit'>
  user: CurrentUser
  queryString: string
}>()
const emit = defineEmits<{
  open: [leaseId: string]
  search: [params: URLSearchParams]
}>()

const pageSize = 20
const maxOffset = 100_000
const nameLimit = 120
const uuidPattern = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i
const directions: Record<AdminFileTransferDirection, string> = {
  UPLOAD: '上传',
  DOWNLOAD: '下载',
}
const statuses: Record<AdminFileTransferStatus, string> = {
  STARTED: '进行中',
  COMPLETED: '已完成',
  FAILED: '失败',
  CANCELLED: '已取消',
}

const filters = reactive({
  hospital_name: '',
  operator_name: '',
  direction: '',
  status: '',
  lease_id: '',
  started_from: '',
  started_to: '',
})
const page = ref<AdminFileTransferAuditPage | null>(null)
const loading = ref(false)
const error = ref('')
const filterError = ref('')
const canView = computed(
  () =>
    props.user.role === 'ADMIN' &&
    props.user.status === 'ACTIVE' &&
    !props.user.password_change_required,
)
const byteFormat = new Intl.NumberFormat('zh-CN')
let generation = 0

function localDateTime(value: string): string {
  if (!value) return ''
  const date = new Date(value)
  if (!Number.isFinite(date.getTime())) return ''
  return new Date(date.getTime() - date.getTimezoneOffset() * 60_000)
    .toISOString()
    .slice(0, 16)
}

function readQuery(
  params: URLSearchParams,
): AdminFileTransferAuditQuery | null {
  const hospitalName = params.get('hospital_name')?.trim() || undefined
  const operatorName = params.get('operator_name')?.trim() || undefined
  if (
    (hospitalName?.length ?? 0) > nameLimit ||
    (operatorName?.length ?? 0) > nameLimit
  ) {
    filterError.value = '医院和发起人的查询条件最多各 120 个字符。'
    return null
  }

  const leaseId = params.get('lease_id')?.trim() || undefined
  if (leaseId && !uuidPattern.test(leaseId)) {
    filterError.value = '请输入有效的租约编号。'
    return null
  }

  const startValue = params.get('started_from')
  const endValue = params.get('started_to')
  const start = startValue ? new Date(startValue) : null
  const end = endValue ? new Date(endValue) : null
  if (
    (start && !Number.isFinite(start.getTime())) ||
    (end && !Number.isFinite(end.getTime()))
  ) {
    filterError.value = '请输入有效的开始和结束时间。'
    return null
  }
  if (start && end && start.getTime() >= end.getTime()) {
    filterError.value = '结束时间须晚于开始时间。'
    return null
  }

  const direction = params.get('direction') || undefined
  const status = params.get('status') || undefined
  if (
    (direction && !Object.hasOwn(directions, direction)) ||
    (status && !Object.hasOwn(statuses, status))
  ) {
    filterError.value = '请选择有效的方向和状态。'
    return null
  }

  const offset = Number(params.get('offset') ?? 0)
  return {
    hospital_name: hospitalName,
    operator_name: operatorName,
    direction: direction as AdminFileTransferDirection | undefined,
    status: status as AdminFileTransferStatus | undefined,
    lease_id: leaseId,
    started_from: start?.toISOString(),
    started_to: end?.toISOString(),
    offset:
      Number.isSafeInteger(offset) && offset >= 0 && offset <= maxOffset
        ? offset
        : 0,
    limit: pageSize,
  }
}

function readFilters(params: URLSearchParams): void {
  for (const key of Object.keys(filters) as (keyof typeof filters)[]) {
    filters[key] = params.get(key) ?? ''
  }
  filters.started_from = localDateTime(filters.started_from)
  filters.started_to = localDateTime(filters.started_to)
}

async function load(): Promise<void> {
  const current = ++generation
  page.value = null
  error.value = ''
  filterError.value = ''
  loading.value = false
  if (!canView.value) return

  const queryString = props.queryString
  const query = readQuery(new URLSearchParams(queryString))
  if (!query) {
    error.value = filterError.value
    filterError.value = ''
    return
  }
  const api = props.api
  const userId = props.user.id
  if (!api.listAdminFileTransferAudit) {
    error.value = '文件传输审计暂不可用。'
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
    const data = await api.listAdminFileTransferAudit(query)
    if (isCurrent()) page.value = data
  } catch (cause) {
    if (isCurrent())
      error.value = safeErrorMessage(cause, '文件传输审计读取失败，请重试。')
  } finally {
    if (isCurrent()) loading.value = false
  }
}

function submitFilters(): void {
  filterError.value = ''
  const params = new URLSearchParams({ view: 'files' })
  for (const [key, value] of Object.entries(filters)) {
    if (value.trim()) params.set(key, value.trim())
  }
  const query = readQuery(params)
  if (!query) return
  if (query.started_from) params.set('started_from', query.started_from)
  if (query.started_to) params.set('started_to', query.started_to)
  submitSearch(params)
}

function submitSearch(params: URLSearchParams): void {
  if (params.toString() === props.queryString) {
    readFilters(params)
    void load()
  } else {
    emit('search', params)
  }
}

function clearFilters(): void {
  submitSearch(new URLSearchParams({ view: 'files' }))
}

function changePage(step: number): void {
  if (!page.value || loading.value) return
  const lastOffset = Math.floor(Math.max(0, page.value.total - 1) / page.value.limit) * page.value.limit
  const nextOffset = Math.max(0, page.value.offset + step * page.value.limit)
  const offset = step < 0 ? Math.min(nextOffset, lastOffset) : nextOffset
  if (
    offset === page.value.offset ||
    (step > 0 && offset >= page.value.total) ||
    offset > maxOffset
  )
    return
  const params = new URLSearchParams(props.queryString)
  if (offset) params.set('offset', String(offset))
  else params.delete('offset')
  emit('search', params)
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
    data-testid="file-transfer-audit"
    aria-labelledby="file-transfer-audit-title"
  >
    <div class="section-heading">
      <h2 id="file-transfer-audit-title">文件传输</h2>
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
      <label class="control-field">医院<input
        v-model="filters.hospital_name"
        maxlength="120"
        data-testid="file-transfer-audit-hospital"
      ></label>
      <label class="control-field">发起人<input
        v-model="filters.operator_name"
        maxlength="120"
        data-testid="file-transfer-audit-operator"
      ></label>
      <label class="control-field">
        方向
        <select
          v-model="filters.direction"
          data-testid="file-transfer-audit-direction"
        >
          <option value="">全部</option>
          <option
            v-for="(label, value) in directions"
            :key="value"
            :value="value"
          >
            {{ label }}
          </option>
        </select>
      </label>
      <label class="control-field">
        状态
        <select
          v-model="filters.status"
          data-testid="file-transfer-audit-status"
        >
          <option value="">全部</option>
          <option
            v-for="(label, value) in statuses"
            :key="value"
            :value="value"
          >
            {{ label }}
          </option>
        </select>
      </label>
      <label class="control-field">开始时间<input
        v-model="filters.started_from"
        type="datetime-local"
        data-testid="file-transfer-audit-started-from"
      ></label>
      <label class="control-field">结束时间<input
        v-model="filters.started_to"
        type="datetime-local"
        data-testid="file-transfer-audit-started-to"
      ></label>
      <label class="control-field">租约编号<input
        v-model="filters.lease_id"
        maxlength="36"
        data-testid="file-transfer-audit-lease-id"
      ></label>
      <div class="form-actions filter-actions">
        <button
          type="button"
          class="secondary-button"
          data-testid="file-transfer-audit-clear"
          @click="clearFilters"
        >
          清空筛选
        </button>
        <button
          type="submit"
          class="primary-button"
          data-testid="file-transfer-audit-search"
        >
          查询
        </button>
      </div>
    </form>
    <p v-if="filterError" class="form-error" role="alert">{{ filterError }}</p>
    <StatePanel v-if="loading" title="正在查询文件传输记录" />
    <StatePanel
      v-else-if="error"
      title="文件传输查询失败"
      :message="error"
      action-label="重试"
      @retry="load"
    />
    <template v-else-if="page">
      <StatePanel
        v-if="!page.items.length"
        :title="page.total ? '当前页没有文件传输记录' : '暂无文件传输记录'"
        :message="page.total ? '记录范围已变化，请返回上一页。' : '当前筛选条件没有匹配结果。'"
      />
      <div
        v-else
        class="table-wrap transfer-audit-table"
        tabindex="0"
        role="region"
        aria-label="文件传输记录"
      >
        <table>
          <thead>
            <tr>
              <th scope="col">时间</th>
              <th scope="col">医院 / 环境（当前名称）</th>
              <th scope="col">发起人</th>
              <th scope="col">方向 / 字节数</th>
              <th scope="col">状态 / 原因</th>
              <th scope="col">租约</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="item in page.items" :key="item.id">
              <td>
                <span>{{ formatApiDateTime(item.started_at) }}</span>
                <small v-if="item.finished_at" class="status-code">结束 {{ formatApiDateTime(item.finished_at) }}</small>
              </td>
              <td>{{ item.hospital_name }} / {{ item.environment_name }}</td>
              <td>{{ item.operator_name || '未记录' }}</td>
              <td>
                <span>{{ directions[item.direction] }}</span>
                <small class="status-code">{{ byteFormat.format(item.byte_count) }} 字节</small>
              </td>
              <td>
                <span
                  :class="[
                    'status-pill',
                    item.status === 'FAILED'
                      ? 'audit-failure'
                      : item.status === 'COMPLETED'
                        ? 'audit-success'
                        : '',
                  ]"
                >{{ statuses[item.status] }}</span>
                <small v-if="item.reason_code" class="status-code">{{
                  item.reason_code
                }}</small>
                <small
                  v-else-if="
                    item.status === 'FAILED' || item.status === 'CANCELLED'
                  "
                  class="status-code"
                >原因未记录</small>
              </td>
              <td>
                <button
                  type="button"
                  class="secondary-button"
                  data-testid="file-transfer-audit-lease"
                  :data-lease-id="item.lease_id"
                  @click="emit('open', item.lease_id)"
                >
                  查看租约详情
                </button>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <nav class="pagination" aria-label="文件传输记录分页">
        <span>共 {{ page.total }} 条{{
          page.items.length
            ? `，第 ${Math.floor(page.offset / page.limit) + 1} 页`
            : ''
        }}</span>
        <div>
          <button
            type="button"
            class="secondary-button"
            data-testid="file-transfer-audit-prev"
            :disabled="page.offset === 0"
            @click="changePage(-1)"
          >
            上一页
          </button>
          <button
            type="button"
            class="secondary-button"
            data-testid="file-transfer-audit-next"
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
.transfer-audit-table table {
  table-layout: fixed;
  min-width: 680px;
}
.transfer-audit-table :is(th, td) {
  white-space: normal;
  overflow-wrap: anywhere;
  vertical-align: top;
}
.transfer-audit-table th:first-child {
  width: 150px;
}
.transfer-audit-table th:last-child {
  width: 110px;
}
</style>
