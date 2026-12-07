import type { EnvironmentType } from '@/api/platform'

export const environmentTypeLabels: Record<EnvironmentType, string> = {
  PRODUCTION: '生产环境',
  TEST: '测试环境',
  DISASTER_RECOVERY: '灾备环境',
  OTHER: '其他环境',
}

export function isProductionEnvironment(value: unknown): value is 'PRODUCTION' {
  return value === 'PRODUCTION'
}

export const productionImpactWarning = '这是生产环境，操作会直接影响医院业务。'
