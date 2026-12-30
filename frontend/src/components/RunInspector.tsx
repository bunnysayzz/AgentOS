import { formatDurationMs } from '@/utils/duration'
import { useEffect, useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import type { RunEvent } from '@/components/ChatInterface'
import { ContextBudgetMeter, HandoffView, RunOutcomeButtons, type PublicRun, type PublicRunStep, type RunOutcome } from '@/components/RunList'
import { cn } from '@/utils/cn'
import { CopyIcon, CheckIcon, SparklesIcon, ClipboardCheckIcon } from '@/components/Icons'
import api from '@/services/api'
import { useWorkspaceRole } from '@/hooks/useWorkspaceRole'
import { useIsGuest } from '@/utils/guest'
import { toast } from '@/stores/toastStore'
import { apiErrorMessage } from '@/types/api'
import RunReceipts from '@/components/RunReceipts'
import { formatCostUsd } from '../utils/cost'

export interface RunUsage {
  prompt_tokens: number
  completion_tokens: number
  total_tokens: number
  cost_usd: number
}

/** A stored trace step carries more than RunList's display type (model,
    duration, args). The trace payload has them; read them when present. */
export type TraceStep = PublicRunStep & {
  model?: string | null
  duration_ms?: number | null
  tool_args?: Record<string, unknown> | null
  input?: string | null
}

interface LiveToolCall {
  key: string
  tool: string
  args?: Record<string, unknown>
  status: 'running' | 'completed' | 'failed'
  attempts?: number
  output?: string | null
}

function summarizeOutput(output: string | null | undefined, limit = 220): string {
  if (!output) return ''
  const text = String(output)
  return text.length > limit ? text.slice(0, limit) + '…' : text
}

function formatArgs(args: Record<string, unknown> | undefined): string {
  if (!args || Object.keys(args).length === 0) return ''
  try {
    const text = JSON.stringify(args)
    return text.length > 160 ? text.slice(0, 160) + '…' : text
  } catch {
    return ''
  }
}

function formatDuration(ms: number | null | undefined): string {
  if (ms == null) return ''
  return formatDurationMs(ms)
}

/** Live view of one run: what it is doing right now, then its stored trace.
    It reads the same run store the Dashboard and Telemetry read (the trace
    fetch below hits the same GET .../runs/{runId} payload RunList uses),
    so the tokens and cost here agree with both by construction. */
export default function RunInspector({
  runId,
  status,
  usage,
  liveEvents,
  trace,
  traceLoading,
  traceFailed,
  targetLabel,
  onDecision,
  decisionPending,
  onOutcome,
  onSaveSkill,
}: {
  runId: string | null
  status: string | null
  usage: RunUsage | null
  liveEvents: RunEvent[]
  trace: PublicRun | null
  traceLoading: boolean
  /** The stored trace fetch failed: the inspector shows the streamed
      events with a note instead of staying silent about the gap. */
  traceFailed?: boolean
  targetLabel: string
  /** Decide on a paused run (approve/reject). The Playground wires
      this to the runs continue endpoint; absent, a paused run only
      shows its waiting text, as before. */
  onDecision?: (decision: 'approve' | 'reject' | 'edit', editedArgs?: Record<string, unknown>) => void
  decisionPending?: boolean
  /** Mark the completed run accepted/rejected, or clear with null. */
  onOutcome?: (outcome: RunOutcome | null, note?: string | null) => Promise<PublicRun | void>
  /** Save this completed run as a reusable skill. */
  onSaveSkill?: () => Promise<void>
}) {
  const [copied, setCopied] = useState(false)
  const [outcomeOverride, setOutcomeOverride] = useState<{ runId: string; outcome: RunOutcome | null; note?: string | null } | null>(null)
  const [outcomePending, setOutcomePending] = useState(false)
  const [skillPending, setSkillPending] = useState(false)
  const [skillSaved, setSkillSaved] = useState(false)
  const pendingApproval = trace?.pending_approval ?? null
  const [editedArgsText, setEditedArgsText] = useState('')
  const [editedArgsError, setEditedArgsError] = useState('')
  // Seed the editor with the exact args the model asked for. Keyed on
  // the pending tool call so a second approval gate re-seeds instead
  // of showing the first gate's edits.
  const pendingKey = pendingApproval ? `${pendingApproval.tool}:${JSON.stringify(pendingApproval.args ?? {})}` : ''
  useEffect(() => {
    if (pendingApproval) {
      setEditedArgsText(JSON.stringify(pendingApproval.args ?? {}, null, 2))
      setEditedArgsError('')
    }
  }, [pendingKey])

  const submitEdit = () => {
    let parsed: unknown
    try {
      parsed = JSON.parse(editedArgsText)
    } catch {
      setEditedArgsError('Arguments must be valid JSON.')
      return
    }
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
      setEditedArgsError('Arguments must be a JSON object.')
      return
    }
    setEditedArgsError('')
    onDecision?.('edit', parsed as Record<string, unknown>)
  }

  // Live tool calls, built from the stream: a started call shows as
  // running until its completed event lands. Team streams never emit a
  // started event (handoffs arrive as completed), so a completed event
  // with no matching started call creates its own row.
  const liveCalls = useMemo<LiveToolCall[]>(() => {
    const calls: LiveToolCall[] = []
    for (const ev of liveEvents) {
      if (ev.type === 'tool_call_started' && ev.tool) {
        calls.push({ key: `${ev.tool}-${calls.length}`, tool: ev.tool, args: ev.args, status: 'running' })
      } else if (ev.type === 'tool_call_completed' && ev.tool) {
        const pending = [...calls].reverse().find((c) => c.tool === ev.tool && c.status === 'running')
        if (pending) {
          pending.status = ev.ok === false ? 'failed' : 'completed'
          pending.attempts = ev.attempts
          pending.output = ev.output ?? null
        } else {
          calls.push({
            key: `${ev.tool}-${calls.length}`, tool: ev.tool, args: ev.args,
            status: ev.ok === false ? 'failed' : 'completed',
            attempts: ev.attempts, output: ev.output ?? null,
          })
        }
      }
    }
    return calls
  }, [liveEvents])

  const currentStep = useMemo(() => {
    for (let i = liveEvents.length - 1; i >= 0; i--) {
      const ev = liveEvents[i]
      if (ev.type === 'tool_call_started') return `Calling ${ev.tool}…`
      if (ev.type === 'tool_call_completed') return ev.ok === false ? `${ev.tool || 'Tool'} failed` : `${ev.tool || 'Tool'} finished`
      if (ev.type === 'model_delta') return 'Thinking…'
      if (ev.type === 'run_completed') return 'Done'
      if (ev.type === 'run_failed') return ev.status === 'cancelled' ? 'Cancelled' : ev.error ? `Failed: ${ev.error}` : 'Failed'
      if (ev.type === 'run_paused') return 'Paused, waiting for approval'
    }
    return null
  }, [liveEvents])

  const modelName = useMemo(() => {
    for (let i = liveEvents.length - 1; i >= 0; i--) {
      if (liveEvents[i].type === 'model_delta' && liveEvents[i].model) return liveEvents[i].model
    }
    return null
  }, [liveEvents])

  const traceSteps = (trace?.steps ?? []) as TraceStep[]
  const isRunning = status === 'running' || status === 'pending'
  const isPaused = status === 'paused' || status === 'awaiting_approval'
  const shortId = runId ? runId.slice(0, 8) : null

  // The header token counts come from the stored trace once it is
  // in, not from the live event. The live event carries the run row,
  // and the run row only counts ledger rows for calls that really
  // happened: a failed provider attempt (AgentRouter 502, all
  // providers unavailable) leaves the row at 0 even though the stored
  // trace kept the turn's tokens, so the header read 0 while the
  // trace below it read 108. Summing the trace steps here keeps the
  // header and the trace in agreement, failed runs included. Cost
  // stays the live number: the ledger is the single source of truth
  // for cost, and step costs do not sum to the run cost. No trace
  // yet, or a trace with no steps, keeps the live numbers.
  const displayUsage = useMemo<RunUsage | null>(() => {
    if (usage === null || traceSteps.length === 0) return usage
    let prompt_tokens = 0
    let completion_tokens = 0
    for (const step of traceSteps) {
      prompt_tokens += step.prompt_tokens ?? 0
      completion_tokens += step.completion_tokens ?? 0
    }
    return {
      prompt_tokens,
      completion_tokens,
      total_tokens: prompt_tokens + completion_tokens,
      cost_usd: usage.cost_usd,
    }
  }, [traceSteps, usage])

  const copyRunId = async () => {
    if (!runId) return
    try { await navigator.clipboard.writeText(runId) } catch { return }
    setCopied(true)
    setTimeout(() => setCopied(false), 1500)
  }

  return (
    <div className="glass-panel p-4 sm:p-5 space-y-4" data-testid="run-inspector">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="font-medium text-surface-100">Run inspector</h3>
        {trace?.partial && <span className="chip text-amber-400 bg-amber-500/10">Partial</span>}
        {status && (
          <span className={cn(
            'chip capitalize',
            status === 'completed' && 'text-emerald-400',
            status === 'failed' && 'text-red-400',
            isRunning && 'text-amber-400',
          )}>
            {status}
          </span>
        )}
      </div>

      {!runId && liveEvents.length === 0 && (
        <p className="text-sm text-surface-400">
          Send a message to {targetLabel ? `test ${targetLabel}` : 'test'} and watch the run live here:
          every tool call, the tokens it uses, and what it costs.
        </p>
      )}

      {runId && (
        <div className="flex items-center gap-2 text-xs text-surface-400 flex-wrap">
          <span>
            Run <span className="font-mono text-surface-200">{shortId}</span>
          </span>
          <button
            onClick={copyRunId}
            title="Copy full run id"
            className="icon-btn"
          >
            {copied ? <CheckIcon size={12} className="text-emerald-400" /> : <CopyIcon size={12} />}
          </button>
          {/* Per-run deep link: the Telemetry page reads ?run= and
              filters its events list to this run id. */}
          <Link to={`/telemetry?tab=events&run=${encodeURIComponent(runId)}`} className="text-primary-400 hover:text-primary-300 underline underline-offset-2">
            View in Telemetry
          </Link>
        </div>
      )}

      {currentStep && (
        <p className="text-sm text-surface-300" data-testid="run-current-step">{currentStep}</p>
      )}

      {trace?.partial && (
        <div className="rounded-xl border border-amber-500/30 bg-amber-500/5 p-3 text-sm space-y-1" data-testid="run-landing">
          <p className="font-medium text-amber-300">Partial result</p>
          {trace.landing?.reason && <p className="text-surface-300">{trace.landing.reason}</p>}
          {trace.landing?.degraded_model && <p className="text-surface-400">Finished on {trace.landing.degraded_model}.</p>}
          {trace.landing?.next_action && <p className="text-surface-400">Next: {trace.landing.next_action}</p>}
        </div>
      )}

      {status === 'completed' && runId && (onOutcome || trace?.outcome) && (
        <RunOutcomeButtons
          outcome={outcomeOverride?.runId === runId ? outcomeOverride.outcome : trace?.outcome ?? null}
          note={outcomeOverride?.runId === runId ? outcomeOverride.note ?? null : trace?.outcome_note ?? null}
          pending={outcomePending}
          onOutcome={onOutcome ? (outcome, note) => {
            setOutcomePending(true)
            onOutcome(outcome, note)
              .then((updated) => setOutcomeOverride({ runId, outcome: updated?.outcome ?? outcome, note: updated?.outcome_note ?? (outcome ? note ?? null : null) }))
              .catch(() => {})
              .finally(() => setOutcomePending(false))
          } : undefined}
        />
      )}

      {(trace?.annotation || trace?.online_eval?.score != null || trace?.prompt_label) && (
        <div className="rounded-xl border border-surface-700/40 bg-surface-900/40 p-3 text-sm space-y-1" data-testid="run-quality">
          {trace.prompt_label && (
            <p className="text-surface-300">
              Prompt <strong>{trace.prompt_label}</strong>
              {trace.prompt_version != null ? ` v${trace.prompt_version}` : ''} served this run.
            </p>
          )}
          {trace.annotation?.status === 'done' && (
            <p className="text-surface-300">
              {trace.annotation.verdict === 'up' ? 'Thumbs up' : 'Thumbs down'}
              {trace.annotation.annotated_by_name ? ` by ${trace.annotation.annotated_by_name}` : ''}
              {trace.annotation.note ? `: ${trace.annotation.note}` : ''}
            </p>
          )}
          {trace.annotation?.status === 'pending' && (
            <p className="text-amber-300">
              In the review queue{trace.annotation.assignee_name ? `, assigned to ${trace.annotation.assignee_name}` : ''}.
            </p>
          )}
          {trace.online_eval?.score != null && (
            <p className="text-surface-300">
              Online judge score <strong>{Number(trace.online_eval.score).toFixed(2)}</strong>
              {trace.online_eval.reasoning ? `: ${trace.online_eval.reasoning}` : ''}
            </p>
          )}
        </div>
      )}

      {runId && trace?.workspace_id && (status === 'completed' || status === 'failed') && (
        <DatasetCaseButton workspaceId={trace.workspace_id} runId={runId} />
      )}

      {/* Paused run: approve or reject here, where you are watching
          it, instead of only on the canvas banner or the workflow
          executions list. */}
      {isPaused && onDecision && (
        <div className="space-y-3 rounded-xl border border-amber-500/30 bg-amber-500/5 p-3" data-testid="approval-card">
          {pendingApproval?.tool ? (
            <>
              <p className="text-sm text-surface-200">
                Approval needed: <strong className="font-mono break-all">{pendingApproval.tool}</strong>
              </p>
              {pendingApproval.reason && (
                <p className="text-xs text-surface-400 break-words">{pendingApproval.reason}</p>
              )}
              <label className="block text-xs text-surface-400" htmlFor="approval-edited-args">
                Tool arguments (edit before approving if the model got them wrong)
              </label>
              <textarea
                id="approval-edited-args"
                data-testid="approval-edited-args"
                className="input-field w-full font-mono text-xs min-h-[96px]"
                value={editedArgsText}
                onChange={(e) => setEditedArgsText(e.target.value)}
                spellCheck={false}
              />
              {editedArgsError && (
                <p className="text-xs text-red-400" role="alert">{editedArgsError}</p>
              )}
            </>
          ) : (
            <p className="text-sm text-surface-300">This run is paused and waiting for a decision.</p>
          )}
          <div className="flex items-center gap-2 flex-wrap">
            <button
              type="button"
              onClick={() => onDecision('approve')}
              disabled={decisionPending}
              className="btn-primary text-xs py-1.5 px-3 disabled:opacity-40"
              data-testid="run-inspector-approve"
            >
              Approve
            </button>
            {pendingApproval?.tool && (
              <button
                type="button"
                onClick={submitEdit}
                disabled={decisionPending}
                className="btn-secondary text-xs py-1.5 px-3 disabled:opacity-40"
                data-testid="run-inspector-edit-approve"
              >
                Edit args and approve
              </button>
            )}
            <button
              type="button"
              onClick={() => onDecision('reject')}
              disabled={decisionPending}
              className="btn-secondary text-xs py-1.5 px-3 disabled:opacity-40"
              data-testid="run-inspector-reject"
            >
              Reject
            </button>
          </div>
        </div>
      )}

      {trace?.receipts && <RunReceipts run={trace} />}

      {status === 'completed' && runId && onSaveSkill && (
        <button
          type="button"
          disabled={skillPending || skillSaved}
          data-testid="save-as-skill"
          className="btn-secondary inline-flex items-center gap-2 text-xs py-1.5 px-3 disabled:opacity-50"
          onClick={() => {
            setSkillPending(true)
            onSaveSkill()
              .then(() => setSkillSaved(true))
              .catch(() => {})
              .finally(() => setSkillPending(false))
          }}
        >
          <SparklesIcon size={14} />
          {skillSaved ? 'Saved as skill' : skillPending ? 'Saving skill...' : 'Save as skill'}
        </button>
      )}

      {displayUsage && (
        <div className="flex items-center gap-4 text-sm flex-wrap" data-testid="run-usage">
          <span>{displayUsage.total_tokens} tokens</span>
          <span className="text-surface-500">
            {displayUsage.prompt_tokens} in · {displayUsage.completion_tokens} out
          </span>
          <span>
            <strong className="text-surface-100">{formatCostUsd(Number(displayUsage.cost_usd || 0))}</strong>
          </span>
        </div>
      )}

      {modelName && (
        <p className="text-xs text-surface-500 break-words">Model <span className="font-mono text-surface-300 break-all">{modelName}</span></p>
      )}

      {liveCalls.length > 0 && (
        <div>
          <p className="microlabel mb-2">Tool calls</p>
          <ol className="space-y-2">
            {liveCalls.map((call) => (
              <li key={call.key} className="rounded-xl border border-surface-700/30 bg-surface-900/40 p-3 text-sm">
                <span className="flex items-center gap-2 flex-wrap">
                  <strong className="font-mono text-[13px] text-surface-100 break-all">{call.tool}</strong>
                  <span className={cn(
                    'chip text-[10px] capitalize',
                    call.status === 'completed' && 'text-emerald-400',
                    call.status === 'failed' && 'text-red-400',
                    call.status === 'running' && 'text-amber-400',
                  )}>
                    {call.status === 'running' ? 'running…' : call.status}
                  </span>
                  {call.attempts != null && call.attempts > 1 && (
                    <span className="text-xs text-surface-500">{call.attempts} attempts</span>
                  )}
                </span>
                {call.args && Object.keys(call.args).length > 0 && (
                  <code className="mt-1 block text-xs text-surface-400 font-mono break-all">
                    {formatArgs(call.args)}
                  </code>
                )}
                {call.output != null && call.output !== '' && (
                  <p className="mt-1 text-xs text-surface-400 whitespace-pre-wrap break-words">
                    {summarizeOutput(call.output)}
                  </p>
                )}
              </li>
            ))}
          </ol>
        </div>
      )}

      {traceLoading && (
        <p className="text-sm text-surface-500">Loading trace…</p>
      )}

      {traceFailed && !trace && !traceLoading && (
        <p className="text-sm text-amber-400">Full trace unavailable, showing live events.</p>
      )}

      {trace && traceSteps.length > 0 && (
        <div>
          <p className="microlabel mb-2">Stored trace</p>
          <ol className="space-y-1">
            {traceSteps.map((step, i) => (
              <li key={step.seq ?? i} id={step.seq != null ? `run-step-${step.seq}` : undefined} className="text-xs text-surface-300 flex items-start gap-2 flex-wrap">
                <span className="font-medium text-surface-200">{step.kind}</span>
                {step.name ? <span>{step.name}</span> : null}
                {step.tool_name ? <span className="font-mono">({step.tool_name})</span> : null}
                <span className="capitalize text-surface-500">{step.status}</span>
                {(step.prompt_tokens != null || step.completion_tokens != null) && (
                  <span className="text-surface-500">
                    {(step.prompt_tokens ?? 0) + (step.completion_tokens ?? 0)} tokens
                  </span>
                )}
                {step.cost_usd != null && (
                  <span className="text-surface-500">{formatCostUsd(Number(step.cost_usd))}</span>
                )}
                {formatDuration(step.duration_ms) && (
                  <span className="text-surface-500">{formatDuration(step.duration_ms)}</span>
                )}
                {step.kind === 'guardrail' && <span className="chip text-[10px]">Guardrail</span>}
                {step.error_message ? <span className="text-red-400 min-w-0 break-words">{step.error_message}</span> : null}
                {step.context_breakdown && (
                  <span className="block w-full"><ContextBudgetMeter breakdown={step.context_breakdown} /></span>
                )}
                {step.handoff && <span className="block w-full"><HandoffView handoff={step.handoff} /></span>}
              </li>
            ))}
          </ol>
        </div>
      )}

      {trace && (trace.child_runs || []).length > 0 && (
        <div>
          <p className="microlabel mb-2">Sub-runs</p>
          <ul className="space-y-1">
            {trace.child_runs!.map((child) => (
              <li key={child.run_id} className="text-xs text-surface-300">
                <strong className="text-surface-200">{child.agent_name || child.run_id.slice(0, 8)}</strong>
                {' - '}<span className="capitalize">{child.status}</span>
                {' · '}{child.usage?.total_tokens ?? 0} tokens
                {child.usage?.cost_usd != null && <> · {formatCostUsd(Number(child.usage.cost_usd))}</>}
              </li>
            ))}
          </ul>
        </div>
      )}

      {trace?.handoff && <HandoffView handoff={trace.handoff} />}
      {trace?.replay_of && <p className="text-xs text-surface-500">Replay of run {trace.replay_of.slice(0, 8)}</p>}
      {trace?.tool_verification?.checked && (
        <p className="text-xs text-surface-400">
          {(trace.tool_verification.problems || []).length
            ? `Tool claims unverified: ${(trace.tool_verification.problems || []).join(' ')}`
            : `Tool claims verified${(trace.tool_verification.tools_called || []).length ? ` (${(trace.tool_verification.tools_called || []).join(', ')})` : ''}`}
        </p>
      )}
      {trace && traceSteps.length === 0 && !(trace.child_runs || []).length && (
        <p className="text-xs text-surface-500">No trace steps stored for this run.</p>
      )}
    </div>
  )
}


/** Trace to dataset (#502): one click opens an editable prefill of
 * the run input and expected output, secrets already stripped by
 * the preview endpoint. Member+ only, same gate as the server. */
function DatasetCaseButton({ workspaceId, runId }: { workspaceId: string; runId: string }) {
  const isGuest = useIsGuest()
  const { canWrite } = useWorkspaceRole(workspaceId)
  const [open, setOpen] = useState(false)
  const [input, setInput] = useState('')
  const [expected, setExpected] = useState('')
  const [pending, setPending] = useState(false)
  const [saved, setSaved] = useState(false)
  if (isGuest || !canWrite) return null
  const base = `/workspaces/${workspaceId}/quality/runs/${runId}`
  const openDialog = async () => {
    try {
      const preview = await api.get(`${base}/dataset-preview`).then((r) => r.data)
      setInput(preview.input || '')
      setExpected(preview.expected_output || '')
      setOpen(true)
    } catch (err) {
      toast.error('Could not load dataset preview', apiErrorMessage(err))
    }
  }
  const save = async () => {
    setPending(true)
    try {
      const result = await api.post(`${base}/dataset-case`, {
        input, expected_output: expected || null,
      }).then((r) => r.data)
      setSaved(true)
      setOpen(false)
      toast.success('Added to dataset', `Case saved in ${result.suite_name || 'the eval suite'}.`)
    } catch (err) {
      toast.error('Could not add dataset case', apiErrorMessage(err))
    } finally {
      setPending(false)
    }
  }
  return (
    <div className="space-y-2">
      <button
        type="button"
        className="btn-secondary inline-flex items-center gap-2 text-xs py-1.5 px-3 disabled:opacity-50"
        data-testid="add-to-dataset"
        disabled={saved}
        onClick={openDialog}
      >
        <ClipboardCheckIcon size={14} />
        {saved ? 'Added to dataset' : 'Add to dataset'}
      </button>
      {open && (
        <div className="rounded-xl border border-surface-700/40 bg-surface-900/40 p-3 space-y-2" data-testid="dataset-case-form">
          <label className="block text-xs text-surface-400">
            Input
            <textarea className="input-field w-full text-sm mt-1 min-h-[72px]" value={input}
              onChange={(e) => setInput(e.target.value)} />
          </label>
          <label className="block text-xs text-surface-400">
            Expected output
            <textarea className="input-field w-full text-sm mt-1 min-h-[72px]" value={expected}
              onChange={(e) => setExpected(e.target.value)} />
          </label>
          <p className="text-[11px] text-surface-500">Secrets are stripped before saving.</p>
          <div className="flex items-center gap-2">
            <button type="button" className="btn-primary text-xs py-1.5 px-3" disabled={pending || !input.trim()}
              onClick={save}>
              {pending ? 'Saving…' : 'Save dataset case'}
            </button>
            <button type="button" className="btn-secondary text-xs py-1.5 px-3" onClick={() => setOpen(false)}>
              Cancel
            </button>
          </div>
        </div>
      )}
    </div>
  )
}
