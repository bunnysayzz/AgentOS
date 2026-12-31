import type { QueryClient, QueryKey } from '@tanstack/react-query'

/**
 * Patch cached lists from a mutation result the client already knows
 * (#499). Invalidation alone left the old row on screen until the
 * refetch landed, and forever when that refetch was slow or failed
 * (Firestore 429): publish toasted success over a still-draft page,
 * a purged trash row stayed enabled, memory edits showed old text.
 * Patch first, then invalidate so the server still reconciles.
 */

export function patchListCache<T>(
  qc: QueryClient,
  queryKey: QueryKey,
  updater: (rows: T[]) => T[],
): void {
  qc.setQueryData<T[]>(queryKey, (old) =>
    Array.isArray(old) ? updater(old) : old,
  )
}

export function removeFromListCache<T>(
  qc: QueryClient,
  queryKey: QueryKey,
  predicate: (row: T) => boolean,
): void {
  patchListCache<T>(qc, queryKey, (rows) => rows.filter((r) => !predicate(r)))
}

export function upsertInListCache<T extends { id: string }>(
  qc: QueryClient,
  queryKey: QueryKey,
  row: T,
): void {
  patchListCache<T>(qc, queryKey, (rows) =>
    rows.some((r) => r.id === row.id)
      ? rows.map((r) => (r.id === row.id ? { ...r, ...row } : r))
      : [...rows, row],
  )
}

/** Patch every cached list under a key prefix (e.g. memory search
 * terms): each cached search term is its own query, and a deleted or
 * edited entry must leave/change in all of them at once. */
export function patchListCachesByPrefix<T>(
  qc: QueryClient,
  prefix: QueryKey,
  updater: (rows: T[]) => T[],
): void {
  qc.setQueriesData<T[]>({ queryKey: prefix }, (old) =>
    Array.isArray(old) ? updater(old) : old,
  )
}

/** Prepend a just-started run to a cached executions list (#532).
 * Invalidating alone left "No executions yet" on screen until the
 * refetch landed, and forever when it failed: the run the user just
 * started must be a row at once. Newest first, deduped by id. */
export function prependRunToListCache<T extends { id: string }>(
  qc: QueryClient,
  queryKey: QueryKey,
  row: T,
): void {
  qc.setQueryData<T[]>(queryKey, (old) => {
    const list = Array.isArray(old) ? old : []
    return list.some((r) => r.id === row.id)
      ? list.map((r) => (r.id === row.id ? { ...r, ...row } : r))
      : [row, ...list]
  })
}
