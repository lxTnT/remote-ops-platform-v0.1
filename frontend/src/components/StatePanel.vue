<script setup lang="ts">
import { computed } from 'vue'

const props = defineProps<{
  title: string
  message?: string
  actionLabel?: string
  actionDisabled?: boolean
  severity?: 'error'
  headingLevel?: 2 | 3 | 4
  loading?: boolean
  variant?: 'loading' | 'empty' | 'error' | 'forbidden'
}>()

const variant = computed(() => props.variant ?? (props.severity === 'error' ? 'error' : props.loading ? 'loading' : 'empty'))
const emit = defineEmits<{ retry: [] }>()
</script>

<template>
  <section
    class="state-panel"
    :class="`state-panel-${variant}`"
    :role="variant === 'error' ? 'alert' : 'status'"
    :aria-busy="variant === 'loading' || undefined"
  >
    <svg v-if="variant !== 'loading'" class="state-panel-icon" viewBox="0 0 24 24" aria-hidden="true">
      <path v-if="variant === 'error'" d="M12 4 3 20h18L12 4Zm0 6v4m0 3h.01" />
      <path v-else-if="variant === 'forbidden'" d="M8 10V7a4 4 0 1 1 8 0v3m-10 0h12v10H6zM12 14v2" />
      <path v-else d="M4 8h16v12H4zM4 8l3-4h10l3 4m-10 4h4" />
    </svg>
    <component :is="`h${headingLevel ?? 2}`" class="state-panel-title">{{ title }}</component>
    <progress v-if="variant === 'loading'" class="state-panel-progress" :aria-label="title" />
    <p v-if="message">{{ message }}</p>
    <p v-else-if="variant === 'forbidden'">请联系平台管理员开通所需权限。</p>
    <button
      v-if="actionLabel"
      class="secondary-button"
      type="button"
      :disabled="actionDisabled"
      @click="emit('retry')"
    >
      {{ variant === 'forbidden' && actionLabel === '重试' ? '重新检查权限' : actionLabel }}
    </button>
  </section>
</template>

<style scoped>
.state-panel-title {
  margin: 0;
  font-size: var(--text-xl);
  line-height: 1.4;
}

.state-panel-icon {
  width: 1.75rem;
  height: 1.75rem;
  margin: 0 auto var(--space-2);
  fill: none;
  stroke: currentColor;
  stroke-width: 1.75;
  stroke-linejoin: round;
  stroke-linecap: round;
}

.state-panel-error {
  border-inline-start: 4px solid var(--tone-danger-fg);
  background: var(--tone-danger-bg);
  color: var(--tone-danger-fg);
}

.state-panel-forbidden {
  border-inline-start: 4px solid var(--tone-warning-dot);
  background: var(--tone-warning-bg);
  color: var(--tone-warning-fg);
}

.state-panel-empty .state-panel-icon { color: var(--fe-muted); }
.state-panel-loading { border-style: dashed; }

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
