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
  HospitalGrantChangeInput,
  HospitalGrantChangePreview,
  HospitalGrantWindow,
} from '@/api/admin'
import { ApiError, safeErrorMessage } from '@/api/platform'
import { formatApiDateTime, parseApiDateTime } from '@/dateTime'
import {
  denyManagement,
  grantLabel,
  type ManagementClient,
} from './accessQueries'

const props = defineProps<{
  api: ManagementClient
  grant: HospitalAccessGrant
  action: HospitalGrantChangeInput['action']
}>()
const emit = defineEmits<{ close: []; saved: [changed: boolean] }>()
const deny = inject(denyManagement)
const dialog = ref<HTMLDialogElement | null>(null)
const closeButton = ref<HTMLButtonElement | null>(null)
const impact = ref<HTMLElement | null>(null)
const errorMessage = ref<HTMLElement | null>(null)
const request = shallowRef<AbortController | null>(null)
const phase = ref<'preview' | 'save' | null>(null)
const error = ref('')
const review = shallowRef<{
  input: HospitalGrantChangeInput
  preview: HospitalGrantChangePreview
} | null>(null)
const reschedule = computed(() => props.action === 'RESCHEDULE')

function localMinute(parsed: Date): string {
  const month = String(parsed.getMonth() + 1).padStart(2, '0')
  const day = String(parsed.getDate()).padStart(2, '0')
  const hour = String(parsed.getHours()).padStart(2, '0')
  const minute = String(parsed.getMinutes()).padStart(2, '0')
  return `${parsed.getFullYear()}-${month}-${day}T${hour}:${minute}`
}

function localInput(value: string | null): string {
  const parsed = value ? parseApiDateTime(value) : null
  return parsed ? localMinute(parsed) : ''
}

function formatWindow({ starts_at, expires_at }: HospitalGrantWindow): string {
  const start = starts_at ? formatApiDateTime(starts_at) : '立即生效'
  const end = expires_at ? formatApiDateTime(expires_at) : '长期有效'
  return `${start} 至 ${end}`
}

const initialStart = localInput(props.grant.starts_at)
const initialEnd = localInput(props.grant.expires_at)
const starts = ref(initialStart)
const ends = ref(initialEnd)
const dirty = computed(
  () => starts.value !== initialStart || ends.value !== initialEnd,
)
const extendsOnly = computed(() => {
  const previousEnd = props.grant.expires_at
  return (
    reschedule.value &&
    !!previousEnd &&
    starts.value === initialStart &&
    ends.value !== initialEnd &&
    (!ends.value || new Date(ends.value).getTime() > Date.parse(previousEnd))
  )
})

function iso(value: string, initial: string, previous: string | null) {
  // The editor uses minute precision. Preserve seconds and fractional seconds
  // on any field the administrator did not change.
  if (value === initial) return previous
  if (!value) return null
  const parsed = new Date(value)
  return Number.isNaN(parsed.getTime()) || localMinute(parsed) !== value
    ? undefined
    : parsed.toISOString()
}

function showError(message: string) {
  error.value = message
  void nextTick(() => errorMessage.value?.focus())
}

function requestInput(): HospitalGrantChangeInput | null {
  if (!reschedule.value) return { action: 'REVOKE' }
  const start = iso(starts.value, initialStart, props.grant.starts_at)
  const end = iso(ends.value, initialEnd, props.grant.expires_at)
  if (
    start === undefined ||
    end === undefined ||
    (start && end && Date.parse(end) <= Date.parse(start))
  ) {
    showError('请输入有效时间，到期时间须晚于生效时间。')
    return null
  }
  return { action: 'RESCHEDULE', starts_at: start, expires_at: end }
}

function begin(nextPhase: 'preview' | 'save') {
  request.value?.abort()
  const controller = new AbortController()
  request.value = controller
  phase.value = nextPhase
  error.value = ''
  return controller
}

function finish(controller: AbortController) {
  if (request.value === controller) {
    request.value = null
    phase.value = null
  }
}

function readError(cause: unknown, fallback: string) {
  if (cause instanceof ApiError && cause.status === 403) return deny?.()
  if (
    cause instanceof ApiError &&
    cause.code === 'HOSPITAL_ACCESS_CHANGE_PREVIEW_STALE'
  ) {
    showError('授权或受影响对象已有变化，请重新预览后再确认。')
    return
  }
  showError(safeErrorMessage(cause, fallback))
}

function canExtendWithoutConfirmation(
  preview: HospitalGrantChangePreview,
): boolean {
  return (
    extendsOnly.value &&
    preview.previous.starts_at === props.grant.starts_at &&
    preview.previous.expires_at === props.grant.expires_at &&
    !preview.lost.length &&
    !preview.future_effects.some(({ lost }) => lost.length) &&
    !preview.affected_active_leases &&
    !preview.affected_active_collaborations
  )
}

async function commit(
  input: HospitalGrantChangeInput,
  preview: HospitalGrantChangePreview,
) {
  const save = props.api.changeHospitalGrant
  if (!save || phase.value === 'save') return
  const controller = begin('save')
  try {
    const { changed } = await save(
      props.grant.id,
      {
        ...input,
        preview_token: preview.preview_token,
      },
      controller.signal,
    )
    if (!controller.signal.aborted) emit('saved', changed)
  } catch (cause) {
    if (!controller.signal.aborted) {
      review.value = null
      readError(cause, '提交结果未确认，请刷新授权列表并重新预览。')
    }
  } finally {
    finish(controller)
  }
}

async function previewChange() {
  const preview = props.api.previewHospitalGrantChange
  if (!preview || phase.value || (reschedule.value && !dirty.value)) return
  const input = requestInput()
  if (!input) return
  const immediate = extendsOnly.value && !error.value && !review.value
  review.value = null
  const controller = begin('preview')
  try {
    const result = await preview(props.grant.id, input, controller.signal)
    if (controller.signal.aborted) return
    if (
      result.grant_id !== props.grant.id ||
      result.hospital_id !== props.grant.hospital_id ||
      result.action !== input.action ||
      !result.preview_token
    ) {
      showError('预览结果与所选规则不一致，请重新预览。')
      return
    }
    review.value = { input, preview: result }
    if (immediate && canExtendWithoutConfirmation(result)) {
      await commit(input, result)
      return
    }
    void nextTick(() => impact.value?.focus())
  } catch (cause) {
    if (!controller.signal.aborted) readError(cause, '影响预览失败，请重试。')
  } finally {
    finish(controller)
  }
}

function confirmChange() {
  if (!phase.value && review.value)
    void commit(review.value.input, review.value.preview)
}

function close() {
  if (phase.value !== 'save') emit('close')
}

watch(
  [starts, ends],
  () => {
    if (phase.value === 'preview') {
      request.value?.abort()
      request.value = null
      phase.value = null
    }
    review.value = null
    error.value = ''
  },
  { flush: 'sync' },
)

onMounted(() => {
  dialog.value?.showModal?.()
  closeButton.value?.focus()
  if (!reschedule.value) void previewChange()
})

onBeforeUnmount(() => {
  request.value?.abort()
  dialog.value?.close?.()
})
</script>

<template>
  <dialog
    ref="dialog"
    class="modal-card grant-change-dialog"
    data-testid="grant-change-dialog"
    aria-labelledby="grant-change-title"
    @cancel.prevent="close"
  >
    <header class="grant-change-header">
      <div>
        <h2 id="grant-change-title">
          {{ reschedule ? '修改有效期' : '撤销医院授权' }}
        </h2>
        <p>{{ grant.hospital_name }} · {{ grantLabel(grant) }}</p>
      </div>
      <button
        ref="closeButton"
        type="button"
        class="secondary-button compact-button"
        :disabled="phase === 'save'"
        @click="close"
      >
        关闭
      </button>
    </header>
    <p v-if="!reschedule || !review" class="muted">
      原有效期：{{ formatWindow(review?.preview.previous ?? grant) }}
    </p>
    <form
      v-if="reschedule"
      class="grant-change-fields"
      @submit.prevent="previewChange"
    >
      <label class="control-field">
        <span>生效时间（本地时间）</span>
        <input
          v-model="starts"
          type="datetime-local"
          data-testid="grant-change-start"
          :disabled="phase === 'save'"
        >
        <small v-if="!starts">立即生效</small>
      </label>
      <label class="control-field">
        <span>到期时间（本地时间）</span>
        <input
          v-model="ends"
          type="datetime-local"
          data-testid="grant-change-end"
          :disabled="phase === 'save'"
        >
        <small v-if="!ends">长期有效</small>
      </label>
      <button
        type="submit"
        class="secondary-button"
        data-testid="grant-change-preview-button"
        :disabled="!!phase || !dirty"
      >
        {{
          review || error
            ? '重新预览'
            : extendsOnly
              ? '保存有效期'
              : '预览影响'
        }}
      </button>
    </form>
    <button
      v-else-if="!phase && !review"
      type="button"
      class="secondary-button"
      data-testid="grant-change-preview-button"
      @click="previewChange"
    >
      重新预览
    </button>
    <p v-if="phase" class="muted" role="status">
      {{ phase === 'preview' ? '正在核对影响…' : '正在提交变更…' }}
    </p>
    <p
      v-if="error"
      ref="errorMessage"
      role="alert"
      class="form-error"
      tabindex="-1"
    >
      {{ error }}
    </p>

    <section
      v-if="review"
      ref="impact"
      class="grant-change-impact"
      data-testid="grant-change-impact"
      aria-labelledby="grant-impact-heading"
      tabindex="-1"
    >
      <h3 id="grant-impact-heading">影响预览</h3>
      <p class="muted">
        核对时间：{{ formatApiDateTime(review.preview.as_of) }}
      </p>
      <dl v-if="review.preview.proposed" class="grant-change-windows">
        <dt>修改前</dt>
        <dd>{{ formatWindow(review.preview.previous) }}</dd>
        <dt>修改后</dt>
        <dd>{{ formatWindow(review.preview.proposed) }}</dd>
      </dl>
      <details data-testid="grant-change-lost" open>
        <summary>立即失去访问 · {{ review.preview.lost.length }} 人</summary>
        <ul v-if="review.preview.lost.length">
          <li v-for="person in review.preview.lost" :key="person.user_id">
            {{ person.name
            }}<span v-if="person.username">（{{ person.username }}）</span>
          </li>
        </ul>
      </details>
      <details data-testid="grant-change-retained">
        <summary>仍可访问 · {{ review.preview.retained.length }} 人</summary>
        <ul v-if="review.preview.retained.length">
          <li v-for="person in review.preview.retained" :key="person.user_id">
            {{ person.name
            }}<span v-if="person.username">（{{ person.username }}）</span>
          </li>
        </ul>
      </details>
      <details v-if="review.preview.gained.length">
        <summary>立即获得访问 · {{ review.preview.gained.length }} 人</summary>
        <ul>
          <li v-for="person in review.preview.gained" :key="person.user_id">
            {{ person.name
            }}<span v-if="person.username">（{{ person.username }}）</span>
          </li>
        </ul>
      </details>
      <template v-if="review.preview.future_effects.length">
        <p class="muted">未来失权人数按当前已有规则估算。</p>
        <details
          v-for="effect in review.preview.future_effects"
          :key="effect.at"
          data-testid="grant-change-future"
        >
          <summary>
            {{ formatApiDateTime(effect.at) }} · 预计失权
            {{ effect.lost.length }} 人
          </summary>
          <ul v-if="effect.lost.length">
            <li v-for="person in effect.lost" :key="person.user_id">
              {{ person.name
              }}<span v-if="person.username">（{{ person.username }}）</span>
            </li>
          </ul>
        </details>
      </template>
      <p class="muted" data-testid="grant-change-activity">
        可能受影响的活动租约
        {{ review.preview.affected_active_leases }} 条，协作
        {{ review.preview.affected_active_collaborations }} 条。
      </p>
      <button
        type="button"
        class="primary-button"
        :class="{ 'danger-button': !reschedule }"
        data-testid="grant-change-confirm"
        :disabled="!!phase"
        @click="confirmChange"
      >
        {{ reschedule ? '确认修改' : '确认撤销' }}
      </button>
    </section>
  </dialog>
</template>

<style scoped>
.grant-change-dialog {
  width: min(680px, calc(100vw - 24px));
  max-height: calc(100dvh - 24px);
  overflow-y: auto;
  overflow-wrap: anywhere;
}
.grant-change-dialog::backdrop {
  background: rgb(14 31 45 / 45%);
}
.grant-change-header,
.grant-change-fields {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: flex-start;
  gap: 12px;
}
.grant-change-header h2,
.grant-change-header p,
.grant-change-impact h3 {
  margin: 0;
}
.grant-change-fields {
  justify-content: flex-start;
  align-items: end;
}
.grant-change-fields label {
  min-width: 0;
}
.grant-change-impact {
  margin-top: 14px;
  padding-top: 14px;
  border-top: 1px solid var(--fe-border);
}
.grant-change-impact details {
  padding: 6px 0;
}
.grant-change-impact summary {
  cursor: pointer;
}
.grant-change-impact ul {
  margin: 6px 0;
}
.grant-change-windows {
  display: grid;
  grid-template-columns: auto minmax(0, 1fr);
  gap: 6px 12px;
}
.grant-change-windows dd {
  margin: 0;
}
</style>
