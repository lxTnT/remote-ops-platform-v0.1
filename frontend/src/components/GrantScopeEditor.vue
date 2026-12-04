<script setup lang="ts">
import {
  computed,
  inject,
  nextTick,
  onBeforeUnmount,
  onMounted,
  ref,
  shallowRef,
  watch,
} from 'vue'
import type {
  HospitalAccessGrant,
  HospitalGrantWindow,
  HospitalScopeInput,
  HospitalScopePreview,
  HospitalScopeSubject,
} from '@/api/admin'
import { ApiError, safeErrorMessage } from '@/api/platform'
import { formatApiDateTime } from '@/dateTime'
import AccessPicker from './AccessPicker.vue'
import GrantScopeHospitals from './GrantScopeHospitals.vue'
import {
  denyManagement,
  grantLabel,
  type AccessChoice,
  type ManagementClient,
} from './accessQueries'

const props = defineProps<{
  api: ManagementClient
  subject?: HospitalScopeSubject
  subjectLabel: string
  grant?: HospitalAccessGrant
}>()
const emit = defineEmits<{ close: []; saved: [changed: boolean] }>()
const deny = inject(denyManagement)
const dialog = ref<HTMLDialogElement | null>(null)
const heading = ref<HTMLElement | null>(null)
const resultHeading = ref<HTMLElement | null>(null)
const conflictHeading = ref<HTMLElement | null>(null)
const errorMessage = ref<HTMLElement | null>(null)
const added = ref<AccessChoice[]>([])
const removed = ref<HospitalAccessGrant[]>([])
const starts = ref('')
const ends = ref('')
const kind = ref<'group' | 'user'>('group')
const target = ref<AccessChoice | null>(null)
const choice = ref<'KEEP_TARGET' | 'USE_SOURCE' | undefined>()
const scopeReady = ref(false)
const scopeRevision = ref(0)
const conflict = shallowRef<HospitalScopePreview['conflict']>(null)
const controller = shallowRef<AbortController | null>(null)
const phase = ref<'preview' | 'save' | null>(null)
const review = shallowRef<{
  input: HospitalScopeInput
  result: HospitalScopePreview
} | null>(null)
const error = ref('')
const changeCount = computed(() => added.value.length + removed.value.length)
const saving = computed(() => phase.value === 'save')
const dispositions = {
  ADD: '新增',
  REMOVE: '移除',
  KEEP: '保留',
  UPDATE: '更新期限',
}
const sameTarget = computed(
  () =>
    !!target.value &&
    target.value.id ===
      (kind.value === 'group' ? props.grant?.group_id : props.grant?.user_id),
)
const canPreview = computed(
  () =>
    (props.grant
      ? !!target.value && !sameTarget.value
      : scopeReady.value &&
        changeCount.value > 0 &&
        changeCount.value <= 100) &&
    (!conflict.value || !!choice.value),
)

function invalidate() {
  if (phase.value === 'preview') {
    controller.value?.abort()
    controller.value = null
    phase.value = null
  }
  review.value = null
  error.value = ''
}
watch([added, removed, starts, ends, choice], invalidate, { flush: 'sync' })
watch(
  kind,
  () => {
    target.value = null
  },
  { flush: 'sync' },
)
watch(
  target,
  () => {
    invalidate()
    conflict.value = null
    choice.value = undefined
  },
  { flush: 'sync' },
)

function dates(window: HospitalGrantWindow) {
  return `${window.starts_at ? formatApiDateTime(window.starts_at) : '立即生效'} 至 ${window.expires_at ? formatApiDateTime(window.expires_at) : '长期有效'}`
}
function rowSubject(row: HospitalScopePreview['rows'][number]) {
  if (props.grant && row.disposition !== 'REMOVE') return target.value?.label
  return props.subjectLabel
}
function matchesSubject(
  row: HospitalScopePreview['rows'][number],
  subject: HospitalScopeSubject,
) {
  return (
    row.user_id === (subject.user_id ?? null) &&
    row.group_id === (subject.group_id ?? null)
  )
}
function matchesSelection(
  input: HospitalScopeInput,
  result: HospitalScopePreview,
) {
  if (input.kind === 'TRANSFER') {
    const source = props.grant
    return (
      !!source &&
      result.rows.length === 2 &&
      result.rows.every((row) => row.hospital_id === source.hospital_id) &&
      result.rows.some(
        (row) =>
          row.disposition === 'REMOVE' &&
          row.grant_id === source.id &&
          row.user_id === source.user_id &&
          row.group_id === source.group_id,
      ) &&
      result.rows.some(
        (row) =>
          row.disposition !== 'REMOVE' && matchesSubject(row, input.target),
      )
    )
  }
  const additions = new Set(input.add_hospital_ids)
  const removals = new Set(input.remove_grant_ids)
  const seen = new Set<string>()
  for (const row of result.rows) {
    if (!matchesSubject(row, input.subject) || seen.has(row.hospital_id))
      return false
    seen.add(row.hospital_id)
    if (row.disposition === 'REMOVE') {
      if (!row.grant_id || !removals.delete(row.grant_id)) return false
    } else if (row.disposition === 'KEEP') {
      additions.delete(row.hospital_id)
    } else if (row.disposition !== 'ADD' || !additions.delete(row.hospital_id))
      return false
  }
  return (
    !result.requires_choice &&
    !result.conflict &&
    !additions.size &&
    !removals.size
  )
}
function makeInput(): HospitalScopeInput | null {
  if (props.grant && target.value) {
    return {
      kind: 'TRANSFER',
      source_grant_id: props.grant.id,
      target:
        kind.value === 'group'
          ? { group_id: target.value.id }
          : { user_id: target.value.id },
      ...(choice.value ? { conflict_policy: choice.value } : {}),
    }
  }
  if (!props.subject) return null
  const start =
    added.value.length && starts.value ? new Date(starts.value) : null
  const end = added.value.length && ends.value ? new Date(ends.value) : null
  if (
    (start && !Number.isFinite(start.getTime())) ||
    (end && !Number.isFinite(end.getTime())) ||
    (start && end && end <= start)
  ) {
    error.value = '请输入有效时间，到期时间须晚于生效时间。'
    return null
  }
  return {
    kind: 'SCOPE',
    subject: props.subject,
    add_hospital_ids: added.value.map((item) => item.id),
    remove_grant_ids: removed.value.map((item) => item.id),
    starts_at: start?.toISOString() ?? null,
    expires_at: end?.toISOString() ?? null,
  }
}
function failed(cause: unknown, fallback: string) {
  if (cause instanceof ApiError && cause.status === 403) return deny?.()
  if (cause instanceof ApiError && cause.status === 409) {
    scopeRevision.value++
    conflict.value = null
    choice.value = undefined
    error.value = '授权或影响范围已发生变化，请重新预览。'
  } else error.value = safeErrorMessage(cause, fallback)
  void nextTick(() => errorMessage.value?.focus())
}
function begin(next: 'preview' | 'save') {
  const request = new AbortController()
  controller.value = request
  phase.value = next
  error.value = ''
  return request
}
function finish(request: AbortController) {
  if (controller.value === request) {
    controller.value = null
    phase.value = null
  }
}
async function preview() {
  if (phase.value || !canPreview.value || !props.api.previewHospitalGrantScope)
    return
  review.value = null
  const input = makeInput()
  if (!input) return
  const request = begin('preview')
  try {
    const result = await props.api.previewHospitalGrantScope(
      input,
      request.signal,
    )
    if (request.signal.aborted) return
    if (!matchesSelection(input, result)) {
      error.value = '预览结果与所选医院或对象不一致，请重新预览。'
      return
    }
    conflict.value = result.conflict
    if (
      !result.requires_choice &&
      result.preview_token &&
      (!result.conflict || choice.value)
    ) {
      review.value = { input, result }
    } else if (!result.requires_choice || !result.conflict) {
      error.value = '未能核对授权范围，请重新预览。'
    }
    void nextTick(() =>
      (result.requires_choice
        ? conflictHeading.value
        : resultHeading.value
      )?.focus(),
    )
  } catch (cause) {
    if (!request.signal.aborted) failed(cause, '授权范围预览失败，可重新预览。')
  } finally {
    finish(request)
  }
}
async function confirm() {
  const current = review.value
  if (!current || phase.value || !props.api.applyHospitalGrantScope) return
  const request = begin('save')
  try {
    const result = await props.api.applyHospitalGrantScope(
      {
        ...current.input,
        preview_token: current.result.preview_token,
      },
      request.signal,
    )
    if (!request.signal.aborted) emit('saved', result.changed)
  } catch (cause) {
    if (!request.signal.aborted) {
      review.value = null
      failed(cause, '提交结果未确认，请重新预览当前范围。')
    }
  } finally {
    finish(request)
  }
}
function close() {
  if (!saving.value) emit('close')
}
onMounted(() => {
  dialog.value?.showModal?.()
  heading.value?.focus()
})
onBeforeUnmount(() => {
  controller.value?.abort()
  dialog.value?.close?.()
})
</script>

<template>
  <dialog
    ref="dialog"
    class="modal-card scope-editor"
    aria-labelledby="scope-editor-title"
    data-testid="grant-scope-dialog"
    @cancel.prevent="close"
  >
    <header class="scope-header">
      <div>
        <h2 id="scope-editor-title" ref="heading" tabindex="-1">
          {{ grant ? '变更授权对象' : '编辑医院范围' }}
        </h2>
        <p v-if="grant">
          原授权：{{ grantLabel(grant) }} · {{ grant.hospital_name }}
        </p>
        <p v-else>授权对象：{{ subjectLabel }}</p>
      </div>
      <button
        class="secondary-button compact-button"
        type="button"
        :disabled="saving"
        @click="close"
      >
        关闭
      </button>
    </header>

    <template v-if="grant">
      <p class="muted">原有效期：{{ dates(grant) }}</p>
      <label class="control-field">新对象类型
        <select v-model="kind" :disabled="saving" data-testid="transfer-kind">
          <option value="group">用户组</option>
          <option value="user">个人运维账号</option>
        </select>
      </label>
      <AccessPicker
        :key="kind"
        v-model="target"
        :api="api"
        :kind="kind"
        :label="kind === 'group' ? '新用户组' : '新运维账号'"
        mode="results"
        :disabled="saving"
        data-testid="transfer-picker"
      />
      <p v-if="sameTarget" class="muted">请选择与原授权不同的对象。</p>
      <fieldset v-if="conflict" data-testid="scope-conflict" :disabled="saving">
        <legend ref="conflictHeading" tabindex="-1">
          目标已有该医院的授权
        </legend>
        <p>原授权期限：{{ dates(conflict.source_window) }}</p>
        <p>目标有效期：{{ dates(conflict.target_window) }}</p>
        <label><input
          v-model="choice"
          type="radio"
          name="scope-transfer-window"
          value="KEEP_TARGET"
        >保留目标期限</label>
        <label><input
          v-model="choice"
          type="radio"
          name="scope-transfer-window"
          value="USE_SOURCE"
        >使用原授权期限</label>
      </fieldset>
    </template>
    <template v-else-if="subject">
      <GrantScopeHospitals
        v-model:added="added"
        v-model:removed="removed"
        :api="api"
        :subject="subject"
        :disabled="saving"
        :revision="scopeRevision"
        @ready="scopeReady = $event"
      />
      <fieldset v-if="added.length" class="scope-window" :disabled="saving">
        <legend>新增医院的有效期</legend>
        <label class="control-field">生效时间（本地时间）<input
          v-model="starts"
          type="datetime-local"
        ><small v-if="!starts">立即生效</small></label>
        <label class="control-field">到期时间（本地时间）<input
          v-model="ends"
          type="datetime-local"
        ><small v-if="!ends">长期有效</small></label>
      </fieldset>
      <p v-if="changeCount > 100" role="alert" class="form-error">
        单次最多调整 100 家医院，请减少本次变更数量。
      </p>
    </template>
    <button
      class="secondary-button"
      type="button"
      :disabled="!!phase || !canPreview"
      data-testid="scope-preview"
      @click="preview"
    >
      {{ phase === 'preview' ? '正在预览…' : '预览变更' }}
    </button>
    <p
      v-if="error"
      ref="errorMessage"
      class="form-error"
      role="alert"
      tabindex="-1"
    >
      {{ error }}
    </p>
    <section
      v-if="review"
      class="scope-review"
      data-testid="scope-review"
      aria-label="变更预览"
    >
      <h3 ref="resultHeading" tabindex="-1">变更预览</h3>
      <div class="table-wrap">
        <table class="scope-rules">
          <thead>
            <tr>
              <th scope="col">变更</th>
              <th>医院</th>
              <th>授权对象</th>
              <th>有效期</th>
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="row in review.result.rows"
              :key="row.hospital_id + ':' + (row.user_id || row.group_id)"
            >
              <td class="scope-disposition">{{ dispositions[row.disposition] }}</td>
              <th scope="row">{{ row.hospital_name }}</th>
              <td data-field="授权对象">{{ rowSubject(row) }}</td>
              <td data-field="有效期">{{ dates(row) }}</td>
            </tr>
          </tbody>
        </table>
      </div>
      <section v-if="review.result.impact.length" data-testid="scope-impact">
        <h3>实际访问影响</h3>
        <section
          v-for="item in review.result.impact"
          :key="item.hospital_id"
          class="scope-impact"
        >
          <h4>{{ item.hospital_name }}</h4>
          <details
            v-for="category in ['gained', 'lost', 'retained'] as const"
            :key="category"
            :open="category === 'lost' && item.lost.length > 0"
          >
            <summary>
              {{
                { gained: '获得访问', lost: '失去访问', retained: '仍可访问' }[
                  category
                ]
              }}
              · {{ item[category].length }} 人
            </summary>
            <ul v-if="item[category].length">
              <li v-for="person in item[category]" :key="person.user_id">
                {{ person.name
                }}<span v-if="person.username">（{{ person.username }}）</span>
              </li>
            </ul>
          </details>
          <p class="muted">
            可能受影响的活动租约 {{ item.affected_active_leases }} 条，协作
            {{ item.affected_active_collaborations }} 条。
          </p>
        </section>
      </section>
      <button
        class="primary-button"
        type="button"
        :disabled="!!phase"
        data-testid="scope-confirm"
        @click="confirm"
      >
        {{ saving ? '保存中…' : '确认保存' }}
      </button>
    </section>
  </dialog>
</template>

<style scoped>
.scope-editor {
  width: min(720px, calc(100vw - 24px));
  max-height: calc(100dvh - 24px);
  overflow-y: auto;
  overflow-wrap: anywhere;
}
.scope-editor::backdrop {
  background: rgb(14 31 45 / 45%);
}
.scope-header,
.scope-window {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: start;
  gap: 10px;
}
.scope-header h2,
.scope-header p,
.scope-impact h4 {
  margin: 0;
}
.scope-header p {
  margin: 5px 0 12px;
}
.scope-editor fieldset {
  min-width: 0;
  border: 1px solid var(--fe-border);
  border-radius: 8px;
  margin: 12px 0;
  padding: 10px;
}
.scope-window {
  justify-content: flex-start;
}
.scope-editor > button {
  margin-top: 12px;
}
.scope-review {
  margin-top: 16px;
  border-top: 1px solid var(--fe-border);
}
.scope-rules { min-width: 0; }
.scope-rules th, .scope-rules td { white-space: normal; overflow-wrap: anywhere; }
.scope-disposition { font-weight: 700; }
@media (max-width: 600px) {
  .scope-rules thead {
    position: absolute;
    width: 1px;
    height: 1px;
    overflow: hidden;
    clip-path: inset(50%);
  }
  .scope-rules, .scope-rules tbody { display: block; }
  .scope-rules tbody tr {
    display: grid;
    grid-template-columns: 4rem minmax(0, 1fr);
    gap: 4px 6px;
    padding: 10px;
  }
  .scope-rules tbody tr + tr { border-top: 1px solid var(--fe-border); }
  .scope-rules tbody :is(td, th) { padding: 0; border: 0; background: transparent; }
  .scope-rules tbody th { font-size: inherit; color: var(--fe-ink); }
  .scope-rules [data-field] { grid-column: 2; }
  .scope-rules [data-field]::before {
    content: attr(data-field) '：';
    color: var(--fe-muted);
  }
}
.scope-impact {
  padding: 8px 0;
  border-bottom: 1px solid var(--fe-border);
}
.scope-impact details {
  padding: 0.2rem 0;
}
.scope-impact summary {
  cursor: pointer;
}
.scope-review > button {
  margin-top: 12px;
}
</style>
