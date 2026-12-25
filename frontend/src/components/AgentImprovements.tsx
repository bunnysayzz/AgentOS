import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import api from '@/services/api'
import { keys } from '@/api/keys'
import { toast } from '@/stores/toastStore'
import { formatCostUsd } from '../utils/cost'

interface Forecast {
  p50_cost_usd: number | null
  p90_cost_usd: number | null
  sample_count: number
  confidence: string
  basis: string
  price_known: boolean
  over_budget: boolean
}

interface Lesson {
  id: string
  rule: string
  status: string
  source: string
}

export function forecastLabel(f: Forecast | undefined): string {
  if (!f) return 'Forecast loading'
  if (!f.price_known || f.p50_cost_usd === null) {
    return `Price unknown for this model, based on ${f.sample_count} past runs`
  }
  return `About ${formatCostUsd(f.p50_cost_usd)}, up to ${formatCostUsd((f.p90_cost_usd ?? 0))} based on ${f.sample_count} past runs (${f.confidence} confidence)`
}

export function trifectaLabel(verdict: string | undefined): string {
  if (verdict === 'trifecta') {
    return 'All three legs present: private data, untrusted content and an exit. One injected instruction could read private data and send it out.'
  }
  if (verdict === 'watch') {
    return 'Two of three legs present. Adding the third completes the trifecta.'
  }
  return 'At most one leg present. No trifecta combination.'
}

export default function AgentImprovements({ wsId, agentId }: { wsId: string; agentId: string }) {
  const qc = useQueryClient()
  const base = `/workspaces/${wsId}/agents/${agentId}`
  const forecast = useQuery({
    queryKey: keys.costForecast(wsId, agentId),
    queryFn: () => api.post(`${base}/cost-forecast`, {}).then((r) => r.data as Forecast),
    enabled: Boolean(wsId && agentId),
  })
  const diet = useQuery({
    queryKey: keys.toolDiet(wsId, agentId),
    queryFn: () => api.get(`${base}/tool-diet`).then((r) => r.data),
    enabled: Boolean(wsId && agentId),
  })
  const lessons = useQuery({
    queryKey: keys.lessons(wsId, agentId),
    queryFn: () => api.get(`${base}/lessons`).then((r) => (r.data.lessons || []) as Lesson[]),
    enabled: Boolean(wsId && agentId),
  })
  const trifecta = useQuery({
    queryKey: keys.trifecta(wsId, agentId),
    queryFn: () => api.get(`${base}/trifecta`).then((r) => r.data),
    enabled: Boolean(wsId && agentId),
  })
  const checklist = useQuery({
    queryKey: keys.selfReview(wsId, agentId),
    queryFn: () => api.get(`${base}/self-review`).then((r) => r.data),
    enabled: Boolean(wsId && agentId),
  })
  const toggleChecklist = useMutation({
    mutationFn: (disabled: string[]) =>
      api.put(`${base}/self-review`, { disabled }).then((r) => r.data),
    onSuccess: () => qc.invalidateQueries({ queryKey: keys.selfReview(wsId, agentId) }),
    onError: () => toast.error('Checklist update failed'),
  })
  const shadow = useQuery({
    queryKey: keys.shadow(wsId, agentId),
    queryFn: () => api.get(`${base}/shadow`).then((r) => r.data),
    enabled: Boolean(wsId && agentId),
  })
  const decide = useMutation({
    mutationFn: ({ id, decision }: { id: string; decision: string }) =>
      api.post(`${base}/lessons/${id}/decision`, { decision }).then((r) => r.data),
    onSuccess: () => qc.invalidateQueries({ queryKey: keys.lessons(wsId, agentId) }),
    onError: () => toast.error('Lesson update failed'),
  })
  const promote = useMutation({
    mutationFn: () => api.post(`${base}/shadow/promote`, {}).then((r) => r.data),
    onSuccess: () => {
      toast.success('Shadow version promoted')
      qc.invalidateQueries({ queryKey: keys.shadow(wsId, agentId) })
    },
    onError: () => toast.error('Promote failed'),
  })

  return (
    <div className="space-y-4">
      <div>
        <h3 className="font-medium mb-1">Pre-run cost forecast</h3>
        <p className="text-sm text-surface-500">{forecastLabel(forecast.data)}</p>
        {forecast.data?.over_budget && (
          <p className="text-sm text-red-400">Worst case is over the remaining budget.</p>
        )}
      </div>
      <div>
        <h3 className="font-medium mb-1">Tool diet</h3>
        <p className="text-sm text-surface-500">
          {diet.data?.active
            ? `${diet.data.offered_tools.length} tools loaded, ${diet.data.catalog_tools.length} searchable, about ${diet.data.saved_tokens} schema tokens saved per call.`
            : 'All tool schemas load directly. Diet starts automatically at 10 tools and 10k schema tokens.'}
        </p>
      </div>
      <div>
        <h3 className="font-medium mb-1">Lessons from corrections</h3>
        {(lessons.data || []).length === 0 && (
          <p className="text-sm text-surface-500">No lessons yet. Approval edits and rejections land here for review before they affect a run.</p>
        )}
        {(lessons.data || []).map((lesson) => (
          <div key={lesson.id} className="flex items-start justify-between gap-3 py-2">
            <p className="text-sm">
              {lesson.rule} <span className="text-surface-500">({lesson.status})</span>
            </p>
            {lesson.status === 'pending' && (
              <span className="flex gap-2 shrink-0">
                <button className="btn-secondary" onClick={() => decide.mutate({ id: lesson.id, decision: 'approve' })}>Approve</button>
                <button className="btn-secondary" onClick={() => decide.mutate({ id: lesson.id, decision: 'reject' })}>Reject</button>
              </span>
            )}
            {lesson.status === 'approved' && (
              <button className="btn-secondary shrink-0" onClick={() => decide.mutate({ id: lesson.id, decision: 'revoke' })}>Revoke</button>
            )}
          </div>
        ))}
      </div>
      <div>
        <h3 className="font-medium mb-1">Safety check: lethal trifecta</h3>
        {trifecta.data ? (
          <>
            <p className="text-sm text-surface-500">
              {trifectaLabel(trifecta.data.verdict)}
            </p>
            <p className="text-sm text-surface-500">
              Private data: {trifecta.data.legs.private_data.tools.join(', ') || 'none'}.
              Untrusted content: {trifecta.data.legs.untrusted_content.tools.join(', ') || 'none'}.
              Exit or state change: {trifecta.data.legs.egress_or_state_change.tools.join(', ') || 'none'}.
            </p>
            <p className="text-sm text-surface-500">{trifecta.data.advice}</p>
            {(trifecta.data.mitigations || []).map((m: string) => (
              <p key={m} className="text-sm text-surface-500">Mitigation: {m}</p>
            ))}
          </>
        ) : (
          <p className="text-sm text-surface-500">Checking this agent's tools...</p>
        )}
      </div>
      <div>
        <h3 className="font-medium mb-1">Self-review checklist</h3>
        {(checklist.data?.items || []).length === 0 && (
          <p className="text-sm text-surface-500">No failed runs yet, so no checklist. Items appear here from this agent's own failures and ride into each run.</p>
        )}
        {(checklist.data?.items || []).map((item: { key: string; label: string; failures: number; enabled: boolean }) => (
          <div key={item.key} className="flex items-start justify-between gap-3 py-1">
            <p className="text-sm">
              {item.label}{' '}
              <span className="text-surface-500">
                ({item.failures} failed {item.failures === 1 ? 'run' : 'runs'}, {item.enabled ? 'on' : 'off'})
              </span>
            </p>
            <button
              className="btn-secondary shrink-0"
              onClick={() => {
                const items = checklist.data.items as Array<{ key: string; enabled: boolean }>
                const disabled = items
                  .filter((i) => (i.key === item.key ? item.enabled : !i.enabled))
                  .map((i) => i.key)
                toggleChecklist.mutate(disabled)
              }}
            >
              {item.enabled ? 'Disable' : 'Enable'}
            </button>
          </div>
        ))}
      </div>
      <div>
        <h3 className="font-medium mb-1">Shadow mode</h3>
        <p className="text-sm text-surface-500">
          {shadow.data?.config?.enabled
            ? `On. Shadow spend today ${formatCostUsd(Number(shadow.data.spend_today_usd || 0))}. Write tools dry-run, output is compared only.`
            : 'Off. Set a shadow version through the API to compare a new prompt or model on real inputs without acting on it.'}
        </p>
        {(shadow.data?.comparisons || []).slice(0, 3).map((c: { shadow_run_id: string; live_output?: string; shadow_output?: string }) => (
          <p key={c.shadow_run_id} className="text-sm text-surface-500">
            Live: {String(c.live_output || '').slice(0, 120)} | Shadow: {String(c.shadow_output || '').slice(0, 120)}
          </p>
        ))}
        {shadow.data?.config?.snapshot && (
          <button className="btn-secondary mt-2" onClick={() => promote.mutate()}>Promote shadow version</button>
        )}
      </div>
    </div>
  )
}
