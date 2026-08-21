<script setup lang="ts">
import type { CurrentUser } from '@/api/platform'
import { navigate as defaultNavigate, type Route } from '@/router'

type SidebarRoute = Exclude<Route, { name: 'hospital' }>

const props = defineProps<{
  user: CurrentUser
  routeName: Route['name']
  navigate?: (route: SidebarRoute) => void
}>()

const go = (route: SidebarRoute) => (props.navigate ?? defaultNavigate)(route)

const operatorGroups = [
  {
    label: '核心工作',
    items: [
      { name: 'directory', label: '医院目录', icon: 'building' },
      { name: 'sessions', label: '我的会话', icon: 'monitor' },
    ],
  },
] as const

const adminGroups = [
  operatorGroups[0],
  {
    label: '运维管理',
    items: [
      { name: 'admin-dashboard', label: '工作空间看板', icon: 'dashboard' },
      { name: 'admin-resources', label: '工作空间资源', icon: 'sliders' },
    ],
  },
  {
    label: '系统管理',
    items: [
      { name: 'sync', label: '同步状态', icon: 'sync' },
      { name: 'admin-users', label: '用户管理', icon: 'users' },
      { name: 'admin-audit', label: '审计查询', icon: 'audit' },
    ],
  },
] as const

const groups = () =>
  props.user.role === 'ADMIN' ? adminGroups : operatorGroups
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
          :class="['sidebar-link', { active: routeName === item.name }]"
          :aria-current="routeName === item.name ? 'page' : undefined"
          type="button"
          @click="go({ name: item.name } as SidebarRoute)"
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
        </button>
      </section>
    </nav>
  </aside>
</template>
