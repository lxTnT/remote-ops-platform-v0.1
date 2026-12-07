<script setup lang="ts">
import { computed } from 'vue'

import type {
  RemoteEnvironment,
  WorkspacePoolOccupancyDetails,
} from '@/api/platform'
import { formatApiDateTime, parseApiDateTime } from '@/dateTime'
import { navigate } from '@/router'
import { blockedPoolDetails } from '@/workspaceOccupancy'

const props = defineProps<{
  environment: RemoteEnvironment
  poolDetailsCurrent: boolean
}>()

const occupancy = computed(() => props.environment.occupancy)
const dedicatedReleaseTime = computed(() => {
  const current = occupancy.value
  if (!props.poolDetailsCurrent || !current?.expected_end_at) return null
  const end = parseApiDateTime(current.expected_end_at)
  const observed = parseApiDateTime(current.observed_at)
  return end && observed && end > observed ? formatApiDateTime(current.expected_end_at) : null
})
const poolDetails = computed(() =>
  props.poolDetailsCurrent ? blockedPoolDetails(props.environment) : null,
)
const capacity = computed(() => {
  const summary = props.environment.availability_summary
  if (!summary) return '容量状态待确认'
  if (summary.capacity_wakeable) {
    return `可立即连接 ${summary.capacity_confirmed_available} 台，需启动 ${summary.capacity_wakeable} 台`
  }
  if (summary.capacity_state === 'EXACT') {
    return `已确认可用 ${summary.capacity_confirmed_available}/${summary.capacity_total}`
  }
  return `已确认 ${summary.capacity_confirmed_available}、待确认 ${summary.capacity_unknown}、不可用 ${summary.capacity_unavailable}`
})

const occupantLabels: Record<
  WorkspacePoolOccupancyDetails['occupants'][number]['status'],
  string
> = {
  LEASED: '已申请，尚未连接',
  IN_USE: '使用中',
  DISCONNECTED: '已断开，租约仍保留',
  RELEASING: '释放中',
}
const unavailableLabels: Record<
  WorkspacePoolOccupancyDetails['unavailable'][number]['reason'],
  string
> = {
  OFFLINE: '离线或未运行',
  MAINTENANCE: '维护中',
  REUSE_PENDING: '待复用确认',
  OCCUPIED: '已占用',
  UNKNOWN: '状态待确认',
  UNAVAILABLE: '其他不可用',
}
const showSessions = computed(
  () =>
    occupancy.value?.state === 'SELF' ||
    poolDetails.value?.occupants.some((item) => item.is_self),
)
</script>

<template>
  <div
    v-if="occupancy && (occupancy.state !== 'CAPACITY' || !environment.asset_list_enabled || poolDetails)"
    class="muted occupancy-summary"
    data-testid="environment-occupancy-summary"
  >
    <template
      v-if="occupancy.state === 'SELF' || occupancy.state === 'OCCUPIED'"
    >
      {{
        occupancy.state === 'SELF'
          ? '你'
          : occupancy.display_name || '其他用户'
      }}正在使用
      <span v-if="occupancy.phase"> · {{ occupancy.phase }}</span>
      <span v-if="dedicatedReleaseTime">
        · 预计释放（仅供参考）：{{ dedicatedReleaseTime }}
      </span>
    </template>
    <template v-else-if="occupancy.state === 'RELEASING'">释放处理中</template>
    <template v-else-if="occupancy.state === 'CAPACITY'">
      <template v-if="!environment.asset_list_enabled">
        {{ capacity }}<template v-if="!poolDetails">（仅显示容量摘要）</template>
      </template>
      <template v-if="poolDetails">
        <ul
          v-if="poolDetails.occupants.length"
          :aria-label="environment.asset_list_enabled ? '资产当前占用' : '共享池当前占用'"
          class="pool-occupants"
        >
          <li v-for="(occupant, index) in poolDetails.occupants" :key="index">
            {{
              occupant.is_self ? '你' : occupant.display_name || '其他用户'
            }}
            · {{ occupantLabels[occupant.status] ?? '状态待确认' }}
            <span v-if="occupant.status !== 'RELEASING' && occupant.expected_end_at">
              · 预计释放（仅供参考）：{{ formatApiDateTime(occupant.expected_end_at) }}
            </span>
          </li>
        </ul>
        <ul
          v-if="poolDetails.unavailable.length"
          :aria-label="environment.asset_list_enabled ? '其他不可用资产' : '共享池其他不可用成员'"
          class="pool-occupants"
        >
          <li v-for="entry in poolDetails.unavailable" :key="entry.reason">
            {{ unavailableLabels[entry.reason] ?? '状态待确认' }}
            {{ entry.count }} 台
          </li>
        </ul>
      </template>
    </template>
    <template v-else-if="occupancy.state === 'AVAILABLE'">
      当前无人占用
    </template>
    <template v-else>占用状态待确认，请稍后刷新。</template>
    <a
      v-if="showSessions"
      class="occupancy-self-link"
      href="/sessions"
      data-testid="self-occupancy-sessions-link"
      @click.prevent="navigate({ name: 'sessions' })"
    >
      查看我的会话
    </a>
  </div>
</template>

<style scoped>
.pool-occupants {
  margin: 0.25rem 0;
  padding-inline-start: 1.25rem;
}
</style>
