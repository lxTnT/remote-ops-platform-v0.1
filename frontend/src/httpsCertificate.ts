import type { HttpsEntry } from '@/api/settings'
import { parseApiDateTime } from '@/dateTime'

type CertificateStatus = {
  tone: 'success' | 'warning' | 'danger' | 'neutral'
  label: string
}

export function certificateStatus(
  entry: HttpsEntry | null,
  now = Date.now(),
): CertificateStatus {
  const expires = entry?.expires_at && parseApiDateTime(entry.expires_at)
  if (
    entry?.checks.includes('EXPIRED') ||
    (expires && expires.getTime() <= now)
  )
    return { tone: 'danger', label: '已过期' }
  if (
    !entry ||
    !expires ||
    !entry.observed_at ||
    entry.checks.includes('UNAVAILABLE')
  )
    return { tone: 'neutral', label: '状态待核实' }
  if (entry.checks.length) return { tone: 'danger', label: '核验未通过' }
  const days = Math.ceil((expires.getTime() - now) / 86_400_000)
  if (days <= 7) return { tone: 'danger', label: `紧急 · 剩 ${days} 天` }
  if (days <= 14) return { tone: 'warning', label: `请续签 · 剩 ${days} 天` }
  if (days <= 30) return { tone: 'warning', label: `即将到期 · 剩 ${days} 天` }
  if (days <= 90) return { tone: 'success', label: `有效 · 剩 ${days} 天` }
  return { tone: 'success', label: `长期有效 · 剩 ${days} 天` }
}

export function httpsAddress(host: string) {
  if (!host) return '未读取到入口'
  return `https://${host}`
}

export function validHttpsHost(host: string): boolean {
  if (!host || host.length > 253) return false
  if (/^[\d.]+$/.test(host)) {
    const parts = host.split('.')
    return (
      parts.length === 4 &&
      parts.every(
        (part) => /^(0|[1-9]\d{0,2})$/.test(part) && Number(part) <= 255,
      )
    )
  }
  return host
    .split('.')
    .every((part) => /^[a-z\d](?:[a-z\d-]{0,61}[a-z\d])?$/i.test(part))
}

const messages: Record<string, string> = {
  DNS_PENDING: 'DNS 暂未解析。请联系 IT 添加内网解析记录，稍后重新检测。',
  DNS_MISMATCH: 'DNS 指向与当前入口不符，请核对解析记录。',
  NAME_MISMATCH: '证书未覆盖目标地址，请检查证书中的域名或 IP。',
  EXPIRED: '证书已过期，请换用有效证书。',
  NOT_YET_VALID: '证书尚未生效，请核对生效时间。',
  CHAIN_INVALID: '证书链验证失败，请检查中间证书及签发机构。',
  KEY_MISMATCH: '证书与私钥不匹配，请重新选择。',
  INVALID_USAGE: '证书不适用于 HTTPS 服务器。',
  UNAVAILABLE: '暂时无法核验证书，请重试或联系平台维护人员。',
  DRIFT: '入口或证书已发生变化，请重新核对。',
  VALIDATION_REQUIRED: '当前仅开放草稿与检测。实际切换需由平台维护人员完成验证并开启，现有入口继续使用。',
  DOMAIN_PENDING: '目标地址尚未解析到本平台，现有入口继续使用。',
  MAINTENANCE_REQUIRED: '请联系平台维护人员安排切换窗口。',
  BUSY: '仍有活动或变更任务，请稍后再检测。',
  RECOVERY_REQUIRED: '上次变更需要恢复，请联系平台维护人员核对原操作。',
  NO_DRAFT: '暂无待生效配置。',
  CHECK_FAILED: '请核对当前入口和草稿的检测结果。若入口配置已更新，请重新保存草稿。',
  HTTPS_INVALID_INPUT: '请核对访问地址、文件格式、证书链及所选私钥。',
  HTTPS_CONFLICT: '配置已被其他操作更新，请重新载入后核对。',
  HTTPS_UNAVAILABLE: '入口管理服务暂不可用，请稍后重新载入。',
  HTTPS_APPLY_BLOCKED: '当前无法应用配置，请重新载入并核对限制条件。',
  HTTPS_APPLY_FAILED: '配置未能应用，请重新载入核对实际入口和恢复状态。',
}

export function httpsMessage(code: string) {
  return Object.hasOwn(messages, code)
    ? messages[code]
    : '状态待核实，请重新载入后核对。'
}
