import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Link, useParams } from 'react-router'
import { ApiError, listSnapshots, type Snapshot } from '../api/client'
import { SnapshotCard } from '../components/SnapshotCard'

const PAGE_SIZE = 100
const REFRESH_MS = 5000

// Everything received so far, newest first and contiguous. Polling only adds to the top and
// "Load older" only to the bottom, so a snapshot that was shown never disappears.
// A refetch replaces the copies it brings back, so a summary that arrives later is shown;
// snapshots below the newest page are refreshed only when "Load older" fetches them again.
interface Timeline {
  snapshots: Snapshot[]
  hasMore: boolean
}

function oldestId(snapshots: Snapshot[]): number | undefined {
  return snapshots[snapshots.length - 1]?.id
}

function mergeIncomingWins(known: Snapshot[], incoming: Snapshot[]): Snapshot[] {
  const byId = new Map(known.map((s) => [s.id, s]))
  for (const s of incoming) byId.set(s.id, s)
  return [...byId.values()].sort((a, b) => b.id - a.id)
}

// Keyed by id so per-competitor UI state, such as a failed "Load older", does not carry over.
export function CompetitorTimeline() {
  const { id = '' } = useParams()
  return <TimelinePage key={id} id={id} />
}

function TimelinePage({ id }: { id: string }) {
  const queryClient = useQueryClient()
  const queryKey = ['snapshots', id]

  const timeline = useQuery({
    queryKey,
    refetchInterval: REFRESH_MS,
    queryFn: async (): Promise<Timeline> => {
      let fresh = await listSnapshots(id, { limit: PAGE_SIZE })
      const known = queryClient.getQueryData<Timeline>(queryKey)
      // Nothing shown yet: this page starts the timeline, exactly as the first load does.
      if (!known?.snapshots.length) return { snapshots: fresh, hasMore: fresh.length >= PAGE_SIZE }
      // More than a page arrived since the last poll: walk down until the windows meet.
      const knownNewest = known.snapshots[0]?.id ?? 0
      let last = fresh.length >= PAGE_SIZE ? oldestId(fresh) : undefined
      while (last !== undefined && last > knownNewest) {
        const page = await listSnapshots(id, { limit: PAGE_SIZE, before: last })
        fresh = [...fresh, ...page]
        last = page.length >= PAGE_SIZE ? oldestId(page) : undefined
      }
      // Re-read: "Load older" may have finished while we were fetching.
      const current = queryClient.getQueryData<Timeline>(queryKey) ?? known
      return { snapshots: mergeIncomingWins(current.snapshots, fresh), hasMore: current.hasMore }
    },
  })

  const older = useMutation({
    mutationFn: async () => {
      const before = oldestId(queryClient.getQueryData<Timeline>(queryKey)?.snapshots ?? [])
      return listSnapshots(id, { limit: PAGE_SIZE, before })
    },
    onSuccess: (page) =>
      queryClient.setQueryData<Timeline>(queryKey, (current) =>
        current && { snapshots: mergeIncomingWins(current.snapshots, page), hasMore: page.length >= PAGE_SIZE },
      ),
  })

  const notTracked = timeline.error instanceof ApiError && timeline.error.status === 404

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
          {timeline.isError && <p role="alert" className="error">Could not reach the API.</p>}
          {timeline.isPending && !timeline.isError && <p>Loading…</p>}
          {timeline.data?.snapshots.length === 0 && <p>No snapshots yet.</p>}
          {timeline.data?.snapshots.map((s) => <SnapshotCard key={s.id} snapshot={s} />)}
          {older.isError && <p role="alert" className="error">Could not load older snapshots.</p>}
          {timeline.data?.hasMore && (
            <button type="button" onClick={() => older.mutate()} disabled={older.isPending}>
              Load older
            </button>
          )}
        </>
      )}
    </main>
  )
}
