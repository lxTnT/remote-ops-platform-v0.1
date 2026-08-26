const UTC_RFC3339_PATTERN =
  /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|\+00:00)$/

export interface LocalDateTimeOptions {
  timeZone?: string
}

export interface ApiFreshnessTimestamps {
  server_time: string
  last_successful_refresh_at: string
}

export function parseApiDateTime(value: string): Date | null {
  if (!UTC_RFC3339_PATTERN.test(value)) return null
  const parsed = new Date(value)
  return Number.isNaN(parsed.getTime()) ? null : parsed
}

/**
 * Estimate freshness age without comparing an API timestamp to an
 * uncalibrated client wall clock.  The API gives us the server time at the
 * response boundary; after that point only the locally measured elapsed time
 * is added to the server-side interval between the two API timestamps.
 */
export function freshnessAgeMs(
  value: ApiFreshnessTimestamps | null | undefined,
  receivedAt: number | null,
  now = Date.now(),
): number | null {
  if (!value) return null
  const serverTime = parseApiDateTime(value.server_time)
  const refreshedAt = parseApiDateTime(value.last_successful_refresh_at)
  if (!serverTime || !refreshedAt) return null
  const elapsedSinceResponse =
    receivedAt === null ? 0 : Math.max(0, now - receivedAt)
  return (
    Math.max(0, serverTime.getTime() - refreshedAt.getTime()) +
    elapsedSinceResponse
  )
}

export function formatApiDateTime(
  value: string,
  options: LocalDateTimeOptions = {},
): string {
  const parsed = parseApiDateTime(value)
  if (!parsed) return '时间格式异常'
  return new Intl.DateTimeFormat('zh-CN', {
    dateStyle: 'medium',
    timeStyle: 'medium',
    hour12: false,
    ...options,
  }).format(parsed)
}
