import { useEffect, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import api from '@/services/api'
import { apiErrorMessage } from '@/types/api'
import { toast } from '@/stores/toastStore'
import { keys } from '@/api/keys'

/**
 * Draft / publish review panel, shared by agent, workflow and
 * prompt pages.
 *
 * Edits here save to a draft on the server. The live thing keeps
 * running exactly as before until Publish applies the draft. The
 * diff shown is computed by the server from the stored draft
 * against the live values, so what you review is what publishes.
 */

export interface DraftFieldDef {
  key: string
  label: string
  type?: 'text' | 'textarea'
}

interface DraftChange {
  field: string
  before: unknown
  after: unknown
  line_diff?: string[]
  dag_diff?: {
    nodes_added: { id: string; name: string; type?: string }[]
    nodes_removed: { id: string; name: string; type?: string }[]
    nodes_changed: { id: string; name: string; type?: string; position_only?: boolean }[]
    edges_added: string[]
    edges_removed: string[]
    settings_changed: boolean
  }
}

function dagDiffLines(change: DraftChange): string[] {
  const d = change.dag_diff
  if (!d) return []
  const lines: string[] = []
  for (const n of d.nodes_added) lines.push(`+ Node added: ${n.name} (${n.type || 'node'})`)
  for (const n of d.nodes_removed) lines.push(`- Node removed: ${n.name} (${n.type || 'node'})`)
  for (const n of d.nodes_changed) {
    lines.push(n.position_only ? `~ Node moved: ${n.name}` : `~ Node changed: ${n.name} (${n.type || 'node'})`)
  }
  for (const e of d.edges_added) lines.push(`+ Edge added: ${e}`)
  for (const e of d.edges_removed) lines.push(`- Edge removed: ${e}`)
  if (d.settings_changed) lines.push('~ DAG settings changed (pins / state keys)')
  return lines.length ? lines : ['Canvas layout changed']
}

export interface EvalGate {
  status: 'no_evals' | 'passed' | 'blocked' | 'warning'
  reason?: string | null
  latest_pass_rate?: number | null
  previous_pass_rate?: number | null
  failed_cases?: string[]
  eval_run_id?: string | null
}

interface DraftReviewData {
  has_draft: boolean
  draft: { fields: Record<string, unknown>; updated_at?: string } | null
  live: Record<string, unknown>
  changes: DraftChange[]
  live_version: number
  stale_base: boolean
  eval_gate?: EvalGate | null
}

/** Pass rates arrive as 0-1 or 0-100 depending on the run summary
    that produced them; render either honestly. */
function fmtRate(rate: number | null | undefined): string {
  if (rate == null) return '-'
  return `${Math.round(rate <= 1 ? rate * 100 : rate)}%`
}

/** A blocked publish answers 409 with detail {message, gate}. */
function gateFromError(err: unknown): { message: string; gate: EvalGate } | null {
  const detail = (err as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail
  if (!detail || typeof detail !== 'object') return null
  const d = detail as { message?: unknown; gate?: EvalGate }
  if (!d.gate || d.gate.status !== 'blocked') return null
  return { message: typeof d.message === 'string' ? d.message : 'Eval gate blocked this publish.', gate: d.gate }
}

function showValue(value: unknown): string {
  if (value === null || value === undefined || value === '') return '(empty)'
  if (typeof value === 'string') return value
  return JSON.stringify(value, null, 2)
}

export default function DraftReview({
  title,
  draftPath,
  fields,
  onPublished,
}: {
  title: string
  /** API path of the draft endpoint, e.g. /workspaces/x/agents/y/draft */
  draftPath: string
  fields: DraftFieldDef[]
  onPublished?: (published: Record<string, unknown>, publishedFields?: Record<string, unknown>) => void
}) {
  const qc = useQueryClient()
  const queryKey = keys.domainInWorkspace('draft-review', draftPath)
  const { data, isLoading, isError } = useQuery({
    queryKey,
    queryFn: () => api.get<DraftReviewData>(draftPath).then((r) => r.data),
  })
  const [form, setForm] = useState<Record<string, string>>({})
  const [seededFor, setSeededFor] = useState<string>('')
  const [overrideReason, setOverrideReason] = useState('')
  // Gate state from a 409 publish response, when the review payload
  // did not already say blocked (evals finished after page load).
  const [blockedGate, setBlockedGate] = useState<EvalGate | null>(null)
  const [publishError, setPublishError] = useState<string | null>(null)

  // Seed the editor from the draft when one exists, else from live.
  // Re-seed only when the server state identity changes, so typing
  // is never overwritten by a refetch of the same state.
  const seedKey = data
    ? `${data.has_draft ? 'draft' : 'live'}:${data.draft?.updated_at || data.live_version}`
    : ''
  useEffect(() => {
    if (!data || seededFor === seedKey) return
    const source = data.has_draft ? data.draft?.fields || {} : data.live
    const next: Record<string, string> = {}
    for (const f of fields) {
      const value = source?.[f.key] ?? data.live?.[f.key]
      next[f.key] = typeof value === 'string' ? value : value == null ? '' : String(value)
    }
    setForm(next)
    setSeededFor(seedKey)
  }, [data, fields, seedKey, seededFor])

  const invalidate = () => qc.invalidateQueries({ queryKey })

  const save = useMutation({
    mutationFn: () =>
      api.put(draftPath, { fields: form }).then((r) => r.data),
    onSuccess: (saved: DraftReviewData) => {
      // The PUT returns the full review payload. Write it into the
      // cache at once (#518): invalidating alone left "No draft"
      // and a disabled Publish up until the refetch landed, and a
      // slow or failed refetch stranded a saved draft looking
      // unsaved. The invalidate below still refetches so the
      // server stays the source of truth.
      if (saved && typeof saved.has_draft === 'boolean') {
        qc.setQueryData<DraftReviewData>(queryKey, saved)
        // The editor already holds what was saved; marking this
        // state seeded stops the seed effect from overwriting
        // anything typed while the save was in flight.
        setSeededFor(
          `${saved.has_draft ? 'draft' : 'live'}:${saved.draft?.updated_at || saved.live_version}`,
        )
      }
      invalidate()
      toast.success('Draft saved', 'Live stays unchanged until you publish.')
    },
    onError: (err: unknown) => toast.error('Could not save draft', apiErrorMessage(err)),
  })
  const publish = useMutation({
    mutationFn: () =>
      (overrideReason.trim()
        ? api.post(`${draftPath}/publish`, { override_reason: overrideReason.trim() })
        : api.post(`${draftPath}/publish`)
      ).then((r) => r.data),
    onMutate: () => setPublishError(null),
    onSuccess: (data: Record<string, unknown>) => {
      setPublishError(null)
      setBlockedGate(null)
      setOverrideReason('')
      // Clear the draft in cache from the response at once (#499);
      // invalidation alone left the unpublished banner up until the
      // refetch landed. The published draft fields become the live
      // values in the same write (#518): keeping the old live
      // values made the seed effect revert the editor to the
      // pre-publish text. Prompts answer with current_version,
      // agents and workflows with version, so read both.
      const publishedVersion =
        typeof data?.current_version === 'number'
          ? data.current_version
          : typeof data?.version === 'number'
            ? data.version
            : null
      // Capture the draft fields before clearing them: the caller
      // seeds its own caches (prompt version content and history)
      // from what just published instead of waiting on a refetch
      // that left the new version looking empty (#532).
      const publishedFields =
        qc.getQueryData<DraftReviewData>(queryKey)?.draft?.fields || {}
      qc.setQueryData<DraftReviewData>(queryKey, (old) =>
        old
          ? {
              ...old,
              has_draft: false,
              draft: null,
              changes: [],
              live: { ...old.live, ...(old.draft?.fields || {}) },
              live_version: publishedVersion ?? old.live_version,
            }
          : old,
      )
      setSeededFor('')
      invalidate()
      onPublished?.(data ?? {}, publishedFields)
      toast.success('Draft published', 'The live version now uses your changes.')
    },
    onError: (err: unknown) => {
      const blocked = gateFromError(err)
      if (blocked) {
        setBlockedGate(blocked.gate)
        invalidate()
        toast.error('Publish blocked by eval gate', blocked.message)
        return
      }
      setPublishError(apiErrorMessage(err))
      toast.error('Could not publish', apiErrorMessage(err))
    },
  })
  const discard = useMutation({
    mutationFn: () => api.delete(draftPath).then((r) => r.data),
    onSuccess: () => {
      setSeededFor('')
      qc.setQueryData<DraftReviewData>(queryKey, (old) =>
        old ? { ...old, has_draft: false, draft: null, changes: [] } : old,
      )
      invalidate()
      toast.success('Draft discarded', 'Live was never touched.')
    },
    onError: (err: unknown) => toast.error('Could not discard', apiErrorMessage(err)),
  })

  if (isLoading) return <div className="glass-panel p-5 text-sm text-surface-500">Loading draft…</div>
  if (isError || !data) {
    return (
      <div className="glass-panel p-5 text-sm text-surface-500">
        Draft review is not available for your role here. Members can draft and publish.
      </div>
    )
  }

  const gate = blockedGate ?? data.eval_gate ?? null

  return (
    <div className="glass-panel p-5 space-y-4" data-testid="draft-review">
      <div className="flex flex-wrap items-center gap-2">
        <h3 className="font-medium">{title}</h3>
        {data.has_draft ? (
          <span className="chip text-amber-400 bg-amber-500/10">Unpublished draft</span>
        ) : (
          <span className="chip">No draft</span>
        )}
        <span className="text-xs text-surface-500">Live version v{data.live_version}</span>
      </div>
      <p className="text-sm text-surface-400">
        Edit here and save a draft. Runs keep using the live version until you
        review the diff and publish.
      </p>
      {data.stale_base && (
        <p className="text-sm text-amber-400">
          The live version changed after this draft was started. The diff below
          is against current live values; check it before publishing.
        </p>
      )}
      <div className="space-y-3">
        {fields.map((f) => (
          <label key={f.key} className="block">
            <span className="text-sm font-medium text-surface-300">{f.label}</span>
            {f.type === 'textarea' ? (
              <textarea
                value={form[f.key] || ''}
                onChange={(e) => setForm({ ...form, [f.key]: e.target.value })}
                className="input-field w-full mt-1 min-h-[90px] font-mono text-sm"
                data-testid={`draft-field-${f.key}`}
              />
            ) : (
              <input
                type="text"
                value={form[f.key] || ''}
                onChange={(e) => setForm({ ...form, [f.key]: e.target.value })}
                className="input-field w-full mt-1"
                data-testid={`draft-field-${f.key}`}
              />
            )}
          </label>
        ))}
      </div>
      {gate && (
        <div
          className={
            gate.status === 'blocked'
              ? 'rounded-xl border border-red-500/30 bg-red-500/5 p-3 space-y-2'
              : gate.status === 'warning'
                ? 'rounded-xl border border-amber-500/30 bg-amber-500/5 p-3 space-y-2'
                : 'rounded-xl border border-surface-700/40 bg-surface-800/40 p-3 space-y-2'
          }
          data-testid="eval-gate"
        >
          <p className="text-sm font-medium text-surface-200">
            Eval gate: {gate.status === 'no_evals' ? 'no evals yet' : gate.status}
            {gate.latest_pass_rate != null && (
              <span className="text-surface-400 font-normal">
                {' '}· latest pass rate {fmtRate(gate.latest_pass_rate)}
                {gate.previous_pass_rate != null && <> (was {fmtRate(gate.previous_pass_rate)})</>}
              </span>
            )}
          </p>
          {gate.reason && <p className="text-sm text-surface-400">{gate.reason}</p>}
          {gate.status === 'no_evals' && (
            <p className="text-sm text-surface-400">
              No completed eval run covers this agent yet, so publishing is not gated. Run a suite first if you want a check.
            </p>
          )}
          {(gate.failed_cases?.length ?? 0) > 0 && (
            <div>
              <p className="text-xs font-medium text-red-300">Failed cases</p>
              <ul className="list-disc pl-5 text-sm text-surface-300 space-y-0.5">
                {gate.failed_cases!.map((c) => <li key={c} className="break-words">{c}</li>)}
              </ul>
            </div>
          )}
          {gate.eval_run_id && (
            <p className="text-[11px] text-surface-500">Eval run <span className="font-mono">{gate.eval_run_id.slice(0, 8)}</span></p>
          )}
          {gate.status === 'blocked' && (
            <label className="block">
              <span className="text-sm font-medium text-surface-300">Override reason (required to publish anyway)</span>
              <input
                type="text"
                value={overrideReason}
                onChange={(e) => setOverrideReason(e.target.value)}
                placeholder="Why is publishing safe despite the failed evals?"
                className="input-field w-full mt-1"
                data-testid="draft-override-reason"
              />
              <span className="text-[11px] text-surface-500">The reason is recorded with the publish.</span>
            </label>
          )}
        </div>
      )}
      {publishError && (
        <p className="text-sm text-red-300" role="alert" data-testid="draft-publish-error">
          Could not publish: {publishError} Your draft is still saved.
        </p>
      )}
      {!data.has_draft && (
        <p className="text-sm text-surface-500">Save a draft first. Publish stays disabled until there is a draft to publish.</p>
      )}
      <div className="flex flex-wrap items-center gap-2">
        <button
          type="button"
          className="btn-secondary"
          disabled={save.isPending}
          onClick={() => save.mutate()}
          data-testid="draft-save"
        >
          {save.isPending ? 'Saving…' : 'Save draft'}
        </button>
        <button
          type="button"
          className="btn-primary"
          disabled={!data.has_draft || publish.isPending || (gate?.status === 'blocked' && !overrideReason.trim())}
          onClick={() => publish.mutate()}
          data-testid="draft-publish"
        >
          {publish.isPending ? (
            <span className="inline-flex items-center gap-2">
              <span className="w-3.5 h-3.5 border-2 border-white/30 border-t-white rounded-full animate-spin" aria-hidden="true" />
              Publishing…
            </span>
          ) : 'Publish draft'}
        </button>
        {publish.isPending && <span className="text-xs text-surface-400" aria-live="polite">Publishing, please wait.</span>}
        {data.has_draft && (
          <button
            type="button"
            className="btn-secondary text-red-400"
            disabled={discard.isPending}
            onClick={() => discard.mutate()}
            data-testid="draft-discard"
          >
            Discard draft
          </button>
        )}
      </div>
      {data.has_draft && (
        <div className="space-y-3" data-testid="draft-diff">
          <h4 className="text-sm font-medium text-surface-300">
            Review: {data.changes.length} field{data.changes.length === 1 ? '' : 's'} change on publish
          </h4>
          {data.changes.length === 0 && (
            <p className="text-sm text-surface-500">Draft matches live. Nothing would change.</p>
          )}
          {data.changes.map((change) => (
            <div key={change.field} className="rounded-xl bg-surface-800/50 p-3">
              <p className="text-xs font-medium text-surface-300 capitalize">
                {change.field === 'dag_definition'
                  ? 'Canvas (nodes and edges)'
                  : change.field.replace(/_/g, ' ')}
              </p>
              {change.dag_diff ? (
                <ul className="mt-2 space-y-0.5 text-xs font-mono text-surface-300">
                  {dagDiffLines(change).map((line) => (
                    <li key={line} className="break-words">{line}</li>
                  ))}
                </ul>
              ) : change.line_diff ? (
                <pre className="text-xs font-mono whitespace-pre-wrap mt-2 text-surface-300">
                  {change.line_diff.join('\n')}
                </pre>
              ) : (
                <div className="grid gap-2 sm:grid-cols-2 mt-2">
                  <div>
                    <p className="text-[11px] text-surface-500">Live</p>
                    <pre className="text-xs whitespace-pre-wrap text-surface-400">{showValue(change.before)}</pre>
                  </div>
                  <div>
                    <p className="text-[11px] text-surface-500">Draft</p>
                    <pre className="text-xs whitespace-pre-wrap text-surface-200">{showValue(change.after)}</pre>
                  </div>
                </div>
              )}
            </div>
          ))}
        </div>
      )}
    </div>
  )
}
