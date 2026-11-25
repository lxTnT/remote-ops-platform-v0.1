import type { Route } from '@/router'

export type SidebarRouteName = Exclude<Route['name'], 'hospital'>
export type SidebarIcon =
  'building' | 'monitor' | 'dashboard' | 'sliders' | 'sync' | 'users' | 'audit'

type RouteMeta = {
  name: Route['name']
  label: string
  activeName: SidebarRouteName
  icon: SidebarIcon | null
}

export const routeMetadata = {
  directory: {
    name: 'directory',
    label: '医院目录',
    activeName: 'directory',
    icon: 'building',
  },
  hospital: {
    name: 'hospital',
    label: '医院详情',
    activeName: 'directory',
    icon: null,
  },
  sessions: {
    name: 'sessions',
    label: '我的会话',
    activeName: 'sessions',
    icon: 'monitor',
  },
  'admin-dashboard': {
    name: 'admin-dashboard',
    label: '工作空间看板',
    activeName: 'admin-dashboard',
    icon: 'dashboard',
  },
  'admin-resources': {
    name: 'admin-resources',
    label: 'Windows 资产',
    activeName: 'admin-resources',
    icon: 'sliders',
  },
  'admin-ops-health': {
    name: 'admin-ops-health',
    label: '系统健康总览',
    activeName: 'admin-ops-health',
    icon: 'monitor',
  },
  sync: {
    name: 'sync',
    label: '同步状态',
    activeName: 'sync',
    icon: 'sync',
  },
  'admin-users': {
    name: 'admin-users',
    label: '用户管理',
    activeName: 'admin-users',
    icon: 'users',
  },
  'admin-access': {
    name: 'admin-access',
    label: '访问授权',
    activeName: 'admin-access',
    icon: 'users',
  },
  'admin-audit': {
    name: 'admin-audit',
    label: '审计查询',
    activeName: 'admin-audit',
    icon: 'audit',
  },
} as const satisfies Record<Route['name'], RouteMeta>

type SidebarItem = {
  name: SidebarRouteName
  label: string
  icon: SidebarIcon
}

export type SidebarGroup = {
  label: string
  items: readonly SidebarItem[]
}

const coreItems = [routeMetadata.directory, routeMetadata.sessions] as const

const adminGroups = [
  {
    label: '核心工作',
    items: coreItems,
  },
  {
    label: '运维管理',
    items: [routeMetadata['admin-dashboard'], routeMetadata['admin-resources']],
  },
  {
    label: '系统管理',
    items: [
      routeMetadata['admin-ops-health'],
      routeMetadata.sync,
      routeMetadata['admin-users'],
      routeMetadata['admin-access'],
      routeMetadata['admin-audit'],
    ],
  },
] as const satisfies readonly SidebarGroup[]

const operatorGroups = [
  {
    label: '核心工作',
    items: coreItems,
  },
] as const satisfies readonly SidebarGroup[]

export function routeLabel(routeName: Route['name']): string {
  return routeMetadata[routeName].label
}

export function activeRouteName(routeName: Route['name']): SidebarRouteName {
  return routeMetadata[routeName].activeName
}

export function sidebarGroupsForRole(
  role: 'ADMIN' | 'OPERATOR',
): readonly SidebarGroup[] {
  return role === 'ADMIN' ? adminGroups : operatorGroups
}
