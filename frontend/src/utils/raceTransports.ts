// Staggered transport race: primary first, fallback when slow or failed.
//
// List pages fetch GraphQL first and fall back to the REST twin when it
// fails. Run sequentially, a cold backend burns the whole budget on the
// first attempt: GraphQL aborts at its 10s cap while the dyno is still
// waking, then REST starts from scratch and the page takes 20s+ to
// render (or to fail). Raced with a stagger, the fallback starts once
// the primary is proven slow, and whichever transport answers first
// wins: warm loads cost nothing extra (the primary lands before the
// stagger), cold loads cost one wake-up instead of two sequential
// timeouts. Each transport keeps its own cap, so the race always
// settles.

export const TRANSPORT_RACE_STAGGER_MS = 4_000

export interface RaceTransportsOptions {
  /** How long the primary gets alone before the fallback starts. */
  staggerMs?: number
  /** A primary failure that must fail at once, never falling back
   * (auth failures: a second transport would only loop the logout). */
  isFatalError?: (err: unknown) => boolean
}

/**
 * Race `primary` against `fallback`, starting the fallback once the
 * primary is slow (staggerMs) or fails fast. First success wins. When
 * both fail, rejects with the primary error, with the fallback error
 * attached as `fallbackError` so the caller can report both.
 */
export function raceTransports<T>(
  primary: () => Promise<T>,
  fallback: () => Promise<T>,
  options: RaceTransportsOptions = {},
): Promise<T> {
  const staggerMs = options.staggerMs ?? TRANSPORT_RACE_STAGGER_MS
  const isFatalError = options.isFatalError
  return new Promise<T>((resolve, reject) => {
    let settled = false
    let primaryError: unknown
    let hasPrimaryError = false
    let fallbackError: unknown
    let hasFallbackError = false
    let fallbackStarted = false
    let staggerTimer: ReturnType<typeof setTimeout> | undefined

    const settleReject = () => {
      if (settled) return
      settled = true
      if (staggerTimer !== undefined) clearTimeout(staggerTimer)
      if (hasFallbackError && primaryError instanceof Error) {
        ;(primaryError as Error & { fallbackError?: unknown }).fallbackError =
          fallbackError
      }
      reject(primaryError)
    }

    const startFallback = () => {
      if (fallbackStarted || settled) return
      fallbackStarted = true
      void fallback().then(
        (value) => {
          if (settled) return
          settled = true
          if (staggerTimer !== undefined) clearTimeout(staggerTimer)
          resolve(value)
        },
        (err) => {
          fallbackError = err
          hasFallbackError = true
          if (hasPrimaryError) settleReject()
          // Otherwise the primary is still in flight; its settlement decides.
        },
      )
    }

    staggerTimer = setTimeout(startFallback, staggerMs)
    void primary().then(
      (value) => {
        if (settled) return
        settled = true
        if (staggerTimer !== undefined) clearTimeout(staggerTimer)
        resolve(value)
      },
      (err) => {
        primaryError = err
        hasPrimaryError = true
        if (isFatalError?.(err)) {
          settleReject()
          return
        }
        if (hasFallbackError) {
          settleReject()
          return
        }
        // Primary failed fast: start the fallback now instead of
        // waiting out the stagger.
        if (staggerTimer !== undefined) clearTimeout(staggerTimer)
        startFallback()
      },
    )
  })
}
