<script setup lang="ts">
import { nextTick, ref, shallowRef, watch } from 'vue'
import { formatApiDateTime } from '@/dateTime'
import AccessPagination from './AccessPagination.vue'
import NamedGrantRuleEditor from './NamedGrantRuleEditor.vue'
import { pageSize, useAccessRead, type ManagementClient } from './accessQueries'

const props = defineProps<{ api: ManagementClient }>()
const emit = defineEmits<{ openLegacy: [] }>()
const search = ref('')
const applied = ref('')
const offset = ref(0)
const list = useAccessRead(
  (signal) =>
    props.api.listGrantRules?.(
      { q: applied.value || undefined, offset: offset.value, limit: pageSize },
      signal,
    ) ?? null,
  '授权规则读取失败。',
)
watch(list.data, (page) => {
  if (page && offset.value > 0 && offset.value >= page.total)
    offset.value = Math.max(
      0,
      Math.floor((page.total - 1) / pageSize) * pageSize,
    )
})
type EditorMode = 'view' | 'edit' | 'create'
const editor = shallowRef<{
  id?: string
  mode: EditorMode
  saved?: boolean
} | null>(null)
const heading = ref<HTMLElement | null>(null)
let opener: HTMLElement | null = null
function submitSearch() {
  applied.value = search.value.trim()
  offset.value = 0
  list.reload()
}
function open(mode: EditorMode, event: Event, id?: string) {
  opener =
    event.currentTarget instanceof HTMLElement ? event.currentTarget : null
  editor.value = { id, mode }
}
function close() {
  editor.value = null
  void nextTick(() => (opener?.isConnected ? opener : heading.value)?.focus())
}
function saved(id: string) {
  editor.value = { id, mode: 'view', saved: true }
  list.reload()
}
</script>

<template>
  <section
    class="content-section rule-page"
    aria-labelledby="named-rules-title"
    data-testid="named-grant-rules"
  >
    <div class="section-heading">
      <h1 id="named-rules-title" ref="heading" tabindex="-1">授权管理</h1>
      <div class="filter-actions">
        <button
          type="button"
          class="secondary-button"
          @click="emit('openLegacy')"
        >
          按对象办理 / 按医院查规则
        </button>
        <button
          type="button"
          class="primary-button"
          data-testid="named-rule-create"
          @click="open('create', $event)"
        >
          新建授权规则
        </button>
      </div>
    </div>
    <section class="panel rules-panel" aria-label="授权规则">
      <div class="rule-list-heading">
        <h2>授权规则</h2>
        <span v-if="list.data.value" class="muted">共 {{ list.data.value.total }} 条</span>
      </div>
      <form class="filter-actions rule-search" @submit.prevent="submitSearch">
        <label class="control-field">搜索规则名称
          <input v-model="search" type="search" maxlength="120">
        </label>
        <button type="submit" class="secondary-button">搜索</button>
      </form>
      <p v-if="list.loading.value" role="status">正在读取授权规则…</p>
      <p v-else-if="list.error.value" class="form-error" role="alert">
        {{ list.error.value }}
        <button type="button" class="secondary-button" @click="list.reload">
          重试
        </button>
      </p>
      <template v-else-if="list.data.value">
        <p v-if="!list.data.value.items.length" class="muted">
          {{ applied ? '没有匹配的授权规则。' : '暂无授权规则。' }}
        </p>
        <table v-else class="rules-table responsive-table" role="table">
          <thead>
            <tr>
              <th>规则名称</th>
              <th>授权对象</th>
              <th>医院范围</th>
              <th>有效期</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="rule in list.data.value.items"
              :key="rule.id"
              data-testid="named-rule-row"
            >
              <th scope="row">{{ rule.name }}</th>
              <td data-label="授权对象">
                {{ rule.group_id ? '用户组' : '个人' }} ·
                {{ rule.subject_name }}
              </td>
              <td data-label="医院范围" class="table-numeric">{{ rule.hospital_count }} 家医院</td>
              <td data-label="有效期">
                {{
                  rule.starts_at
                    ? formatApiDateTime(rule.starts_at) + ' 生效'
                    : '立即生效'
                }}
                <small>{{
                  rule.expires_at
                    ? formatApiDateTime(rule.expires_at) + ' 到期'
                    : '长期有效'
                }}</small>
              </td>
              <td data-label="操作">
                <div class="rule-actions">
                  <button
                    type="button"
                    class="secondary-button compact-button"
                    data-testid="named-rule-detail"
                    :aria-label="'查看 ' + rule.name"
                    @click="open('view', $event, rule.id)"
                  >
                    查看
                  </button>
                  <button
                    type="button"
                    class="secondary-button compact-button"
                    data-testid="named-rule-edit"
                    :aria-label="'编辑 ' + rule.name"
                    @click="open('edit', $event, rule.id)"
                  >
                    编辑
                  </button>
                </div>
              </td>
            </tr>
          </tbody>
        </table>
        <AccessPagination
          v-model:offset="offset"
          :total="list.data.value.total"
          :limit="pageSize"
          label="授权规则分页"
        />
      </template>
    </section>
    <NamedGrantRuleEditor
      v-if="editor"
      :key="JSON.stringify([editor.id, editor.mode, editor.saved])"
      :api="api"
      :rule-id="editor.id"
      :initial-mode="editor.mode"
      :saved="editor.saved"
      @close="close"
      @saved="saved"
    />
  </section>
</template>

<style scoped>
.rule-page {
  grid-template-columns: minmax(0, 1fr);
}
.rules-panel {
  min-width: 0;
}
.rule-list-heading,
.rule-actions {
  display: flex;
  align-items: center;
  gap: 0.5rem;
  flex-wrap: wrap;
}
.rule-list-heading h2 {
  margin: 0;
}
.rule-search {
  justify-content: flex-start;
  margin: 0.75rem 0;
}
.rule-search label {
  width: min(100%, 25rem);
}
.rules-table {
  width: 100%;
  min-width: 0;
}
.rules-table :is(td, th) {
  overflow-wrap: anywhere;
}
.rules-table small {
  display: block;
  color: var(--fe-muted);
}
@media (max-width: 760px) {
  .rules-table,
  .rules-table tbody,
  .rules-table td,
  .rules-table th {
    display: block;
  }
  .rules-table thead {
    display: none;
  }
  .rules-table tr {
    display: grid;
    gap: 5px;
    padding: 0.65rem 0;
    border-top: 1px solid var(--fe-border);
  }
  .rules-table td,
  .rules-table th {
    border: 0;
    padding: 0;
  }
}
</style>
