import type { AssetNetwork } from '@/api/platform'

const states = new Map([
  ['MANUAL', '手动指定'],
  ['READY', '地址已核对'],
  ['OFFLINE', '等待开机'],
  ['STALE', '地址待重新核对'],
  ['WAIT_AGENT', '等待 Guest Agent'],
  ['WAIT_DHCP', '等待 DHCP 分配'],
  ['WAIT_RDP', '等待远程桌面'],
  ['CONFLICT', '地址或身份冲突'],
  ['UNAVAILABLE', '网络不可用'],
  ['PAUSED', '自动唤醒已暂停'],
])

const reasons = new Map([
  ['AGENT_UNAVAILABLE', 'Guest Agent 未响应，请检查 Windows 服务和 VirtIO 串口驱动。'],
  ['AGENT_DISABLED', 'Guest Agent 未启用，请核对虚拟机配置。'],
  ['DHCP_PENDING', '暂未取得有效 IPv4，请核对 DHCP 和网络准入。'],
  ['ADDRESS_CONFLICT', '地址与其他资产冲突，请核对网络分配。'],
  ['ADDRESS_INVALID', '未找到唯一、符合允许网段的管理地址，请核对网卡与网段。'],
  ['IDENTITY_CHANGED', '虚拟机或管理网卡身份有变化，请重新核对绑定。'],
  ['PVE_UNAVAILABLE', '无法读取 PVE 网络信息，请检查连接和令牌权限。'],
  ['RDP_NOT_READY', '远程桌面尚未就绪，请检查 RDP 服务和端口。'],
  ['VM_OFFLINE', '虚拟机已关机，历史地址仅供参考。'],
  ['RETRY_PAUSED', '多次检测失败，自动唤醒已暂停。请排查后重新检测。'],
  ['NETWORK_TIMEOUT', '等待网络就绪超时，请检查网络准入、DHCP 和 Guest Agent。'],
])

export function networkLabel(network: AssetNetwork): string {
  return states.get(network.state) ?? '网络状态待确认'
}

export function networkHint(network: AssetNetwork): string {
  return reasons.get(network.reason ?? '') ?? networkLabel(network)
}

export function networkCodeHint(code: string): string {
  if (code === 'VM_NETWORK_CHANGED') return '资产或网络设置已变化，请刷新后再核对。'
  if (code === 'WORKSPACE_IN_USE') return '这台资产正在使用，请等待租约释放。'
  if (code === 'INSTANCE_POWER_OPERATION') return '请等待启停操作完成后再修改。'
  return code.startsWith('VM_NETWORK_') ? reasons.get(code.slice('VM_NETWORK_'.length)) ?? '' : ''
}

export function networkIssue(network?: AssetNetwork | null): boolean {
  return network?.mode === 'AUTO' &&
    (network.failures >= 3 || (Boolean(network.reason) && network.state !== 'OFFLINE'))
}

export function verifiedIPv4(network?: AssetNetwork | null): string | null {
  if (!network?.ipv4 || network.state !== 'READY' || network.agent_enabled !== true ||
      network.reason || !network.observed_at) return null
  const parts = network.ipv4.split('.')
  if (parts.length !== 4 || !parts.every(part =>
    /^(?:0|[1-9]\d{0,2})$/.test(part) && Number(part) <= 255)) return null
  if (parts[0] === '0' || parts[0] === '127' || Number(parts[0]) >= 224 ||
      (parts[0] === '169' && parts[1] === '254')) return null
  return network.ipv4
}

export function addressLabel(network: AssetNetwork): string {
  if (!network.ipv4) return '暂无地址'
  return `${verifiedIPv4(network) ? 'IPv4' : '上次 IPv4'}：${network.ipv4}`
}
