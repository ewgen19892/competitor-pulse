import type { Competitor, Snapshot } from '../api/client'

export function snapshot(partial: Partial<Snapshot> = {}): Snapshot {
  return {
    id: 1,
    fetchedAt: '2026-09-10T17:32:00Z',
    outcome: 'ok',
    detail: null,
    title: null,
    tagline: null,
    price: null,
    description: null,
    changed: false,
    changeKind: null,
    changedFields: null,
    summary: null,
    summaryStatus: 'none',
    summarySource: null,
    summaryReason: null,
    summaryDetail: null,
    summaryAttempts: 0,
    ...partial,
  }
}

export function competitor(partial: Partial<Competitor> = {}): Competitor {
  return {
    id: 'acme-crm',
    createdAt: '2026-09-01T10:00:00Z',
    status: 'active',
    lastPolledAt: null,
    lastChangedAt: null,
    changedLast24h: false,
    ...partial,
  }
}
