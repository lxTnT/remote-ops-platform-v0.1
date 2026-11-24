<script setup lang="ts">
import { computed } from 'vue'

import type { CurrentUser } from '@/api/platform'
import { navigate as defaultNavigate, type Route } from '@/router'
import {
  activeRouteName,
  sidebarGroupsForRole,
  type SidebarRouteName,
} from '@/routeMetadata'

type SidebarRoute = Extract<Route, { name: SidebarRouteName }>

const props = defineProps<{
  user: CurrentUser
  routeName: Route['name']
  pendingInvitationCount?: number | null
  navigate?: (route: SidebarRoute) => void
}>()

const invitationCount = computed(() => {
  const count = props.pendingInvitationCount
  return props.user.role === 'OPERATOR' &&
    props.user.status === 'ACTIVE' &&
    !props.user.password_change_required &&
    typeof count === 'number' && Number.isSafeInteger(count) && count > 0
    ? count
    : null
})

function go(name: SidebarRouteName) {
  const navigate = props.navigate ?? defaultNavigate
  if (name === 'sessions' && invitationCount.value !== null) {
    navigate({ name: 'sessions', showInvitations: true })
  } else {
    navigate({ name } as SidebarRoute)
  }
}

const groups = () => sidebarGroupsForRole(props.user.role)
const selectedRoute = () => activeRouteName(props.routeName)
</script>

<template>
  <aside class="app-sidebar" aria-label="任务导航">
    <div class="sidebar-role">
      <span class="sidebar-role-dot" aria-hidden="true" />
      <span>{{ user.role === 'ADMIN' ? '管理员' : '运维人员' }}</span>
    </div>
    <nav class="sidebar-nav">
      <section
        v-for="group in groups()"
        :key="group.label"
        class="sidebar-group"
      >
        <h2>{{ group.label }}</h2>
        <button
          v-for="item in group.items"
          :key="item.name"
          :data-route="item.name"
          :class="['sidebar-link', { active: selectedRoute() === item.name }]"
          :aria-current="selectedRoute() === item.name ? 'page' : undefined"
          :aria-label="item.name === 'sessions' && invitationCount !== null ? `${item.label}，${invitationCount} 条待处理协作邀请` : undefined"
          type="button"
          @click="go(item.name)"
        >
          <svg class="sidebar-icon" viewBox="0 0 20 20" aria-hidden="true">
            <path
              v-if="item.icon === 'building'"
              d="M4 17.2V5.8L10 3l6 2.8v11.4M7 17.2v-3h6v3M7.2 8h.1m2.7 0h.1m2.7 0h.1M7.2 10.8h.1m2.7 0h.1m2.7 0h.1"
            />
            <path
              v-else-if="item.icon === 'monitor'"
              d="M3.5 4.5h13v9h-13zM8 16.5h4M10 13.5v3"
            />
            <path
              v-else-if="item.icon === 'dashboard'"
              d="M3.5 3.5h5v5h-5zM11.5 3.5h5v5h-5zM3.5 11.5h5v5h-5zM11.5 11.5h5v5h-5z"
            />
            <path
              v-else-if="item.icon === 'sliders'"
              d="M4 5h12M4 10h12M4 15h12M7 3.5v3M13 8.5v3M8.5 13.5v3"
            />
            <path
              v-else-if="item.icon === 'sync'"
              d="M15.5 7.5A5.8 5.8 0 0 0 5 5.7L3.5 7.5M4.5 12.5A5.8 5.8 0 0 0 15 14.3l1.5-1.8M3.5 7.5h3v-3M16.5 12.5h-3v3"
            />
            <path
              v-else-if="item.icon === 'users'"
              d="M7.2 9a2.5 2.5 0 1 0 0-5 2.5 2.5 0 0 0 0 5ZM2.8 16.3a4.4 4.4 0 0 1 8.8 0M13.2 9a2.1 2.1 0 1 0 0-4.2M13.2 11.2a4 4 0 0 1 4 4"
            />
            <path v-else d="M4 3.5h9l3 3v10H4zM7 9h6M7 12h6M7 15h4" />
          </svg>
          <span>{{ item.label }}</span>
          <span
            v-if="item.name === 'sessions' && invitationCount !== null"
            class="invitation-badge"
            data-testid="collaboration-invite-badge"
            aria-hidden="true"
          >{{ invitationCount }}</span>
        </button>
      </section>
    </nav>
  </aside>
</template>

<style scoped>
.invitation-badge {
  margin-inline-start: auto;
  padding: 0 0.45em;
  border-radius: 1em;
  background: var(--fe-brand-strong);
  color: #fff;
  font-size: 0.75rem;
  font-weight: 700;
}
</style>
