import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import * as api from '../api/client'
import { competitor } from '../test/factories'
import { CompetitorList } from './CompetitorList'

vi.mock('../api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../api/client')>()),
  listCompetitors: vi.fn(),
  addCompetitor: vi.fn(),
  removeCompetitor: vi.fn(),
  getStatus: vi.fn(),
}))

const status = {
  pollIntervalSeconds: 60,
  tracked: 2,
  overdue: 0,
  oldestOverdueSeconds: null,
  llm: { day: '2026-09-10', used: 12, cap: 2000 },
}

function renderList() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <CompetitorList />
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

beforeEach(() => {
  vi.mocked(api.getStatus).mockResolvedValue(status)
})

describe('CompetitorList', () => {
  it('lists competitors with their status', async () => {
    vi.mocked(api.listCompetitors).mockResolvedValue([
      competitor({ id: 'acme-crm', status: 'active' }),
      competitor({ id: 'zzz-typo', status: 'not_found' }),
    ])
    renderList()
    const link = await screen.findByRole('link', { name: 'acme-crm' })
    expect(link).toHaveAttribute('href', '/competitors/acme-crm')
    expect(within(screen.getByTestId('row-acme-crm')).getByText('active')).toBeInTheDocument()
    expect(within(screen.getByTestId('row-zzz-typo')).getByText('not found')).toBeInTheDocument()
    expect(screen.getByText('LLM budget today: 12 / 2000')).toBeInTheDocument()
  })

  it('marks only competitors that changed in the last 24 hours', async () => {
    const recent = new Date(Date.now() - 2 * 3600_000).toISOString()
    vi.mocked(api.listCompetitors).mockResolvedValue([
      competitor({ id: 'acme-crm', changedLast24h: true, lastChangedAt: recent }),
      competitor({ id: 'north', changedLast24h: false, lastChangedAt: '2026-01-01T00:00:00Z' }),
    ])
    renderList()
    const row = await screen.findByTestId('row-acme-crm')
    expect(within(row).getByText('changed 2h ago')).toBeInTheDocument()
    expect(within(screen.getByTestId('row-north')).queryByText(/changed/)).not.toBeInTheDocument()
  })

  it('shows the 409 message inline and keeps the input', async () => {
    vi.mocked(api.listCompetitors).mockResolvedValue([])
    vi.mocked(api.addCompetitor).mockRejectedValue(new api.ApiError(409, 'dup'))
    renderList()
    const input = await screen.findByPlaceholderText('competitor id, e.g. acme-crm')
    await userEvent.type(input, ' acme-crm ')
    await userEvent.click(screen.getByRole('button', { name: 'Track' }))
    expect(await screen.findByText('This competitor is already tracked.')).toBeInTheDocument()
    expect(api.addCompetitor).toHaveBeenCalledWith('acme-crm')
    expect(input).toHaveValue(' acme-crm ')
  })

  it('shows the 422 message inline', async () => {
    vi.mocked(api.listCompetitors).mockResolvedValue([])
    vi.mocked(api.addCompetitor).mockRejectedValue(new api.ApiError(422, 'bad'))
    renderList()
    await userEvent.type(await screen.findByPlaceholderText('competitor id, e.g. acme-crm'), '!!')
    await userEvent.click(screen.getByRole('button', { name: 'Track' }))
    expect(
      await screen.findByText('Use letters, digits, dots, dashes or underscores (up to 64 characters).'),
    ).toBeInTheDocument()
  })

  it('disables Track while the input is empty', async () => {
    vi.mocked(api.listCompetitors).mockResolvedValue([])
    renderList()
    expect(await screen.findByRole('button', { name: 'Track' })).toBeDisabled()
    await userEvent.type(screen.getByPlaceholderText('competitor id, e.g. acme-crm'), '   ')
    expect(screen.getByRole('button', { name: 'Track' })).toBeDisabled()
  })

  it('removes a competitor and refreshes the list', async () => {
    vi.mocked(api.listCompetitors)
      .mockResolvedValueOnce([competitor({ id: 'acme-crm' })])
      .mockResolvedValue([])
    vi.mocked(api.removeCompetitor).mockResolvedValue()
    renderList()
    await userEvent.click(await screen.findByRole('button', { name: 'Remove' }))
    expect(api.removeCompetitor).toHaveBeenCalledWith('acme-crm')
    await waitFor(() => expect(screen.queryByRole('link', { name: 'acme-crm' })).not.toBeInTheDocument())
    expect(screen.getByText('No competitors tracked yet.')).toBeInTheDocument()
  })

  it('says polling is behind when a poll is overdue', async () => {
    vi.mocked(api.listCompetitors).mockResolvedValue([])
    vi.mocked(api.getStatus).mockResolvedValue({ ...status, overdue: 3, oldestOverdueSeconds: 125 })
    renderList()
    expect(await screen.findByText('Polling is behind: the oldest poll is 2m overdue.')).toBeInTheDocument()
  })

  it('says polling is behind from 10 seconds of lag', async () => {
    vi.mocked(api.listCompetitors).mockResolvedValue([])
    vi.mocked(api.getStatus).mockResolvedValue({ ...status, overdue: 1, oldestOverdueSeconds: 10 })
    renderList()
    expect(await screen.findByText('Polling is behind: the oldest poll is 10s overdue.')).toBeInTheDocument()
  })

  it('stays quiet about a lag below 10 seconds', async () => {
    vi.mocked(api.listCompetitors).mockResolvedValue([])
    vi.mocked(api.getStatus).mockResolvedValue({ ...status, overdue: 1, oldestOverdueSeconds: 9.6 })
    renderList()
    await screen.findByText('LLM budget today: 12 / 2000')
    expect(screen.queryByText(/Polling is behind/)).not.toBeInTheDocument()
  })

  it('says when the API cannot be reached', async () => {
    vi.mocked(api.listCompetitors).mockRejectedValue(new Error('network'))
    renderList()
    expect(await screen.findByText('Could not reach the API.')).toBeInTheDocument()
  })
})
