import { useState } from 'react'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import api from '@/services/api'
import { useWorkspaceId } from '@/hooks/useWorkspaceId'
import { useWorkspaceRole } from '@/hooks/useWorkspaceRole'
import { useIsGuest } from '@/utils/guest'
import { useAuthStore } from '@/stores/authStore'
import RequireWorkspace from '@/components/RequireWorkspace'
import PageHeader from '@/components/PageHeader'
import { BellIcon, ClipboardCheckIcon, StarIcon, ThumbsDownIcon, ThumbsUpIcon, Trash2Icon } from '@/components/Icons'
import { toast } from '@/stores/toastStore'
import { apiErrorMessage } from '@/types/api'
import { keys } from '@/api/keys'
import { ListErrorCard } from '@/components/StaleBadge'
import { patchListCache, removeFromListCache, upsertInListCache } from '@/api/cachePatch'

/**
 * Batch 15 (#502) Review Queue: annotation queue, online eval
 * sampling, and alert rules in one place. Writes follow the server
 * gates: Member+ annotates, Admin+ changes spending and alerts.
 * Guests and viewers see why, not an enabled form that would 403.
 */

interface Annotation {
  status: 'pending' | 'done'
  assignee_id?: string | null
  assignee_name?: string | null
  verdict?: 'up' | 'down' | null
  note?: string | null
  annotated_by_name?: string | null
}

interface QueueItem {
  run_id: string
  agent_name?: string | null
  input?: string
  output?: string
  created_at?: string | null
  annotation?: Annotation | null
  online_eval?: { score?: number; passed?: boolean } | null
  prompt_label?: string | null
  prompt_version?: number | null
}

interface AlertRule {
  id: string
  name: string
  metric: string
  threshold: number
  window_hours: number
  channel: string
  enabled: boolean
  has_webhook?: boolean
  webhook_hint?: string | null
  last_fired_at?: string | null
  last_error?: string | null
}

interface Member { user_id: string; username?: string; email?: string; role?: string }

interface PairwiseData {
  pairs?: { agent_name?: string | null; left: QueueItem; right: QueueItem }[]
  preferences?: {
    id: string; agent_name?: string | null; winner: string
    note?: string | null; reviewed_by_name?: string | null; created_at?: string
  }[]
}

interface ThreadEvalData {
  items?: {
    session_id: string; agent_name?: string | null; score: number
    passed?: boolean; reasoning?: string; run_count?: number; scored_at?: string
  }[]
  scored_count?: number
  average_score?: number | null
}

interface ScoreAnalyticsData {
  days?: number
  agents?: {
    agent_id: string; agent_name?: string | null
    annotations_up: number; annotations_down: number
    annotation_positive_rate?: number | null
    judge_average?: number | null; judge_count: number
    thread_average?: number | null; thread_count: number
    pairwise_wins: number; pairwise_losses: number; pairwise_ties: number
    series?: {
      date: string; annotations_up: number; annotations_down: number
      judge_average?: number | null; judge_count: number
    }[]
  }[]
}

interface PromptExperiment {
  id: string; prompt_id: string; prompt_name?: string | null
  agent_name?: string | null; suite_name?: string | null
  pass_rate_delta?: number; cost_delta_usd?: number; created_at?: string
  arms?: Record<string, {
    label: string; prompt_version?: number; pass_rate?: number | null
    avg_score?: number | null; total_cost_usd?: number; passed?: number; total?: number
  }>
}

interface OnlineEvalData {
  settings?: { enabled?: boolean; thread_enabled?: boolean; sample_percent?: number; daily_budget_usd?: number }
  summary?: {
    scored_count?: number
    average_score?: number | null
    spend_today_usd?: number
    recent?: { run_id: string; agent_name?: string | null; score: number; reasoning?: string }[]
  }
}

export default function Quality() {
  const wsId = useWorkspaceId()
  return (
    <RequireWorkspace title="Review Queue" description="Select a workspace to review runs" wsId={wsId}>
      {(wsId) => <QualityContent wsId={wsId} />}
    </RequireWorkspace>
  )
}

function QualityContent({ wsId }: { wsId: string }) {
  const qc = useQueryClient()
  const isGuest = useIsGuest()
  const { canWrite, canAdmin } = useWorkspaceRole(wsId)
  const currentUser = useAuthStore((s) => s.user)
  const base = `/workspaces/${wsId}/quality`
  const [notes, setNotes] = useState<Record<string, string>>({})
  const [assignees, setAssignees] = useState<Record<string, string>>({})
  const [showDone, setShowDone] = useState(false)

  const queue = useQuery({
    queryKey: keys.qualityAnnotations(wsId, showDone),
    queryFn: () => api.get(`${base}/annotations`, { params: { include_done: showDone } }).then((r) => r.data),
    enabled: !!wsId && !isGuest,
  })
  const online = useQuery({
    queryKey: keys.qualityOnlineEval(wsId),
    queryFn: () => api.get(`${base}/online-eval`).then((r) => r.data),
    enabled: !!wsId && !isGuest,
  })
  const rules = useQuery({
    queryKey: keys.qualityAlertRules(wsId),
    queryFn: () => api.get<AlertRule[]>(`${base}/alert-rules`).then((r) => r.data),
    enabled: !!wsId && !isGuest,
  })
  const members = useQuery({
    queryKey: keys.workspaceMembers(wsId),
    queryFn: () => api.get<Member[]>(`/workspaces/${wsId}/members`).then((r) => r.data),
    enabled: !!wsId && !isGuest && canWrite,
  })

  const invalidate = () => {
    qc.invalidateQueries({ queryKey: keys.qualityAnnotations(wsId, showDone) })
    qc.invalidateQueries({ queryKey: keys.qualitySummary(wsId) })
  }
  // Patch the queue in cache from the action just taken (#532):
  // invalidating alone left the count and rows disagreeing until
  // the refetch landed, and forever when it was slow or failed.
  type QueueData = { items: QueueItem[]; pending_count: number; unassigned_count: number }
  const patchQueue = (fn: (data: QueueData) => QueueData) => {
    qc.setQueryData<QueueData>(keys.qualityAnnotations(wsId, showDone), (old) =>
      old && Array.isArray(old.items) ? fn(old) : old,
    )
  }
  const assign = useMutation({
    mutationFn: (item: QueueItem) => {
      const member = (members.data || []).find((m) => m.user_id === assignees[item.run_id])
      const assigneeId = assignees[item.run_id] || currentUser?.id || ''
      return api.post(`${base}/runs/${item.run_id}/assign`, {
        assignee_id: assigneeId,
        assignee_name: member?.username || member?.email || currentUser?.username || null,
      }).then((r) => r.data)
    },
    onSuccess: (_data, item) => {
      patchQueue((data) => ({
        ...data,
        pending_count: data.pending_count + (item.annotation ? 0 : 1),
        unassigned_count: Math.max(0, data.unassigned_count - (item.annotation ? 0 : 1)),
        items: data.items.map((row) => row.run_id === item.run_id
          ? { ...row, annotation: { status: 'pending' as const, assignee_id: assignees[item.run_id] || currentUser?.id || null } }
          : row),
      }))
      invalidate(); toast.success('Run assigned', 'It is in the reviewer queue now.')
    },
    onError: (err: unknown) => toast.error('Could not assign run', apiErrorMessage(err)),
  })
  const annotate = useMutation({
    mutationFn: (d: { runId: string; verdict: 'up' | 'down' }) =>
      api.post(`${base}/runs/${d.runId}/annotate`, {
        verdict: d.verdict, note: notes[d.runId]?.trim() || null,
      }).then((r) => r.data),
    onSuccess: (_data, d) => {
      patchQueue((data) => {
        const row = data.items.find((item) => item.run_id === d.runId)
        const wasPending = row?.annotation?.status === 'pending'
        const wasUnassigned = !row?.annotation
        return {
          ...data,
          pending_count: Math.max(0, data.pending_count - (wasPending ? 1 : 0)),
          unassigned_count: Math.max(0, data.unassigned_count - (wasUnassigned ? 1 : 0)),
          items: showDone
            ? data.items.map((item) => item.run_id === d.runId
              ? { ...item, annotation: { ...(item.annotation || {}), status: 'done' as const, verdict: d.verdict, note: notes[d.runId]?.trim() || null } }
              : item)
            : data.items.filter((item) => item.run_id !== d.runId),
        }
      })
      invalidate(); toast.success('Annotation saved', 'It shows on the run trace.')
    },
    onError: (err: unknown) => toast.error('Could not save annotation', apiErrorMessage(err)),
  })

  const items: QueueItem[] = queue.data?.items || []
  // The backend counts assigned runs as pending and the rest as
  // unassigned, while the list shows both (#532): the headline must
  // be their sum or it reads "0 pending" above 51 waiting rows.
  const assignedCount: number = queue.data?.pending_count ?? 0
  const unassignedCount: number = queue.data?.unassigned_count ?? 0
  const pendingCount = assignedCount + unassignedCount

  return (
    <div className="space-y-6">
      <PageHeader
        title="Review Queue"
        subtitle="Annotate runs, sample live runs for judge scoring, and alert on cost and errors"
        icon={<ClipboardCheckIcon size={20} />}
        workspacePicker
      />

      {isGuest ? (
        <div className="glass-panel p-5 text-sm text-surface-300">
          Sign in to review runs. The guest demo is read only, and online
          evals never spend in the demo workspace.
        </div>
      ) : (
        <>
          <section className="glass-panel p-5 space-y-4" aria-label="Annotation queue">
            <div className="flex items-center justify-between flex-wrap gap-2">
              <h2 className="font-semibold flex items-center gap-2">
                <ClipboardCheckIcon size={16} /> Annotation queue
                <span className="chip text-[11px]" data-testid="pending-count">{pendingCount} awaiting review ({assignedCount} assigned, {unassignedCount} unassigned)</span>
              </h2>
              <label className="text-xs text-surface-400 flex items-center gap-2">
                <input type="checkbox" checked={showDone} onChange={(e) => setShowDone(e.target.checked)} />
                Show annotated
              </label>
            </div>
            {!canWrite && (
              <p className="text-xs text-surface-400">
                Your role can read this queue. Annotating needs a member role.
              </p>
            )}
            {queue.isError ? (
              <ListErrorCard title="Could not load the annotation queue" error={queue.error} onRetry={() => queue.refetch()} />
            ) : queue.isLoading ? (
              <p className="text-sm text-surface-400" aria-busy="true">Loading runs…</p>
            ) : items.length === 0 ? (
              <p className="text-sm text-surface-400">
                No completed runs waiting. Finished agent runs land here for review.
              </p>
            ) : (
              <div className="space-y-3">
                {items.map((item) => (
                  <article key={item.run_id} className="rounded-xl bg-surface-800/50 p-4 space-y-2">
                    <div className="flex items-center gap-2 flex-wrap text-xs text-surface-400">
                      <strong className="text-surface-200 text-sm">{item.agent_name || 'Agent run'}</strong>
                      {item.prompt_label && (
                        <span className="chip text-[10px]">Prompt {item.prompt_label} v{item.prompt_version}</span>
                      )}
                      {item.online_eval?.score != null && (
                        <span className="chip text-[10px]">Judge {item.online_eval.score.toFixed(2)}</span>
                      )}
                      {item.annotation?.status === 'pending' && (
                        <span className="chip text-[10px] text-amber-300">
                          Assigned to {item.annotation.assignee_name || 'a reviewer'}
                        </span>
                      )}
                      {item.annotation?.status === 'done' && (
                        <span className="chip text-[10px]">
                          {item.annotation.verdict === 'up' ? 'Thumbs up' : 'Thumbs down'}
                          {item.annotation.annotated_by_name ? ` by ${item.annotation.annotated_by_name}` : ''}
                        </span>
                      )}
                    </div>
                    <p className="text-sm text-surface-200 break-words">{item.input}</p>
                    <p className="text-sm text-surface-400 break-words whitespace-pre-wrap">{item.output}</p>
                    {item.annotation?.note && (
                      <p className="text-xs text-surface-400">Note: {item.annotation.note}</p>
                    )}
                    {canWrite && item.annotation?.status !== 'done' && (
                      <div className="flex items-center gap-2 flex-wrap pt-1">
                        <select
                          aria-label="Reviewer"
                          className="input-field text-xs py-1.5 w-auto"
                          value={assignees[item.run_id] || currentUser?.id || ''}
                          onChange={(e) => setAssignees({ ...assignees, [item.run_id]: e.target.value })}
                        >
                          {(members.data || []).length === 0 && (
                            <option value={currentUser?.id || ''}>Me</option>
                          )}
                          {(members.data || []).map((m) => (
                            <option key={m.user_id} value={m.user_id}>
                              {m.username || m.email || m.user_id}{m.user_id === currentUser?.id ? ' (me)' : ''}
                            </option>
                          ))}
                        </select>
                        <button type="button" className="btn-secondary text-xs" disabled={assign.isPending}
                          onClick={() => assign.mutate(item)}>
                          Assign
                        </button>
                        <input
                          aria-label="Annotation note"
                          className="input-field text-xs py-1.5 flex-1 min-w-[160px]"
                          placeholder="Why? (optional note)"
                          value={notes[item.run_id] || ''}
                          onChange={(e) => setNotes({ ...notes, [item.run_id]: e.target.value })}
                        />
                        <button type="button" className="btn-secondary text-xs flex items-center gap-1"
                          disabled={annotate.isPending && annotate.variables?.runId === item.run_id}
                          onClick={() => annotate.mutate({ runId: item.run_id, verdict: 'up' })}>
                          <ThumbsUpIcon size={13} /> Good
                        </button>
                        <button type="button" className="btn-secondary text-xs flex items-center gap-1"
                          disabled={annotate.isPending && annotate.variables?.runId === item.run_id}
                          onClick={() => annotate.mutate({ runId: item.run_id, verdict: 'down' })}>
                          <ThumbsDownIcon size={13} /> Bad
                        </button>
                      </div>
                    )}
                  </article>
                ))}
              </div>
            )}
          </section>

          <PairwiseSection wsId={wsId} canWrite={canWrite} />
          <PromptExperimentsSection wsId={wsId} canWrite={canWrite} />
          <ScoreAnalyticsSection wsId={wsId} />
          <OnlineEvalSection wsId={wsId} canAdmin={canAdmin} data={online.data} isError={online.isError} onRetry={() => online.refetch()} />
          <ThreadEvalSection wsId={wsId} />
          <AlertRulesSection wsId={wsId} canAdmin={canAdmin} rules={rules.data || []} isError={rules.isError} onRetry={() => rules.refetch()} />
        </>
      )}
    </div>
  )
}

function OnlineEvalSection({ wsId, canAdmin, data, isError, onRetry }: {
  wsId: string; canAdmin: boolean; data: OnlineEvalData | undefined; isError: boolean; onRetry: () => void
}) {
  const qc = useQueryClient()
  const settings = data?.settings || {}
  const summary = data?.summary || {}
  const [form, setForm] = useState<{ enabled: boolean; thread_enabled: boolean; sample_percent: string; daily_budget_usd: string } | null>(null)
  const values = form || {
    enabled: !!settings.enabled,
    thread_enabled: !!settings.thread_enabled,
    sample_percent: String(settings.sample_percent ?? 10),
    daily_budget_usd: String(settings.daily_budget_usd ?? 1),
  }
  const save = useMutation({
    mutationFn: () => api.put(`/workspaces/${wsId}/quality/online-eval`, {
      enabled: values.enabled,
      thread_enabled: values.thread_enabled,
      sample_percent: Number(values.sample_percent),
      daily_budget_usd: Number(values.daily_budget_usd),
    }).then((r) => r.data),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: keys.qualityOnlineEval(wsId) })
      qc.invalidateQueries({ queryKey: keys.qualitySummary(wsId) })
      toast.success('Online eval settings saved')
    },
    onError: (err: unknown) => toast.error('Could not save online eval settings', apiErrorMessage(err)),
  })
  return (
    <section className="glass-panel p-5 space-y-4" aria-label="Online evals">
      <h2 className="font-semibold flex items-center gap-2"><StarIcon size={16} /> Online evals</h2>
      <p className="text-sm text-surface-400">
        Sample live runs for LLM judge scoring in the background. Scores land on
        the run and the dashboard. Off by default, capped by a daily judge budget.
      </p>
      {isError ? (
        <ListErrorCard title="Could not load online eval settings" onRetry={onRetry} />
      ) : (
        <>
          <div className="flex items-center gap-4 flex-wrap text-sm">
            <span>Scored (7 days): <strong>{summary.scored_count ?? 0}</strong></span>
            <span>Average score: <strong>{summary.average_score != null ? summary.average_score.toFixed(2) : 'none yet'}</strong></span>
            <span>Judge spend today: <strong>${Number(summary.spend_today_usd || 0).toFixed(4)}</strong></span>
          </div>
          {canAdmin ? (
            <div className="flex items-end gap-3 flex-wrap">
              <label className="text-xs text-surface-400 flex items-center gap-2 pb-2">
                <input type="checkbox" checked={values.enabled}
                  onChange={(e) => setForm({ ...values, enabled: e.target.checked })} />
                Enabled
              </label>
              <label className="text-xs text-surface-400 flex items-center gap-2 pb-2">
                <input type="checkbox" checked={values.thread_enabled}
                  onChange={(e) => setForm({ ...values, thread_enabled: e.target.checked })} />
                Score whole chat sessions too
              </label>
              <label className="text-xs text-surface-400">
                Sample percent
                <input type="number" min={0} max={100} className="input-field text-sm mt-1 w-28"
                  value={values.sample_percent}
                  onChange={(e) => setForm({ ...values, sample_percent: e.target.value })} />
              </label>
              <label className="text-xs text-surface-400">
                Daily judge budget (USD)
                <input type="number" min={0} step="0.1" className="input-field text-sm mt-1 w-36"
                  value={values.daily_budget_usd}
                  onChange={(e) => setForm({ ...values, daily_budget_usd: e.target.value })} />
              </label>
              <button type="button" className="btn-primary text-sm" disabled={save.isPending}
                onClick={() => save.mutate()}>
                {save.isPending ? 'Saving…' : 'Save'}
              </button>
            </div>
          ) : (
            <p className="text-xs text-surface-400">Changing sampling needs an admin role, since it spends judge budget.</p>
          )}
          {(summary.recent || []).length > 0 && (
            <ul className="text-sm space-y-1">
              {(summary.recent || []).slice(0, 5).map((r) => (
                <li key={r.run_id} className="text-surface-300">
                  <strong>{Number(r.score).toFixed(2)}</strong> {r.agent_name || 'Agent'}: {r.reasoning}
                </li>
              ))}
            </ul>
          )}
        </>
      )}
    </section>
  )
}

function AlertRulesSection({ wsId, canAdmin, rules, isError, onRetry }: {
  wsId: string; canAdmin: boolean; rules: AlertRule[]; isError: boolean; onRetry: () => void
}) {
  const qc = useQueryClient()
  const base = `/workspaces/${wsId}/quality/alert-rules`
  const [form, setForm] = useState({ name: '', metric: 'cost_per_day', threshold: '', window_hours: '24', channel: 'slack', webhook_url: '' })
  const invalidate = () => {
    qc.invalidateQueries({ queryKey: keys.qualityAlertRules(wsId) })
    qc.invalidateQueries({ queryKey: keys.qualitySummary(wsId) })
  }
  const create = useMutation({
    mutationFn: () => api.post(base, {
      name: form.name || null, metric: form.metric,
      threshold: Number(form.threshold), window_hours: Number(form.window_hours),
      channel: form.channel, webhook_url: form.webhook_url || null,
    }).then((r) => r.data),
    onSuccess: (created) => {
      if (created?.id) upsertInListCache<AlertRule>(qc, keys.qualityAlertRules(wsId), created)
      invalidate(); setForm({ ...form, name: '', threshold: '', webhook_url: '' }); toast.success('Alert rule created')
    },
    onError: (err: unknown) => toast.error('Could not create alert rule', apiErrorMessage(err)),
  })
  const test = useMutation({
    mutationFn: (id: string) => api.post(`${base}/${id}/test`).then((r) => r.data),
    onSuccess: () => toast.success('Test alert sent'),
    onError: (err: unknown) => toast.error('Test alert failed', apiErrorMessage(err)),
  })
  const toggle = useMutation({
    mutationFn: (rule: AlertRule) => api.patch(`${base}/${rule.id}`, { enabled: !rule.enabled }).then((r) => r.data),
    // Optimistic (#537): Disable used to leave the rule reading On
    // with no feedback until a refetch landed. Flip the cached row
    // at once, roll it back if the server refuses.
    onMutate: async (rule) => {
      await qc.cancelQueries({ queryKey: keys.qualityAlertRules(wsId) })
      const previous = qc.getQueryData<AlertRule[]>(keys.qualityAlertRules(wsId))
      patchListCache<AlertRule>(qc, keys.qualityAlertRules(wsId), (rows) =>
        rows.map((row) => (row.id === rule.id ? { ...row, enabled: !rule.enabled } : row)),
      )
      return { previous }
    },
    onSuccess: (_data, rule) => {
      invalidate()
      toast.success(rule.enabled ? 'Alert rule disabled' : 'Alert rule enabled', rule.name)
    },
    onError: (err: unknown, _rule, context) => {
      if (context?.previous) qc.setQueryData(keys.qualityAlertRules(wsId), context.previous)
      toast.error('Could not update alert rule', apiErrorMessage(err))
    },
  })
  const remove = useMutation({
    mutationFn: (id: string) => api.delete(`${base}/${id}`).then((r) => r.data),
    // Optimistic delete (#532): the row leaves at once instead of
    // lingering until the refetch, and comes back on failure.
    onMutate: async (id) => {
      await qc.cancelQueries({ queryKey: keys.qualityAlertRules(wsId) })
      const previous = qc.getQueryData<AlertRule[]>(keys.qualityAlertRules(wsId))
      removeFromListCache<AlertRule>(qc, keys.qualityAlertRules(wsId), (row) => row.id === id)
      return { previous }
    },
    onSuccess: () => { invalidate(); toast.success('Alert rule deleted') },
    onError: (err: unknown, _id, context) => {
      if (context?.previous) qc.setQueryData(keys.qualityAlertRules(wsId), context.previous)
      toast.error('Could not delete alert rule', apiErrorMessage(err))
    },
  })
  const metricLabel: Record<string, string> = {
    cost_per_day: 'Cost per day (USD)', error_rate: 'Error rate (%)', failed_runs: 'Failed runs',
  }
  return (
    <section className="glass-panel p-5 space-y-4" aria-label="Alert rules">
      <h2 className="font-semibold flex items-center gap-2"><BellIcon size={16} /> Alert rules</h2>
      <p className="text-sm text-surface-400">
        Notify Slack (the workspace Slack Notify tool) or a webhook when a
        threshold crosses. One incident sends one alert per day.
      </p>
      {isError ? (
        <ListErrorCard title="Could not load alert rules" onRetry={onRetry} />
      ) : rules.length === 0 ? (
        <p className="text-sm text-surface-400">No alert rules yet.</p>
      ) : (
        <div className="space-y-2">
          {rules.map((rule) => (
            <div key={rule.id} className="flex items-center gap-3 flex-wrap rounded-xl bg-surface-800/50 px-4 py-3 text-sm">
              <strong>{rule.name}</strong>
              <span className="text-surface-400">
                {metricLabel[rule.metric] || rule.metric} at or above {rule.threshold}, window {rule.window_hours}h, via {rule.channel}
                {rule.webhook_hint ? ` (${rule.webhook_hint})` : ''}
              </span>
              <span className="chip text-[10px]">{rule.enabled ? 'On' : 'Off'}</span>
              {rule.last_fired_at && <span className="text-xs text-surface-500">Last fired {new Date(rule.last_fired_at).toLocaleString()}</span>}
              {rule.last_error && <span className="text-xs text-red-400">{rule.last_error}</span>}
              {canAdmin && (
                <span className="flex items-center gap-2 ml-auto">
                  <button type="button" className="btn-secondary text-xs" disabled={test.isPending}
                    onClick={() => test.mutate(rule.id)}>Send test alert</button>
                  <button type="button" className="btn-secondary text-xs" disabled={toggle.isPending} onClick={() => toggle.mutate(rule)}>
                    {rule.enabled ? 'Disable' : 'Enable'}
                  </button>
                  <button type="button" className="btn-secondary text-xs text-red-400" aria-label={`Delete ${rule.name}`}
                    onClick={() => remove.mutate(rule.id)}><Trash2Icon size={13} /></button>
                </span>
              )}
            </div>
          ))}
        </div>
      )}
      {canAdmin ? (
        <div className="flex items-end gap-3 flex-wrap">
          <label className="text-xs text-surface-400">Name
            <input className="input-field text-sm mt-1 w-44" value={form.name} placeholder="Daily cost"
              onChange={(e) => setForm({ ...form, name: e.target.value })} />
          </label>
          <label className="text-xs text-surface-400">Metric
            <select className="input-field text-sm mt-1 w-auto" value={form.metric}
              onChange={(e) => setForm({ ...form, metric: e.target.value })}>
              <option value="cost_per_day">Cost per day (USD)</option>
              <option value="error_rate">Error rate (%)</option>
              <option value="failed_runs">Failed runs</option>
            </select>
          </label>
          <label className="text-xs text-surface-400">Threshold
            <input type="number" min={0} step="any" className="input-field text-sm mt-1 w-28" value={form.threshold}
              onChange={(e) => setForm({ ...form, threshold: e.target.value })} />
          </label>
          <label className="text-xs text-surface-400">Window (hours)
            <input type="number" min={1} max={720} className="input-field text-sm mt-1 w-24" value={form.window_hours}
              onChange={(e) => setForm({ ...form, window_hours: e.target.value })} />
          </label>
          <label className="text-xs text-surface-400">Channel
            <select className="input-field text-sm mt-1 w-auto" value={form.channel}
              onChange={(e) => setForm({ ...form, channel: e.target.value })}>
              <option value="slack">Slack Notify tool</option>
              <option value="webhook">Webhook URL</option>
            </select>
          </label>
          {form.channel === 'webhook' && (
            <label className="text-xs text-surface-400">Webhook URL
              <input className="input-field text-sm mt-1 w-64" value={form.webhook_url}
                placeholder="https://hooks.example.com/..."
                onChange={(e) => setForm({ ...form, webhook_url: e.target.value })} />
            </label>
          )}
          <button type="button" className="btn-primary text-sm" disabled={create.isPending || !form.threshold}
            onClick={() => create.mutate()}>
            Add rule
          </button>
        </div>
      ) : (
        <p className="text-xs text-surface-400">Alert rules need an admin role to change.</p>
      )}
    </section>
  )
}

/**
 * Batch 16 (#539) sections: pairwise review, prompt experiments,
 * score analytics, thread evals. Same gates as the server: Member+
 * writes, guests never see a spending form.
 */

function PairwiseSection({ wsId, canWrite }: { wsId: string; canWrite: boolean }) {
  const qc = useQueryClient()
  const [notes, setNotes] = useState<Record<string, string>>({})
  const query = useQuery({
    queryKey: keys.qualityPairwise(wsId),
    queryFn: () => api.get<PairwiseData>(`/workspaces/${wsId}/quality/pairwise`).then((r) => r.data),
    enabled: !!wsId,
  })
  const pick = useMutation({
    mutationFn: (d: { left: string; right: string; winner: 'left' | 'right' | 'tie' }) =>
      api.post(`/workspaces/${wsId}/quality/pairwise`, {
        left_run_id: d.left, right_run_id: d.right, winner: d.winner,
        note: notes[`${d.left}:${d.right}`]?.trim() || null,
      }).then((r) => r.data),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: keys.qualityPairwise(wsId) })
      qc.invalidateQueries({ queryKey: keys.qualityScoreAnalytics(wsId) })
      toast.success('Preference saved')
    },
    onError: (err: unknown) => toast.error('Could not save preference', apiErrorMessage(err)),
  })
  const pairs = query.data?.pairs || []
  const preferences = query.data?.preferences || []
  return (
    <section className="glass-panel p-5 space-y-4" aria-label="Pairwise review">
      <h2 className="font-semibold flex items-center gap-2">
        <ClipboardCheckIcon size={16} /> Pairwise review
        <span className="chip text-[11px]">{pairs.length} pairs waiting</span>
      </h2>
      <p className="text-sm text-surface-400">
        Two runs of the same agent side by side. Pick the better answer, or call
        it a tie. Preferences feed score analytics below.
      </p>
      {query.isError ? (
        <ListErrorCard title="Could not load pairwise pairs" onRetry={() => query.refetch()} />
      ) : pairs.length === 0 ? (
        <p className="text-sm text-surface-400">
          No pairs waiting. An agent needs two completed runs before a pair forms.
        </p>
      ) : (
        pairs.slice(0, 5).map((pair) => {
          const pairKey = `${pair.left.run_id}:${pair.right.run_id}`
          return (
            <article key={pairKey} className="rounded-xl bg-surface-800/50 p-4 space-y-3">
              <strong className="text-sm">{pair.agent_name || 'Agent'}</strong>
              <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
                {(['left', 'right'] as const).map((side) => (
                  <div key={side} className="rounded-lg bg-surface-900/40 p-3 space-y-2">
                    <p className="text-xs text-surface-400 break-words">{pair[side].input}</p>
                    <p className="text-sm text-surface-200 break-words whitespace-pre-wrap">{pair[side].output}</p>
                    {canWrite && (
                      <button type="button" className="btn-secondary text-xs" disabled={pick.isPending}
                        onClick={() => pick.mutate({ left: pair.left.run_id, right: pair.right.run_id, winner: side })}>
                        This one is better
                      </button>
                    )}
                  </div>
                ))}
              </div>
              {canWrite && (
                <div className="flex items-center gap-2 flex-wrap">
                  <input aria-label="Pairwise note" className="input-field text-xs py-1.5 flex-1 min-w-[160px]"
                    placeholder="Why? (optional note)" value={notes[pairKey] || ''}
                    onChange={(e) => setNotes({ ...notes, [pairKey]: e.target.value })} />
                  <button type="button" className="btn-secondary text-xs" disabled={pick.isPending}
                    onClick={() => pick.mutate({ left: pair.left.run_id, right: pair.right.run_id, winner: 'tie' })}>
                    Tie
                  </button>
                </div>
              )}
            </article>
          )
        })
      )}
      {preferences.length > 0 && (
        <ul className="text-sm space-y-1">
          {preferences.slice(0, 5).map((pref) => (
            <li key={pref.id} className="text-surface-300">
              <strong>{pref.agent_name || 'Agent'}</strong>: {pref.winner === 'tie' ? 'tie' : `${pref.winner} won`}
              {pref.note ? ` - ${pref.note}` : ''}
              {pref.reviewed_by_name ? ` (by ${pref.reviewed_by_name})` : ''}
            </li>
          ))}
        </ul>
      )}
    </section>
  )
}

function PromptExperimentsSection({ wsId, canWrite }: { wsId: string; canWrite: boolean }) {
  const qc = useQueryClient()
  const [promptId, setPromptId] = useState('')
  const [agentId, setAgentId] = useState('')
  const [suiteId, setSuiteId] = useState('')
  const experiments = useQuery({
    queryKey: keys.qualityPromptExperiments(wsId),
    queryFn: () => api.get<PromptExperiment[]>(`/workspaces/${wsId}/quality/prompt-experiments`).then((r) => r.data),
    enabled: !!wsId,
  })
  const prompts = useQuery({
    queryKey: keys.prompts(wsId),
    queryFn: () => api.get(`/workspaces/${wsId}/prompts`).then((r) => r.data),
    enabled: !!wsId && canWrite,
  })
  const agents = useQuery({
    queryKey: keys.agents(wsId),
    queryFn: () => api.get(`/workspaces/${wsId}/agents/`).then((r) => r.data),
    enabled: !!wsId && canWrite,
  })
  const suites = useQuery({
    queryKey: keys.evalSuites(wsId),
    queryFn: () => api.get(`/workspaces/${wsId}/evaluations/suites`).then((r) => r.data),
    enabled: !!wsId && canWrite,
  })
  const run = useMutation({
    mutationFn: () => api.post(`/workspaces/${wsId}/quality/prompt-experiments`, {
      prompt_id: promptId, agent_id: agentId, suite_id: suiteId,
    }).then((r) => r.data),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: keys.qualityPromptExperiments(wsId) })
      toast.success('Experiment finished', 'Staging and production compared below.')
    },
    onError: (err: unknown) => toast.error('Experiment failed', apiErrorMessage(err)),
  })
  const promote = useMutation({
    mutationFn: (exp: PromptExperiment) => api.post(`/prompts/${exp.prompt_id}/labels`, {
      label: 'production', version: exp.arms?.staging?.prompt_version,
    }).then((r) => r.data),
    onSuccess: () => toast.success('Staging promoted to production'),
    onError: (err: unknown) => toast.error('Could not promote', apiErrorMessage(err)),
  })
  type PromptRow = { id: string; name: string; labels?: { staging?: number; production?: number } }
  type NamedRow = { id: string; name: string; test_cases?: unknown[] }
  const promptList: PromptRow[] = Array.isArray(prompts.data) ? prompts.data : []
  const agentList: NamedRow[] = Array.isArray(agents.data) ? agents.data : []
  const suiteList: NamedRow[] = Array.isArray(suites.data) ? suites.data : []
  const rows = Array.isArray(experiments.data) ? experiments.data : []
  return (
    <section className="glass-panel p-5 space-y-4" aria-label="Prompt experiments">
      <h2 className="font-semibold flex items-center gap-2"><StarIcon size={16} /> Prompt experiments</h2>
      <p className="text-sm text-surface-400">
        Run the staging and production label over one dataset through one agent,
        compare pass rate and cost, then promote only if staging earns it.
        Both arms spend real model budget.
      </p>
      {canWrite ? (
        <div className="flex items-end gap-3 flex-wrap">
          <label className="text-xs text-surface-400">Prompt
            <select aria-label="Experiment prompt" className="input-field text-sm mt-1 w-48" value={promptId}
              onChange={(e) => setPromptId(e.target.value)}>
              <option value="">Pick a prompt</option>
              {promptList.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.name}{p.labels?.staging ? ` (staging v${p.labels.staging}` : ' (no staging'}
                  {p.labels?.production ? `, production v${p.labels.production})` : ', no production)'}
                </option>
              ))}
            </select>
          </label>
          <label className="text-xs text-surface-400">Agent
            <select aria-label="Experiment agent" className="input-field text-sm mt-1 w-44" value={agentId}
              onChange={(e) => setAgentId(e.target.value)}>
              <option value="">Pick an agent</option>
              {agentList.map((a) => <option key={a.id} value={a.id}>{a.name}</option>)}
            </select>
          </label>
          <label className="text-xs text-surface-400">Dataset (eval suite)
            <select aria-label="Experiment suite" className="input-field text-sm mt-1 w-48" value={suiteId}
              onChange={(e) => setSuiteId(e.target.value)}>
              <option value="">Pick a suite</option>
              {suiteList.map((s) => (
                <option key={s.id} value={s.id}>{s.name} ({s.test_cases?.length || 0} cases)</option>
              ))}
            </select>
          </label>
          <button type="button" className="btn-primary text-sm"
            disabled={run.isPending || !promptId || !agentId || !suiteId}
            onClick={() => run.mutate()}>
            {run.isPending ? 'Running both arms…' : 'Run experiment'}
          </button>
        </div>
      ) : (
        <p className="text-xs text-surface-400">Running an experiment needs a member role, since it spends model budget.</p>
      )}
      {rows.length === 0 ? (
        <p className="text-sm text-surface-400">No experiments yet.</p>
      ) : (
        <div className="space-y-3">
          {rows.slice(0, 5).map((exp) => (
            <article key={exp.id} className="rounded-xl bg-surface-800/50 p-4 space-y-2">
              <div className="flex items-center gap-2 flex-wrap text-sm">
                <strong>{exp.prompt_name || 'Prompt'}</strong>
                <span className="text-surface-400">
                  on {exp.suite_name || 'suite'} via {exp.agent_name || 'agent'}
                </span>
                {exp.pass_rate_delta != null && (
                  <span className="chip text-[11px]">
                    Staging {exp.pass_rate_delta >= 0 ? '+' : ''}{exp.pass_rate_delta} pass rate points
                  </span>
                )}
              </div>
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 text-sm">
                {(['production', 'staging'] as const).map((label) => {
                  const arm = exp.arms?.[label]
                  return (
                    <div key={label} className="rounded-lg bg-surface-900/40 p-3">
                      <p className="font-medium capitalize">{label} v{arm?.prompt_version ?? '-'}</p>
                      <p className="text-surface-400">
                        Pass rate {arm?.pass_rate ?? '-'}% ({arm?.passed ?? 0}/{arm?.total ?? 0}),
                        avg score {arm?.avg_score ?? '-'}, cost ${Number(arm?.total_cost_usd || 0).toFixed(4)}
                      </p>
                    </div>
                  )
                })}
              </div>
              {canWrite && exp.arms?.staging?.prompt_version && (
                <button type="button" className="btn-secondary text-xs" disabled={promote.isPending}
                  onClick={() => promote.mutate(exp)}>
                  Promote staging v{exp.arms.staging.prompt_version} to production
                </button>
              )}
            </article>
          ))}
        </div>
      )}
    </section>
  )
}

function ScoreAnalyticsSection({ wsId }: { wsId: string }) {
  const query = useQuery({
    queryKey: keys.qualityScoreAnalytics(wsId),
    queryFn: () => api.get<ScoreAnalyticsData>(
      `/workspaces/${wsId}/quality/score-analytics`, { params: { days: 30 } },
    ).then((r) => r.data),
    enabled: !!wsId,
  })
  const agents = query.data?.agents || []
  return (
    <section className="glass-panel p-5 space-y-4" aria-label="Score analytics">
      <h2 className="font-semibold flex items-center gap-2"><StarIcon size={16} /> Score analytics</h2>
      <p className="text-sm text-surface-400">
        Annotation and judge trends per agent, last {query.data?.days ?? 30} days.
      </p>
      {query.isError ? (
        <ListErrorCard title="Could not load score analytics" onRetry={() => query.refetch()} />
      ) : agents.length === 0 ? (
        <p className="text-sm text-surface-400">
          No scores yet. Annotate runs or enable online evals and trends land here.
        </p>
      ) : (
        <div className="space-y-3">
          {agents.map((agent) => (
            <article key={agent.agent_id} className="rounded-xl bg-surface-800/50 p-4 space-y-2">
              <strong className="text-sm">{agent.agent_name || 'Agent'}</strong>
              <div className="flex items-center gap-4 flex-wrap text-sm text-surface-300">
                <span>
                  Annotations: {agent.annotations_up} up, {agent.annotations_down} down
                  {agent.annotation_positive_rate != null
                    ? ` (${Math.round(agent.annotation_positive_rate * 100)}% positive)` : ''}
                </span>
                <span>Judge: {agent.judge_average != null ? agent.judge_average.toFixed(2) : 'none'} ({agent.judge_count} scored)</span>
                <span>Threads: {agent.thread_average != null ? agent.thread_average.toFixed(2) : 'none'} ({agent.thread_count})</span>
                <span>Pairwise: {agent.pairwise_wins} wins, {agent.pairwise_losses} losses, {agent.pairwise_ties} ties</span>
              </div>
              {(agent.series || []).length > 0 && (
                <ul className="text-xs text-surface-400 space-y-0.5">
                  {(agent.series || []).slice(-7).map((day) => (
                    <li key={day.date}>
                      {day.date}: {day.annotations_up} up, {day.annotations_down} down
                      {day.judge_average != null ? `, judge ${day.judge_average.toFixed(2)} over ${day.judge_count}` : ''}
                    </li>
                  ))}
                </ul>
              )}
            </article>
          ))}
        </div>
      )}
    </section>
  )
}

function ThreadEvalSection({ wsId }: { wsId: string }) {
  const query = useQuery({
    queryKey: keys.qualityThreadEvals(wsId),
    queryFn: () => api.get<ThreadEvalData>(`/workspaces/${wsId}/quality/thread-evals`).then((r) => r.data),
    enabled: !!wsId,
  })
  const items = query.data?.items || []
  return (
    <section className="glass-panel p-5 space-y-4" aria-label="Thread evals">
      <h2 className="font-semibold flex items-center gap-2"><StarIcon size={16} /> Thread evals</h2>
      <p className="text-sm text-surface-400">
        Whole chat sessions judged as one conversation: runs that share a
        session, sampled like online evals under the same daily budget.
        Turn it on with Score whole chat sessions in Online evals above.
      </p>
      {query.isError ? (
        <ListErrorCard title="Could not load thread evals" onRetry={() => query.refetch()} />
      ) : items.length === 0 ? (
        <p className="text-sm text-surface-400">No scored sessions yet.</p>
      ) : (
        <>
          <p className="text-sm">
            Scored sessions: <strong>{query.data?.scored_count ?? items.length}</strong>
            {query.data?.average_score != null && (
              <> · average <strong>{query.data.average_score.toFixed(2)}</strong></>
            )}
          </p>
          <ul className="text-sm space-y-1">
            {items.slice(0, 5).map((item) => (
              <li key={item.session_id} className="text-surface-300">
                <strong>{Number(item.score).toFixed(2)}</strong>{' '}
                {item.agent_name || 'Agent'} session, {item.run_count ?? '-'} turns: {item.reasoning}
              </li>
            ))}
          </ul>
        </>
      )}
    </section>
  )
}
