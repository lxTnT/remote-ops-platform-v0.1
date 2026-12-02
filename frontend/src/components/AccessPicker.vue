<script setup lang="ts">
import { computed, nextTick, ref } from 'vue'
import type { AccessPage } from '@/api/admin'
import {
  type AccessChoice,
  type ManagementClient,
  pageSize,
  groupLabel,
  userLabel,
  useAccessRead,
} from './accessQueries'
import AccessPagination from './AccessPagination.vue'

const props = withDefaults(
  defineProps<{
    api: ManagementClient
    kind: 'user' | 'group' | 'hospital'
    label: string
    disabled?: boolean
    mode?: 'select' | 'results' | 'multiple'
    maxSelections?: number
  }>(),
  { mode: 'select', maxSelections: 100 },
)
const choice = defineModel<AccessChoice | null>({ default: null })
const choices = defineModel<AccessChoice[]>('choices', { default: () => [] })
const selectedIds = computed(() => new Set(choices.value.map(({ id }) => id)))
const selectionFull = computed(
  () => choices.value.length >= props.maxSelections,
)
const query = ref('')
const applied = ref('')
const offset = ref(0)
const showResults = ref(false)
const changeSelection = ref<HTMLButtonElement | null>(null)

const { data, error, loading, reload } = useAccessRead<
  AccessPage<AccessChoice>
>(async (signal) => {
  const params = { q: applied.value, offset: offset.value, limit: pageSize }
  if (props.kind === 'user') {
    if (!props.api.listAccessUsers) throw new Error('Missing user search')
    const page = await props.api.listAccessUsers(
      { ...params, activeOperatorsOnly: true },
      signal,
    )
    return {
      ...page,
      items: page.items.map((user) => ({
        id: user.id,
        label: userLabel(user),
      })),
    }
  }
  if (props.kind === 'group') {
    const page = await props.api.listAccessGroups(params, signal)
    return {
      ...page,
      items: page.items.map((group) => ({
        id: group.id,
        label: groupLabel(group),
      })),
    }
  }
  const page = await props.api.listHospitals(params, signal)
  return {
    ...page,
    items: page.items.map((hospital) => ({
      id: hospital.id,
      label: `${hospital.name}（${hospital.external_hospital_id}）`,
    })),
  }
}, '选项读取失败，请重试。')

function search() {
  if (props.disabled) return
  showResults.value = true
  offset.value = 0
  applied.value = query.value.trim()
  reload()
}
function select(event: Event) {
  const id = (event.target as HTMLSelectElement).value
  choice.value = data.value?.items.find((item) => item.id === id) ?? null
}
function pick(item: AccessChoice) {
  if (props.disabled) return
  choice.value = item
  showResults.value = false
  void nextTick(() => changeSelection.value?.focus())
}
function toggle(item: AccessChoice) {
  if (props.disabled) return
  if (selectedIds.value.has(item.id)) {
    choices.value = choices.value.filter(({ id }) => id !== item.id)
  } else if (!selectionFull.value) {
    choices.value = [...choices.value, item]
  }
}
</script>

<template>
  <div class="access-picker">
    <form class="filter-actions" @submit.prevent="search">
      <label class="control-field">
        <span>搜索{{ label }}</span>
        <input
          v-model="query"
          type="search"
          maxlength="128"
          :disabled="disabled"
        >
      </label>
      <button class="secondary-button" type="submit" :disabled="disabled">
        搜索
      </button>
    </form>
    <label v-if="mode === 'select'" class="control-field">
      <span>{{ label }}</span>
      <select
        :value="choice?.id || ''"
        :disabled="disabled || loading || !!error"
        @change="select"
      >
        <option value="">请选择{{ label }}</option>
        <option
          v-if="choice && !data?.items.some((item) => item.id === choice?.id)"
          :value="choice.id"
        >
          {{ choice.label }}
        </option>
        <option v-for="item in data?.items" :key="item.id" :value="item.id">
          {{ item.label }}
        </option>
      </select>
    </label>
    <template v-else>
      <div v-if="mode === 'results' && choice" class="access-selection">
        <span><strong>已选{{ label }}</strong> {{ choice.label }}</span>
        <button
          ref="changeSelection"
          class="secondary-button compact-button"
          type="button"
          :disabled="disabled"
          :aria-expanded="showResults"
          @click="showResults = !showResults"
        >
          更换{{ label }}
        </button>
      </div>
      <div
        v-if="mode === 'multiple' && choices.length"
        class="access-selection-list"
      >
        <p class="muted" role="status">
          已选 {{ choices.length }} 家医院<span v-if="selectionFull">，达到单次上限</span>
        </p>
        <ul aria-label="已选医院">
          <li v-for="item in choices" :key="item.id">
            {{ item.label }}
            <button
              class="secondary-button compact-button"
              type="button"
              :aria-label="'移除 ' + item.label"
              :disabled="disabled"
              @click="toggle(item)"
            >
              移除
            </button>
          </li>
        </ul>
      </div>
      <p v-if="loading" class="muted" role="status">正在读取{{ label }}…</p>
      <ul
        v-if="
          (mode === 'multiple' || !choice || showResults) && data?.items.length
        "
        class="access-picker-results"
        :aria-label="label + '搜索结果'"
      >
        <li v-for="item in data.items" :key="item.id">
          <label v-if="mode === 'multiple'" class="access-picker-option">
            <input
              type="checkbox"
              :checked="selectedIds.has(item.id)"
              :disabled="
                disabled || (selectionFull && !selectedIds.has(item.id))
              "
              @change="toggle(item)"
            >
            {{ item.label }}
          </label>
          <button
            v-else
            class="secondary-button access-picker-option"
            type="button"
            :aria-pressed="choice?.id === item.id"
            :disabled="disabled"
            @click="pick(item)"
          >
            {{ item.label }}
          </button>
        </li>
      </ul>
    </template>
    <p v-if="error" role="alert" class="form-error">
      {{ error }}
      <button
        type="button"
        class="secondary-button"
        :disabled="disabled"
        @click="reload"
      >
        重试
      </button>
    </p>
    <p v-else-if="data && !data.items.length" role="status" class="muted">
      没有匹配的{{ label }}。
    </p>
    <AccessPagination
      v-if="data && (mode !== 'results' || !choice || showResults)"
      v-model:offset="offset"
      :limit="data.limit"
      :total="data.total"
      :label="label + '选项分页'"
      :disabled="disabled"
    />
  </div>
</template>

<style scoped>
.access-picker {
  display: grid;
  gap: 8px;
  max-width: 36rem;
}
.filter-actions {
  align-items: end;
  justify-content: flex-start;
}
.filter-actions label {
  flex: 1;
  min-width: 0;
}
.access-selection,
.access-selection-list li {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  overflow-wrap: anywhere;
}
.access-selection-list ul,
.access-picker-results {
  display: grid;
  gap: 4px;
  list-style: none;
  padding: 0;
  margin: 0;
  max-height: 12rem;
  overflow-y: auto;
}
.access-selection-list .muted {
  margin: 0 0 4px;
}
.access-picker-option {
  display: flex;
  align-items: center;
  gap: 8px;
  width: 100%;
  min-height: 32px;
  padding: 5px 8px;
  text-align: left;
  overflow-wrap: anywhere;
}
</style>
