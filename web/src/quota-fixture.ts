import type { Quota } from './api'
export const quotaFixture: Quota = {
  day: '2026-03-01',
  reset_at: '2026-03-02T00:00:00Z',
  used: 3,
  limit: 10,
  remaining: 7,
  exhausted: false,
}
