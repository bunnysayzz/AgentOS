/**
 * One cost formatter for every dollar figure in the app (#440).
 *
 * Receipts, evals, dashboard, budget and telemetry used to round the
 * same run differently ($0.0000 in one place, $0.000005 in another),
 * which reads as fake zero. Rules:
 * - null/undefined/non-finite render as the caller's fallback
 *   (default 'unknown', pass '' or '-' where the surface wants that)
 * - exactly zero renders '$0.00'
 * - a real cost below half a micro-dollar renders '<$0.000001'
 *   instead of rounding to zero
 * - sub-cent costs keep up to 6 decimal places, trailing zeros trimmed
 * - cent-and-above costs render with 2 decimal places
 */
export function formatCostUsd(
  value: number | null | undefined,
  fallback = 'unknown',
): string {
  if (value == null || !Number.isFinite(value)) return fallback
  if (value === 0) return '$0.00'
  const sign = value < 0 ? '-' : ''
  const abs = Math.abs(value)
  if (abs < 0.0000005) return `${sign}<$0.000001`
  if (abs >= 0.01) return `${sign}$${abs.toFixed(2)}`
  const text = abs.toFixed(6).replace(/0+$/, '').replace(/\.$/, '')
  const decimals = text.split('.')[1]?.length ?? 0
  return sign + '$' + (decimals < 2 ? abs.toFixed(2) : text)
}
