<script setup lang="ts">
import { productionImpactWarning } from '@/environmentType'

defineProps<{
  target: string
  production?: boolean
}>()
</script>

<template>
  <div class="confirmation-target">
    <template v-if="target">
      <p class="confirmation-target-label">操作对象</p>
      <p class="confirmation-target-name">{{ target }}</p>
    </template>
    <p v-if="production" class="confirmation-production-warning">{{ productionImpactWarning }}</p>
  </div>
</template>

<style scoped>
.confirmation-target {
  margin-block: var(--space-3);
  padding: var(--space-3);
  border: 1px solid var(--fe-border);
  border-radius: var(--fe-control-radius);
  background: var(--fe-surface-soft);
  overflow-wrap: anywhere;
}

.confirmation-target p {
  margin: 0;
}

.confirmation-target-label {
  color: var(--fe-muted);
  font-size: var(--text-xs);
}

.confirmation-target-name {
  color: var(--fe-ink);
  font-weight: 600;
}

.confirmation-production-warning {
  color: var(--tone-danger-fg);
}
</style>
