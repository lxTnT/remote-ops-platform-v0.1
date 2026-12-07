<script setup lang="ts">
import { computed, ref, useId, watch } from 'vue'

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
  numbered?: boolean
  pageSizes?: readonly number[]
}>()

const emit = defineEmits<{
  'update:offset': [offset: number]
  'update:limit': [limit: number]
}>()
const maxOffset = 100_000
const currentPage = computed(() => Math.floor(props.offset / props.limit) + 1)
const lastPage = computed(() => Math.min(
  Math.max(1, Math.ceil(props.total / props.limit)),
  Math.floor(maxOffset / props.limit) + 1,
))
const showNumbered = computed(() => props.numbered && lastPage.value > 5)
const showPageSize = computed(() => !!props.pageSizes?.some((size) => size < props.total))
const showNavigation = computed(() => props.always || props.offset > 0 || props.total > props.limit)
const jumpPage = ref<number | ''>('')
const jumpError = ref('')
const jumpErrorId = useId()
const pageItems = computed(() => {
  const current = Math.min(currentPage.value, lastPage.value)
  const start = Math.min(Math.max(current - 1, 2), lastPage.value - 3)
  const end = Math.min(start + 2, lastPage.value - 1)
  return [1, ...(start > 2 ? ['before'] : []),
    ...Array.from({ length: Math.max(end - start + 1, 0) }, (_, i) => start + i),
    ...(end < lastPage.value - 1 ? ['after'] : []), lastPage.value]
})
const previousOffset = computed(() => {
  const offset = Math.max(0, props.offset - props.limit)
  if (!props.recoverStalePage) return offset
  const lastOffset = Math.floor(Math.max(0, props.total - 1) / props.limit) * props.limit
  return Math.min(offset, lastOffset)
})

watch([() => props.offset, () => props.limit], () => {
  jumpPage.value = ''
  jumpError.value = ''
})

function selectPage(page: number | '') {
  if (props.disabled) return
  if (page === '' || !Number.isInteger(page) || page < 1 || page > lastPage.value) {
    jumpError.value = `请输入 1 至 ${lastPage.value} 之间的整数页码。`
    return
  }
  jumpError.value = ''
  if (page !== currentPage.value) emit('update:offset', (page - 1) * props.limit)
}

function changePageSize(event: Event) {
  const select = event.target as HTMLSelectElement
  const limit = Number(select.value)
  select.value = String(props.limit)
  if (!props.disabled && props.pageSizes?.includes(limit)) emit('update:limit', limit)
}
</script>

<template>
  <nav
    v-if="showNavigation || showPageSize"
    class="access-pagination pagination"
    :aria-label="label"
  >
    <button
      v-if="showNavigation"
      class="secondary-button compact-button"
      type="button"
      aria-label="上一页"
      :data-testid="previousTestId"
      :disabled="disabled || offset === 0"
      @click="emit('update:offset', previousOffset)"
    >
      上一页
    </button>
    <div v-if="showNumbered" class="pagination-numbers" role="group" aria-label="选择页码">
      <template v-for="item in pageItems" :key="item">
        <button
          v-if="typeof item === 'number'"
          type="button"
          class="ghost-button compact-button pagination-number"
          :aria-label="`第 ${item} 页`"
          :aria-current="currentPage === item ? 'page' : undefined"
          :disabled="disabled"
          @click="selectPage(item)"
        >
          {{ item }}
        </button>
        <span v-else aria-hidden="true">…</span>
      </template>
    </div>
    <template v-else-if="showNavigation">
      <slot name="summary">
        <span v-if="offset < total && showPageNumber">
          共 {{ total }} 条，第 {{ currentPage }} 页
        </span>
        <span v-else-if="offset < total">
          {{ offset + 1 }}–{{ Math.min(offset + limit, total) }} / {{ total }}
        </span>
        <span v-else-if="total === 0">共 0 条</span>
        <span v-else>此页已无记录，共 {{ total }} 条</span>
      </slot>
    </template>
    <button
      v-if="showNavigation"
      class="secondary-button compact-button"
      type="button"
      aria-label="下一页"
      :data-testid="nextTestId"
      :disabled="
        disabled || offset + limit >= total || offset + limit > maxOffset
      "
      @click="emit('update:offset', offset + limit)"
    >
      下一页
    </button>
    <template v-if="showNumbered"><slot name="summary" /></template>
    <label v-if="showPageSize" class="control-field page-size-control">
      <span>每页</span>
      <select aria-label="每页条数" :value="limit" :disabled="disabled" @change="changePageSize">
        <option v-for="size in pageSizes" :key="size" :value="size">{{ size }} 条</option>
      </select>
    </label>
    <details v-if="showNumbered" class="page-jump">
      <summary class="ghost-button compact-button">跳到指定页</summary>
      <form novalidate @submit.prevent="selectPage(jumpPage)">
        <label class="control-field">
          <span>目标页码</span>
          <input
            v-model.number="jumpPage"
            aria-label="目标页码"
            type="number"
            inputmode="numeric"
            min="1"
            :max="lastPage"
            :aria-invalid="jumpError ? 'true' : undefined"
            :aria-describedby="jumpError ? jumpErrorId : undefined"
            :disabled="disabled"
            @input="jumpError = ''"
          >
        </label>
        <button class="secondary-button compact-button" type="submit" :disabled="disabled">跳转</button>
      </form>
      <p v-if="jumpError" :id="jumpErrorId" class="form-error" role="alert">{{ jumpError }}</p>
    </details>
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

.pagination-numbers {
  flex-wrap: wrap;
  align-items: center;
  gap: var(--space-1);
}
.pagination-number {
  min-width: 2.25rem;
  font-variant-numeric: tabular-nums;
}
.pagination-number[aria-current='page']:not(:disabled) {
  color: var(--fe-brand-strong);
  background: var(--fe-brand-soft);
  border-color: var(--fe-brand);
}
.page-size-control {
  display: inline-flex;
  align-items: center;
  gap: var(--space-2);
}
.page-size-control select {
  width: auto;
}
.page-jump {
  max-width: 100%;
}
.page-jump summary {
  width: fit-content;
  list-style: none;
  cursor: pointer;
}
.page-jump summary::-webkit-details-marker {
  display: none;
}
.page-jump form {
  display: flex;
  flex-wrap: wrap;
  align-items: end;
  gap: var(--space-2);
  margin-top: var(--space-2);
}
.page-jump input {
  width: 5.5rem;
}
</style>
