<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import type { ApiFreshness } from '@/api/platform'
import { formatApiDateTime, freshnessAgeMs } from '@/dateTime'

const props = defineProps<{
  freshness: ApiFreshness | null
  receivedAt: number | null
  stale?: boolean
  showDataTime?: boolean
}>()

const now = ref(Date.now())
let timer: number | undefined
const updateClock = () => { now.value = Date.now() }
onMounted(() => { timer = window.setInterval(updateClock, 30_000) })
onBeforeUnmount(() => window.clearInterval(timer))
watch(() => props.receivedAt, updateClock)

const age = computed(() => freshnessAgeMs(props.freshness, props.receivedAt, now.value))
const elapsed = computed(() => {
  if (age.value === null) return '暂无记录'
  const minutes = Math.floor(age.value / 60_000)
  if (minutes === 0) return '刚刚'
  if (minutes < 60) return `${minutes} 分钟前`
  const hours = Math.floor(minutes / 60)
  if (hours < 24) return `${hours} 小时前`
  return `${Math.floor(hours / 24)} 天前`
})

function time(value?: string | null) {
  return value ? formatApiDateTime(value) : '暂无记录'
}
</script>

<template>
  <div class="source-state freshness-status" :class="{ 'freshness-warning': stale }">
    <details v-if="freshness">
      <summary :title="time(freshness.last_successful_refresh_at)">
        <span :class="['freshness-dot', { 'freshness-dot-known': age !== null }]" aria-hidden="true" />最近刷新 · {{ elapsed }}
      </summary>
      <dl class="freshness-times">
        <div><dt>最近成功刷新</dt><dd>{{ time(freshness.last_successful_refresh_at) }}</dd></div>
        <div v-if="showDataTime"><dt>服务端数据时间</dt><dd>{{ time(freshness.data_updated_at) }}</dd></div>
      </dl>
    </details>
    <span v-if="stale" role="status">状态可能陈旧，请刷新。</span>
  </div>
</template>

<style scoped>
.freshness-status {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: var(--space-2);
}

summary { display: flex; align-items: center; gap: var(--space-2); list-style: none; cursor: pointer; }
summary::-webkit-details-marker { display: none; }
.freshness-dot { flex: none; width: 0.42rem; height: 0.42rem; border-radius: 50%; background: var(--tone-neutral-dot); }
.freshness-dot-known { background: var(--tone-success-dot); }
.freshness-warning .freshness-dot { background: var(--tone-warning-dot); }
.freshness-warning { color: var(--tone-warning-fg); }
.freshness-times { margin: var(--space-2) 0 0; }
.freshness-times > div { display: flex; flex-wrap: wrap; gap: var(--space-2); }
.freshness-times dd { margin: 0; font-variant-numeric: tabular-nums; }
</style>
