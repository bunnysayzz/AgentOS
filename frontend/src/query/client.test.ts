import { describe, expect, it, beforeEach, afterEach, vi } from 'vitest'
import { dehydrate } from '@tanstack/react-query'
import {
  PERSISTED_CACHE_KEY,
  PERSISTED_CACHE_MAX_AGE_MS,
  PERSISTED_CACHE_VERSION,
  QUERY_GC_TIME_MS,
  QUERY_RETRY_COUNT,
  shouldRetryQuery,
  QUERY_STALE_TIME_MS,
  buildPersistedPayload,
  createQueryClient,
  isPersistableQueryKey,
  markPersistedStateStale,
  parsePersistedPayload,
} from './client'
import { keys } from '@/api/keys'

describe('query cache defaults', () => {
  it('keeps lists fresh for a minute and around for half an hour', () => {
    const client = createQueryClient()
    const queries = client.getDefaultOptions().queries
    expect(queries?.staleTime).toBe(QUERY_STALE_TIME_MS)
    expect(queries?.gcTime).toBe(QUERY_GC_TIME_MS)
    expect(queries?.retry).toBe(shouldRetryQuery)
    expect(queries?.refetchOnWindowFocus).toBe(true)
    expect(queries?.refetchOnReconnect).toBe(true)
    client.clear()
  })

  it('retries transient failures but never timeouts or 4xx', () => {
    expect(shouldRetryQuery(0, new Error('network down'))).toBe(true)
    expect(shouldRetryQuery(0, { response: { status: 503 } })).toBe(true)
    expect(shouldRetryQuery(QUERY_RETRY_COUNT, { response: { status: 503 } })).toBe(false)
    expect(shouldRetryQuery(0, { code: 'ECONNABORTED' })).toBe(false)
    expect(shouldRetryQuery(0, { name: 'AbortError' })).toBe(false)
    expect(shouldRetryQuery(0, { response: { status: 403 } })).toBe(false)
    expect(shouldRetryQuery(0, { response: { status: 404 } })).toBe(false)
  })
})

describe('persisted payload', () => {
  it('round-trips a dehydrated state', () => {
    const client = createQueryClient()
    client.setQueryData(keys.agents('ws-1'), [{ id: 'a-1', name: 'Test' }])
    const raw = buildPersistedPayload(dehydrate(client))
    expect(raw).not.toBeNull()
    const state = parsePersistedPayload(raw)
    expect(state).not.toBeNull()
    expect(state?.queries.map((q) => q.queryKey)).toContainEqual(keys.agents('ws-1'))
    client.clear()
  })

  it('drops unscoped dashboard-stats snapshots on read (#423)', () => {
    const raw = JSON.stringify({
      version: PERSISTED_CACHE_VERSION,
      savedAt: Date.now(),
      state: {
        queries: [
          { queryKey: ['dashboard-stats', null], state: { data: { workspaceCount: 99 } } },
          { queryKey: ['dashboard-stats', null, 'guest'], state: { data: { workspaceCount: 1 } } },
          { queryKey: ['budget', 'ws-1'], state: { data: { monthly: { total_calls: 0 } } } },
          { queryKey: ['budget', 'ws-1', 'user:u1'], state: { data: { monthly: { total_calls: 23 } } } },
          { queryKey: ['agents', 'ws-1'], state: { data: [] } },
        ],
      },
    })
    const state = parsePersistedPayload(raw)
    expect(state?.queries.map((q) => q.queryKey)).toEqual([
      ['dashboard-stats', null, 'guest'],
      ['budget', 'ws-1', 'user:u1'],
      ['agents', 'ws-1'],
    ])
  })

  it('rejects garbage, a wrong version, and a stale snapshot', () => {
    expect(parsePersistedPayload(null)).toBeNull()
    expect(parsePersistedPayload('not json')).toBeNull()
    expect(parsePersistedPayload(JSON.stringify({ version: 99, savedAt: 0, state: { queries: [] } }))).toBeNull()
    const old = JSON.stringify({
      version: PERSISTED_CACHE_VERSION,
      savedAt: Date.now() - PERSISTED_CACHE_MAX_AGE_MS - 1000,
      state: { queries: [] },
    })
    expect(parsePersistedPayload(old)).toBeNull()
    const noQueries = JSON.stringify({
      version: PERSISTED_CACHE_VERSION,
      savedAt: Date.now(),
      state: {},
    })
    expect(parsePersistedPayload(noQueries)).toBeNull()
  })

  it('drops a payload over the size cap instead of writing it half', () => {
    const client = createQueryClient()
    client.setQueryData(keys.agents('ws-1'), 'x'.repeat(600 * 1024))
    expect(buildPersistedPayload(dehydrate(client))).toBeNull()
    client.clear()
  })

  it('never persists api keys, secrets, or the workflow list', () => {
    expect(isPersistableQueryKey(keys.apiKeys)).toBe(false)
    expect(isPersistableQueryKey(keys.secrets('ws-1'))).toBe(false)
    // The workflow list carries the DAG the canvas loads exactly
    // once per id: a pre-save snapshot hydrated at reload would
    // lock the canvas onto the old graph.
    expect(isPersistableQueryKey(keys.workflows('ws-1'))).toBe(false)
    expect(isPersistableQueryKey(keys.agents('ws-1'))).toBe(true)
    // Dashboard stats persist only auth-scoped (#423): an unscoped
    // key carries no identity, so guest demo numbers could hydrate
    // under a signed-in session.
    expect(isPersistableQueryKey(keys.dashboardStats('ws-1'))).toBe(false)
    expect(isPersistableQueryKey(keys.dashboardStats(null, 'guest'))).toBe(true)
    expect(isPersistableQueryKey(keys.dashboardStats('ws-1', 'user:u1'))).toBe(true)
    // Budget persists only auth-scoped too (#431).
    expect(isPersistableQueryKey(keys.budget('ws-1'))).toBe(false)
    expect(isPersistableQueryKey(keys.budget('ws-1', 'guest'))).toBe(true)
    expect(isPersistableQueryKey(keys.budget('ws-1', 'user:u1'))).toBe(true)
    expect(isPersistableQueryKey(keys.budget('ws-1', 'signed-in'))).toBe(false)
  })
})

describe('persisted cache round trip', () => {
  beforeEach(() => {
    window.localStorage.clear()
    vi.useFakeTimers()
  })

  afterEach(() => {
    vi.clearAllTimers()
    vi.useRealTimers()
    window.localStorage.clear()
  })

  it('hydrates a fresh client from the last good list, minus secrets', async () => {
    const writer = createQueryClient()
    writer.setQueryData(keys.agents('ws-1'), [{ id: 'a-1', name: 'Test' }])
    writer.setQueryData(keys.apiKeys, [{ id: 'k-1', prefix: 'sk-live' }])
    writer.setQueryData(keys.workflows('ws-1'), [{ id: 'w-1', dag_definition: { nodes: [], edges: [] } }])
    await vi.advanceTimersByTimeAsync(1500)

    const stored = window.localStorage.getItem(PERSISTED_CACHE_KEY)
    expect(stored).not.toBeNull()
    const state = parsePersistedPayload(stored)
    expect(state?.queries.map((q) => q.queryKey)).toContainEqual(keys.agents('ws-1'))
    expect(state?.queries.map((q) => q.queryKey)).not.toContainEqual(keys.apiKeys)
    expect(state?.queries.map((q) => q.queryKey)).not.toContainEqual(keys.workflows('ws-1'))

    const reader = createQueryClient()
    expect(reader.getQueryData(keys.agents('ws-1'))).toEqual([{ id: 'a-1', name: 'Test' }])
    expect(reader.getQueryData(keys.apiKeys)).toBeUndefined()
    expect(reader.getQueryData(keys.workflows('ws-1'))).toBeUndefined()
    writer.clear()
    reader.clear()
  })

  it('hydrates the snapshot as stale, so the first mount refetches', async () => {
    // A snapshot written before a save must not pose as fresh truth
    // after a reload: the canvas save/reload e2e caught exactly that
    // (pre-save graph rendered, no refetch, 1 node instead of 3).
    const writer = createQueryClient()
    writer.setQueryData(keys.agents('ws-1'), [{ id: 'a-1', name: 'Test' }])
    await vi.advanceTimersByTimeAsync(1500)

    const reader = createQueryClient()
    expect(reader.getQueryData(keys.agents('ws-1'))).toEqual([{ id: 'a-1', name: 'Test' }])
    expect(reader.getQueryState(keys.agents('ws-1'))?.dataUpdatedAt).toBe(0)
    writer.clear()
    reader.clear()
  })

  it('markPersistedStateStale zeroes timestamps and leaves data alone', () => {
    const client = createQueryClient()
    client.setQueryData(keys.agents('ws-1'), [{ id: 'a-1', name: 'Test' }])
    const marked = markPersistedStateStale(dehydrate(client))
    expect(marked.queries).toHaveLength(1)
    expect(marked.queries[0].state.dataUpdatedAt).toBe(0)
    expect(marked.queries[0].state.data).toEqual([{ id: 'a-1', name: 'Test' }])
    client.clear()
  })
})
