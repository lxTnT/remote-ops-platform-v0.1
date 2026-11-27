<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'

import type {
  AdminPlatformApi,
  AdminWorkspaceLeasePage,
  AdminWorkspaceOccupancyTrend,
} from '@/api/admin'
import { safeErrorMessage, type WorkspaceLeaseStatus } from '@/api/platform'
import { formatApiDateTime } from '@/dateTime'
import { navigate } from '@/router'

const props = defineProps<{
  api: Pick<
    AdminPlatformApi,
    'getAdminWorkspaceOccupancyTrend' | 'listAdminWorkspaceLeases'
  >
  refreshId: number
}>()

const ranges = [7, 30] as const
const range = ref<(typeof ranges)[number]>(7)
const trend = ref<AdminWorkspaceOccupancyTrend | null>(null)
const trendLoading = ref(false)
const trendError = ref('')
let trendRequest: AbortController | undefined

const selectedDay = ref<string | null>(null)
const detail = ref<AdminWorkspaceLeasePage | null>(null)
const detailLoading = ref(false)
const detailError = ref('')
const offset = ref(0)
const pageSize = 10
let detailRequest: AbortController | undefined

const peakScale = computed(() =>
  Math.max(1, ...(trend.value?.days.map((day) => day.peak_occupied) ?? [])),
)
const zone = { timeZone: 'Asia/Shanghai' }
const leaseStatuses: Record<WorkspaceLeaseStatus, string> = {
  LEASED: '已占用',
  IN_USE: '连接中',
  DISCONNECTED: '已断开',
  RELEASING: '释放中',
  RELEASED: '已释放',
  EXPIRED: '已到期',
  FORCE_RELEASED: '管理员已释放',
}

async function loadTrend(): Promise<void> {
  trendRequest?.abort()
  const request = new AbortController()
  trendRequest = request
  trend.value = null
  trendLoading.value = true
  trendError.value = ''
  try {
    const result = await props.api.getAdminWorkspaceOccupancyTrend?.(
      range.value,
      request.signal,
    )
    if (request.signal.aborted) return
    if (!result) {
      trendError.value = '工作空间使用趋势暂不可用。'
      return
    }
    trend.value = result
    if (
      selectedDay.value &&
      !result.days.some((day) => day.date === selectedDay.value)
    ) {
      selectedDay.value = null
      offset.value = 0
    }
  } catch (error) {
    if (!request.signal.aborted) {
      trendError.value = safeErrorMessage(error, '工作空间使用趋势读取失败。')
    }
  } finally {
    if (!request.signal.aborted) trendLoading.value = false
  }
}

function selectDay(date: string) {
  if (selectedDay.value === date) return
  offset.value = 0
  selectedDay.value = date
}

async function loadDetail(): Promise<void> {
  detailRequest?.abort()
  detail.value = null
  detailError.value = ''
  const day = selectedDay.value
  detailLoading.value = day !== null
  if (!day) return

  const request = new AbortController()
  detailRequest = request
  try {
    const page = await props.api.listAdminWorkspaceLeases(
      { occupied_on: day, offset: offset.value, limit: pageSize },
      request.signal,
    )
    if (request.signal.aborted) return
    if (offset.value > 0 && offset.value >= page.total) {
      offset.value =
        Math.floor(Math.max(0, page.total - 1) / pageSize) * pageSize
      return
    }
    detail.value = page
  } catch (error) {
    if (!request.signal.aborted)
      detailError.value = safeErrorMessage(error, '当日租约读取失败。')
  } finally {
    if (!request.signal.aborted) detailLoading.value = false
  }
}

watch(
  () => [props.api, range.value, props.refreshId],
  () => {
    void loadTrend()
  },
  { immediate: true },
)
watch(
  () => [props.api, selectedDay.value, offset.value, props.refreshId],
  () => {
    void loadDetail()
  },
)
onBeforeUnmount(() => {
  trendRequest?.abort()
  detailRequest?.abort()
})
</script>

<template>
  <section
    class="panel occupancy-trend"
    aria-labelledby="occupancy-trend-title"
  >
    <header class="trend-heading">
      <div>
        <h2 id="occupancy-trend-title">工作空间使用趋势</h2>
        <p class="muted">每日峰值同时占用数 · 北京时间</p>
      </div>
      <div class="range-options" role="group" aria-label="统计范围">
        <button
          v-for="option in ranges"
          :key="option"
          type="button"
          class="secondary-button compact-button"
          :aria-pressed="range === option"
          @click="range = option"
        >
          近 {{ option }} 天
        </button>
      </div>
    </header>

    <p v-if="trendLoading" class="muted trend-state" role="status">
      正在读取使用趋势…
    </p>
    <div
      v-else-if="trendError"
      class="notice error-notice trend-state"
      role="alert"
    >
      {{ trendError }}
      <button
        type="button"
        class="secondary-button compact-button"
        @click="loadTrend"
      >
        重试趋势
      </button>
    </div>
    <template v-else-if="trend?.days.length">
      <p class="muted trend-guidance">
        选择日期查看占用租约，断开但未释放的租约仍计入占用。
      </p>
      <div class="chart-scroll">
        <div class="chart" :class="{ 'long-range': range === 30 }">
          <div class="chart-axis" aria-hidden="true">
            <span>{{ peakScale }}</span>
            <span>0</span>
          </div>
          <div
            class="chart-days"
            :style="{ '--days': trend.days.length }"
            role="group"
            aria-label="每日峰值，选择日期查看当日租约"
          >
            <button
              v-for="day in trend.days"
              :key="day.date"
              type="button"
              class="chart-day"
              :style="{
                '--bar-height': `${(day.peak_occupied / peakScale) * 100}%`,
              }"
              :data-testid="`occupancy-day-${day.date}`"
              :aria-pressed="selectedDay === day.date"
              :aria-label="`${day.date}，峰值 ${day.peak_occupied} 台`"
              :title="`${day.date}，峰值 ${day.peak_occupied} 台`"
              @click="selectDay(day.date)"
            >
              <span class="bar-plot" aria-hidden="true">
                <span class="bar-fill" />
                <span class="bar-value">{{ day.peak_occupied }}</span>
              </span>
              <span class="bar-date" aria-hidden="true">{{
                day.date.slice(5).replace('-', '/')
              }}</span>
            </button>
          </div>
        </div>
      </div>
      <p class="source-state trend-observed">
        统计截至 {{ formatApiDateTime(trend.as_of, zone) }}
      </p>
    </template>
    <p v-else-if="trend" class="muted trend-state" role="status">
      该范围暂无趋势数据。
    </p>

    <section
      v-if="selectedDay"
      class="trend-detail"
      aria-labelledby="occupancy-detail-title"
    >
      <h3 id="occupancy-detail-title">{{ selectedDay }} 占用租约</h3>
      <p v-if="detailLoading" class="muted" role="status">正在读取当日租约…</p>
      <div v-else-if="detailError" class="notice error-notice" role="alert">
        {{ detailError }}
        <button
          type="button"
          class="secondary-button compact-button"
          @click="loadDetail"
        >
          重试租约明细
        </button>
      </div>
      <p v-else-if="detail && detail.total === 0" class="muted">
        该日无占用租约。
      </p>
      <template v-else-if="detail">
        <ul class="lease-list" aria-label="当日租约记录">
          <li v-for="lease in detail.items" :key="lease.lease_id">
            <div class="lease-identity">
              <strong>{{ lease.hospital_name }} ·
                {{ lease.remote_environment_name }}</strong>
              <span class="muted">{{ lease.vm_name || '工作空间' }} · {{ lease.user_name }}</span>
            </div>
            <div class="lease-time">
              <span>开始 {{ formatApiDateTime(lease.started_at, zone) }}</span>
              <span v-if="lease.released_at">释放 {{ formatApiDateTime(lease.released_at, zone) }}</span>
              <span v-else>尚未释放</span>
            </div>
            <span class="lease-status">{{
              leaseStatuses[lease.status] ?? '状态待确认'
            }}</span>
            <button
              type="button"
              class="secondary-button compact-button"
              @click="
                navigate({
                  name: 'admin-dashboard',
                  initialLeaseId: lease.lease_id,
                })
              "
            >
              查看租约
            </button>
          </li>
        </ul>
        <nav
          v-if="detail.total > pageSize"
          class="detail-pagination"
          aria-label="按日租约分页"
        >
          <span>第 {{ offset + 1 }}–{{ offset + detail.items.length }} 条，共
            {{ detail.total }} 条</span>
          <button
            type="button"
            class="secondary-button compact-button"
            :disabled="offset === 0"
            @click="offset -= pageSize"
          >
            上一页
          </button>
          <button
            type="button"
            class="secondary-button compact-button"
            :disabled="offset + pageSize >= detail.total"
            @click="offset += pageSize"
          >
            下一页
          </button>
        </nav>
      </template>
    </section>
  </section>
</template>

<style scoped>
.occupancy-trend,
.chart-scroll {
  min-width: 0;
}
.trend-heading,
.range-options {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  justify-content: space-between;
  gap: 8px;
}
.trend-heading :is(h2, p),
.trend-detail h3 {
  margin: 0;
}
.trend-heading h2,
.trend-detail h3 {
  font-size: 1rem;
}
.range-options button[aria-pressed='true'] {
  color: var(--fe-brand-strong);
  background: var(--fe-brand-soft);
  border-color: var(--fe-brand);
}
.trend-state,
.trend-guidance {
  margin: 12px 0 0;
}
.trend-guidance,
.trend-observed {
  font-size: 0.8rem;
}
.chart-scroll {
  overflow-x: auto;
  padding: 6px 3px 3px;
}
.chart {
  --plot-height: 8.25rem;
  display: grid;
  grid-template-columns: 2rem minmax(0, 1fr);
  min-width: 16rem;
  padding-top: 1.35rem;
}
.chart.long-range {
  min-width: 55rem;
}
.chart-axis {
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  height: var(--plot-height);
  padding-right: 7px;
  color: var(--fe-muted);
  text-align: end;
  font-size: 0.75rem;
}
.chart-days {
  display: grid;
  grid-template-columns: repeat(var(--days), minmax(0, 1fr));
  background: linear-gradient(var(--fe-border), var(--fe-border)) left top /
    100% 1px no-repeat;
}
.chart-day {
  display: grid;
  min-width: 0;
  padding: 0;
  border: 0;
  color: var(--fe-ink);
  background: transparent;
  font: inherit;
}
.chart-day:focus-visible {
  outline: 2px solid var(--fe-brand-strong);
  outline-offset: 1px;
  z-index: 1;
}
.bar-plot {
  position: relative;
  display: block;
  height: var(--plot-height);
  border-bottom: 1px solid var(--fe-border);
}
.bar-fill,
.bar-value {
  position: absolute;
  inset-inline-start: 50%;
  transform: translateX(-50%);
}
.bar-fill {
  bottom: 0;
  width: min(65%, 2rem);
  height: var(--bar-height);
  border-radius: 4px 4px 0 0;
  background: var(--fe-brand);
  opacity: 0.77;
}
.bar-value {
  bottom: calc(var(--bar-height) + 2px);
  font-size: 0.75rem;
  font-variant-numeric: tabular-nums;
}
.bar-date {
  display: block;
  padding: 4px 0;
  color: var(--fe-muted);
  font-size: 0.7rem;
  white-space: nowrap;
}
.chart-day:hover,
.chart-day[aria-pressed='true'] {
  background-color: var(--fe-brand-soft);
}
.chart-day[aria-pressed='true'] .bar-fill {
  background-color: var(--fe-brand-strong);
  opacity: 1;
}
.trend-observed {
  margin: 5px 0 0;
  text-align: end;
}
.trend-detail {
  margin-top: 12px;
  padding-top: 12px;
  border-top: 1px solid var(--fe-border);
}
.lease-list {
  padding: 0;
  margin: 8px 0 0;
  list-style: none;
}
.lease-list li {
  display: grid;
  grid-template-columns: minmax(0, 2fr) minmax(0, 1.45fr) auto auto;
  align-items: center;
  gap: 10px;
  padding: 8px 0;
}
.lease-list li + li {
  border-top: 1px solid var(--fe-border);
}
.lease-identity,
.lease-time {
  display: grid;
  gap: 2px;
  min-width: 0;
  overflow-wrap: anywhere;
  font-size: 0.8rem;
}
.lease-time,
.lease-status {
  color: var(--fe-muted);
  font-size: 0.75rem;
}
.detail-pagination {
  display: flex;
  justify-content: flex-end;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  margin-top: 6px;
  color: var(--fe-muted);
  font-size: 0.8rem;
}
@media (max-width: 620px) {
  .lease-list li {
    grid-template-columns: minmax(0, 1fr) auto;
  }
  .lease-identity,
  .lease-time {
    grid-column: 1 / -1;
  }
}
</style>
