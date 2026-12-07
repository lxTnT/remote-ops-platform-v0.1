<script setup lang="ts">
import { computed, onBeforeUnmount, ref } from 'vue'
import type { Hospital } from '@/api/platform'
import { navigate, routePath } from '@/router'

const props = defineProps<{
  hospital: Hospital
  favorite: boolean
  admin: boolean
  card?: boolean
}>()
defineEmits<{ favorite: [id: string] }>()

const menu = ref<HTMLDetailsElement | null>(null)
const menuTrigger = ref<HTMLElement | null>(null)
const menuOpen = ref(false)
const configRoute = computed(() => ({ name: 'admin-resources' as const, initialHospitalId: props.hospital.id }))

function closeOnExit(event: Event): void {
  if (!(event.target instanceof Node) || !menu.value?.contains(event.target)) closeMenu()
}

function removeMenuListeners(): void {
  document.removeEventListener('pointerdown', closeOnExit)
  document.removeEventListener('focusin', closeOnExit)
}

function handleMenuToggle(): void {
  menuOpen.value = Boolean(menu.value?.open)
  if (menuOpen.value) {
    document.addEventListener('pointerdown', closeOnExit)
    document.addEventListener('focusin', closeOnExit)
  } else {
    removeMenuListeners()
  }
}

function closeMenu(): void {
  if (menu.value) menu.value.open = false
  menuOpen.value = false
  removeMenuListeners()
}

function handleEscape(event: KeyboardEvent): void {
  if (!menu.value?.open) return
  event.preventDefault()
  event.stopPropagation()
  closeMenu()
  menuTrigger.value?.focus()
}

function openConfiguration(): void {
  closeMenu()
  navigate(configRoute.value)
}

onBeforeUnmount(removeMenuListeners)
</script>

<template>
  <div :class="{ 'card-actions': card, 'directory-actions-open': menuOpen }">
    <button
      class="ghost-button compact-button"
      :class="{ 'favorite-icon': card, 'favorite-active': favorite }"
      type="button"
      data-testid="hospital-favorite-toggle"
      :data-hospital-id="hospital.id"
      :aria-pressed="card ? undefined : favorite"
      :aria-label="`${favorite ? '取消收藏' : '收藏'} ${hospital.name}`"
      :title="card ? (favorite ? '取消收藏' : '收藏') : undefined"
      @click="$emit('favorite', hospital.id)"
    >
      <span v-if="card" aria-hidden="true">{{ favorite ? '★' : '☆' }}</span>
      <template v-else>{{ favorite ? '已收藏' : '收藏' }}</template>
    </button>
    <a
      v-if="!card"
      class="ghost-button compact-button"
      :href="routePath({ name: 'hospital', id: hospital.id })"
      @click.left.exact.prevent="navigate({ name: 'hospital', id: hospital.id })"
    >
      查看医院详情
    </a>
    <details
      v-if="admin && card"
      ref="menu"
      class="card-menu"
      @toggle="handleMenuToggle"
      @keydown.esc="handleEscape"
    >
      <summary
        ref="menuTrigger"
        class="ghost-button compact-button card-menu-trigger"
        :aria-label="`${hospital.name} 的更多操作`"
        title="更多操作"
      >
        <span aria-hidden="true">⋯</span>
      </summary>
      <div class="card-menu-options">
        <a
          class="ghost-button compact-button"
          :href="routePath(configRoute)"
          data-testid="configure-directory-hospital"
          @click.left.exact.prevent="openConfiguration"
        >配置远程访问</a>
      </div>
    </details>
    <a
      v-else-if="admin"
      class="ghost-button compact-button"
      :href="routePath(configRoute)"
      data-testid="configure-directory-hospital"
      @click.left.exact.prevent="openConfiguration"
    >
      配置远程访问
    </a>
  </div>
</template>

<style scoped>
.favorite-active {
  border-color: var(--fe-brand);
  color: var(--fe-brand-strong);
}

.card-actions {
  display: flex;
  align-items: flex-start;
  gap: var(--space-1);
}
.card-actions .favorite-icon,
.card-menu-trigger {
  width: 2rem;
  min-height: 2rem;
  padding: 0;
  font-size: var(--text-lg);
}
.card-menu {
  position: relative;
}
.card-menu-trigger {
  list-style: none;
  cursor: pointer;
}
.card-menu-trigger::-webkit-details-marker {
  display: none;
}
.card-menu-options {
  position: absolute;
  inset-block-start: calc(100% + var(--space-1));
  inset-inline-end: 0;
  width: max-content;
  padding: var(--space-1);
  border: 1px solid var(--fe-border);
  border-radius: var(--fe-control-radius);
  background: var(--fe-surface);
  box-shadow: var(--fe-shadow-hover);
}
@media (max-width: 760px) {
  .card-actions .favorite-icon,
  .card-menu-trigger {
    width: 44px;
    min-height: 44px;
  }
}
</style>
