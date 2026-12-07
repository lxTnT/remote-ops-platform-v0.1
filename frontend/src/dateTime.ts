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

export function validCalendarDay(value: unknown): string {
  if (typeof value !== 'string' || value < '1000-01-01') return ''
  const day = parseApiDateTime(`${value}T00:00:00Z`)
  return day?.toISOString().slice(0, 10) === value ? value : ''
}

function localMidnight(day: string, nextDay: boolean): Date | undefined {
  if (!validCalendarDay(day)) return undefined
  // Advance the calendar date before resolving local midnight. A local day
  // need not be 24 hours, and midnight itself can fall in a DST gap.
  const calendar = new Date(`${day}T00:00:00Z`)
  if (nextDay) calendar.setUTCDate(calendar.getUTCDate() + 1)
  return new Date(calendar.toISOString().slice(0, -1))
}

export function localCalendarRange(from: string, to: string) {
  const start = from ? localMidnight(from, false) : undefined
  const end = to ? localMidnight(to, true) : undefined
  if ((from && (!start || Number.isNaN(start.getTime()))) ||
      (to && (!end || Number.isNaN(end.getTime()))) ||
      (start && end && start >= end)) {
    return undefined
  }
  const minimum = '1000-01-01T00:00:00.000Z'
  const afterDatabaseRange = end && end.getUTCFullYear() > 9999
  // A range ending past year 9999 needs no upper predicate. Keep a
  // lower bound so a date-filtered read still excludes NULL end times.
  const endedAtFrom = start
    ? start.getUTCFullYear() < 1000 ? minimum : start.toISOString()
    : afterDatabaseRange ? minimum : undefined
  const endedAtBefore = end && !afterDatabaseRange ? end.toISOString() : undefined
  return { endedAtFrom, endedAtBefore }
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
