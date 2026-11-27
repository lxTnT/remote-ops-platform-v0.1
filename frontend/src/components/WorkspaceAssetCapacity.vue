<script setup lang="ts">
import { computed } from 'vue'
import type { RemoteEnvironment } from '@/api/platform'

const props = withDefaults(defineProps<{
  environment: RemoteEnvironment
  current?: boolean
}>(), { current: true })

function isCount(value: unknown): value is number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= 0
}

const capacity = computed(() => {
  const summary = props.environment.availability_summary
  const occupancy = props.environment.asset_list_enabled ? props.environment.occupancy : undefined
  const total = summary?.capacity_total ?? occupancy?.capacity_total
  const available = summary?.capacity_confirmed_available ?? occupancy?.capacity_available
  const configuredText = isCount(total) ? `${total} 台` : '待确认'
  let availableText = '待确认'
  if (props.current && isCount(total) && isCount(available) && available <= total) {
    if (summary?.capacity_state === 'EXACT' || (!summary && occupancy?.state !== 'UNKNOWN')) {
      availableText = `${available} 台`
    } else if (summary?.capacity_state === 'PARTIAL' && available > 0) {
      availableText = `至少 ${available} 台`
    }
  }
  const wakeable = summary?.capacity_wakeable ?? 0
  if (props.current && isCount(total) && isCount(available) && isCount(wakeable) &&
      wakeable > 0 && available + wakeable <= total) {
    availableText = `${available + wakeable} 台（${available} 台可立即连接，${wakeable} 台需启动）`
  }
  return { available: availableText, configured: configuredText }
})
</script>

<template>
  <p class="muted" data-testid="workspace-asset-capacity">
    当前可申请 {{ capacity.available }} / 已配置 {{ capacity.configured }}
  </p>
</template>
