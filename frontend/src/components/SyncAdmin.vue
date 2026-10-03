<script setup lang="ts">
/* eslint-disable vue/html-indent, vue/html-closing-bracket-newline */
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'

import {
  type ApiCollection,
  type CurrentUser,
  type ApiFreshness,
  type PlatformApi,
  type SyncError,
  type SyncRun,
  isPermissionError,
  safeErrorMessage,
} from '@/api/platform'
import { formatApiDateTime, freshnessAgeMs } from '@/dateTime'
import { createBoundedPolling } from '@/freshnessPolling'

import PveRefreshStatus from './PveRefreshStatus.vue'
import StatePanel from './StatePanel.vue'

const props = defineProps<{
  api: PlatformApi
  user: CurrentUser
}>()

const runs = ref<SyncRun[]>([])
const errors = ref<SyncError[]>([])
const runOffset = ref(0)
const runPageSize = 20
const hasNextRuns = ref(false)
const runPageLoading = ref(false)
const runPageError = ref('')
const runRetryOffset = ref(0)
const errorOffset = ref(0)
const errorPageSize = 8
const hasNextErrors = ref(false)
const errorPageLoading = ref(false)
const errorPageError = ref('')
const errorRetryOffset = ref(0)
const state = ref<'loading' | 'ready' | 'error' | 'forbidden'>('loading')
const errorMessage = ref('')
const refreshing = ref(false)
const requestInFlight = ref(false)
const freshness = ref<ApiFreshness | null>(null)
const freshnessReceivedAt = ref<number | null>(null)
let viewRevision = 0

function applyRunFreshness(result: ApiCollection<SyncRun>): void {
  freshness.value = result.freshness ?? result[0]?.freshness ?? null
  freshnessReceivedAt.value = freshness.value ? Date.now() : null
}

function withoutLegacyRegionErrors(items: SyncError[]): SyncError[] {
  return items.filter((item) => {
    const fieldName = item.field_name?.trim().toLowerCase()
    return fieldName !== 'region' && !item.error_code.startsWith('REGION_')
  })
}

const statusLabels: Record<SyncRun['status'], string> = {
  RUNNING: '运行中',
  SUCCEEDED: '成功',
  PARTIAL: '部分成功',
  SOURCE_UNAVAILABLE: '源不可用',
  FAILED: '失败',
}

const syncErrorLabels: Record<string, string> = {
  HOSPITAL_NAME_REQUIRED: '医院名称缺失',
  HOSPITAL_EXTERNAL_ID_REQUIRED: '医院业务标识缺失',
  HOSPITAL_DUPLICATE: '医院记录重复',
  FIELD_INVALID: '字段值校验失败',
  SOURCE_RECORD_INVALID: '源记录无效',
}

function syncErrorLabel(errorCode: string | null): string {
  if (!errorCode) return '无'
  return syncErrorLabels[errorCode] ?? '同步记录校验失败'
}

function formatDate(value: string | null): string {
  return value ? formatApiDateTime(value) : '进行中'
}

async function load(source: 'manual' | 'auto' = 'manual'): Promise<boolean> {
  if (props.user.role !== 'ADMIN') {
    state.value = 'forbidden'
    return false
  }
  if (requestInFlight.value) return false
  const requestRevision = viewRevision
  requestInFlight.value = true
  const hasVisibleData = runs.value.length > 0 || errors.value.length > 0
  if (!hasVisibleData) state.value = 'loading'
  else refreshing.value = true
  errorMessage.value = ''
  try {
    if (source === 'manual') {
      runOffset.value = 0
      errorOffset.value = 0
    }
    runPageError.value = ''
    errorPageError.value = ''
    const [runResult, errorResult] = await Promise.all([
      props.api.listSyncRuns(runOffset.value, runPageSize),
      props.api.listSyncErrors(undefined, errorOffset.value, errorPageSize),
    ])
    if (requestRevision !== viewRevision) return false
    runs.value = runResult
    hasNextRuns.value = runResult.length === runPageSize
    errors.value = withoutLegacyRegionErrors(errorResult)
    hasNextErrors.value = errorResult.length === errorPageSize
    applyRunFreshness(runResult)
    state.value = 'ready'
    return true
  } catch (error) {
    const message = safeErrorMessage(error, '同步状态加载失败')
    if (!hasVisibleData) {
      state.value = isPermissionError(error) ? 'forbidden' : 'error'
      errorMessage.value = message
    } else {
      errorMessage.value = message
    }
    return false
  } finally {
    refreshing.value = false
    requestInFlight.value = false
    polling.reschedule()
  }
}

const hasActiveSync = computed(() =>
  runs.value.some((run) => run.status === 'RUNNING'),
)

const polling = createBoundedPolling({
  isActive: () =>
    hasActiveSync.value &&
    !requestInFlight.value &&
    !runPageLoading.value &&
    !errorPageLoading.value,
  intervalMs: () => 5_000,
  refresh: async () => load('auto'),
})

const freshnessIsStale = computed(() => {
  if (polling.stale.value) return true
  const age = freshnessAgeMs(freshness.value, freshnessReceivedAt.value)
  return Boolean(age !== null && age > 10_000)
})

async function changeRunPage(delta: number) {
  if (requestInFlight.value || runPageLoading.value) return
  const nextOffset = Math.max(0, runOffset.value + delta * runPageSize)
  requestInFlight.value = true
  viewRevision += 1
  runRetryOffset.value = nextOffset
  runPageLoading.value = true
  runPageError.value = ''
  try {
    const result = await props.api.listSyncRuns(nextOffset, runPageSize)
    applyRunFreshness(result)
    if (result.length === 0) {
      hasNextRuns.value = false
      runPageError.value = '已到同步批次最后一页，当前页数据已保留。'
      return
    }
    runs.value = result
    runOffset.value = nextOffset
    hasNextRuns.value = result.length === runPageSize
  } catch (error) {
    runPageError.value = safeErrorMessage(error, '同步批次加载失败')
  } finally {
    runPageLoading.value = false
    requestInFlight.value = false
    polling.reschedule()
  }
}

function retryRunPage() {
  const delta = runRetryOffset.value >= runOffset.value ? 1 : -1
  void changeRunPage(delta)
}

async function loadErrorPage(requestedOffset: number) {
  if (requestInFlight.value || errorPageLoading.value) return
  errorRetryOffset.value = requestedOffset
  requestInFlight.value = true
  viewRevision += 1
  errorPageLoading.value = true
  errorPageError.value = ''
  try {
    const result = await props.api.listSyncErrors(
      undefined,
      requestedOffset,
      errorPageSize,
    )
    if (requestedOffset > 0 && result.length === 0) {
      hasNextErrors.value = false
      errorPageError.value = '已到失败明细最后一页，当前页数据已保留。'
      return
    }
    errors.value = withoutLegacyRegionErrors(result)
    errorOffset.value = requestedOffset
    hasNextErrors.value = result.length === errorPageSize
  } catch (error) {
    errorPageError.value = safeErrorMessage(error, '失败明细加载失败')
  } finally {
    errorPageLoading.value = false
    requestInFlight.value = false
    polling.reschedule()
  }
}

function changeErrorPage(delta: number) {
  void loadErrorPage(Math.max(0, errorOffset.value + delta * errorPageSize))
}

function retryErrorPage() {
  void loadErrorPage(errorRetryOffset.value)
}

let mounted = false

onMounted(() => {
  mounted = true
  void load().finally(() => {
    if (mounted) polling.start()
  })
})
onBeforeUnmount(() => {
  mounted = false
  polling.stop()
})
</script>

<template>
  <StatePanel
    v-if="user.role !== 'ADMIN'"
    title="无权查看同步状态"
    message="仅管理员可以查看同步批次；同步由受控 sync-worker 执行。"
  />
  <template v-else>
    <section class="content-section" aria-labelledby="sync-title">
      <div class="section-heading">
        <div>
          <p class="eyebrow">管理员</p>
          <h1 id="sync-title">飞书同步状态</h1>
          <p class="muted">
            查看医院主数据同步批次与脱敏失败原因；同步由受控 sync-worker 执行。
          </p>
        </div>
      </div>

      <button
        class="secondary-button"
        type="button"
        :disabled="refreshing || requestInFlight"
        @click="polling.refreshManually"
      >
        {{ refreshing ? '刷新中…' : '刷新状态' }}
      </button>

      <p
        v-if="freshness || freshnessIsStale"
        class="source-state freshness-status"
        data-testid="sync-freshness"
      >
        最近成功刷新：{{
          formatDate(freshness?.last_successful_refresh_at ?? null)
        }}； 服务端数据时间：{{
          formatDate(freshness?.data_updated_at ?? null)
        }}
        <span v-if="freshnessIsStale" class="form-error">
          状态可能陈旧，请点击“刷新状态”重试。
        </span>
      </p>

      <PveRefreshStatus :api="api" :user="user" />

      <StatePanel v-if="state === 'loading'" title="正在加载同步状态" />
      <StatePanel
        v-else-if="state === 'forbidden'"
        title="无权查看同步状态"
        message="仅管理员可以查看同步批次；同步由受控 sync-worker 执行。"
        action-label="重试"
        @retry="load"
      />
      <StatePanel
        v-else-if="state === 'error'"
        title="同步状态加载失败"
        :message="errorMessage"
        action-label="重试"
        @retry="load"
      />
      <template v-else>
        <section class="panel" aria-labelledby="run-list-title">
          <div class="panel-heading">
            <h2 id="run-list-title">最近同步批次</h2>
            <span class="source-state"
              >第 {{ Math.floor(runOffset / runPageSize) + 1 }} 页</span
            >
          </div>
          <div v-if="runPageError" class="notice error-notice" role="alert">
            <span>{{ runPageError }}</span>
            <button
              class="secondary-button"
              type="button"
              :disabled="requestInFlight"
              @click="retryRunPage"
            >
              重试当前页
            </button>
          </div>
          <StatePanel
            v-if="runs.length === 0"
            title="暂无同步记录"
            message="系统尚未记录同步批次。"
          />
          <div v-else class="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>开始时间</th>
                  <th>触发方式</th>
                  <th>状态</th>
                  <th>读取</th>
                  <th>新增/更新</th>
                  <th>停用</th>
                  <th>失败</th>
                  <th>错误码</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="run in runs" :key="run.id">
                  <td>{{ formatDate(run.started_at) }}</td>
                  <td>{{ run.trigger === 'manual' ? '手动' : '定时' }}</td>
                  <td>
                    <span class="status-pill">{{
                      statusLabels[run.status]
                    }}</span>
                  </td>
                  <td>{{ run.records_read }}</td>
                  <td>{{ run.records_created }} / {{ run.records_updated }}</td>
                  <td>{{ run.records_deactivated }}</td>
                  <td>{{ run.records_failed }}</td>
                  <td>
                    <span>{{ syncErrorLabel(run.error_code) }}</span>
                    <small v-if="run.error_code" class="status-code">{{
                      run.error_code
                    }}</small>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
          <nav
            v-if="runs.length > 0"
            class="pagination"
            aria-label="同步批次分页"
          >
            <span>每页 {{ runPageSize }} 条</span>
            <div>
              <button
                class="secondary-button"
                type="button"
                :disabled="
                  runOffset === 0 ||
                  runPageLoading ||
                  requestInFlight ||
                  requestInFlight
                "
                @click="changeRunPage(-1)"
              >
                上一页
              </button>
              <button
                class="secondary-button"
                type="button"
                :disabled="
                  !hasNextRuns ||
                  runPageLoading ||
                  requestInFlight ||
                  requestInFlight
                "
                @click="changeRunPage(1)"
              >
                下一页
              </button>
            </div>
          </nav>
        </section>

        <section class="panel" aria-labelledby="error-list-title">
          <div class="panel-heading">
            <h2 id="error-list-title">最近失败明细</h2>
            <span class="source-state"
              >第 {{ Math.floor(errorOffset / errorPageSize) + 1 }} 页</span
            >
          </div>
          <div v-if="errorPageError" class="notice error-notice" role="alert">
            <span>{{ errorPageError }}</span>
            <button
              class="secondary-button"
              type="button"
              :disabled="requestInFlight"
              @click="retryErrorPage"
            >
              重试当前页
            </button>
          </div>
          <StatePanel
            v-if="errors.length === 0"
            title="暂无失败明细"
            message="最近同步没有记录逐条失败。"
          />
          <ul v-else class="error-list">
            <li v-for="item in errors" :key="item.id" class="error-list-item">
              <strong>{{ syncErrorLabel(item.error_code) }}</strong>
              <small class="status-code">{{ item.error_code }}</small>
              <span>{{ item.message }}</span>
              <span>飞书记录：{{ item.feishu_record_id || '未提供' }}</span>
              <span
                >医院业务标识：{{ item.external_hospital_id || '未提供' }}</span
              >
              <span>字段：{{ item.field_name || '未提供' }}</span>
              <small>{{ formatDate(item.created_at) }}</small>
            </li>
          </ul>
          <nav
            v-if="errors.length > 0 || hasNextErrors || errorOffset > 0"
            class="pagination"
            aria-label="同步错误分页"
          >
            <span>每页 {{ errorPageSize }} 条</span>
            <div>
              <button
                class="secondary-button"
                type="button"
                :disabled="
                  errorOffset === 0 ||
                  errorPageLoading ||
                  requestInFlight ||
                  requestInFlight
                "
                @click="changeErrorPage(-1)"
              >
                上一页
              </button>
              <button
                class="secondary-button"
                type="button"
                :disabled="
                  !hasNextErrors ||
                  errorPageLoading ||
                  requestInFlight ||
                  requestInFlight
                "
                @click="changeErrorPage(1)"
              >
                下一页
              </button>
            </div>
          </nav>
        </section>
      </template>
    </section>
  </template>
</template>
