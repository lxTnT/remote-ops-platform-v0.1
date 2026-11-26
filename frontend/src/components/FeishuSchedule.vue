<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { ApiError, safeErrorMessage, type PlatformApi } from '@/api/platform'
import type { FeishuSyncSchedule } from '@/api/settings'
import { formatApiDateTime } from '@/dateTime'
import { createBoundedPolling } from '@/freshnessPolling'
import { createUuid } from '@/uuid'

const props = defineProps<{ api: PlatformApi; userId: string }>()
const emit = defineEmits<{ completed: [] }>()
const state = ref<FeishuSyncSchedule | null>(null)
const editing = ref(false)
const interval = ref<number | string>('')
const unit = ref(60)
const baseRevision = ref(0)
const readError = ref('')
const writeError = ref('')
const notice = ref('')
const conflict = ref(false)
const busy = ref(false)
const reading = ref(false)
const storageKey = `remoteops:feishu-sync-request:${props.userId}`
let pendingKey: string | null = null
const owner = new AbortController()
let readGeneration = 0
const statuses = {
  RUNNING: '运行中',
  SUCCEEDED: '成功',
  PARTIAL: '部分成功',
  SOURCE_UNAVAILABLE: '源不可用',
  FAILED: '失败',
} as const
const active = computed(
  () =>
    !!state.value?.pending_request_id ||
    state.value?.latest_run?.status === 'RUNNING',
)
const polling = createBoundedPolling({
  isActive: () => state.value !== null && !busy.value,
  intervalMs: () => (active.value ? 5000 : 60000),
  refresh: () => refresh(),
})

function intervalLabel(seconds: number) {
  if (seconds % 3600 === 0) return `${seconds / 3600} 小时`
  return seconds % 60 === 0 ? `${seconds / 60} 分钟` : `${seconds} 秒`
}
function apply(result: FeishuSyncSchedule) {
  const previous = state.value
  const wasActive = active.value
  state.value = result
  if (
    previous &&
    ((wasActive && !active.value) ||
      previous.latest_run?.id !== result.latest_run?.id ||
      previous.latest_run?.status !== result.latest_run?.status)
  )
    emit('completed')
}
function requestKey() {
  if (pendingKey) return pendingKey
  try {
    const stored = sessionStorage.getItem(storageKey)
    if (
      stored &&
      /^[a-f\d]{8}-[a-f\d]{4}-4[a-f\d]{3}-[89ab][a-f\d]{3}-[a-f\d]{12}$/i.test(
        stored,
      )
    )
      pendingKey = stored
  } catch {
    /* Memory still covers a retry on this page. */
  }
  pendingKey ??= createUuid()
  try {
    sessionStorage.setItem(storageKey, pendingKey)
  } catch {
    /* Optional persistence. */
  }
  return pendingKey
}
async function refresh(): Promise<boolean> {
  if (busy.value || reading.value || owner.signal.aborted) return false
  const generation = ++readGeneration
  reading.value = true
  readError.value = ''
  try {
    if (!props.api.getFeishuSyncSchedule) throw new Error()
    const result = await props.api.getFeishuSyncSchedule(owner.signal)
    if (owner.signal.aborted || generation !== readGeneration) return false
    apply(result)
    return true
  } catch {
    if (!owner.signal.aborted && generation === readGeneration)
      readError.value = '同步计划读取失败。'
    return false
  } finally {
    if (!owner.signal.aborted && generation === readGeneration)
      reading.value = false
    polling.reschedule()
  }
}
function edit() {
  if (!state.value) return
  baseRevision.value = state.value.revision
  unit.value = state.value.interval_seconds % 60 === 0 ? 60 : 1
  interval.value = state.value.interval_seconds / unit.value
  editing.value = true
  conflict.value = false
  writeError.value = ''
  notice.value = ''
}
async function reloadEdit() {
  if (await refresh()) edit()
}
function cancelEdit() {
  editing.value = false
  writeError.value = ''
}
async function change(action: 'interval' | 'request') {
  if (busy.value || !state.value) return
  const seconds = Number(interval.value) * unit.value
  if (
    action === 'interval' &&
    (!Number.isInteger(seconds) || seconds < 60 || seconds > 86400)
  ) {
    writeError.value = '同步周期应在 1 分钟至 24 小时之间，精确到秒。'
    return
  }
  busy.value = true
  readGeneration++
  reading.value = false
  writeError.value = ''
  notice.value = ''
  try {
    let result: FeishuSyncSchedule
    if (action === 'interval') {
      if (!props.api.updateFeishuSyncSchedule) throw new Error()
      result = await props.api.updateFeishuSyncSchedule(
        { interval_seconds: seconds, expected_revision: baseRevision.value },
        owner.signal,
      )
    } else {
      if (!props.api.requestFeishuSync) throw new Error()
      result = await props.api.requestFeishuSync(
        { request_id: requestKey() },
        owner.signal,
      )
    }
    if (owner.signal.aborted) return
    apply(result)
    if (action === 'interval') {
      editing.value = false
      notice.value = '同步周期已保存。'
    } else {
      pendingKey = null
      try {
        sessionStorage.removeItem(storageKey)
      } catch {
        /* Optional persistence. */
      }
      notice.value = active.value ? '' : '同步请求已确认。'
    }
  } catch (cause) {
    if (owner.signal.aborted) return
    conflict.value =
      action === 'interval' && cause instanceof ApiError && cause.status === 409
    writeError.value = conflict.value
      ? '同步周期已被其他管理员修改，请重新载入后核对。'
      : safeErrorMessage(
          cause,
          action === 'interval'
            ? '同步周期保存失败。'
            : '同步请求结果未确认，可重试同一请求。',
        )
  } finally {
    if (!owner.signal.aborted) {
      busy.value = false
      polling.reschedule()
    }
  }
}
onMounted(async () => {
  await refresh()
  if (!owner.signal.aborted) polling.start()
})
onBeforeUnmount(() => {
  owner.abort()
  polling.stop()
})
defineExpose({ refresh: polling.refreshManually })
</script>

<template>
  <section class="panel" aria-labelledby="schedule-title">
    <div class="panel-heading">
      <h2 id="schedule-title">飞书同步计划</h2>
      <button
        class="primary-button"
        type="button"
        :disabled="busy || !state || active"
        @click="change('request')"
      >
        {{
          state?.pending_request_id
            ? '已排队'
            : state?.latest_run?.status === 'RUNNING'
              ? '同步运行中'
              : '立即同步'
        }}
      </button>
    </div>
    <p v-if="readError" role="alert" class="form-error">
      {{ readError }}
      <button
        class="secondary-button"
        type="button"
        @click="polling.refreshManually"
      >
        重试
      </button>
    </p>
    <p v-else-if="!state" role="status" class="muted">正在读取同步计划…</p>
    <template v-if="state">
      <dl class="schedule-facts">
        <div>
          <dt>自动同步周期</dt>
          <dd>{{ intervalLabel(state.interval_seconds) }}</dd>
        </div>
        <div>
          <dt>下次计划执行</dt>
          <dd>
            {{
              state.next_run_at
                ? formatApiDateTime(state.next_run_at)
                : '等待调度'
            }}
          </dd>
        </div>
        <div>
          <dt>最近批次</dt>
          <dd>
            {{
              state.latest_run
                ? statuses[state.latest_run.status]
                : '暂无执行记录'
            }}
            <small v-if="state.latest_run">{{
              formatApiDateTime(
                state.latest_run.finished_at || state.latest_run.started_at,
              )
            }}</small>
          </dd>
        </div>
      </dl>
      <p v-if="state.pending_request_id" role="status" class="notice">
        同步请求已排队，等待后台执行。<span v-if="state.pending_requested_at">{{
          formatApiDateTime(state.pending_requested_at)
        }}</span>
      </p>
      <button
        v-if="!editing"
        class="secondary-button"
        type="button"
        :disabled="busy"
        @click="edit"
      >
        调整同步周期
      </button>
      <form v-else class="filter-actions" @submit.prevent="change('interval')">
        <label class="control-field">同步周期<input
          v-model="interval"
          type="number"
          min="1"
          step="1"
          required
          :disabled="busy"
        ></label>
        <label class="control-field">单位<select v-model.number="unit" :disabled="busy">
          <option :value="60">分钟</option>
          <option :value="1">秒</option>
        </select></label>
        <button class="primary-button" :disabled="busy || conflict">
          保存同步周期
        </button>
        <button
          class="secondary-button"
          type="button"
          :disabled="busy"
          @click="cancelEdit"
        >
          取消
        </button>
      </form>
      <p v-if="notice" role="status" class="notice">{{ notice }}</p>
      <p v-if="writeError" role="alert" class="form-error">
        {{ writeError }}
        <button
          v-if="conflict"
          class="secondary-button"
          type="button"
          @click="reloadEdit"
        >
          重新载入
        </button>
      </p>
    </template>
  </section>
</template>
<style scoped>
.schedule-facts,
.filter-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 16px;
  align-items: end;
}
.schedule-facts {
  align-items: start;
}
.schedule-facts div {
  min-width: 11rem;
}
.schedule-facts dt,
.schedule-facts small {
  color: var(--fe-muted);
}
.schedule-facts dd {
  margin: 4px 0;
  font-weight: 600;
}
.schedule-facts small {
  display: block;
  font-weight: 400;
}
</style>
