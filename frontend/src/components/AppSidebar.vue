<script setup lang="ts">
import { computed } from 'vue'

import type { CurrentUser } from '@/api/platform'
import { navigate as defaultNavigate, type AuditView, type Route } from '@/router'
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
const selectedRoute = () => activeRouteName(props.route.name)
const selectedAuditView = computed(() => {
  const route = props.route
  if (route.name !== 'admin-audit') return undefined
  return route.auditView ?? (route.taskKind ? 'tasks' : route.leaseTimelineId ? 'history' : 'all')
})

function goAudit(view: AuditView): void {
  const navigate = props.navigate ?? defaultNavigate
  navigate({ name: 'admin-audit', auditView: view === 'all' ? undefined : view })
}
</script>

<template>
  <aside class="app-sidebar" aria-label="任务导航">
    <div class="sidebar-role">
      <span class="sidebar-role-dot" aria-hidden="true" />
      <span>{{ user.role === 'ADMIN' ? '管理员' : '运维人员' }}</span>
    </div>
    <nav class="sidebar-nav">
      <template v-for="group in groups()" :key="group.label">
        <section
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
        <details
          v-if="group.showAuditAfter"
          class="sidebar-group audit-sidebar-group"
          data-testid="sidebar-audit"
        >
          <summary :class="['audit-sidebar-summary', { active: route.name === 'admin-audit' }]">
            审计中心
          </summary>
          <div class="audit-sidebar-sections">
            <section v-for="category in auditViewGroups" :key="category.label">
              <h3>{{ category.label }}</h3>
              <div class="audit-sidebar-links">
                <button
                  v-for="item in category.items"
                  :key="item.id"
                  class="sidebar-link audit-sidebar-link"
                  :class="{ active: selectedAuditView === item.id }"
                  :aria-current="selectedAuditView === item.id ? 'page' : undefined"
                  data-route="admin-audit"
                  :data-audit-view="item.id"
                  type="button"
                  @click="goAudit(item.id)"
                >
                  {{ item.label }}
                </button>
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
  min-height: 38px;
  padding: 8px 12px;
  border: 1px solid transparent;
  border-radius: 9px;
  color: #465c69;
  cursor: pointer;
  font-size: 0.82rem;
  font-weight: 650;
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
  color: var(--fe-subtle);
  font-size: 0.72rem;
}

.audit-sidebar-link {
  min-height: 34px;
  padding-block: 6px;
  padding-inline-start: 28px;
}

@media (max-width: 760px) {
  .audit-sidebar-group {
    grid-column: 1 / -1;
  }

  .audit-sidebar-sections {
    max-height: 30vh;
    overflow: auto;
  }

  .audit-sidebar-links {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }

  .audit-sidebar-link {
    min-width: 0;
    padding-inline-start: 12px;
  }
}
</style>
