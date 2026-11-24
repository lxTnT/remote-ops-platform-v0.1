export const DEFAULT_WORKSPACE_DURATION_MINUTES = 240

export const WORKSPACE_DURATION_OPTIONS = [
  { minutes: 30, label: '30 分钟' },
  { minutes: 60, label: '1 小时' },
  { minutes: 120, label: '2 小时' },
  { minutes: DEFAULT_WORKSPACE_DURATION_MINUTES, label: '4 小时（默认）' },
  { minutes: 480, label: '8 小时' },
] as const
