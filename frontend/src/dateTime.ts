const UTC_RFC3339_PATTERN =
  /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|\+00:00)$/

export interface LocalDateTimeOptions {
  timeZone?: string
}

export function parseApiDateTime(value: string): Date | null {
  if (!UTC_RFC3339_PATTERN.test(value)) return null
  const parsed = new Date(value)
  return Number.isNaN(parsed.getTime()) ? null : parsed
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
