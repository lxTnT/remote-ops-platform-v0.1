<script setup lang="ts">
import { computed, useId } from 'vue'

import type { CurrentUser } from '@/api/platform'
import { navigate as defaultNavigate, routePath, type AuditView, type Route } from '@/router'
import {
  activeRouteName,
  auditViewGroups,
  sidebarGroupsForRole,
  type SidebarRouteName,
} from '@/routeMetadata'

type SidebarRoute = Extract<Route, { name: SidebarRouteName }>

const props = defineProps<{
  user: CurrentUser
  route: Route
  pendingInvitationCount?: number | null
  navigate?: (route: SidebarRoute) => void
}>()
const groupHeadingPrefix = useId()

const invitationCount = computed(() => {
  const count = props.pendingInvitationCount
  return props.user.role === 'OPERATOR' &&
    props.user.status === 'ACTIVE' &&
    !props.user.password_change_required &&
    typeof count === 'number' && Number.isSafeInteger(count) && count > 0
    ? count
    : null
})

const emit = defineEmits<{ navigated: [] }>()

function go(route: SidebarRoute) {
  const navigate = props.navigate ?? defaultNavigate
  navigate(route)
  emit('navigated')
}

function sidebarRoute(name: SidebarRouteName): SidebarRoute {
  if (name === 'sessions' && invitationCount.value !== null) {
    return { name: 'sessions', showInvitations: true }
  }
  return { name } as SidebarRoute
}

const groups = () => sidebarGroupsForRole(props.user.role)
const selectedRoute = () => activeRouteName(props.route.name)
const selectedAuditView = computed(() => {
  const route = props.route
  if (route.name !== 'admin-audit') return undefined
  return route.auditView ?? (route.taskKind ? 'tasks' : route.leaseTimelineId ? 'history' : 'all')
})

function auditRoute(view: AuditView): SidebarRoute {
  return { name: 'admin-audit', auditView: view === 'all' ? undefined : view }
}
</script>

<template>
  <aside class="app-sidebar" aria-label="任务导航">
    <div class="sidebar-role">
      <span class="sidebar-role-dot" aria-hidden="true" />
      <span>{{ user.role === 'ADMIN' ? '管理员' : '运维人员' }}</span>
    </div>
    <nav class="sidebar-nav">
      <template v-for="(group, index) in groups()" :key="group.label">
        <section
          class="sidebar-group"
          :aria-labelledby="`${groupHeadingPrefix}-${index}`"
        >
          <p :id="`${groupHeadingPrefix}-${index}`" class="sidebar-group-label">{{ group.label }}</p>
          <a
            v-for="item in group.items"
            :key="item.name"
            :data-route="item.name"
            :class="['sidebar-link', { active: selectedRoute() === item.name }]"
            :aria-current="selectedRoute() === item.name ? 'page' : undefined"
            :aria-label="item.name === 'sessions' && invitationCount !== null ? `${item.label}，${invitationCount} 条待处理协作邀请` : undefined"
            :href="routePath(sidebarRoute(item.name))"
            @click.left.exact.prevent="go(sidebarRoute(item.name))"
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
                v-else-if="item.icon === 'sessions'"
                d="M4 4.5h12v11H4zM7 8h6M7 11.5h3"
              />
              <path
                v-else-if="item.icon === 'health'"
                d="M3 10h3.5l2-5 3 9 2-4H17"
              />
              <path
                v-else-if="item.icon === 'assets'"
                d="M4 4.5h12v4H4zM4 11.5h12v4H4zM6.8 6.5h.1M6.8 13.5h.1"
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
              <path
                v-else-if="item.icon === 'user'"
                d="M10 9a2.8 2.8 0 1 0 0-5.6 2.8 2.8 0 0 0 0 5.6ZM4.5 16.5a5.5 5.5 0 0 1 11 0"
              />
              <path
                v-else-if="item.icon === 'access'"
                d="M10 3.4 16 6v3.2c0 3.5-2.4 6-6 7.4-3.6-1.4-6-3.9-6-7.4V6l6-2.6ZM7.5 10l1.8 1.8 3.3-3.6"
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
          </a>
        </section>
        <details
          v-if="group.showAuditAfter"
          class="sidebar-group audit-sidebar-group"
          data-testid="sidebar-audit"
          :open="route.name === 'admin-audit'"
        >
          <summary :class="['audit-sidebar-summary', { active: route.name === 'admin-audit' }]">
            <svg class="sidebar-icon" viewBox="0 0 20 20" aria-hidden="true">
              <path d="M4 3.5h9l3 3v10H4zM7 9h6M7 12h6M7 15h4" />
            </svg>
            审计中心
          </summary>
          <div class="audit-sidebar-sections">
            <section v-for="category in auditViewGroups" :key="category.label">
              <h3>{{ category.label }}</h3>
              <div class="audit-sidebar-links">
                <a
                  v-for="item in category.items"
                  :key="item.id"
                  class="sidebar-link audit-sidebar-link"
                  :class="{ active: selectedAuditView === item.id }"
                  :aria-current="selectedAuditView === item.id ? 'page' : undefined"
                  data-route="admin-audit"
                  :data-audit-view="item.id"
                  :href="routePath(auditRoute(item.id))"
                  @click.left.exact.prevent="go(auditRoute(item.id))"
                >
                  {{ item.label }}
                </a>
              </div>
            </section>
          </div>
        </details>
      </template>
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

.audit-sidebar-group {
  display: block;
}

.audit-sidebar-summary {
  display: flex;
  align-items: center;
  gap: 10px;
  min-height: 38px;
  padding: 8px 12px;
  border: 1px solid transparent;
  border-radius: 9px;
  color: #465c69;
  cursor: pointer;
  font-size: var(--text-sm, 0.8125rem);
  font-weight: 500;
  list-style: none;
}

.audit-sidebar-summary::-webkit-details-marker {
  display: none;
}

.audit-sidebar-summary::after {
  width: 7px;
  height: 7px;
  margin-inline: auto 2px;
  border-right: 1.5px solid currentColor;
  border-bottom: 1.5px solid currentColor;
  transform: rotate(-45deg);
  content: '';
}

.audit-sidebar-group[open] .audit-sidebar-summary::after {
  transform: rotate(45deg);
}

.audit-sidebar-summary:hover,
.audit-sidebar-summary.active {
  color: var(--fe-brand-strong);
  background: var(--fe-brand-soft);
}

.audit-sidebar-sections {
  display: grid;
  gap: 10px;
  margin-top: 4px;
}

.audit-sidebar-sections h3 {
  margin: 6px 12px 2px;
  color: var(--fe-muted);
  font-size: var(--text-xs, 0.75rem);
}

.sidebar-link {
  text-decoration: none;
}

.audit-sidebar-link {
  min-height: 34px;
  padding-block: 6px;
  padding-inline-start: 28px;
}

</style>
