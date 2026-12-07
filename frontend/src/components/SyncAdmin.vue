<script setup lang="ts">
/* eslint-disable vue/html-indent, vue/html-closing-bracket-newline */
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'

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
import { navigate } from '@/router'

import PveRefreshStatus from './PveRefreshStatus.vue'
import FeishuSchedule from './FeishuSchedule.vue'
import StatePanel from './StatePanel.vue'
import FreshnessBadge from './FreshnessBadge.vue'

const props = defineProps<{
  api: PlatformApi
  user: CurrentUser
  initialRunId?: string
}>()

const runs = ref<SyncRun[]>([])
const schedule = ref<InstanceType<typeof FeishuSchedule> | null>(null)
function refreshPage() {
  void polling.refreshManually()
  void schedule.value?.refresh()
}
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
const targetRunHeading = ref<HTMLHeadingElement | null>(null)
const targetRunId = computed(() => props.initialRunId?.trim().toLowerCase())
const syncRunIdPattern = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/
let viewRevision = 0
let mounted = false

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

function isCurrentView(revision: number): boolean {
  return mounted && revision === viewRevision
}

async function readErrors(runId: string | undefined, pageOffset: number) {
  const result = await props.api.listSyncErrors(runId, pageOffset, errorPageSize)
  if (runId !== undefined && result.some((entry) => entry.sync_run_id !== runId)) {
    throw new Error('同步失败明细与目标批次不一致。')
  }
  return result
}

async function load(source: 'manual' | 'auto' = 'manual'): Promise<boolean> {
  if (props.user.role !== 'ADMIN') {
    state.value = 'forbidden'
    return false
  }
  if (requestInFlight.value) return false
  const requestRevision = viewRevision
  const runId = targetRunId.value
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
    let runResult: ApiCollection<SyncRun>
    let errorResult: SyncError[]
    if (runId !== undefined) {
      if (!syncRunIdPattern.test(runId) || !props.api.getSyncRun) {
        throw new Error('无法确认指定同步批次。')
      }
      const run = await props.api.getSyncRun(runId)
      if (!isCurrentView(requestRevision)) return false
      if (run?.id !== runId) throw new Error('同步结果与目标批次不一致。')
      runResult = [run]
      errorResult = await readErrors(runId, errorOffset.value)
    } else {
      [runResult, errorResult] = await Promise.all([
        props.api.listSyncRuns(runOffset.value, runPageSize),
        readErrors(undefined, errorOffset.value),
      ])
    }
    if (!isCurrentView(requestRevision)) return false
    runs.value = runResult
    hasNextRuns.value = runId === undefined && runResult.length === runPageSize
    errors.value = withoutLegacyRegionErrors(errorResult)
    hasNextErrors.value = errorResult.length === errorPageSize
    applyRunFreshness(runResult)
    state.value = 'ready'
    return true
  } catch (error) {
    if (!isCurrentView(requestRevision)) return false
    const message = runId === undefined
      ? safeErrorMessage(error, '同步状态加载失败')
      : '无法确认指定同步批次，请重试或查看全部批次。'
    if (!hasVisibleData || runId !== undefined) {
      state.value = isPermissionError(error) ? 'forbidden' : 'error'
      errorMessage.value = message
    } else {
      errorMessage.value = message
    }
    return false
  } finally {
    if (isCurrentView(requestRevision)) {
      refreshing.value = false
      requestInFlight.value = false
      polling.reschedule()
    }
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
  if (targetRunId.value !== undefined || requestInFlight.value || runPageLoading.value) return
  const nextOffset = Math.max(0, runOffset.value + delta * runPageSize)
  requestInFlight.value = true
  const requestRevision = ++viewRevision
  runRetryOffset.value = nextOffset
  runPageLoading.value = true
  runPageError.value = ''
  try {
    const result = await props.api.listSyncRuns(nextOffset, runPageSize)
    if (!isCurrentView(requestRevision)) return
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
    if (isCurrentView(requestRevision)) {
      runPageError.value = safeErrorMessage(error, '同步批次加载失败')
    }
  } finally {
    if (isCurrentView(requestRevision)) {
      runPageLoading.value = false
      requestInFlight.value = false
      polling.reschedule()
    }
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
  const requestRevision = ++viewRevision
  const runId = targetRunId.value
  errorPageLoading.value = true
  errorPageError.value = ''
  try {
    const result = await readErrors(runId, requestedOffset)
    if (!isCurrentView(requestRevision)) return
    if (requestedOffset > 0 && result.length === 0) {
      hasNextErrors.value = false
      errorPageError.value = '已到失败明细最后一页，当前页数据已保留。'
      return
    }
    errors.value = withoutLegacyRegionErrors(result)
    errorOffset.value = requestedOffset
    hasNextErrors.value = result.length === errorPageSize
  } catch (error) {
    if (isCurrentView(requestRevision)) {
      errorPageError.value = runId === undefined
        ? safeErrorMessage(error, '失败明细加载失败')
        : '无法确认该批次的失败明细。'
    }
  } finally {
    if (isCurrentView(requestRevision)) {
      errorPageLoading.value = false
      requestInFlight.value = false
      polling.reschedule()
    }
  }
}

function changeErrorPage(delta: number) {
  void loadErrorPage(Math.max(0, errorOffset.value + delta * errorPageSize))
}

function retryErrorPage() {
  void loadErrorPage(errorRetryOffset.value)
}

watch(
  [targetRunId, () => props.api, () => props.user.id, () => props.user.role, () => props.user.status],
  () => {
    const revision = ++viewRevision
    runs.value = []
    errors.value = []
    freshness.value = null
    freshnessReceivedAt.value = null
    requestInFlight.value = false
    refreshing.value = false
    runPageLoading.value = false
    errorPageLoading.value = false
    hasNextRuns.value = false
    hasNextErrors.value = false
    polling.markFresh()
    void nextTick(() => {
      if (isCurrentView(revision)) void load()
    })
  },
  { flush: 'sync' },
)

watch(
  [state, targetRunId, () => runs.value[0]?.id],
  ([status, runId, loadedId]) => {
    if (status === 'ready' && runId && loadedId === runId) {
      targetRunHeading.value?.focus()
    }
  },
  { flush: 'post' },
)

onMounted(() => {
  mounted = true
  polling.start()
  void load()
})
onBeforeUnmount(() => {
  mounted = false
  viewRevision += 1
  polling.stop()
})
</script>

<template>
  <section class="content-section" aria-labelledby="sync-title">
    <div class="section-heading">
      <div>
        <h1 id="sync-title">飞书同步状态</h1>
        <p v-if="user.role === 'ADMIN'" class="muted">
          查看医院主数据同步批次与脱敏失败原因。同步由受控 sync-worker 执行。
        </p>
      </div>
    </div>
    <StatePanel
      v-if="user.role !== 'ADMIN'"
      variant="forbidden"
      :heading-level="3"
      title="无权查看同步状态"
      message="仅管理员可以查看同步批次。请联系平台管理员开通所需权限。"
    />
    <template v-else>
      <button
        class="secondary-button"
        type="button"
        :disabled="refreshing || requestInFlight"
        @click="refreshPage"
      >
        {{ refreshing ? '刷新中…' : '刷新状态' }}
      </button>
      <button
        v-if="targetRunId !== undefined"
        class="secondary-button"
        type="button"
        @click="navigate({ name: 'sync' })"
      >
        查看全部批次
      </button>

      <FreshnessBadge
        v-if="freshness || freshnessIsStale"
        data-testid="sync-freshness"
        :freshness="freshness"
        :received-at="freshnessReceivedAt"
        :stale="freshnessIsStale"
        show-data-time
      />

      <FeishuSchedule
v-if="!targetRunId && user.status === 'ACTIVE' && !user.password_change_required"
        ref="schedule" :key="user.id" :api="api" :user-id="user.id" @completed="load()" />
      <PveRefreshStatus :api="api" :user="user" />

      <StatePanel v-if="state === 'loading'" variant="loading" :heading-level="3" title="正在加载同步状态" />
      <StatePanel
        v-else-if="state === 'forbidden'"
        variant="forbidden"
        :heading-level="3"
        title="无权查看同步状态"
        message="仅管理员可以查看同步批次。请联系平台管理员开通所需权限。"
        action-label="重新检查权限"
        @retry="load"
      />
      <StatePanel
        v-else-if="state === 'error'"
        variant="error"
        :heading-level="3"
        :title="targetRunId === undefined ? '同步状态加载失败' : '同步批次待核对'"
        :message="errorMessage"
        action-label="重试"
        @retry="load"
      />
      <template v-else>
        <section
          class="panel"
          aria-labelledby="run-list-title"
          :data-testid="targetRunId === undefined ? undefined : 'sync-target-run'"
        >
          <div class="panel-heading">
            <h2 id="run-list-title" ref="targetRunHeading" tabindex="-1">
              {{ targetRunId === undefined ? '最近同步批次' : '指定同步批次' }}
            </h2>
            <span v-if="targetRunId === undefined" class="source-state"
              >第 {{ Math.floor(runOffset / runPageSize) + 1 }} 页</span
            >
            <span v-else class="source-state">批次 {{ targetRunId }}</span>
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
            :heading-level="3"
            title="暂无同步记录"
            message="系统尚未记录同步批次。"
          />
          <div v-else class="table-wrap">
            <table class="responsive-table" role="table">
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
                  <td data-label="开始时间" class="table-numeric">{{ formatDate(run.started_at) }}</td>
                  <td data-label="触发方式">{{ run.trigger === 'scheduled' ? '定时' : ['manual', 'controlled_manual', 'admin_request'].includes(run.trigger) ? '手动' : '其他' }}</td>
                  <td data-label="状态">
                    <span class="status-pill">{{
                      statusLabels[run.status]
                    }}</span>
                  </td>
                  <td data-label="读取" class="table-numeric">{{ run.records_read }}</td>
                  <td data-label="新增／更新" class="table-numeric">{{ run.records_created }} / {{ run.records_updated }}</td>
                  <td data-label="停用" class="table-numeric">{{ run.records_deactivated }}</td>
                  <td data-label="失败" class="table-numeric">{{ run.records_failed }}</td>
                  <td data-label="错误码">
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
            v-if="targetRunId === undefined && runs.length > 0"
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

        <section
          class="panel"
          aria-labelledby="error-list-title"
          :data-testid="targetRunId === undefined ? undefined : 'sync-target-errors'"
        >
          <div class="panel-heading">
            <h2 id="error-list-title">
              {{ targetRunId === undefined ? '最近失败明细' : '该批次的失败明细' }}
            </h2>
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
            :heading-level="3"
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
    </template>
  </section>
</template>
