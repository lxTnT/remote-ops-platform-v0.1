<script setup lang="ts">
import type { WorkspaceSupportReport } from '@/workspaceSupportReport'
import LeaseSupportReference from './LeaseSupportReference.vue'

defineProps<{
  notice?: string
  error?: string
  report?: WorkspaceSupportReport
  canRetry?: boolean
  retrying?: boolean
}>()

defineEmits<{ retry: []; dismiss: [] }>()
</script>

<template>
  <p v-if="notice" class="notice session-feedback" role="status">{{ notice }}</p>
  <div v-if="error" class="notice error-notice session-feedback" role="alert">
    <span>{{ error }}</span>
    <button
      v-if="canRetry"
      class="secondary-button"
      type="button"
      :disabled="retrying"
      @click="$emit('retry')"
    >
      {{ retrying ? '重试中…' : '重试连接' }}
    </button>
    <button class="ghost-button" type="button" @click="$emit('dismiss')">关闭</button>
    <LeaseSupportReference v-if="report" :report="report" class="feedback-reference" />
  </div>
</template>

<style scoped>
.session-feedback {
  flex-wrap: wrap;
}
.feedback-reference {
  flex-basis: 100%;
}
</style>
