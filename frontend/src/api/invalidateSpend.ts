import type { QueryClient } from '@tanstack/react-query'
import { keys } from './keys'

/**
 * One place that marks every spend/usage surface stale after a run
 * (#435). Dashboard, budget, cost breakdowns, telemetry and recent
 * executions all read the same ledger; invalidating only some of
 * them left the others showing pre-run totals as if current for up
 * to the 60s staleTime. Call this when any run settles (success or
 * failure: a failed run can still have spent), from chat,
 * playground, eval, orchestrator, team, workflow and approval
 * paths alike. Prefix keys match the auth-scoped entries.
 */
export function invalidateSpend(qc: QueryClient, wsId?: string | null): void {
  qc.invalidateQueries({ queryKey: keys.dashboardStats() })
  qc.invalidateQueries({ queryKey: keys.budget(wsId ?? undefined) })
  qc.invalidateQueries({ queryKey: keys.budgetBreakdownPrefix(wsId ?? null) })
  qc.invalidateQueries({ queryKey: keys.budgetCostsPrefix(wsId ?? null) })
  qc.invalidateQueries({ queryKey: keys.recentExecutions(wsId ?? null) })
  qc.invalidateQueries({ queryKey: keys.telemetryStats(wsId ?? null) })
  qc.invalidateQueries({ queryKey: keys.workspaceStats(wsId ?? null) })
  // A finished run is also a new Review Queue row (#532): without
  // this the queue kept its pre-run count until a manual refresh.
  qc.invalidateQueries({ queryKey: keys.qualityAnnotationsPrefix(wsId ?? null) })
  qc.invalidateQueries({ queryKey: keys.qualitySummary(wsId ?? null) })
}
