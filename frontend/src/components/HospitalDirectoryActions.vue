<script setup lang="ts">
import type { Hospital } from '@/api/platform'
import { navigate, routePath } from '@/router'

defineProps<{
  hospital: Hospital
  favorite: boolean
  admin: boolean
}>()
defineEmits<{ favorite: [id: string] }>()
</script>

<template>
  <div>
    <button
      class="ghost-button compact-button"
      type="button"
      data-testid="hospital-favorite-toggle"
      :data-hospital-id="hospital.id"
      :aria-pressed="favorite"
      :aria-label="'收藏 ' + hospital.name"
      @click="$emit('favorite', hospital.id)"
    >
      {{ favorite ? '已收藏' : '收藏' }}
    </button>
    <a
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
</style>
