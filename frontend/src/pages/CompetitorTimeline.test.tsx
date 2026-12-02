import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { Link, MemoryRouter, Route, Routes } from 'react-router'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import * as api from '../api/client'
import { snapshot } from '../test/factories'
import { CompetitorTimeline } from './CompetitorTimeline'

vi.mock('../api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../api/client')>()),
  listSnapshots: vi.fn(),
}))

// Fake server: snapshots 1..newest, newest first, paged with limit/before like the API.
function serve(newest: { value: number }) {
  vi.mocked(api.listSnapshots).mockImplementation(async (_id, { limit, before }) => {
    const top = before === undefined ? newest.value : before - 1
    const ids = Array.from({ length: Math.min(limit, Math.max(top, 0)) }, (_, i) => top - i)
    return ids.map((id) => snapshot({ id, summaryStatus: 'ready', summary: `snap ${id}` }))
  })
}

function shownIds() {
  return screen.queryAllByText(/^snap \d+$/).map((el) => Number(el.textContent?.slice(5)))
}

function renderTimeline(path = '/competitors/acme-crm') {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const view = render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route path="/" element={<p>list</p>} />
          <Route path="/competitors/:id" element={<CompetitorTimeline />} />
        </Routes>
        <Link to="/competitors/b">go to b</Link>
      </MemoryRouter>
    </QueryClientProvider>,
  )
  return { client, ...view }
}

beforeEach(() => {
  vi.mocked(api.listSnapshots).mockReset()
})

describe('CompetitorTimeline', () => {
  it('keeps every snapshot shown when new ones arrive after loading older pages', async () => {
    const newest = { value: 200 }
    serve(newest)
    const { client } = renderTimeline()
    await screen.findByText('snap 200')
    await userEvent.click(screen.getByRole('button', { name: 'Load older' }))
    await screen.findByText('snap 1')

    newest.value = 201
    await client.refetchQueries({ queryKey: ['snapshots'] })
    await screen.findByText('snap 201')

    const ids = shownIds()
    expect(ids).toEqual(Array.from({ length: 201 }, (_, i) => 201 - i))
  })

  it('hides "Load older" when the last page came back short', async () => {
    serve({ value: 150 })
    renderTimeline()
    await screen.findByText('snap 150')
    await userEvent.click(screen.getByRole('button', { name: 'Load older' }))
    await screen.findByText('snap 1')
    expect(screen.queryByRole('button', { name: 'Load older' })).not.toBeInTheDocument()
  })

  it('hides "Load older" when the first page is short', async () => {
    serve({ value: 3 })
    renderTimeline()
    await screen.findByText('snap 3')
    expect(screen.queryByRole('button', { name: 'Load older' })).not.toBeInTheDocument()
  })

  it('shows a not-tracked message with the back link on 404', async () => {
    vi.mocked(api.listSnapshots).mockRejectedValue(new api.ApiError(404, 'nope'))
    renderTimeline()
    expect(await screen.findByText('This competitor is not tracked.')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: '← Back to competitors' })).toHaveAttribute('href', '/')
  })

  it("does not show one competitor's snapshots under another", async () => {
    serve({ value: 150 })
    renderTimeline('/competitors/a')
    await screen.findByText('snap 150')
    await userEvent.click(screen.getByRole('button', { name: 'Load older' }))
    await screen.findByText('snap 1')
    vi.mocked(api.listSnapshots).mockImplementation(async () => [
      snapshot({ id: 900, summaryStatus: 'ready', summary: 'snap 900' }),
    ])
    await userEvent.click(screen.getByRole('link', { name: 'go to b' }))
    await screen.findByText('snap 900')
    expect(shownIds()).toEqual([900])
  })

  it('shows a summary that arrives after the snapshot was first shown', async () => {
    vi.mocked(api.listSnapshots)
      .mockResolvedValueOnce([snapshot({ id: 7, changed: true, summaryStatus: 'pending', summaryReason: 'queued' })])
      .mockResolvedValue([snapshot({ id: 7, changed: true, summaryStatus: 'ready', summary: 'Price went up.' })])
    const { client } = renderTimeline()
    await screen.findByText('Summary is being generated.')

    await client.refetchQueries({ queryKey: ['snapshots'] })

    expect(await screen.findByText('Price went up.')).toBeInTheDocument()
    expect(screen.queryByText('Summary is being generated.')).not.toBeInTheDocument()
  })

  it('does not walk the whole history when a full page arrives after an empty timeline', async () => {
    const newest = { value: 0 }
    serve(newest)
    const { client } = renderTimeline()
    await screen.findByText('No snapshots yet.')

    newest.value = 450
    await client.refetchQueries({ queryKey: ['snapshots'] })
    await screen.findByText('snap 450')

    expect(api.listSnapshots).toHaveBeenCalledTimes(2)
    expect(shownIds()).toEqual(Array.from({ length: 100 }, (_, i) => 450 - i))
    expect(screen.getByRole('button', { name: 'Load older' })).toBeInTheDocument()
  })

  it('drops the "Load older" error when moving to another competitor', async () => {
    serve({ value: 150 })
    renderTimeline('/competitors/a')
    await screen.findByText('snap 150')
    vi.mocked(api.listSnapshots).mockRejectedValue(new Error('network'))
    await userEvent.click(screen.getByRole('button', { name: 'Load older' }))
    await screen.findByText('Could not load older snapshots.')

    serve({ value: 3 })
    await userEvent.click(screen.getByRole('link', { name: 'go to b' }))
    await screen.findByText('snap 3')
    expect(screen.queryByText('Could not load older snapshots.')).not.toBeInTheDocument()
  })
})
