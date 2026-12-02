import type { Snapshot } from '../api/client'
import { summaryLine } from '../lib/reasons'
import { formatTimestamp } from '../lib/time'

const KIND_LABEL = { delisted: 'Delisted', relisted: 'Relisted' } as const

export function SnapshotCard({ snapshot: s }: { snapshot: Snapshot }) {
  const kind = s.changeKind === 'delisted' || s.changeKind === 'relisted' ? KIND_LABEL[s.changeKind] : null
  return (
    <article className="card">
      <time dateTime={s.fetchedAt}>{formatTimestamp(s.fetchedAt)}</time>
      {s.outcome === 'ok' && (
        <div data-testid="listing">
          <p>
            <strong>
              {s.title} — {s.tagline}
            </strong>
          </p>
          <p>{s.price}</p>
          <p>{s.description}</p>
        </div>
      )}
      {kind && <p>{kind}</p>}
      {s.changedFields?.map((c) => (
        <p key={c.field} className="change">{`${c.field}: ${c.from} → ${c.to}`}</p>
      ))}
      <p className="summary">{summaryLine(s)}</p>
    </article>
  )
}
