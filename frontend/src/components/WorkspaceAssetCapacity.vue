<script setup lang="ts">
import { computed } from 'vue'
import type { RemoteEnvironment } from '@/api/platform'
import { workspaceAssetCapacity } from '@/workspaceOccupancy'

const props = withDefaults(defineProps<{
  environment: RemoteEnvironment
  current?: boolean
}>(), { current: true })

const capacity = computed(() => workspaceAssetCapacity(props.environment, props.current))
</script>

<template>
  <p class="muted" data-testid="workspace-asset-capacity">
    当前可申请 {{ capacity.available }} / 已配置 {{ capacity.configured }}
  </p>
</template>
