<script setup lang="ts">
defineProps<{
  offset: number
  limit: number
  total: number
  disabled?: boolean
  label: string
}>()

const emit = defineEmits<{ 'update:offset': [offset: number] }>()
</script>

<template>
  <nav
    v-if="offset > 0 || total > limit"
    class="access-pagination"
    :aria-label="label"
  >
    <button
      class="secondary-button compact-button"
      type="button"
      :disabled="disabled || offset === 0"
      @click="emit('update:offset', Math.max(0, offset - limit))"
    >
      上一页
    </button>
    <span v-if="offset < total">
      {{ offset + 1 }}–{{ Math.min(offset + limit, total) }} / {{ total }}
    </span>
    <span v-else>此页已无记录，共 {{ total }} 条</span>
    <button
      class="secondary-button compact-button"
      type="button"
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
  gap: 8px;
  margin-top: 10px;
}
</style>
