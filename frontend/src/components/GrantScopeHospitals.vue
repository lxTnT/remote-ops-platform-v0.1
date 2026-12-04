<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import type { HospitalAccessGrant, HospitalScopeSubject } from '@/api/admin'
import AccessPagination from './AccessPagination.vue'
import {
  pageSize,
  useAccessRead,
  type AccessChoice,
  type ManagementClient,
} from './accessQueries'

const props = defineProps<{
  api: ManagementClient
  subject: HospitalScopeSubject
  disabled: boolean
  revision: number
}>()
const emit = defineEmits<{ ready: [ready: boolean] }>()
const added = defineModel<AccessChoice[]>('added', { required: true })
const removed = defineModel<HospitalAccessGrant[]>('removed', {
  required: true,
})
const query = ref('')
const applied = ref('')
const offset = ref(0)
const onlyExisting = ref(false)
const reconciliation = ref('')

const current = useAccessRead(async (signal) => {
  void props.revision
  const subject = props.subject
  const grants = new Map<string, HospitalAccessGrant>()
  let count: number | undefined
  let next = 0
  do {
    const result = await props.api.listHospitalGrants(
      { ...subject, offset: next, limit: 100 },
      signal,
    )
    if (signal.aborted) return grants
    if (
      result.offset !== next ||
      (count !== undefined && result.total !== count) ||
      (!result.items.length && next < result.total)
    )
      throw new Error('Grant range changed')
    count = result.total
    for (const item of result.items) {
      if (
        grants.has(item.hospital_id) ||
        (subject.user_id
          ? item.user_id !== subject.user_id
          : item.group_id !== subject.group_id)
      )
        throw new Error('Inconsistent grant page')
      grants.set(item.hospital_id, item)
    }
    next += result.items.length
  } while (next < count)
  if (grants.size !== count) throw new Error('Incomplete grant range')
  return grants
}, '已有授权范围读取不完整，请重新读取。')

watch(
  current.data,
  (rules) => {
    emit('ready', rules !== null)
    if (!rules) return
    const validRemovals = removed.value.filter(
      (row) => rules.get(row.hospital_id)?.id === row.id,
    )
    const newAdditions = added.value.filter((row) => !rules.has(row.id))
    if (
      validRemovals.length !== removed.value.length ||
      newAdditions.length !== added.value.length
    ) {
      removed.value = validRemovals
      added.value = newAdditions
      reconciliation.value = '已有授权范围已更新，请核对勾选后再预览。'
    }
  },
  { flush: 'sync', immediate: true },
)

const directory = useAccessRead(
  (signal) =>
    onlyExisting.value
      ? null
      : props.api.listHospitals(
          {
            q: applied.value,
            offset: offset.value,
            limit: pageSize,
          },
          signal,
        ),
  '医院搜索失败，请重试。',
)

const existingMatches = computed(() =>
  [...(current.data.value?.values() ?? [])].filter((row) =>
    row.hospital_name.includes(applied.value),
  ),
)
const options = computed(() =>
  onlyExisting.value
    ? existingMatches.value
        .slice(offset.value, offset.value + pageSize)
        .map((item) => ({ id: item.hospital_id, label: item.hospital_name }))
    : (directory.data.value?.items ?? []).map((item) => ({
        id: item.id,
        label: `${item.name}（${item.external_hospital_id}）`,
      })),
)
const addedIds = computed(() => new Set(added.value.map((item) => item.id)))
const removedIds = computed(
  () => new Set(removed.value.map((item) => item.hospital_id)),
)
function checked(id: string) {
  return (
    addedIds.value.has(id) ||
    (current.data.value?.has(id) && !removedIds.value.has(id))
  )
}
function toggle(hospital: AccessChoice) {
  if (props.disabled || !current.data.value) return
  const grant = current.data.value.get(hospital.id)
  if (grant) {
    removed.value = removedIds.value.has(hospital.id)
      ? removed.value.filter((item) => item.id !== grant.id)
      : [...removed.value, grant]
  } else {
    added.value = addedIds.value.has(hospital.id)
      ? added.value.filter((item) => item.id !== hospital.id)
      : [...added.value, hospital]
  }
}
function search() {
  offset.value = 0
  applied.value = query.value.trim()
  directory.reload()
}
</script>

<template>
  <section data-testid="scope-hospital-picker" aria-label="选择医院范围">
    <p v-if="current.error.value" class="form-error" role="alert">
      {{ current.error.value }}
      <button class="secondary-button" type="button" @click="current.reload">
        重新读取
      </button>
    </p>
    <p v-else-if="!current.data.value" role="status">正在读取已有授权范围…</p>
    <template v-else>
      <p v-if="reconciliation" role="status" class="notice">
        {{ reconciliation }}
      </p>
      <form class="filter-actions" @submit.prevent="search">
        <label class="control-field">搜索医院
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
      <label class="scope-checkbox">
        <input
          v-model="onlyExisting"
          type="checkbox"
          :disabled="disabled"
          @change="offset = 0"
        >
        仅看已有授权（{{ current.data.value.size }} 家）
      </label>
      <p
        v-if="!onlyExisting && directory.error.value"
        role="alert"
        class="form-error"
      >
        {{ directory.error.value }}
        <button
          class="secondary-button"
          type="button"
          @click="directory.reload"
        >
          重试
        </button>
      </p>
      <p v-else-if="!onlyExisting && directory.loading.value" role="status">
        正在读取医院…
      </p>
      <p v-else-if="!options.length" class="muted">没有匹配的医院。</p>
      <ul v-else class="scope-options" aria-label="医院搜索结果">
        <li v-for="item in options" :key="item.id">
          <label class="scope-checkbox">
            <input
              type="checkbox"
              :disabled="disabled"
              :checked="checked(item.id)"
              @change="toggle(item)"
            >
            {{ item.label }}
          </label>
        </li>
      </ul>
      <AccessPagination
        v-model:offset="offset"
        :limit="pageSize"
        :disabled="disabled"
        :total="
          onlyExisting
            ? existingMatches.length
            : (directory.data.value?.total ?? 0)
        "
        label="医院范围分页"
      />
      <div class="scope-diff" aria-live="polite">
        <p>新增 {{ added.length }} 家 · 移除 {{ removed.length }} 家</p>
        <span v-for="item in added" :key="item.id">新增 · {{ item.label }}</span>
        <span v-for="item in removed" :key="item.id">移除 · {{ item.hospital_name }}</span>
      </div>
    </template>
  </section>
</template>

<style scoped>
.scope-options {
  list-style: none;
  padding: 0;
  margin: 0.5rem 0;
  max-height: 15rem;
  overflow: auto;
}
.scope-options li + li {
  border-top: 1px solid var(--fe-border);
}
.scope-checkbox {
  display: flex;
  gap: 0.5rem;
  align-items: baseline;
  padding: 0.4rem 0;
}
.scope-diff p {
  margin: 0.5rem 0;
  font-weight: 650;
}
.scope-diff span {
  display: inline-block;
  margin: 0 0.5rem 0.35rem 0;
  color: var(--fe-muted);
}
</style>
