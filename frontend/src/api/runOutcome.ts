import api from '@/services/api'
import type { PublicRun, RunOutcome } from '@/components/RunList'

/**
 * Mark a completed run accepted or rejected, or clear the mark with
 * null. The outcome endpoint is workspace-scoped, unlike the nested
 * agent/team/orchestrator run reads, so every run list posts here.
 */
export async function postRunOutcome(
  workspaceId: string,
  runId: string,
  outcome: RunOutcome | null,
  note?: string | null,
): Promise<PublicRun> {
  const r = await api.post(`/workspaces/${workspaceId}/runs/${runId}/outcome`, { outcome, note: note ?? null })
  return r.data as PublicRun
}
