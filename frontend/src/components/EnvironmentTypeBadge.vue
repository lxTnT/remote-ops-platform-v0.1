<script setup lang="ts">
import type { EnvironmentType } from '@/api/platform'
import { environmentTypeLabels, isProductionEnvironment } from '@/environmentType'

defineProps<{
  type?: EnvironmentType | null
}>()
</script>

<template>
  <span
    v-if="type && Object.hasOwn(environmentTypeLabels, type)"
    class="environment-type-badge"
    :class="{ 'environment-type-production': isProductionEnvironment(type) }"
    :data-environment-type="type"
  >
    {{ environmentTypeLabels[type] }}
  </span>
</template>

<style scoped>
.environment-type-badge {
  display: inline-flex;
  align-items: center;
  padding: var(--space-1) var(--space-2);
  border-radius: var(--fe-control-radius);
  color: var(--tone-neutral-fg);
  background: var(--tone-neutral-bg);
  font-size: var(--text-xs);
  font-weight: 600;
  line-height: 1.25;
  white-space: nowrap;
}

.environment-type-production {
  color: var(--fe-surface);
  background: var(--tone-danger-fg);
}
</style>
