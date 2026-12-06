import { useState } from 'react'

export interface PublicRunStep {
  seq?: number
  kind: string
  name?: string | null
  status: string
  tool_name?: string | null
  output?: string | null
  error_message?: string | null
  prompt_tokens?: number
  completion_tokens?: number
  cost_usd?: number
}

export interface PublicRun {
  run_id: string
  agent_id?: string
  agent_name?: string | null
  agent_version?: number | null
  prompt_id?: string | null
  prompt_version?: number | null
  system_prompt_version?: number | null
  team_id?: string | null
  status: string
  trigger_source?: string | null
  input?: string | null
  output?: string | null
  error_message?: string | null
  usage?: { prompt_tokens: number; completion_tokens: number; total_tokens: number; cost_usd: number }
  child_runs?: { run_id: string; agent_name?: string; status: string; usage?: { total_tokens: number; cost_usd: number } }[]
  steps?: PublicRunStep[]
  created_at?: string
}

const TRIGGER_LABELS: Record<string, string> = {
  manual: 'Manual',
  api: 'API',
  schedule: 'Schedule',
  webhook: 'Webhook',
}

export function TriggerSourceBadge({ source }: { source?: string | null }) {
  const label = TRIGGER_LABELS[source || 'manual'] || source || 'Manual'
  return <span className="chip text-[10px]">{label}</span>
}

function formatWhen(iso: string | null | undefined): string {
  if (!iso) return ''
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return iso
  return d.toLocaleString()
}

/** A run list with trigger source, tokens and cost, and an expandable trace. */
export default function RunList({
  runs,
  onExpand,
}: {
  runs: PublicRun[]
  /** Fetch the full trace (steps + child runs) for a run id. */
  onExpand?: (runId: string) => Promise<PublicRun | null>
}) {
  const [expandedId, setExpandedId] = useState<string | null>(null)
  const [traces, setTraces] = useState<Record<string, PublicRun>>({})

  const toggle = async (run: PublicRun) => {
    if (expandedId === run.run_id) {
      setExpandedId(null)
      return
    }
    setExpandedId(run.run_id)
    if (!run.steps && onExpand && !traces[run.run_id]) {
      const trace = await onExpand(run.run_id)
      if (trace) setTraces((t) => ({ ...t, [run.run_id]: trace }))
    }
  }

  if (runs.length === 0) {
    return (
      <p className="text-sm text-[var(--hatch-widget-muted)]">
        No runs yet. Manual, scheduled and API runs will show up here with their trigger source.
      </p>
    )
  }

  return (
    <ul className="space-y-2">
      {runs.map((run) => {
        const full = traces[run.run_id] || run
        const usage = full.usage || run.usage
        return (
          <li
            key={run.run_id}
            className="rounded-xl border border-[var(--hatch-widget-border)] p-3 text-sm"
          >
            <button
              type="button"
              onClick={() => void toggle(run)}
              className="w-full text-left"
            >
              <span className="flex items-center gap-2 flex-wrap">
                <strong className="capitalize">{run.status}</strong>
                <TriggerSourceBadge source={run.trigger_source} />
                {full.prompt_id && (
                  <span className="chip text-[10px]" title="Prompt version that ran">
                    Prompt v{full.prompt_version ?? 'latest'}
                  </span>
                )}
                {usage && (
                  <span className="text-xs text-[var(--hatch-widget-muted)]">
                    {usage.total_tokens} tokens · ${Number(usage.cost_usd || 0).toFixed(5)}
                  </span>
                )}
                {run.created_at && (
                  <span className="text-xs text-[var(--hatch-widget-muted)]">
                    {formatWhen(run.created_at)}
                  </span>
                )}
              </span>
              {run.input && (
                <span className="mt-1 block text-[var(--hatch-widget-muted)] break-words">
                  {run.input}
                </span>
              )}
            </button>
            {expandedId === run.run_id && (
              <div className="mt-2 space-y-2 border-t border-[var(--hatch-widget-border)] pt-2">
                {full.error_message && (
                  <p className="text-xs text-red-600">{full.error_message}</p>
                )}
                {full.output && (
                  <p className="text-xs whitespace-pre-wrap break-words">{full.output}</p>
                )}
                {(full.child_runs || []).length > 0 && (
                  <div>
                    <p className="microlabel">Sub-runs</p>
                    <ul className="space-y-1">
                      {full.child_runs!.map((child) => (
                        <li key={child.run_id} className="text-xs">
                          <strong>{child.agent_name || child.run_id}</strong> - {child.status}
                          {' · '}{child.usage?.total_tokens ?? 0} tokens
                        </li>
                      ))}
                    </ul>
                  </div>
                )}
                {(full.steps || []).length > 0 && (
                  <div>
                    <p className="microlabel">Trace</p>
                    <ol className="space-y-1">
                      {full.steps!.map((step, i) => (
                        <li key={step.seq ?? i} className="text-xs">
                          <span className="font-medium">{step.kind}</span>
                          {step.name ? ` ${step.name}` : ''}
                          {step.tool_name ? ` (${step.tool_name})` : ''}
                          {' - '}{step.status}
                          {step.error_message ? ` - ${step.error_message}` : ''}
                        </li>
                      ))}
                    </ol>
                  </div>
                )}
                {!(full.steps || []).length && !(full.child_runs || []).length && !full.output && (
                  <p className="text-xs text-[var(--hatch-widget-muted)]">No trace steps yet.</p>
                )}
              </div>
            )}
          </li>
        )
      })}
    </ul>
  )
}
