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
}

interface DraftReviewData {
  has_draft: boolean
  draft: { fields: Record<string, unknown>; updated_at?: string } | null
  live: Record<string, unknown>
  changes: DraftChange[]
  live_version: number
  stale_base: boolean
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
  onPublished?: () => void
}) {
  const qc = useQueryClient()
  const queryKey = keys.domainInWorkspace('draft-review', draftPath)
  const { data, isLoading, isError } = useQuery({
    queryKey,
    queryFn: () => api.get<DraftReviewData>(draftPath).then((r) => r.data),
  })
  const [form, setForm] = useState<Record<string, string>>({})
  const [seededFor, setSeededFor] = useState<string>('')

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
    onSuccess: () => {
      invalidate()
      toast.success('Draft saved', 'Live stays unchanged until you publish.')
    },
    onError: (err: unknown) => toast.error('Could not save draft', apiErrorMessage(err)),
  })
  const publish = useMutation({
    mutationFn: () => api.post(`${draftPath}/publish`).then((r) => r.data),
    onSuccess: () => {
      invalidate()
      onPublished?.()
      toast.success('Draft published', 'The live version now uses your changes.')
    },
    onError: (err: unknown) => toast.error('Could not publish', apiErrorMessage(err)),
  })
  const discard = useMutation({
    mutationFn: () => api.delete(draftPath).then((r) => r.data),
    onSuccess: () => {
      setSeededFor('')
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
      <div className="flex flex-wrap gap-2">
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
          disabled={!data.has_draft || publish.isPending}
          onClick={() => publish.mutate()}
          data-testid="draft-publish"
        >
          {publish.isPending ? 'Publishing…' : 'Publish draft'}
        </button>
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
                {change.field.replace(/_/g, ' ')}
              </p>
              {change.line_diff ? (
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
