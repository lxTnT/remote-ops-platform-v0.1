<script setup lang="ts">
/* eslint-disable vue/html-self-closing */
import { reactive, ref } from 'vue'

import type {
  PlatformApi,
  RemoteEnvironment,
  WorkspaceLease,
} from '@/api/platform'
import {
  createIdempotencyKey,
  enterWorkspace,
  workspaceErrorMessage,
} from '@/workspaceFlow'
import { createUuid } from '@/uuid'

const props = defineProps<{
  api: PlatformApi
  environment: RemoteEnvironment
}>()

const emit = defineEmits<{
  close: []
  acquired: [lease: WorkspaceLease]
}>()

const form = reactive({
  reason: '',
  ticketNo: '',
  durationMinutes: 240,
})
const acquireKey = createIdempotencyKey('lease-acquire')
const launchKey = createUuid()
const submitting = ref(false)
const errorMessage = ref('')

async function submit() {
  const reason = form.reason.trim()
  if (!reason) {
    errorMessage.value = '请填写使用原因。'
    return
  }
  submitting.value = true
  errorMessage.value = ''
  try {
    const lease = await props.api.acquireLease(props.environment.id, {
      duration_minutes: form.durationMinutes,
      idempotency_key: acquireKey,
      reason,
      ticket_no: form.ticketNo.trim() || null,
    })
    emit('acquired', lease)
    await enterWorkspace(props.api, lease, launchKey)
    emit('close')
  } catch (error) {
    errorMessage.value = workspaceErrorMessage(error)
  } finally {
    submitting.value = false
  }
}
</script>

<template>
  <div class="modal-backdrop" role="presentation">
    <section
      class="modal-card workspace-request-modal"
      role="dialog"
      aria-modal="true"
      aria-labelledby="workspace-request-title"
    >
      <div class="panel-heading">
        <div>
          <p class="eyebrow">工作空间申请</p>
          <h2 id="workspace-request-title">{{ environment.name }}</h2>
          <p class="muted">
            申请成功后将进入受控远程桌面；VPN、堡垒机和资产选择仍在医院环境内完成。
          </p>
        </div>
        <button
          class="icon-button"
          type="button"
          aria-label="关闭"
          :disabled="submitting"
          @click="emit('close')"
        >
          ×
        </button>
      </div>

      <form class="environment-form" @submit.prevent="submit">
        <label class="full-width">
          使用原因（必填）
          <textarea
            v-model="form.reason"
            rows="3"
            maxlength="500"
            required
            placeholder="例如：处理医院报修或执行计划内巡检"
          />
        </label>
        <label>
          工单号（可选）
          <input v-model="form.ticketNo" maxlength="128" autocomplete="off" />
        </label>
        <label>
          预计时长
          <select v-model.number="form.durationMinutes">
            <option :value="30">30 分钟</option>
            <option :value="60">1 小时</option>
            <option :value="120">2 小时</option>
            <option :value="240">4 小时（默认）</option>
            <option :value="480">8 小时</option>
          </select>
        </label>
        <p v-if="errorMessage" class="form-error" role="alert">
          {{ errorMessage }}
        </p>
        <div class="form-actions">
          <button
            class="secondary-button"
            type="button"
            :disabled="submitting"
            @click="emit('close')"
          >
            取消
          </button>
          <button class="primary-button" type="submit" :disabled="submitting">
            {{ submitting ? '申请并连接中…' : '申请并进入工作空间' }}
          </button>
        </div>
      </form>
    </section>
  </div>
</template>
