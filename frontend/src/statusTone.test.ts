import { describe, expect, it } from 'vitest'

import { statusTone } from './statusTone'

describe('statusTone', () => {
  it('covers every lease status and a state awaiting confirmation', () => {
    const expected = {
      LEASED: 'tone-info',
      IN_USE: 'tone-success',
      DISCONNECTED: 'tone-info',
      RELEASING: 'tone-warning',
      RELEASED: 'tone-neutral',
      EXPIRED: 'tone-neutral',
      FORCE_RELEASED: 'tone-danger',
      UNKNOWN: 'tone-warning',
    }
    for (const [status, tone] of Object.entries(expected)) {
      expect(statusTone(status)).toBe(tone)
    }
  })

  it('uses a conservative default for unrecognized or missing values', () => {
    expect(statusTone('enabled')).toBe('tone-success')
    expect(statusTone('unrecognized')).toBe('tone-neutral')
    expect(statusTone(null)).toBe('tone-neutral')
  })
})
