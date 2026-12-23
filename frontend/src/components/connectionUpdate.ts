import type { AssetActivity, ResourceOnboardingStatus } from '@/api/platform'

export const inputNotReceivedMessage =
  '配置服务未收到连接信息，本次更新已结束，资产预留已释放。如需修改，请重新编辑连接。'

export const connectionUpdateLabels: Record<ResourceOnboardingStatus, string> = {
  AWAITING_INPUT: '等待连接信息',
  QUEUED: '连接更新已排队',
  WAITING_FOR_IDLE: '等待资产可更新',
  APPLYING: '正在更新连接',
  REGISTERING: '正在核对连接配置',
  NEEDS_ATTENTION: '连接更新待核对',
  COMPLETED: '连接配置已更新',
  FAILED: '连接配置更新失败',
}

export function hasConnectionUpdate(activity?: AssetActivity): activity is AssetActivity & {
  connection_update_status: Exclude<ResourceOnboardingStatus, 'COMPLETED' | 'FAILED'>
} {
  const status = activity?.connection_update_status
  return !!status && status !== 'COMPLETED' && status !== 'FAILED'
}

export function connectionUpdateMessage(activity: AssetActivity) {
  const status = activity.connection_update_status
  const reason = activity.connection_update_reason
  if (reason === 'SOURCE_CHANGED' || reason === 'TARGET_CHANGED')
    return '资产或配置已变化，请核对原操作。'
  if (reason === 'HOST_UNAVAILABLE') return '暂时无法联系配置服务，请稍后核对原操作。'
  if (status === 'NEEDS_ATTENTION') return '请在操作记录中核对原任务，勿重复提交。'
  if (status === 'AWAITING_INPUT') return '请在操作记录中选择「处理等待输入」，确认连接信息是否已接收。'
  return '此资产暂不接受新申请。'
}
