import { useState } from 'react'
import RunReceipts from '@/components/RunReceipts'
import { formatCostUsd } from '../utils/cost'
import { downloadRunsCsv } from '@/utils/runsCsv'

export interface TypedHandoff {
  from_agent?: string
  to_agent?: string
  role?: string
  task?: string
  context?: string | null
  constraints?: string[]
  expected_output?: string | null
  artifacts?: string[]
  original_request?: string
}

export type RunOutcome = 'accepted' | 'rejected'

export interface ContextBreakdown {
  system?: number
  tools?: number
  history?: number
  tool_results?: number
  retrieval?: number
  total_estimated?: number
  prompt_tokens_reported?: number | null
}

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
  handoff?: TypedHandoff | null
  trust?: string | null
  context_breakdown?: ContextBreakdown | null
}

export interface PublicRun {
  run_id: string
  agent_id?: string
  agent_name?: string | null
  agent_version?: number | null
  prompt_id?: string | null
  prompt_version?: number | null
  system_prompt_version?: number | null
  prompt_label?: string | null
  workspace_id?: string
  annotation?: {
    status?: string
    verdict?: 'up' | 'down' | null
    note?: string | null
    assignee_name?: string | null
    annotated_by_name?: string | null
  } | null
  online_eval?: {
    score?: number | null
    passed?: boolean
    reasoning?: string
    model?: string | null
  } | null
  team_id?: string | null
  status: string
  trigger_source?: string | null
  input?: string | null
  output?: string | null
  error_message?: string | null
  usage?: { prompt_tokens: number; completion_tokens: number; total_tokens: number; cost_usd: number }
  child_runs?: { run_id: string; agent_name?: string; status: string; usage?: { total_tokens: number; cost_usd: number }; handoff?: TypedHandoff | null }[]
  steps?: PublicRunStep[]
  handoff?: TypedHandoff | null
  replay_of?: string | null
  forked_from?: { run_id: string; from_step: number; instruction?: string | null } | null
  forkable_steps?: number[]
  untrusted_content?: { tainted?: boolean; sources?: string[] } | null
  outcome?: RunOutcome | null
  outcome_at?: string | null
  outcome_by?: string | null
  outcome_note?: string | null
  partial?: boolean
  landing?: { reason?: string | null; degraded_model?: string | null; next_action?: string | null } | null
  pending_approval?: { approval_id?: string; tool?: string; args?: Record<string, unknown>; reason?: string; stale_reasons?: string[] } | null
  tool_verification?: { checked?: boolean; tools_called?: string[]; problems?: string[] } | null
  output_validation?: { checked?: boolean; valid?: boolean; problems?: string[]; retries?: number } | null
  citations?: { n?: number; document_name?: string | null; heading?: string | null; excerpt?: string }[] | null
  duration_ms?: number | null
  receipts?: {
    tools_used?: { tool?: string | null; status?: string | null; seq?: number | null; duration_ms?: number | null }[]
    citations?: { n?: number; document_name?: string | null; heading?: string | null; excerpt?: string }[] | null
    model?: string | null
    provider?: string | null
    prompt_tokens?: number | null
    completion_tokens?: number | null
    total_tokens?: number | null
    cost_usd?: number | null
    duration_ms?: number | null
    output_validation?: { checked?: boolean; valid?: boolean; problems?: string[]; retries?: number } | null
  } | null
  created_at?: string
}

const TRIGGER_LABELS: Record<string, string> = {
  manual: 'Manual',
  api: 'API',
  schedule: 'Schedule',
  webhook: 'Webhook',
  replay: 'Replay',
  fork: 'Fork',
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

const CONTEXT_SEGMENTS: { key: keyof ContextBreakdown; label: string; color: string }[] = [
  { key: 'system', label: 'System', color: 'bg-sky-500' },
  { key: 'tools', label: 'Tools', color: 'bg-violet-500' },
  { key: 'history', label: 'History', color: 'bg-emerald-500' },
  { key: 'tool_results', label: 'Tool results', color: 'bg-amber-500' },
  { key: 'retrieval', label: 'Retrieval', color: 'bg-rose-500' },
]

/** Stacked context budget bar for one model step. Segment sizes are
    token estimates, labelled as such; the provider-reported prompt
    total sits next to them when the step carries it. */
export function ContextBudgetMeter({ breakdown }: { breakdown: ContextBreakdown }) {
  const segments = CONTEXT_SEGMENTS
    .map((seg) => ({ ...seg, value: Math.max(0, Number(breakdown[seg.key] ?? 0)) }))
    .filter((seg) => seg.value > 0)
  const sum = segments.reduce((total, seg) => total + seg.value, 0)
  const total = Math.max(sum, Number(breakdown.total_estimated ?? 0))
  if (total <= 0) return null
  return (
    <span className="block w-full max-w-md space-y-1" data-testid="context-budget-meter">
      <span className="flex h-2.5 w-full overflow-hidden rounded-full bg-surface-800" role="img"
        aria-label={`Context estimate ${total.toLocaleString()} tokens`}>
        {segments.map((seg) => (
          <span key={seg.key} className={seg.color} style={{ width: `${(seg.value / total) * 100}%` }} />
        ))}
      </span>
      <span className="flex flex-wrap gap-x-3 gap-y-0.5 text-[11px] text-[var(--hatch-widget-muted)]">
        {segments.map((seg) => (
          <span key={seg.key} className="inline-flex items-center gap-1">
            <span className={`inline-block h-2 w-2 rounded-sm ${seg.color}`} />
            {seg.label} {seg.value.toLocaleString()}
          </span>
        ))}
      </span>
      <span className="block text-[11px] text-[var(--hatch-widget-muted)]">
        Estimated {total.toLocaleString()} context tokens
        {breakdown.prompt_tokens_reported != null && (
          <> · provider reported {Number(breakdown.prompt_tokens_reported).toLocaleString()} prompt tokens</>
        )}
      </span>
    </span>
  )
}

/** Accept / Reject toggle for a completed run. Clicking the active
    mark again clears it. Without a handler the mark is read-only. */
export function RunOutcomeButtons({
  outcome,
  note,
  onOutcome,
  pending,
}: {
  outcome?: RunOutcome | null
  note?: string | null
  onOutcome?: (outcome: RunOutcome | null, note?: string | null) => void
  pending?: boolean
}) {
  const [draft, setDraft] = useState(note ?? '')
  if (!onOutcome) {
    return outcome ? (
      <span className="inline-flex items-center gap-1.5">
        <span className="chip text-[10px] capitalize">{outcome}</span>
        {note && <span className="text-[11px] text-[var(--hatch-widget-muted)]">{note}</span>}
      </span>
    ) : null
  }
  return (
    <span className="inline-flex items-center gap-1.5" data-testid="run-outcome">
      <button
        type="button"
        aria-pressed={outcome === 'accepted'}
        disabled={pending}
        onClick={() => onOutcome(outcome === 'accepted' ? null : 'accepted')}
        className={outcome === 'accepted'
          ? 'text-xs px-2 py-1 rounded-lg bg-emerald-500/15 text-emerald-400 border border-emerald-500/30 disabled:opacity-40'
          : 'btn-secondary text-xs px-2 py-1 disabled:opacity-40'}
      >
        Accept
      </button>
      <button
        type="button"
        aria-pressed={outcome === 'rejected'}
        disabled={pending}
        onClick={() => onOutcome(outcome === 'rejected' ? null : 'rejected')}
        className={outcome === 'rejected'
          ? 'text-xs px-2 py-1 rounded-lg bg-red-500/15 text-red-400 border border-red-500/30 disabled:opacity-40'
          : 'btn-secondary text-xs px-2 py-1 disabled:opacity-40'}
      >
        Reject
      </button>
      {outcome && <span className="text-[11px] text-[var(--hatch-widget-muted)]">Marked {outcome}. Click again to clear.</span>}
      {outcome && (
        <span className="inline-flex items-center gap-1.5">
          <input
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            placeholder="Why? (optional note)"
            maxLength={500}
            aria-label="Outcome note"
            className="input text-xs px-2 py-1 w-52"
          />
          <button
            type="button"
            disabled={pending || draft.trim() === (note ?? '')}
            onClick={() => onOutcome(outcome, draft.trim() || null)}
            className="btn-secondary text-xs px-2 py-1 disabled:opacity-40"
          >
            Save note
          </button>
        </span>
      )}
    </span>
  )
}

/** A run list with trigger source, tokens and cost, and an expandable trace. */
export function HandoffView({ handoff }: { handoff: TypedHandoff }) {
  return (
    <div className="rounded-lg border border-[var(--hatch-widget-border)] p-2 text-xs space-y-1" data-testid="typed-handoff">
      <p><strong>What {handoff.to_agent || 'the next agent'} saw</strong>{handoff.role ? ` (${handoff.role})` : ''}</p>
      {handoff.task && <p>Task: {handoff.task}</p>}
      {handoff.context && <p className="whitespace-pre-wrap">Context: {handoff.context}</p>}
      {(handoff.constraints || []).length > 0 && <p>Constraints: {(handoff.constraints || []).join('; ')}</p>}
      {handoff.expected_output && <p>Expected output: {handoff.expected_output}</p>}
      {(handoff.artifacts || []).length > 0 && <p>Artifacts: {(handoff.artifacts || []).join(', ')}</p>}
    </div>
  )
}

export default function RunList({
  runs,
  onExpand,
  onReplay,
  onMakeTest,
  onFork,
  onOutcome,
  onSaveSkill,
}: {
  runs: PublicRun[]
  /** Fetch the full trace (steps + child runs) for a run id. */
  onExpand?: (runId: string) => Promise<PublicRun | null>
  onReplay?: (runId: string) => void
  onMakeTest?: (runId: string) => void
  /** Fork a new run from one trace step, original untouched. */
  onFork?: (runId: string, fromStep: number) => void
  /** Mark a completed run accepted/rejected, or clear with null.
      Resolves with the updated run when the API returns one. */
  onOutcome?: (runId: string, outcome: RunOutcome | null, note?: string | null) => Promise<PublicRun | void>
  /** Save a completed run as a reusable workspace skill. */
  onSaveSkill?: (runId: string) => void
}) {
  const [expandedId, setExpandedId] = useState<string | null>(null)
  const [traces, setTraces] = useState<Record<string, PublicRun>>({})
  const [outcomeOverrides, setOutcomeOverrides] = useState<Record<string, RunOutcome | null>>({})
  const [noteOverrides, setNoteOverrides] = useState<Record<string, string | null>>({})
  const [outcomePending, setOutcomePending] = useState<string | null>(null)

  const markOutcome = async (runId: string, outcome: RunOutcome | null, note?: string | null) => {
    if (!onOutcome) return
    setOutcomePending(runId)
    try {
      const updated = await onOutcome(runId, outcome, note)
      setOutcomeOverrides((o) => ({ ...o, [runId]: updated?.outcome ?? outcome }))
      setNoteOverrides((o) => ({ ...o, [runId]: updated?.outcome_note ?? (outcome ? note ?? null : null) }))
    } catch {
      // The page handler toasts the failure; the mark stays as it was.
    } finally {
      setOutcomePending(null)
    }
  }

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
        No runs yet. Chat, manual, scheduled and API runs will show up here with their trigger source.
      </p>
    )
  }

  return (
    <div>
      <div className="flex justify-end mb-2">
        <button
          type="button"
          className="btn-secondary text-xs px-2 py-1"
          onClick={() => downloadRunsCsv(runs)}
          title="Download these runs as CSV for cost and quality review"
        >
          Export CSV
        </button>
      </div>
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
                {full.partial && <span className="chip text-[10px] text-amber-400 bg-amber-500/10">Partial</span>}
                {(outcomeOverrides[run.run_id] ?? full.outcome) && (
                  <span className="chip text-[10px] capitalize">{outcomeOverrides[run.run_id] ?? full.outcome}</span>
                )}
                {full.replay_of && <span className="chip text-[10px]">Replay of {full.replay_of.slice(0, 8)}</span>}
                {full.forked_from && <span className="chip text-[10px]">Fork of {full.forked_from.run_id.slice(0, 8)} step {full.forked_from.from_step}</span>}
                {full.untrusted_content?.tainted && <span className="chip text-[10px]" title="This run consumed untrusted tool output; destructive or egress tools need approval">Untrusted content seen</span>}
                {full.tool_verification?.checked && (
                  <span className="chip text-[10px]">{(full.tool_verification.problems || []).length ? 'Tool claims unverified' : 'Tool claims verified'}</span>
                )}
                {full.prompt_id && (
                  <span className="chip text-[10px]" title="Prompt version that ran">
                    Prompt{full.prompt_label ? ` ${full.prompt_label}` : ''} · {full.prompt_version != null ? `v${full.prompt_version}` : 'latest'}
                  </span>
                )}
                {full.annotation?.status === 'done' && (
                  <span className="chip text-[10px]" title={full.annotation.note || undefined}>
                    {full.annotation.verdict === 'up' ? 'Thumbs up' : 'Thumbs down'}
                  </span>
                )}
                {full.annotation?.status === 'pending' && (
                  <span className="chip text-[10px] text-amber-400">In review queue</span>
                )}
                {full.online_eval?.score != null && (
                  <span className="chip text-[10px]" title={full.online_eval.reasoning || undefined}>
                    Judge {Number(full.online_eval.score).toFixed(2)}
                  </span>
                )}
                {usage && (
                  <span className="text-xs text-[var(--hatch-widget-muted)]">
                    {usage.total_tokens} tokens · {formatCostUsd(Number(usage.cost_usd || 0))}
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
                {full.partial && (
                  <div className="rounded-lg border border-amber-500/30 bg-amber-500/5 p-2 text-xs space-y-1" data-testid="run-landing">
                    <p className="font-medium text-amber-300">Partial result</p>
                    {full.landing?.reason && <p>{full.landing.reason}</p>}
                    {full.landing?.degraded_model && <p>Finished on {full.landing.degraded_model}.</p>}
                    {full.landing?.next_action && <p>Next: {full.landing.next_action}</p>}
                  </div>
                )}
                {run.status === 'completed' && (onOutcome || full.outcome) && (
                  <div>
                    <RunOutcomeButtons
                      outcome={outcomeOverrides[run.run_id] ?? full.outcome ?? null}
                      note={noteOverrides[run.run_id] ?? full.outcome_note ?? null}
                      pending={outcomePending === run.run_id}
                      onOutcome={onOutcome ? (outcome, note) => void markOutcome(run.run_id, outcome, note) : undefined}
                    />
                  </div>
                )}
                {(onReplay || onMakeTest || (onSaveSkill && run.status === 'completed')) && run.status !== 'running' && run.status !== 'pending' && (
                  <div className="flex gap-2 flex-wrap">
                    {onReplay && <button type="button" className="btn-secondary text-xs px-2 py-1" onClick={() => onReplay(run.run_id)}>Replay run</button>}
                    {onMakeTest && <button type="button" className="btn-secondary text-xs px-2 py-1" onClick={() => onMakeTest(run.run_id)}>Make test from run</button>}
                    {onSaveSkill && run.status === 'completed' && <button type="button" className="btn-secondary text-xs px-2 py-1" onClick={() => onSaveSkill(run.run_id)}>Save as skill</button>}
                  </div>
                )}
                {full.receipts && <RunReceipts run={full} />}
                {full.handoff && <HandoffView handoff={full.handoff} />}
                {full.tool_verification?.checked && (full.tool_verification.problems || []).length > 0 && (
                  <p className="text-xs text-amber-500">{(full.tool_verification.problems || []).join(' ')}</p>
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
                        <li key={step.seq ?? i} id={step.seq != null ? `run-step-${step.seq}` : undefined} className="text-xs">
                          <span className="font-medium">{step.kind}</span>
                          {step.name ? ` ${step.name}` : ''}
                          {step.tool_name ? ` (${step.tool_name})` : ''}
                          {' - '}{step.status}
                          {step.trust ? ' · untrusted output' : ''}
                          {step.error_message ? ` - ${step.error_message}` : ''}
                          {onFork && step.seq != null && (full.forkable_steps ?? []).includes(step.seq) && run.status !== 'running' && run.status !== 'pending' && (
                            <button type="button" className="btn-secondary text-[11px] px-2 py-0.5 ml-2" onClick={() => onFork(run.run_id, step.seq!)}>
                              Fork from here
                            </button>
                          )}
                          {step.kind === 'guardrail' && <span className="chip text-[10px] ml-2">Guardrail</span>}
                          {step.context_breakdown && (
                            <span className="block mt-1"><ContextBudgetMeter breakdown={step.context_breakdown} /></span>
                          )}
                          {step.handoff && <span className="block mt-1"><HandoffView handoff={step.handoff} /></span>}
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
    </div>
  )
}
