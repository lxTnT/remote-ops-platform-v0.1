const countFormat = new Intl.NumberFormat('zh-CN')

const reasons: Record<string, string> = {
  GLOBAL_TRANSFER_DISABLED: '管理员已关闭文件中转',
  FILE_TRANSFER_GLOBAL_DISABLED: '平台已暂停文件中转',
  FILE_TRANSFER_DIRECTION_DISABLED: '当前租约不允许这个传输方向',
  FILE_TRANSFER_LEASE_DISABLED: '当前租约不再允许文件中转',
  FILE_TRANSFER_VERSION_FENCE: '文件中转策略已变更',
  COLLABORATION_TRANSPORT_CLOSED: '协作通道已关闭',
  HOSPITAL_ACCESS_REVOKED: '医院访问权限已撤销',
  TUNNEL_CLOSED: '远程连接已关闭',
  TUNNEL_DISCONNECTED: '远程连接已断开',
  GUAC_ACK_FAILED: '远端拒绝了文件传输',
  GUAC_PROTOCOL_ERROR: '远程桌面协议返回错误',
  INVALID_BLOB_BASE64: '传输数据块格式无效',
  TRANSFER_CANCELLED: '传输已取消',
  TRANSFER_FAILED: '文件传输失败',
  TRANSFER_BLOCKED: '传输被策略阻止',
  TRANSFER_EXPIRED: '租约已到期',
  TRANSFER_FORCE_CANCELLED: '租约被强制释放',
  TRANSFER_RELEASE_TIMEOUT: '释放租约时等待传输超时',
  TRANSFER_STATUS_UNAVAILABLE: '暂时无法确认传输权限',
  FILE_TRANSFER_STATUS_UNAVAILABLE: '暂时无法确认传输权限',
  TRANSFER_STATUS_STALE: '传输状态已过期',
  FILE_TRANSFER_STATUS_STALE: '传输状态已过期',
  TRANSFER_START_AUDIT_FAILED: '未能记录传输开始',
  TRANSFER_COMPLETE_AUDIT_FAILED: '未能确认传输完成记录',
  TRANSFER_END_WRITE_FAILED: '未能向远端写入上传结束指令',
  TRANSFER_NO_BLOB: '未观察到文件数据块',
  TRANSFER_ZERO_BYTES: '观察到空数据块',
}

export function transferReason(code: string | null): string {
  return code && Object.hasOwn(reasons, code) ? reasons[code]! : ''
}

export function transferBytes(count: number | null, reason: string | null): string {
  if (count === 0 && reason === 'TRANSFER_ZERO_BYTES') return '0 字节'
  if (!count || !Number.isSafeInteger(count) || count < 0) return '字节数未确认'
  return `${countFormat.format(count)} 字节`
}
