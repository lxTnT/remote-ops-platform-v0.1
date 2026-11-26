import type { WorkspaceDurationPolicy } from '@/api/settings'

export function durationFixture(): WorkspaceDurationPolicy {
  return {
    options_minutes: [30, 60, 120, 240, 480],
    default_request_minutes: 240,
    default_renew_minutes: 240,
    max_minutes: 1440,
    revision: 0,
  }
}
