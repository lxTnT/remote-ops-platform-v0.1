<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { ApiError, safeErrorMessage, type PlatformApi } from '@/api/platform'
import { durationLabel, useWorkspaceDuration } from '@/workspaceRequestDuration'

const props = defineProps<{ api: PlatformApi; userId: string }>()
const {
  policy,
  error: readError,
  reload,
} = useWorkspaceDuration(
  () => props.api,
  () => props.userId,
)
const optionText = ref('')
const defaultRequest = ref(0)
const defaultRenew = ref(0)
const maximum = ref(0)
const message = ref('')
const error = ref('')
const conflict = ref(false)
const saving = ref(false)
const owner = new AbortController()
onBeforeUnmount(() => owner.abort())
watch(policy, (current) => {
  if (!current) return
  optionText.value = current.options_minutes.join('、')
  defaultRequest.value = current.default_request_minutes
  defaultRenew.value = current.default_renew_minutes
  maximum.value = current.max_minutes
  conflict.value = false
})

const options = computed(() => {
  const tokens = optionText.value.trim().split(/[、,，\s]+/)
  return tokens.every((token) => /^\d+$/.test(token)) ? tokens.map(Number) : []
})
function validate(): string {
  if (
    !Number.isInteger(maximum.value) ||
    maximum.value < 1 ||
    maximum.value > 2880
  )
    return '时长上限应为 1 至 2880 的整数分钟。'
  const values = options.value
  if (
    !values.length ||
    values.length > 16 ||
    new Set(values).size !== values.length ||
    values.some((value) => value < 1 || value > maximum.value)
  )
    return '请输入 1 至 16 个不同的正整数档位，每个档位均须小于或等于上限。'
  if (
    !values.includes(defaultRequest.value) ||
    !values.includes(defaultRenew.value)
  )
    return '请在可选档位中选择默认申请和默认续用时长。'
  return ''
}
async function save() {
  const current = policy.value
  if (
    !current ||
    saving.value ||
    conflict.value ||
    !props.api.updateWorkspaceDurationPolicy
  )
    return
  message.value = ''
  error.value = validate()
  if (error.value) return
  saving.value = true
  try {
    const saved = await props.api.updateWorkspaceDurationPolicy(
      {
        revision: current.revision,
        options_minutes: options.value,
        default_request_minutes: defaultRequest.value,
        default_renew_minutes: defaultRenew.value,
        max_minutes: maximum.value,
      },
      owner.signal,
    )
    if (owner.signal.aborted) return
    policy.value = saved
    message.value = '已保存，后续申请和续用使用新策略。'
  } catch (cause) {
    if (owner.signal.aborted) return
    conflict.value = cause instanceof ApiError && cause.status === 409
    error.value = conflict.value
      ? '策略已被其他管理员更新，请重新载入后核对。'
      : safeErrorMessage(cause, '时长策略保存失败。')
  } finally {
    if (!owner.signal.aborted) saving.value = false
  }
}
function reread() {
  message.value = ''
  error.value = ''
  reload()
}
</script>

<template>
  <section class="panel" aria-labelledby="duration-title">
    <div class="panel-heading">
      <h2 id="duration-title">工作空间时长</h2>
      <button
        class="secondary-button"
        type="button"
        :disabled="saving"
        @click="reread"
      >
        重新载入
      </button>
    </div>
    <p v-if="readError" class="form-error" role="alert">{{ readError }}</p>
    <p v-else-if="!policy" class="muted" role="status">正在读取时长策略…</p>
    <template v-else>
      <p>
        当前申请默认
        {{ durationLabel(policy.default_request_minutes) }}，续用默认
        {{ durationLabel(policy.default_renew_minutes) }}，上限
        {{ durationLabel(policy.max_minutes) }}。
      </p>
      <form
        class="environment-form"
        data-testid="duration-policy-form"
        @submit.prevent="save"
      >
        <label class="full-width">可选时长（分钟）
          <input
            v-model="optionText"
            required
            maxlength="120"
            :disabled="saving"
            aria-describedby="duration-hint"
          >
          <small id="duration-hint" class="muted">多个档位用逗号分隔。</small>
        </label>
        <label>默认申请时长
          <select v-model.number="defaultRequest" required :disabled="saving">
            <option
              v-for="option in [...new Set(options)]"
              :key="option"
              :value="option"
            >
              {{ durationLabel(option) }}
            </option>
          </select>
        </label>
        <label>默认续用时长
          <select v-model.number="defaultRenew" required :disabled="saving">
            <option
              v-for="option in [...new Set(options)]"
              :key="option"
              :value="option"
            >
              {{ durationLabel(option) }}
            </option>
          </select>
        </label>
        <label>时长上限（分钟）
          <input
            v-model.number="maximum"
            type="number"
            min="1"
            max="2880"
            step="1"
            required
            :disabled="saving"
          >
        </label>
        <p class="full-width muted">
          修改后从下一次申请或续用生效，已有租约保留当前截止时间。
        </p>
        <p v-if="error" class="full-width form-error" role="alert">
          {{ error }}
        </p>
        <p v-if="message" class="full-width notice" role="status">
          {{ message }}
        </p>
        <div class="form-actions">
          <button class="primary-button" :disabled="saving || conflict">
            保存时长策略
          </button>
        </div>
      </form>
    </template>
  </section>
</template>
