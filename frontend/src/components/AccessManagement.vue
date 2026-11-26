<script setup lang="ts">
import { computed, provide, ref, watch } from 'vue'
import type { CurrentUser } from '@/api/platform'
import { type ManagementClient, denyManagement } from './accessQueries'
import HospitalGrantManagement from './HospitalGrantManagement.vue'
import AccessGroups from './AccessGroups.vue'
import StatePanel from './StatePanel.vue'

const props = defineProps<{
  api: ManagementClient
  user: CurrentUser
  module?: 'grants' | 'groups'
  userId?: string
  groupId?: string
}>()
const denied = ref(false)
const allowed = computed(
  () =>
    props.user.status === 'ACTIVE' &&
    props.user.role === 'ADMIN' &&
    !props.user.password_change_required,
)
watch(
  () => [props.api, props.user.id, allowed.value],
  () => {
    denied.value = false
  },
  { flush: 'sync' },
)
provide(denyManagement, () => {
  denied.value = true
})
</script>
<template>
  <StatePanel
    v-if="!allowed || denied"
    title="无权查看访问授权"
    message="请使用已启用的管理员账号。"
  />
  <AccessGroups
    v-else-if="module === 'groups'"
    :key="JSON.stringify([user.id, groupId])"
    :api="api"
    :initial-group-id="groupId"
  />
  <HospitalGrantManagement
    v-else
    :key="JSON.stringify([user.id, groupId, userId])"
    :api="api"
    :user-id="userId"
    :group-id="groupId"
  />
</template>
