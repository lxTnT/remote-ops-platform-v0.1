import { parseApiDateTime } from './dateTime'

const minuteMs = 60_000

export function estimatedServerTime(
  freshness: { server_time: string } | null,
  receivedAt: number | null,
  now: number,
): number | null {
  const serverTime = freshness && parseApiDateTime(freshness.server_time)
  if (!serverTime || receivedAt === null) return null
  return serverTime.getTime() + Math.max(0, now - receivedAt)
}

export function leaseRemaining(
  expectedEndAt: string,
  freshness: { server_time: string } | null,
  receivedAt: number | null,
  now: number,
) {
  const end = parseApiDateTime(expectedEndAt)
  const serverNow = estimatedServerTime(freshness, receivedAt, now)
  if (!end || serverNow === null) return null

  const remainingMs = Math.max(0, end.getTime() - serverNow)
  const minutes = Math.floor(remainingMs / minuteMs)
  const hours = Math.floor(minutes / 60)
  const label = remainingMs === 0
    ? '已到预计结束时间'
    : minutes === 0
      ? '剩余不足 1 分钟'
      : hours > 0
        ? `剩余 ${hours} 小时 ${minutes % 60} 分钟`
        : `剩余 ${minutes} 分钟`
  return { remainingMs, label, expiringSoon: remainingMs > 0 && remainingMs <= 15 * minuteMs }
}
