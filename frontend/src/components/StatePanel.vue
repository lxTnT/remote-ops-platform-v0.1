<script setup lang="ts">
defineProps<{
  title: string
  message?: string
  actionLabel?: string
  actionDisabled?: boolean
}>()

const emit = defineEmits<{ retry: [] }>()
</script>

<template>
  <section class="state-panel" role="status">
    <h2>{{ title }}</h2>
    <p v-if="message">{{ message }}</p>
    <button
      v-if="actionLabel"
      class="secondary-button"
      type="button"
      :disabled="actionDisabled"
      @click="emit('retry')"
    >
      {{ actionLabel }}
    </button>
  </section>
</template>
