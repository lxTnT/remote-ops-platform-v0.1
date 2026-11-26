<script setup lang="ts">
import type { Hospital } from '@/api/platform'
import { navigate } from '@/router'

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
      class="secondary-button compact-button"
      type="button"
      data-testid="hospital-favorite-toggle"
      :data-hospital-id="hospital.id"
      :aria-pressed="favorite"
      :aria-label="'收藏 ' + hospital.name"
      @click="$emit('favorite', hospital.id)"
    >
      {{ favorite ? '已收藏' : '收藏' }}
    </button>
    <button
      class="secondary-button compact-button"
      type="button"
      @click="navigate({ name: 'hospital', id: hospital.id })"
    >
      查看医院详情
    </button>
    <button
      v-if="admin"
      class="secondary-button compact-button"
      type="button"
      data-testid="configure-directory-hospital"
      @click="
        navigate({ name: 'admin-resources', initialHospitalId: hospital.id })
      "
    >
      配置远程访问
    </button>
  </div>
</template>

<style scoped>
button[aria-pressed='true'] {
  border-color: var(--fe-brand);
  color: var(--fe-brand-strong);
}
</style>
