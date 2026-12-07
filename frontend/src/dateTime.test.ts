import { describe, expect, it, vi } from 'vitest'

import { formatApiDateTime, freshnessAgeMs, localCalendarRange } from './dateTime'

describe('formatApiDateTime', () => {
  it.each([
    ['Asia/Shanghai', '2026年1月15日 20:00:00'],
    ['UTC', '2026年1月15日 12:00:00'],
    ['America/New_York', '2026年1月15日 07:00:00'],
  ])('renders the same UTC instant in %s', (timeZone, expected) => {
    expect(formatApiDateTime('2026-01-15T12:00:00Z', { timeZone })).toBe(
      expected,
    )
  })

  it('rejects an API datetime without an explicit timezone', () => {
    expect(formatApiDateTime('2026-01-15T12:00:00')).toBe('时间格式异常')
  })

  it('calculates freshness from server timestamps plus calibrated response elapsed time', () => {
    expect(
      freshnessAgeMs(
        {
          server_time: '2026-01-15T12:00:00Z',
          last_successful_refresh_at: '2026-01-15T11:59:00Z',
        },
        1_000,
        61_000,
      ),
    ).toBe(120_000)
  })
})

describe('localCalendarRange', () => {
  it.each([
    ['Asia/Shanghai', '2026-08-01', '2026-07-31T16:00:00.000Z', '2026-08-01T16:00:00.000Z'],
    ['America/New_York', '2026-03-08', '2026-03-08T05:00:00.000Z', '2026-03-09T04:00:00.000Z'],
    ['America/New_York', '2026-11-01', '2026-11-01T04:00:00.000Z', '2026-11-02T05:00:00.000Z'],
  ])('uses consecutive local midnights in %s on %s', (zone, day, from, before) => {
    vi.stubEnv('TZ', zone)
    try {
      expect(localCalendarRange(day, day)).toEqual({ endedAtFrom: from, endedAtBefore: before })
    } finally {
      vi.unstubAllEnvs()
    }
  })

  it('keeps date-only input valid at the limits of the stored UTC dates', () => {
    vi.stubEnv('TZ', 'UTC')
    try {
      expect(localCalendarRange('2026-02-30', '')).toBeUndefined()
      expect(localCalendarRange('', '9999-12-31')).toEqual({
        endedAtFrom: '1000-01-01T00:00:00.000Z',
        endedAtBefore: undefined,
      })
      vi.stubEnv('TZ', 'Asia/Shanghai')
      expect(localCalendarRange('1000-01-01', '')?.endedAtFrom).toBe('1000-01-01T00:00:00.000Z')
    } finally {
      vi.unstubAllEnvs()
    }
  })
})
