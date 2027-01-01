import { useEffect, useState } from 'react'
import { AlertTriangleIcon, RefreshCwIcon } from '@/components/Icons'
import { isQuotaError, quotaMessage } from '@/utils/apiError'

// ─── Stale / failed list states ────────────────────────────────────────
// A list query that fails while cached data exists shows the cached
// rows with this badge, never a fake empty list. A list query that
// fails with nothing cached shows the error card below, never the
// "No X yet" empty state: an error is not an empty list.

interface StaleBadgeProps {
  onRetry?: () => void
}

export function StaleBadge({ onRetry }: StaleBadgeProps) {
  return (
    <div
      role="status"
      className="flex flex-wrap items-center gap-2 rounded-xl border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-sm text-amber-200"
    >
      <AlertTriangleIcon size={15} className="shrink-0 text-amber-400" />
      <span>Showing cached data. The server could not be reached.</span>
      {onRetry && (
        <button
          type="button"
          onClick={onRetry}
          className="ml-auto inline-flex items-center gap-1.5 rounded-lg border border-amber-500/30 px-2 py-1 text-xs font-medium text-amber-200 hover:bg-amber-500/10"
        >
          <RefreshCwIcon size={13} /> Retry
        </button>
      )}
    </div>
  )
}

interface ListErrorCardProps {
  title: string
  description?: string
  /** The thrown query error, when the caller has one. Used only to tell
   * a quota outage apart from any other failure: the raw error is never
   * rendered (a GraphQL client error embeds the full query text and
   * variables), it goes to the console instead. */
  error?: unknown
  /** Precomputed quota flag, for callers whose error is wrapped. Wins
   * over the derivation from `error` when given. */
  isQuota?: boolean
  onRetry?: () => void
}

export function ListErrorCard({ title, description, error, isQuota: isQuotaProp, onRetry }: ListErrorCardProps) {
  const isQuota = isQuotaProp ?? (error !== undefined && isQuotaError(error))
  // The raw error goes to the console only, never to the page.
  useEffect(() => {
    if (error !== undefined) console.error(`${title}:`, error)
  }, [error, title])
  return (
    <div role="alert" className="glass-panel p-12 text-center">
      <div className="w-16 h-16 mx-auto mb-4 rounded-2xl bg-surface-800 border border-surface-700/50 flex items-center justify-center">
        <AlertTriangleIcon size={24} className="text-amber-400" />
      </div>
      <h3 className="text-lg font-bold text-surface-100 mb-2">{title}</h3>
      <p className="text-sm text-surface-500 max-w-sm mx-auto mb-6">
        {description ??
          (isQuota
            ? quotaMessage()
            : 'The server could not be reached. Your data is still there, try again in a moment.')}
      </p>
      {onRetry && (
        <button
          type="button"
          onClick={onRetry}
          className="btn-primary inline-flex items-center gap-2"
        >
          <RefreshCwIcon size={15} /> Try again
        </button>
      )}
    </div>
  )
}

/** Shown while a page refetches over cached data (#435): the totals
 * on screen are the previous snapshot until this clears, so they
 * never read as current while a run's spend is still syncing. */
export const UPDATING_SLOW_MS = 12_000

export function UpdatingBadge({ onRetry }: { onRetry?: () => void } = {}) {
  // A refetch over a cold backend can spin for a long time (#532):
  // after a bound, stop claiming progress and say the numbers may
  // be old, with a way to retry, instead of "Updating usage..."
  // forever.
  const [slow, setSlow] = useState(false)
  useEffect(() => {
    const timer = window.setTimeout(() => setSlow(true), UPDATING_SLOW_MS)
    return () => window.clearTimeout(timer)
  }, [])
  if (slow) {
    return (
      <p role="status" className="flex flex-wrap items-center gap-1.5 text-xs text-amber-300">
        <AlertTriangleIcon size={12} />
        Usage update is taking long. Numbers may be out of date.
        {onRetry && (
          <button type="button" onClick={onRetry} className="underline underline-offset-2 font-medium">
            Refresh usage
          </button>
        )}
      </p>
    )
  }
  return (
    <p role="status" className="flex items-center gap-1.5 text-xs text-surface-500">
      <RefreshCwIcon size={12} className="animate-spin" />
      Updating usage...
    </p>
  )
}
