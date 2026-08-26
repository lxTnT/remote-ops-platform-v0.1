import { describe, expect, it } from 'vitest'

import { formatApiDateTime, freshnessAgeMs } from './dateTime'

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
