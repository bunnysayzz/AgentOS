import { QueryClient, dehydrate, hydrate } from '@tanstack/react-query'
import type { DehydratedState } from '@tanstack/react-query'

// ─── Frontend query cache ──────────────────────────────────────────────
// One shared QueryClient for the whole app, with defaults that make
// navigation cheap and backend blips survivable:
//
// - Lists and counts stay fresh for a minute. Navigating back inside
//   that window renders from cache with no request at all.
// - After that the data is stale but still rendered while a background
//   refetch runs, so a page never shows a bare skeleton for data we
//   already have. The 5s skeleton on every navigation (issue 26) was
//   the old 30s staleTime plus the 5-minute default gcTime throwing
//   the cache away on any round trip through a few pages.
// - The cache survives a reload: successful list/count queries are
//   persisted to localStorage (debounced) and hydrated at boot, so a
//   backend blip on first paint still shows the last good data with a
//   stale badge instead of an empty list.
//
// Persistence is best-effort only: a full, blocked, or corrupt store
// never breaks the app, the in-memory cache keeps working. Nothing
// sensitive is persisted: api keys and secrets stay in memory only.

export const QUERY_STALE_TIME_MS = 60_000
export const QUERY_GC_TIME_MS = 30 * 60_000
export const QUERY_RETRY_COUNT = 2

// Retry only failures a retry can fix. A plain retry count replayed
// timed-out and 4xx list queries up to three times on top of the 30s
// request timeout, so a page skeleton could sit for roughly 90
// seconds before the error card: that is the stuck-on-loading feel.
// Timeouts and client errors settle at once into the error state
// with its Retry button; transient 5xx and network blips still get
// the two retries.
export function shouldRetryQuery(failureCount: number, error: unknown): boolean {
  if (failureCount >= QUERY_RETRY_COUNT) return false
  const e = error as {
    code?: string
    name?: string
    response?: { status?: number }
    status?: number
  } | null
  if (e?.code === 'ECONNABORTED' || e?.code === 'ETIMEDOUT') return false
  if (e?.name === 'AbortError' || e?.name === 'TimeoutError') return false
  const status = e?.response?.status ?? e?.status
  if (typeof status === 'number' && status >= 400 && status < 500) return false
  return true
}
export const PERSISTED_CACHE_KEY = 'agentos-query-cache-v2'
export const PERSISTED_CACHE_VERSION = 2
export const PERSISTED_CACHE_MAX_AGE_MS = 60 * 60_000
export const PERSISTED_CACHE_MAX_BYTES = 512 * 1024

// First key segment of queries that must never be written to
// localStorage.
// - api-keys, secrets: key material and secret values must not sit
//   in localStorage beyond the session that fetched them.
// - workflows: the list carries each workflow's DAG, and the canvas
//   loads it exactly once per workflow id (the loadedForRef guard in
//   WorkflowCanvas, so a background refetch never clobbers
//   in-progress edits). A reload that hydrated a pre-save snapshot
//   would lock the canvas onto the old DAG with no correction: the
//   canvas save/reload e2e caught it (1 node instead of 3 after
//   autosave). The list still caches in memory (gcTime), it just
//   never survives a reload.
// Allowlist, not denylist: only these list/count prefixes may be
// written to localStorage. Anything new is memory-only until it is
// deliberately added here, so a future sensitive query cannot leak
// into persisted storage by default.
const PERSISTABLE_PREFIXES = [
  'workspaces', 'workspace', 'workspace-stats', 'demo-workspace',
  'agents', 'agent-templates', 'teams', 'orchestrators',
  'dashboard-stats', 'gallery', 'setup-status', 'provider-configs',
  'tools', 'prompts', 'artifacts', 'budget', 'mcp-servers',
] as const

export function isPersistableQueryKey(queryKey: readonly unknown[]): boolean {
  const first = queryKey[0]
  if (typeof first !== 'string') return false
  if (!(PERSISTABLE_PREFIXES as readonly string[]).includes(first)) return false
  // Dashboard stats are auth-scoped (#423): only a key carrying its
  // scope segment ('guest' or 'user:<id>') may persist, so a guest
  // demo snapshot can never hydrate under a signed-in session (or
  // the reverse, or another user's). Unscoped keys from older
  // builds are dropped on write and on read (parsePersistedPayload).
  if (first === 'dashboard-stats' || first === 'budget') {
    // Budget is auth-scoped the same way (#431): an unscoped budget
    // snapshot carries no identity, so one session's spend (or its
    // zeros) must never hydrate under another.
    const scope = queryKey[2]
    return scope === 'guest' || (typeof scope === 'string' && scope.startsWith('user:'))
  }
  return true
}

interface PersistedQueryPayload {
  version: number
  savedAt: number
  state: DehydratedState
}

// Serialise a dehydrated cache for storage. Returns null when the
// payload would blow the size cap: an oversized snapshot is dropped
// whole rather than written half, the next persist retries.
export function buildPersistedPayload(
  state: DehydratedState,
  now: number = Date.now(),
): string | null {
  const raw = JSON.stringify({
    version: PERSISTED_CACHE_VERSION,
    savedAt: now,
    state,
  } satisfies PersistedQueryPayload)
  return raw.length > PERSISTED_CACHE_MAX_BYTES ? null : raw
}

// Parse a stored snapshot back out. Anything wrong with it, wrong
// version, too old, wrong shape, unparseable, is a miss, not an error:
// the app just starts with a cold cache.
export function parsePersistedPayload(
  raw: string | null,
  now: number = Date.now(),
): DehydratedState | null {
  if (!raw) return null
  try {
    const parsed: unknown = JSON.parse(raw)
    if (!parsed || typeof parsed !== 'object') return null
    const { version, savedAt, state } = parsed as Partial<PersistedQueryPayload>
    if (version !== PERSISTED_CACHE_VERSION) return null
    if (typeof savedAt !== 'number' || now - savedAt > PERSISTED_CACHE_MAX_AGE_MS) return null
    if (!state || typeof state !== 'object') return null
    if (!Array.isArray((state as DehydratedState).queries)) return null
    // Drop anything that is not persistable under today's rules,
    // notably unscoped dashboard-stats snapshots written before
    // #423: they carry no auth identity, so they must not hydrate.
    const queries = (state as DehydratedState).queries.filter((q) =>
      isPersistableQueryKey(q.queryKey as readonly unknown[]),
    )
    return { ...(state as DehydratedState), queries }
  } catch {
    return null
  }
}

// A persisted snapshot is a render placeholder, never fresh truth:
// the tab that wrote it may have saved after the debounced write,
// or another tab may have. Zero the timestamps so the first mount
// refetches in the background while the cached rows still render
// instantly. Without this, a reload inside staleTime showed the
// pre-save graph: the canvas save/reload e2e caught it (1 node
// instead of 3 after autosave, because the snapshot predated the
// save and the query looked fresh).
export function markPersistedStateStale(state: DehydratedState): DehydratedState {
  return {
    ...state,
    queries: state.queries.map((query) => ({
      ...query,
      state: { ...query.state, dataUpdatedAt: 0 },
    })),
  }
}

function readPersistedState(): DehydratedState | null {
  if (typeof window === 'undefined') return null
  try {
    return parsePersistedPayload(window.localStorage.getItem(PERSISTED_CACHE_KEY))
  } catch {
    return null
  }
}

function writePersistedState(client: QueryClient): void {
  if (typeof window === 'undefined') return
  try {
    const state = dehydrate(client, {
      shouldDehydrateQuery: (query) =>
        query.state.status === 'success' && isPersistableQueryKey(query.queryKey),
    })
    const raw = buildPersistedPayload(state)
    if (raw === null) return
    window.localStorage.setItem(PERSISTED_CACHE_KEY, raw)
  } catch {
    // Best effort: a full or blocked localStorage must never break
    // the app. The in-memory cache keeps working.
  }
}

// Debounced persist: every cache change schedules one write a second
// out, so a burst of invalidations still costs one localStorage write.
// Returns an unsubscribe that also clears a pending write.
export function startQueryCachePersistence(
  client: QueryClient,
  delayMs: number = 1000,
): () => void {
  let timer: ReturnType<typeof setTimeout> | undefined
  const unsubscribe = client.getQueryCache().subscribe(() => {
    if (timer !== undefined) return
    timer = setTimeout(() => {
      timer = undefined
      writePersistedState(client)
    }, delayMs)
  })
  return () => {
    if (timer !== undefined) clearTimeout(timer)
    unsubscribe()
  }
}

export function clearPersistedQueryCache(): void {
  if (typeof window === 'undefined') return
  try {
    window.localStorage.removeItem(PERSISTED_CACHE_KEY)
  } catch {
    // Best effort.
  }
}

export function createQueryClient(): QueryClient {
  const client = new QueryClient({
    defaultOptions: {
      queries: {
        staleTime: QUERY_STALE_TIME_MS,
        gcTime: QUERY_GC_TIME_MS,
        // Two retries for transient failures only (see
        // shouldRetryQuery): a backend blip does not surface as an
        // error state, a timeout or 4xx does not replay behind a
        // skeleton either.
        retry: shouldRetryQuery,
        refetchOnWindowFocus: true,
        refetchOnReconnect: true,
      },
    },
  })
  const persisted = readPersistedState()
  if (persisted) {
    try {
      hydrate(client, markPersistedStateStale(persisted))
    } catch {
      // A corrupt snapshot must not break boot.
    }
  }
  startQueryCachePersistence(client)
  return client
}

export const queryClient = createQueryClient()
