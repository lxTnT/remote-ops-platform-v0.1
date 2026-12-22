import type { AuditView, Route } from '@/router'

export type SidebarRouteName = Exclude<Route['name'], 'hospital'>
export type SidebarIcon =
  'building' | 'monitor' | 'dashboard' | 'sliders' | 'sync' | 'users' | 'audit' |
  'user' | 'access' | 'sessions' | 'assets' | 'health'

type RouteMeta = {
  name: Route['name']
  label: string
  activeName: SidebarRouteName
  icon: SidebarIcon | null
}

export const routeMetadata = {
  dashboard: {
    name: 'dashboard',
    label: '平台概览',
    activeName: 'dashboard',
    icon: 'dashboard',
  },
  help: {
    name: 'help',
    label: '使用手册',
    activeName: 'help',
    icon: null,
  },
  'admin-settings': {
    name: 'admin-settings',
    label: '系统设置',
    activeName: 'admin-settings',
    icon: 'sliders',
  },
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
    label: '会话与占用',
    activeName: 'admin-dashboard',
    icon: 'sessions',
  },
  'admin-resources': {
    name: 'admin-resources',
    label: 'Windows 资产',
    activeName: 'admin-resources',
    icon: 'assets',
  },
  'admin-ops-health': {
    name: 'admin-ops-health',
    label: '系统健康',
    activeName: 'admin-ops-health',
    icon: 'health',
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
    icon: 'user',
  },
  'admin-groups': {
    name: 'admin-groups',
    label: '用户组管理',
    activeName: 'admin-groups',
    icon: 'users',
  },
  'admin-access': {
    name: 'admin-access',
    label: '授权管理',
    activeName: 'admin-access',
    icon: 'access',
  },
  'admin-audit': {
    name: 'admin-audit',
    label: '审计中心',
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
  showAuditAfter?: boolean
}

export const auditViewGroups = [
  {
    label: '会话审计',
    items: [
      { id: 'current', label: '在线工作空间' },
      { id: 'history', label: '历史租约' },
      { id: 'collaborations', label: '协作记录' },
      { id: 'files', label: '文件传输' },
    ],
  },
  {
    label: '日志审计',
    items: [
      { id: 'login', label: '登录日志' },
      { id: 'password', label: '改密日志' },
      { id: 'operation', label: '操作日志' },
      { id: 'all', label: '全部日志' },
    ],
  },
  {
    label: '任务审计',
    items: [{ id: 'tasks', label: '后台任务记录' }],
  },
] as const satisfies readonly {
  label: string
  items: readonly { id: AuditView; label: string }[]
}[]

const coreItems = [routeMetadata.dashboard, routeMetadata.directory, routeMetadata.sessions] as const

const adminGroups = [
  {
    label: '核心工作',
    items: coreItems,
  },
  {
    label: '运维管理',
    items: [
      routeMetadata['admin-dashboard'],
      routeMetadata['admin-resources'],
      routeMetadata['admin-ops-health'],
    ],
    showAuditAfter: true,
  },
  {
    label: '系统管理',
    items: [
      routeMetadata['admin-settings'],
      routeMetadata.sync,
    ],
  },
  {
    label: '用户与权限',
    items: [routeMetadata['admin-users'], routeMetadata['admin-groups'], routeMetadata['admin-access']],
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
