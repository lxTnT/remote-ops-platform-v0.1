<script setup lang="ts">
defineProps<{
  title: string
  message?: string
  actionLabel?: string
  actionDisabled?: boolean
  severity?: 'error'
  headingLevel?: 2 | 3 | 4
  loading?: boolean
}>()

const emit = defineEmits<{ retry: [] }>()
</script>

<template>
  <section class="state-panel" :role="severity === 'error' ? 'alert' : 'status'">
    <component :is="`h${headingLevel ?? 2}`" class="state-panel-title">{{ title }}</component>
    <progress v-if="loading" class="state-panel-progress" :aria-label="title" />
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

<style scoped>
.state-panel-title {
  margin: 0;
  font-size: var(--text-xl);
  line-height: 1.4;
}

.state-panel-progress {
  display: block;
  width: 6rem;
  height: 0.35rem;
  margin: var(--space-3) auto;
  accent-color: var(--fe-brand);
}

@media (prefers-reduced-motion: reduce) {
  .state-panel-progress {
    display: none;
  }
}
</style>
