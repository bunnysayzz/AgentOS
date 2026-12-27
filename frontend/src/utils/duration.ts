/** Human duration for stats and receipts (#470): "850 ms", "2.4 s",
 * "20 s". Raw "19976ms" in a stat card is a number nobody reads. */
export function formatDurationMs(ms: number | null | undefined): string {
  if (ms == null || !Number.isFinite(ms)) return '-'
  if (ms < 1000) return `${Math.round(ms)} ms`
  const seconds = ms / 1000
  return `${seconds >= 10 ? Math.round(seconds) : seconds.toFixed(1)} s`
}
