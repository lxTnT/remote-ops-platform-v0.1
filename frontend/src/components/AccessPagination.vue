<script setup lang="ts">
import { computed } from 'vue'

const props = defineProps<{
  offset: number
  limit: number
  total: number
  disabled?: boolean
  always?: boolean
  label: string
  showPageNumber?: boolean
  recoverStalePage?: boolean
  previousTestId?: string
  nextTestId?: string
}>()

const emit = defineEmits<{ 'update:offset': [offset: number] }>()
const previousOffset = computed(() => {
  const offset = Math.max(0, props.offset - props.limit)
  if (!props.recoverStalePage) return offset
  const lastOffset = Math.floor(Math.max(0, props.total - 1) / props.limit) * props.limit
  return Math.min(offset, lastOffset)
})
</script>

<template>
  <nav
    v-if="always || offset > 0 || total > limit"
    class="access-pagination pagination"
    :aria-label="label"
  >
    <button
      class="secondary-button compact-button"
      type="button"
      aria-label="上一页"
      :data-testid="previousTestId"
      :disabled="disabled || offset === 0"
      @click="emit('update:offset', previousOffset)"
    >
      上一页
    </button>
    <slot name="summary">
      <span v-if="offset < total && showPageNumber">
        共 {{ total }} 条，第 {{ Math.floor(offset / limit) + 1 }} 页
      </span>
      <span v-else-if="offset < total">
        {{ offset + 1 }}–{{ Math.min(offset + limit, total) }} / {{ total }}
      </span>
      <span v-else-if="total === 0">共 0 条</span>
      <span v-else>此页已无记录，共 {{ total }} 条</span>
    </slot>
    <button
      class="secondary-button compact-button"
      type="button"
      aria-label="下一页"
      :data-testid="nextTestId"
      :disabled="
        disabled || offset + limit >= total || offset + limit > 100_000
      "
      @click="emit('update:offset', offset + limit)"
    >
      下一页
    </button>
  </nav>
</template>

<style scoped>
.access-pagination {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--space-2);
  margin-top: var(--space-3);
}
</style>
