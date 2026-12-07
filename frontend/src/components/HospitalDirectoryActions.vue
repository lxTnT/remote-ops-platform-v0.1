<script setup lang="ts">
import type { Hospital } from '@/api/platform'
import { navigate, routePath } from '@/router'

defineProps<{
  hospital: Hospital
  favorite: boolean
  admin: boolean
  card?: boolean
}>()
defineEmits<{ favorite: [id: string] }>()
</script>

<template>
  <div :class="{ 'card-actions': card }">
    <button
      class="ghost-button compact-button"
      :class="{ 'favorite-icon': card }"
      type="button"
      data-testid="hospital-favorite-toggle"
      :data-hospital-id="hospital.id"
      :aria-pressed="favorite"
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
    <a
      v-if="admin"
      class="ghost-button compact-button"
      :href="routePath({ name: 'admin-resources', initialHospitalId: hospital.id })"
      data-testid="configure-directory-hospital"
      @click.left.exact.prevent="
        navigate({ name: 'admin-resources', initialHospitalId: hospital.id })
      "
    >
      配置远程访问
    </a>
  </div>
</template>

<style scoped>
button[aria-pressed='true'] {
  border-color: var(--fe-brand);
  color: var(--fe-brand-strong);
}

.card-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--space-1);
}
.card-actions .favorite-icon {
  width: 2rem;
  min-height: 2rem;
  padding: 0;
  font-size: var(--text-lg);
}
@media (max-width: 760px) {
  .card-actions .favorite-icon {
    width: 44px;
    min-height: 44px;
  }
}
</style>
