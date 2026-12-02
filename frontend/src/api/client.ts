import createClient from 'openapi-fetch'
import type { components, paths } from './schema'

export type Competitor = components['schemas']['CompetitorOut']
export type Snapshot = components['schemas']['SnapshotOut']
export type Status = components['schemas']['StatusOut']

export class ApiError extends Error {
  status: number

  constructor(status: number, message: string) {
    super(message)
    this.name = 'ApiError'
    this.status = status
  }
}

const client = createClient<paths>({ baseUrl: '/' })

// openapi-fetch returns { data, error } instead of throwing; callers want exceptions with the status.
function unwrap<T>(result: { data?: T; error?: unknown; response: Response }): T {
  if (!result.response.ok) {
    const { error } = result
    const detail =
      typeof error === 'object' && error !== null && 'detail' in error && typeof error.detail === 'string'
        ? error.detail
        : result.response.statusText
    throw new ApiError(result.response.status, detail || `HTTP ${result.response.status}`)
  }
  return result.data as T
}

export async function listCompetitors(): Promise<Competitor[]> {
  return unwrap(await client.GET('/api/competitors'))
}

export async function addCompetitor(id: string): Promise<Competitor> {
  return unwrap(await client.POST('/api/competitors', { body: { id } }))
}

export async function removeCompetitor(id: string): Promise<void> {
  unwrap(await client.DELETE('/api/competitors/{id}', { params: { path: { id } } }))
}

export async function listSnapshots(id: string, page: { limit: number; before?: number }): Promise<Snapshot[]> {
  return unwrap(
    await client.GET('/api/competitors/{id}/snapshots', {
      params: { path: { id }, query: { limit: page.limit, before: page.before } },
    }),
  )
}

export async function getStatus(): Promise<Status> {
  return unwrap(await client.GET('/api/status'))
}
