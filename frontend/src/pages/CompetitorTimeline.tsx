import { useQuery } from '@tanstack/react-query'
import { useState } from 'react'
import { Link, useParams } from 'react-router'
import { ApiError, listSnapshots, type Snapshot } from '../api/client'
import { SnapshotCard } from '../components/SnapshotCard'

const PAGE_SIZE = 100
const REFRESH_MS = 5000

export function CompetitorTimeline() {
  const { id = '' } = useParams()
  // The newest page is polled; older pages are fetched on demand and kept beside it.
  const [older, setOlder] = useState<Snapshot[]>([])
  const [lastOlderCount, setLastOlderCount] = useState<number | null>(null)
  const [loadingOlder, setLoadingOlder] = useState(false)
  const [olderFailed, setOlderFailed] = useState(false)

  const newest = useQuery({
    queryKey: ['snapshots', id],
    queryFn: () => listSnapshots(id, { limit: PAGE_SIZE }),
    refetchInterval: REFRESH_MS,
  })

  const seen = new Set<number>()
  const snapshots = [...(newest.data ?? []), ...older]
    .filter((s) => !seen.has(s.id) && seen.add(s.id))
    .sort((a, b) => b.id - a.id)
  const hasMore = (lastOlderCount ?? newest.data?.length ?? 0) >= PAGE_SIZE

  async function loadOlder() {
    const last = snapshots[snapshots.length - 1]
    if (!last) return
    setLoadingOlder(true)
    setOlderFailed(false)
    try {
      const page = await listSnapshots(id, { limit: PAGE_SIZE, before: last.id })
      setOlder((prev) => [...prev, ...page])
      setLastOlderCount(page.length)
    } catch {
      setOlderFailed(true)
    } finally {
      setLoadingOlder(false)
    }
  }

  const notTracked = newest.error instanceof ApiError && newest.error.status === 404

  return (
    <main>
      <h1>CompetitorPulse</h1>
      <p>
        <Link to="/">← Back to competitors</Link>
      </p>
      <h2>{id}</h2>
      {notTracked ? (
        <p>This competitor is not tracked.</p>
      ) : (
        <>
          {newest.isError && <p role="alert" className="error">Could not reach the API.</p>}
          {newest.isPending && !newest.isError && <p>Loading…</p>}
          {newest.data?.length === 0 && <p>No snapshots yet.</p>}
          {snapshots.map((s) => (
            <SnapshotCard key={s.id} snapshot={s} />
          ))}
          {olderFailed && <p role="alert" className="error">Could not load older snapshots.</p>}
          {newest.data && hasMore && (
            <button type="button" onClick={loadOlder} disabled={loadingOlder}>
              Load older
            </button>
          )}
        </>
      )}
    </main>
  )
}
