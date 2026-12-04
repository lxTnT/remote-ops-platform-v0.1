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
  GrantRuleHospital,
  HospitalGrantWindow,
  NamedGrantRuleDetail,
  NamedGrantRuleInput,
  NamedGrantRulePreview,
} from '@/api/admin'
import { ApiError, safeErrorMessage } from '@/api/platform'
import { formatApiDateTime, parseApiDateTime } from '@/dateTime'
import AccessPicker from './AccessPicker.vue'
import {
  denyManagement,
  type AccessChoice,
  type ManagementClient,
} from './accessQueries'

const props = defineProps<{
  api: ManagementClient
  ruleId?: string
  initialMode: 'view' | 'create' | 'edit'
  saved?: boolean
}>()
const emit = defineEmits<{ close: []; saved: [id: string] }>()
const deny = inject(denyManagement)
const mode = ref(props.initialMode)
const baseline = shallowRef<NamedGrantRuleDetail | null>(null)
const name = ref('')
const kind = ref<'group' | 'user'>('group')
const subject = ref<AccessChoice | null>(null)
const selected = ref<AccessChoice[]>([])
const starts = ref('')
const ends = ref('')
const busy = ref<'load' | 'preview' | 'apply' | null>(null)
const failure = ref('')
const needsReload = ref(false)
const conflicts = ref<string[]>([])
const review = shallowRef<{
  input: NamedGrantRuleInput
  result: NamedGrantRulePreview
} | null>(null)
const dialog = ref<HTMLDialogElement | null>(null)
const heading = ref<HTMLElement | null>(null)
const reviewHeading = ref<HTMLElement | null>(null)
const errorPanel = ref<HTMLElement | null>(null)
let active: AbortController | null = null

function localMinute(value: string | null): string {
  const date = value ? parseApiDateTime(value) : null
  if (!date) return ''
  const parts = [
    date.getMonth() + 1,
    date.getDate(),
    date.getHours(),
    date.getMinutes(),
  ].map((part) => String(part).padStart(2, '0'))
  return `${date.getFullYear()}-${parts[0]}-${parts[1]}T${parts[2]}:${parts[3]}`
}
function dateInput(
  value: string,
  original: string | null,
): string | null | undefined {
  if (value === localMinute(original)) return original
  if (!value) return null
  const parsed = new Date(value)
  if (!Number.isFinite(parsed.getTime())) return undefined
  const iso = parsed.toISOString()
  return localMinute(iso) === value ? iso : undefined
}
function windowLabel(window: HospitalGrantWindow): string {
  return `${window.starts_at ? formatApiDateTime(window.starts_at) : '立即生效'} 至 ${window.expires_at ? formatApiDateTime(window.expires_at) : '长期有效'}`
}
const originalIds = computed(
  () => new Set(baseline.value?.hospitals.map((hospital) => hospital.id)),
)
const changeCount = computed(() => {
  const additions = selected.value.filter(
    (hospital) => !originalIds.value.has(hospital.id),
  ).length
  const old = baseline.value
  if (
    old &&
    (kind.value !== (old.group_id ? 'group' : 'user') ||
      subject.value?.id !== (old.user_id ?? old.group_id) ||
      starts.value !== localMinute(old.starts_at) ||
      ends.value !== localMinute(old.expires_at))
  )
    return originalIds.value.size + additions
  return (
    additions + originalIds.value.size - (selected.value.length - additions)
  )
})
const dirty = computed(() => {
  const old = baseline.value
  return (
    !old ||
    old.name !== name.value.trim() ||
    subject.value?.id !== (old.user_id ?? old.group_id) ||
    kind.value !== (old.group_id ? 'group' : 'user') ||
    changeCount.value > 0 ||
    starts.value !== localMinute(old.starts_at) ||
    ends.value !== localMinute(old.expires_at)
  )
})
const canPreview = computed(
  () =>
    !!name.value.trim() &&
    !!subject.value &&
    dirty.value &&
    (!props.ruleId ? selected.value.length > 0 : !!baseline.value) &&
    changeCount.value <= 100 &&
    !busy.value &&
    !needsReload.value,
)

function begin(phase: NonNullable<typeof busy.value>) {
  active?.abort()
  const request = new AbortController()
  active = request
  busy.value = phase
  failure.value = ''
  conflicts.value = []
  return request
}
function finish(request: AbortController) {
  if (active === request) {
    active = null
    busy.value = null
  }
}
function error(cause: unknown, fallback: string) {
  if (cause instanceof ApiError && cause.status === 403) {
    deny?.()
    return
  }
  if (cause instanceof ApiError && cause.code === 'GRANT_RULE_PREVIEW_STALE') {
    needsReload.value = !!props.ruleId
    failure.value = props.ruleId
      ? '规则或影响范围已变化。请重新读取当前规则，核对后再办理。'
      : '授权范围已变化，请重新预览。'
  } else if (
    cause instanceof ApiError &&
    cause.code === 'GRANT_RULE_HOSPITAL_CONFLICT'
  ) {
    failure.value = '所选对象的部分医院已有其他规则授权，请调整医院或授权对象。'
    if (Array.isArray(cause.details)) {
      conflicts.value = cause.details.flatMap((row) =>
        row && typeof row.hospital_name === 'string'
          ? [
              typeof row.rule_name === 'string'
                ? `${row.hospital_name} · ${row.rule_name}`
                : row.hospital_name,
            ]
          : [],
      )
    }
  } else failure.value = safeErrorMessage(cause, fallback)
  void nextTick(() => errorPanel.value?.focus())
}
function invalidate() {
  if (busy.value === 'preview') {
    active?.abort()
    active = null
    busy.value = null
  }
  review.value = null
  if (!needsReload.value) failure.value = ''
  conflicts.value = []
}
watch(
  kind,
  () => {
    subject.value = null
  },
  { flush: 'sync' },
)
watch([name, kind, subject, selected, starts, ends], invalidate, {
  flush: 'sync',
})

async function load() {
  const id = props.ruleId
  if (!id || busy.value === 'apply') return
  const request = begin('load')
  review.value = null
  try {
    const data = await props.api.getGrantRule!(id, request.signal)
    if (request.signal.aborted) return
    if (
      data.id !== id ||
      !data.revision_token ||
      data.hospital_count !== data.hospitals.length ||
      new Set(data.hospitals.map((h) => h.id)).size !== data.hospitals.length
    )
      throw new Error('Incomplete rule')
    baseline.value = data
    needsReload.value = false
    name.value = data.name
    kind.value = data.group_id ? 'group' : 'user'
    subject.value = {
      id: (data.group_id ?? data.user_id)!,
      label: data.subject_name,
    }
    selected.value = data.hospitals.map((h) => ({ id: h.id, label: h.name }))
    starts.value = localMinute(data.starts_at)
    ends.value = localMinute(data.expires_at)
  } catch (cause) {
    if (!request.signal.aborted) error(cause, '授权规则详情读取失败。')
  } finally {
    finish(request)
  }
}
function draft(): NamedGrantRuleInput | null {
  if (!subject.value) return null
  const old = baseline.value
  const start = dateInput(starts.value, old?.starts_at ?? null)
  const end = dateInput(ends.value, old?.expires_at ?? null)
  if (
    start === undefined ||
    end === undefined ||
    (start && end && utcKey(start) >= utcKey(end))
  ) {
    failure.value = '请输入有效的生效与到期时间，到期须晚于生效。'
    return null
  }
  return {
    ...(old ? { rule_id: old.id, expected_revision: old.revision_token } : {}),
    name: name.value.trim(),
    subject:
      kind.value === 'group'
        ? { group_id: subject.value.id }
        : { user_id: subject.value.id },
    hospital_ids: selected.value.map((h) => h.id),
    starts_at: start,
    expires_at: end,
  }
}
// API dates are UTC and can include microseconds; JavaScript Date would drop them.
function utcKey(value: string): string {
  const [seconds, fraction = ''] = value
    .replace(/(?:Z|\+00:00)$/, '')
    .split('.')
  return seconds + '.' + fraction.padEnd(6, '0')
}
function sameIds(rows: GrantRuleHospital[], ids: Set<string>): boolean {
  return (
    rows.length === ids.size &&
    new Set(rows.map((h) => h.id)).size === ids.size &&
    rows.every((h) => ids.has(h.id))
  )
}
function matches(
  input: NamedGrantRuleInput,
  result: NamedGrantRulePreview,
): boolean {
  const chosen = new Set(input.hospital_ids)
  return (
    !!result.preview_token &&
    result.rule_id === (input.rule_id ?? null) &&
    sameIds(
      result.added,
      new Set(input.hospital_ids.filter((id) => !originalIds.value.has(id))),
    ) &&
    sameIds(
      result.removed,
      new Set([...originalIds.value].filter((id) => !chosen.has(id))),
    ) &&
    sameIds(
      result.retained,
      new Set(input.hospital_ids.filter((id) => originalIds.value.has(id))),
    )
  )
}
async function preview() {
  if (!canPreview.value) return
  const input = draft()
  if (!input) return
  const request = begin('preview')
  review.value = null
  try {
    const result = await props.api.previewGrantRule!(input, request.signal)
    if (request.signal.aborted) return
    if (!matches(input, result)) throw new Error('Preview selection mismatch')
    review.value = { input, result }
    void nextTick(() => reviewHeading.value?.focus())
  } catch (cause) {
    if (!request.signal.aborted) error(cause, '规则预览失败，请重新核对。')
  } finally {
    finish(request)
  }
}
async function confirm() {
  const current = review.value
  if (!current || busy.value || needsReload.value) return
  const request = begin('apply')
  try {
    const saved = await props.api.applyGrantRule!(
      { ...current.input, preview_token: current.result.preview_token },
      request.signal,
    )
    if (request.signal.aborted) return
    if (!saved.rule_id || (props.ruleId && saved.rule_id !== props.ruleId))
      throw new Error('Rule save result mismatch')
    emit('saved', saved.rule_id)
  } catch (cause) {
    if (!request.signal.aborted) {
      review.value = null
      error(cause, '保存结果待核对，请从规则列表重新读取。')
    }
  } finally {
    finish(request)
  }
}
function close() {
  if (busy.value !== 'apply') emit('close')
}
onMounted(() => {
  dialog.value?.showModal?.()
  heading.value?.focus()
  void load()
})
onBeforeUnmount(() => {
  active?.abort()
  dialog.value?.close?.()
})
</script>

<template>
  <dialog
    ref="dialog"
    class="modal-card rule-editor"
    data-testid="named-rule-editor"
    aria-labelledby="named-rule-title"
    @cancel.prevent="close"
  >
    <header class="editor-header">
      <h2 id="named-rule-title" ref="heading" tabindex="-1">
        {{
          mode === 'create'
            ? '新建授权规则'
            : mode === 'view'
              ? '规则详情'
              : '编辑授权规则'
        }}
      </h2>
      <button
        type="button"
        class="secondary-button compact-button"
        :disabled="busy === 'apply'"
        @click="close"
      >
        关闭
      </button>
    </header>
    <p v-if="saved && mode === 'view'" role="status" class="notice">
      规则已保存。
    </p>
    <p v-if="busy === 'load'" role="status">正在读取当前规则…</p>
    <div
      v-if="failure"
      ref="errorPanel"
      tabindex="-1"
      role="alert"
      class="form-error"
    >
      {{ failure }}
      <ul v-if="conflicts.length">
        <li v-for="conflict in conflicts" :key="conflict">{{ conflict }}</li>
      </ul>
      <button
        v-if="ruleId && (needsReload || !baseline)"
        type="button"
        class="secondary-button compact-button"
        :disabled="!!busy"
        @click="load"
      >
        {{ needsReload ? '放弃草稿并重新读取' : '重新读取' }}
      </button>
    </div>
    <template v-if="busy !== 'load' && (baseline || mode === 'create')">
      <template v-if="mode === 'view' && baseline">
        <dl class="rule-meta">
          <dt>规则名称</dt>
          <dd>{{ baseline.name }}</dd>
          <dt>授权对象</dt>
          <dd>
            {{ baseline.group_id ? '用户组' : '个人' }} ·
            {{ baseline.subject_name }}
          </dd>
          <dt>有效期</dt>
          <dd>{{ windowLabel(baseline) }}</dd>
        </dl>
        <section data-testid="named-rule-hospitals" aria-label="医院明细">
          <h3>医院范围 · {{ baseline.hospital_count }} 家</h3>
          <ul class="hospital-names">
            <li v-for="h in baseline.hospitals" :key="h.id">{{ h.name }}</li>
          </ul>
        </section>
        <button type="button" class="secondary-button" @click="mode = 'edit'">
          编辑规则
        </button>
      </template>
      <template v-else>
        <div class="rule-fields">
          <label class="control-field">规则名称<input
            v-model="name"
            maxlength="120"
            data-testid="rule-name"
            :disabled="busy === 'apply'"
          ></label>
          <label class="control-field">授权对象类型<select
            v-model="kind"
            data-testid="rule-subject-kind"
            :disabled="busy === 'apply'"
          >
            <option value="group">用户组</option>
            <option value="user">个人运维账号</option>
          </select></label>
        </div>
        <AccessPicker
          :key="kind"
          v-model="subject"
          :api="api"
          :kind="kind"
          mode="results"
          :label="kind === 'group' ? '用户组' : '运维账号'"
          :disabled="busy === 'apply'"
          data-testid="rule-subject-picker"
        />
        <div class="rule-fields">
          <label class="control-field">生效时间（本地时间）<input
            v-model="starts"
            type="datetime-local"
            data-testid="rule-start"
            :disabled="busy === 'apply'"
          ><small v-if="!starts">立即生效</small></label>
          <label class="control-field">到期时间（本地时间）<input
            v-model="ends"
            type="datetime-local"
            data-testid="rule-end"
            :disabled="busy === 'apply'"
          ><small v-if="!ends">长期有效</small></label>
        </div>
        <AccessPicker
          v-model:choices="selected"
          :api="api"
          kind="hospital"
          mode="multiple"
          label="医院"
          :max-selections="originalIds.size + 100"
          :disabled="busy === 'apply'"
          data-testid="rule-hospital-picker"
        />
        <p v-if="changeCount > 100" class="form-error">
          本次会影响 {{ changeCount }} 家医院，一次最多可变更 100
          家。仅改规则名称可保留原有范围。
        </p>
        <button
          type="button"
          class="primary-button"
          data-testid="rule-preview"
          :disabled="!canPreview"
          @click="preview"
        >
          预览规则
        </button>
        <p v-if="busy === 'preview'" role="status">正在核对变更影响…</p>
        <section
          v-if="review"
          class="rule-review"
          data-testid="rule-review"
          aria-label="规则变更预览"
        >
          <h3 ref="reviewHeading" tabindex="-1">规则变更预览</h3>
          <p v-if="baseline" class="muted">
            原规则：{{ baseline.name }} · {{ baseline.subject_name }} ·
            {{ windowLabel(baseline) }}
          </p>
          <p>
            保存后：{{ review.input.name }} · {{ subject?.label }} ·
            {{ windowLabel(review.input) }}
          </p>
          <p>
            新增 {{ review.result.added.length }} 家，移除
            {{ review.result.removed.length }} 家，保留
            {{ review.result.retained.length }} 家。
          </p>
          <p v-if="!review.input.hospital_ids.length" class="notice">
            保存后此规则的医院范围将清空。
          </p>
          <details
            v-for="item in [
              { label: '新增医院', rows: review.result.added },
              { label: '移除医院', rows: review.result.removed },
              { label: '保留医院', rows: review.result.retained },
            ].filter((x) => x.rows.length)"
            :key="item.label"
            :open="item.label !== '保留医院'"
          >
            <summary>{{ item.label }} · {{ item.rows.length }} 家</summary>
            <ul class="hospital-names">
              <li v-for="h in item.rows" :key="h.id">{{ h.name }}</li>
            </ul>
          </details>
          <details v-if="review.result.impact.length">
            <summary>
              人员和会话影响 · {{ review.result.impact.length }} 家医院
            </summary>
            <section
              v-for="item in review.result.impact"
              :key="item.hospital_id"
              class="rule-impact"
            >
              <h4>{{ item.hospital_name }}</h4>
              <details
                v-for="people in [
                  { label: '获得访问', list: item.gained },
                  { label: '失去访问', list: item.lost },
                  { label: '仍可访问', list: item.retained },
                ]"
                :key="people.label"
              >
                <summary>
                  {{ people.label }} · {{ people.list.length }} 人
                </summary>
                <ul>
                  <li v-for="person in people.list" :key="person.user_id">
                    {{ person.name
                    }}<span v-if="person.username">（{{ person.username }}）</span>
                  </li>
                </ul>
              </details>
              <p>
                可能受影响的活动租约 {{ item.affected_active_leases }} 条，协作
                {{ item.affected_active_collaborations }} 条。
              </p>
            </section>
          </details>
          <button
            type="button"
            class="primary-button"
            data-testid="rule-confirm"
            :disabled="!!busy"
            @click="confirm"
          >
            {{ busy === 'apply' ? '保存中…' : '确认保存' }}
          </button>
        </section>
      </template>
    </template>
  </dialog>
</template>

<style scoped>
.rule-editor {
  width: min(750px, calc(100vw - 24px));
  max-height: calc(100dvh - 24px);
  overflow: auto;
  overflow-wrap: anywhere;
}
.rule-editor::backdrop {
  background: rgb(14 31 45 / 45%);
}
.editor-header,
.rule-fields {
  display: flex;
  align-items: baseline;
  gap: 10px;
  flex-wrap: wrap;
}
.editor-header {
  justify-content: space-between;
}
.editor-header h2 {
  margin: 0;
}
.rule-fields {
  margin: 12px 0;
  align-items: start;
}
.rule-fields label {
  flex: 1 1 13rem;
  min-width: 0;
}
.rule-editor :deep(.access-selection-list ul),
.rule-editor :deep(.access-picker-results),
.hospital-names {
  max-height: 12rem;
  overflow: auto;
}
.rule-editor :deep(.access-selection-list ul) {
  max-height: 6rem;
}
.rule-editor > .primary-button,
.rule-review button {
  margin-top: 12px;
}
.rule-meta {
  display: grid;
  grid-template-columns: auto 1fr;
  gap: 7px 14px;
}
.rule-meta dd {
  margin: 0;
}
.rule-meta dt {
  color: var(--fe-muted);
}
.rule-review {
  margin-top: 14px;
  border-top: 1px solid var(--fe-border);
}
.rule-review details {
  margin: 6px 0;
}
.rule-review summary {
  cursor: pointer;
  padding: 3px 0;
}
.rule-impact {
  border-inline-start: 2px solid var(--fe-border);
  padding-inline-start: 10px;
}
.rule-impact h4 {
  margin: 0.5rem 0;
}
</style>
