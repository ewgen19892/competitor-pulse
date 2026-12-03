import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { Link } from 'react-router'
import { ApiError, addCompetitor, getStatus, listCompetitors, removeCompetitor } from '../api/client'
import { formatDuration, timeAgo } from '../lib/time'

const REFRESH_MS = 5000
// A due competitor can wait for the poller's next idle tick before it is claimed; that is not lag.
const LAG_SHOWN_FROM_SECONDS = 10

const STATUS_LABEL = {
  pending: 'pending',
  active: 'active',
  failing: 'failing',
  delisted: 'delisted',
  not_found: 'not found',
} as const

function addErrorMessage(error: unknown): string {
  if (error instanceof ApiError && error.status === 409) return 'This competitor is already tracked.'
  if (error instanceof ApiError && error.status === 422) {
    return 'Use letters, digits, dots, dashes or underscores (up to 64 characters).'
  }
  return 'Could not add the competitor. Try again.'
}

export function CompetitorList() {
  const queryClient = useQueryClient()
  const [draft, setDraft] = useState('')
  const competitors = useQuery({
    queryKey: ['competitors'],
    queryFn: listCompetitors,
    refetchInterval: REFRESH_MS,
  })
  const status = useQuery({ queryKey: ['status'], queryFn: getStatus, refetchInterval: REFRESH_MS })
  const refresh = () => queryClient.invalidateQueries({ queryKey: ['competitors'] })
  const add = useMutation({
    mutationFn: (id: string) => addCompetitor(id),
    onSuccess: async () => {
      setDraft('')
      await refresh()
    },
  })
  const remove = useMutation({ mutationFn: (id: string) => removeCompetitor(id), onSuccess: refresh })

  const id = draft.trim()
  const now = new Date()
  const lag = status.data?.oldestOverdueSeconds

  return (
    <main>
      <h1>CompetitorPulse</h1>
      <form
        onSubmit={(e) => {
          e.preventDefault()
          add.mutate(id)
        }}
      >
        <input
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          placeholder="competitor id, e.g. acme-crm"
          aria-label="Competitor id"
        />{' '}
        <button type="submit" disabled={id === '' || add.isPending}>
          Track
        </button>
        {add.isError && <p role="alert" className="error">{addErrorMessage(add.error)}</p>}
      </form>
      {remove.isError && <p role="alert" className="error">Could not remove the competitor. Try again.</p>}

      {competitors.isError && <p role="alert" className="error">Could not reach the API.</p>}
      {competitors.isPending && !competitors.isError && <p>Loading…</p>}
      {competitors.data?.length === 0 && <p>No competitors tracked yet.</p>}
      <ul className="competitors">
        {competitors.data?.map((c) => (
          <li key={c.id} data-testid={`row-${c.id}`}>
            <div>
              <Link to={`/competitors/${encodeURIComponent(c.id)}`}>{c.id}</Link>{' '}
              <span className={`status status-${c.status}`}>{STATUS_LABEL[c.status]}</span>
              {c.changedLast24h && c.lastChangedAt && <div>changed {timeAgo(c.lastChangedAt, now)}</div>}
            </div>
            <button type="button" onClick={() => remove.mutate(c.id)}>
              Remove
            </button>
          </li>
        ))}
      </ul>

      {status.data && (
        <footer>
          <p>
            LLM budget today: {status.data.llm.used} / {status.data.llm.cap}
          </p>
          {lag != null && lag >= LAG_SHOWN_FROM_SECONDS && (
            <p>Polling is behind: the oldest poll is {formatDuration(lag)} overdue.</p>
          )}
        </footer>
      )}
    </main>
  )
}
