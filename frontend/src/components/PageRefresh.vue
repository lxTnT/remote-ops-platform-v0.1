<script setup lang="ts">
import type { ApiFreshness } from '@/api/platform'
import FreshnessBadge from './FreshnessBadge.vue'

defineProps<{
  freshness?: ApiFreshness | null
  receivedAt?: number | null
  stale?: boolean
  refreshing?: boolean
  disabled?: boolean
  showDataTime?: boolean
  buttonTestId?: string
}>()

defineEmits<{ refresh: [] }>()
</script>

<template>
  <div class="page-refresh">
    <FreshnessBadge
      v-if="freshness || stale"
      :freshness="freshness ?? null"
      :received-at="receivedAt ?? null"
      :stale="stale"
      :show-data-time="showDataTime"
    />
    <button
      class="ghost-button compact-button page-refresh-button"
      type="button"
      :data-testid="buttonTestId"
      aria-label="刷新"
      :aria-busy="refreshing || undefined"
      :disabled="disabled || refreshing"
      @click="$emit('refresh')"
    >
      <svg :class="{ rotating: refreshing }" viewBox="0 0 24 24" aria-hidden="true">
        <path d="M20 6v5h-5M4 18v-5h5M5 9a7 7 0 0 1 11.5-3L20 10M4 14l3.5 4A7 7 0 0 0 19 15" />
      </svg>
      {{ refreshing ? '刷新中…' : '刷新' }}
    </button>
  </div>
</template>

<style scoped>
.page-refresh { display: flex; flex-wrap: wrap; align-items: baseline; gap: var(--space-1) var(--space-2); }
.page-refresh-button { display: inline-flex; align-items: center; gap: var(--space-1); }
svg { width: 1rem; height: 1rem; fill: none; stroke: currentColor; stroke-width: 1.75; stroke-linecap: round; stroke-linejoin: round; }
.rotating { animation: refresh-turn 1s linear infinite; }
@keyframes refresh-turn { to { transform: rotate(360deg); } }
@media (prefers-reduced-motion: reduce) { .rotating { animation: none; } }
</style>
