<script setup lang="ts">
import { computed, provide, ref, watch } from 'vue'
import type { CurrentUser } from '@/api/platform'
import { type ManagementClient, denyManagement } from './accessQueries'
import HospitalGrantManagement from './HospitalGrantManagement.vue'
import AccessGroups from './AccessGroups.vue'
import StatePanel from './StatePanel.vue'
import NamedGrantRules from './NamedGrantRules.vue'
import { navigate } from '@/router'

const props = defineProps<{
  api: ManagementClient
  user: CurrentUser
  module?: 'grants' | 'groups'
  userId?: string
  groupId?: string
}>()
const denied = ref(false)
const legacy = ref(false)
const pinned = computed(() => !!(props.groupId || props.userId))
const hasNamedRules = computed(
  () =>
    !!props.api.listGrantRules &&
    !!props.api.getGrantRule &&
    !!props.api.previewGrantRule &&
    !!props.api.applyGrantRule,
)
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
    legacy.value = false
  },
  { flush: 'sync' },
)
provide(denyManagement, () => {
  denied.value = true
})
function openRuleList() {
  legacy.value = false
  if (pinned.value) navigate({ name: 'admin-access' })
}
</script>
<template>
  <StatePanel
    v-if="!allowed || denied"
    variant="forbidden"
    title="无权查看访问授权"
    message="此页面仅向已启用的管理员账号开放。请联系平台管理员开通所需权限。"
  />
  <AccessGroups
    v-else-if="module === 'groups'"
    :key="JSON.stringify([user.id, groupId])"
    :api="api"
    :initial-group-id="groupId"
  />
  <NamedGrantRules
    v-else-if="hasNamedRules && !pinned && !legacy"
    :key="user.id"
    :api="api"
    @open-legacy="legacy = true"
  />
  <template v-else>
    <button
      v-if="hasNamedRules"
      type="button"
      class="secondary-button compact-button"
      @click="openRuleList"
    >
      返回授权规则
    </button>
    <HospitalGrantManagement
      :key="JSON.stringify([user.id, groupId, userId])"
      :api="api"
      :user-id="userId"
      :group-id="groupId"
    />
  </template>
</template>
