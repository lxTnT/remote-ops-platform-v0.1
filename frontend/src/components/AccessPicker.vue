<script setup lang="ts">
import { ref } from 'vue'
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

const props = defineProps<{
  api: ManagementClient
  kind: 'user' | 'group' | 'hospital'
  label: string
  disabled?: boolean
}>()
const choice = defineModel<AccessChoice | null>({ required: true })
const query = ref('')
const applied = ref('')
const offset = ref(0)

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
  offset.value = 0
  applied.value = query.value.trim()
  reload()
}
function select(event: Event) {
  const id = (event.target as HTMLSelectElement).value
  choice.value = data.value?.items.find((item) => item.id === id) ?? null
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
    <label class="control-field">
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
    <p v-if="error" role="alert" class="form-error">
      {{ error }}
      <button type="button" class="secondary-button" @click="reload">
        重试
      </button>
    </p>
    <p v-else-if="data && !data.items.length" role="status" class="muted">
      没有匹配的{{ label }}。
    </p>
    <AccessPagination
      v-if="data"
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
</style>
