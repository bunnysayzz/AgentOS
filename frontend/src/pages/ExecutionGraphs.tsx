import { formatDurationMs } from '@/utils/duration'
import { useEffect, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { ArrowLeftIcon, RouteIcon } from '@/components/Icons'
import api from '@/services/api'
import { useWorkspaceId } from '@/hooks/useWorkspaceId'
import RequireWorkspace from '@/components/RequireWorkspace'
import EmptyState from '@/components/EmptyState'
import PageHeader from '@/components/PageHeader'
import ExecutionGraphView from '@/components/ExecutionGraphView'
import { cn } from '@/utils/cn'
import type { ExecutionGraph, ExecutionTrace } from '@/types/api'
import { keys } from '@/api/keys'
import { formatCostUsd } from '../utils/cost'

const EXECUTION_STATUS_COLORS: Record<string, string> = {
  completed: 'text-emerald-400 bg-emerald-500/10 border-emerald-500/20',
  failed: 'text-red-400 bg-red-500/10 border-red-500/20',
  running: 'text-blue-400 bg-blue-500/10 border-blue-500/20',
  pending: 'text-amber-400 bg-amber-500/10 border-amber-500/20',
  paused: 'text-surface-400 bg-surface-800 border-surface-700/30',
  awaiting_approval: 'text-primary-400 bg-primary-500/10 border-primary-500/20',
}

const KIND_LABELS: Record<string, string> = {
  workflow: 'Workflow',
  agent: 'Agent',
  team: 'Team',
  orchestrator: 'Orchestrator',
}

interface RecentExecution {
  id: string
  kind: 'workflow' | 'agent' | 'team' | 'orchestrator'
  status: string
  name?: string | null
  workflow_id?: string | null
  workflow_name?: string | null
  agent_name?: string | null
  created_at: string
  duration_ms?: number | null
}

function fmtDuration(ms?: number | null) {
  if (ms == null) return null
  return formatDurationMs(ms)
}

export default function ExecutionGraphs() {
  const wsId = useWorkspaceId()
  return (
    <RequireWorkspace title="Execution Graphs" description="Select a workspace to view graphs" wsId={wsId}>
      {(wsId) => <ExecutionGraphsContent wsId={wsId} />}
    </RequireWorkspace>
  )
}

function ExecutionGraphsContent({ wsId }: { wsId: string }) {
  const [searchParams, setSearchParams] = useSearchParams()
  const [executionId, setExecutionId] = useState('')
  const [loadedExec, setLoadedExec] = useState(() => searchParams.get('execution') || '')

  // Deep links: /graphs?execution=<id> auto-loads that run and keeps the URL shareable.
  useEffect(() => {
    const fromUrl = searchParams.get('execution')
    if (fromUrl && fromUrl !== loadedExec) {
      setLoadedExec(fromUrl)
      setExecutionId(fromUrl)
    }
  }, [searchParams, loadedExec])

  const loadExec = (id: string) => {
    if (!id.trim()) return
    setLoadedExec(id.trim())
    setExecutionId(id.trim())
    setSearchParams({ execution: id.trim() }, { replace: true })
  }

  const { data: recent = [], isLoading: recentLoading, isError: recentError, refetch: refetchRecent } = useQuery({
    queryKey: keys.recentExecutions(wsId),
    queryFn: () => api.get<RecentExecution[]>(`/workspaces/${wsId}/executions`, { params: { page_size: 50 } }).then((r) => r.data),
    enabled: !!wsId,
  })

  const { data: graph, isLoading, isError: graphError } = useQuery({
    queryKey: keys.executionGraph(wsId, loadedExec),
    queryFn: () => api.get<ExecutionGraph>(`/workspaces/${wsId}/executions/${loadedExec}/graph`).then((r) => r.data),
    enabled: !!wsId && !!loadedExec,
  })

  // One trace for the loaded run: ledger, graph, runs and telemetry
  // joined by the backend, with the totals from each source so a
  // mismatch is visible on this page instead of hidden across pages.
  const { data: trace } = useQuery({
    queryKey: keys.executionTrace(wsId, loadedExec),
    queryFn: () => api.get<ExecutionTrace>(`/workspaces/${wsId}/executions/${loadedExec}/trace`).then((r) => r.data),
    enabled: !!wsId && !!loadedExec,
  })

  // The loaded execution's source workflow, for the back link below.
  const loadedExecution = loadedExec ? recent.find((ex) => ex.id === loadedExec) : undefined

  return (
    <div className="space-y-6">
      <PageHeader title="Execution Graphs" subtitle="Node-level execution tracing for workflow, agent, team and orchestrator runs" />

      {/* Back to the workflow this execution came from: the execution
          row carries its workflow_id. Shown once an execution is
          loaded; with nothing loaded there is no source to go back to. */}
      {loadedExecution?.workflow_id && (
        <Link
          to={`/workspaces/${wsId}/workflows/${loadedExecution.workflow_id}`}
          className="inline-flex items-center gap-1.5 text-sm text-surface-400 hover:text-surface-200 transition-colors"
        >
          <ArrowLeftIcon size={14} />
          Back to workflow
        </Link>
      )}

      {/* Recent executions picker - the list the page was missing. */}
      <div className="glass-panel p-5">
        <p className="microlabel mb-3">Recent executions{recent.length > 0 ? ` (${recent.length} most recent ${recent.length === 1 ? 'run' : 'runs'} across workflows, agents, teams and orchestrators)` : ''}</p>
        {recentLoading && <p className="text-sm text-surface-500">Loading recent runs…</p>}
        {recentError && (
          <p className="text-sm text-surface-500">
            Could not load recent runs.{' '}
            <button onClick={() => refetchRecent()} className="text-primary-400 hover:underline">Retry</button>
          </p>
        )}
        {!recentLoading && !recentError && recent.length === 0 && (
          <p className="text-sm text-surface-500">No executions or runs yet in this workspace. Run an agent, team, orchestrator, or workflow, then pick it here. This list and Telemetry read the same runs.</p>
        )}
        {!recentLoading && recent.length > 0 && (
          <ul className="divide-y divide-surface-700/30">
            {recent.map((ex) => (
              <li key={ex.id}>
                <button
                  onClick={() => loadExec(ex.id)}
                  className={cn(
                    'w-full flex flex-wrap items-center gap-2 sm:gap-3 py-2.5 text-left rounded-lg px-2 -mx-2 transition-colors',
                    loadedExec === ex.id ? 'bg-primary-500/10' : 'hover:bg-surface-800/60',
                  )}
                >
                  <span className={cn('chip', EXECUTION_STATUS_COLORS[ex.status] || 'text-surface-400')}>{ex.status}</span>
                  <span className="chip text-surface-400">{KIND_LABELS[ex.kind] || ex.kind}</span>
                  <span className="font-medium text-surface-100 truncate" title={ex.name || ex.workflow_name || KIND_LABELS[ex.kind] || 'Run'}>{ex.name || ex.workflow_name || KIND_LABELS[ex.kind] || 'Run'}</span>
                  <span className="text-xs text-surface-500 font-mono truncate">{ex.id.slice(0, 8)}</span>
                  <span className="text-xs text-surface-500 ml-auto">
                    {new Date(ex.created_at).toLocaleString()}
                    {fmtDuration(ex.duration_ms) ? ` · ${fmtDuration(ex.duration_ms)}` : ''}
                  </span>
                </button>
              </li>
            ))}
          </ul>
        )}
      </div>

      <div className="flex gap-2">
        <input type="text" placeholder="Or paste an execution or run ID…" value={executionId} onChange={(e) => setExecutionId(e.target.value)} onKeyDown={(e) => { if (e.key === 'Enter') loadExec(executionId) }} className="input-field flex-1" />
        <button onClick={() => loadExec(executionId)} disabled={!executionId.trim()} className={executionId.trim() ? "btn-primary" : "btn-secondary opacity-60 cursor-not-allowed"}>Load graph</button>
      </div>

      {isLoading && <div className="glass-panel p-12 text-center"><div className="w-8 h-8 border-2 border-primary-500/30 border-t-primary-500 rounded-full animate-spin mx-auto" /></div>}

      {graph && !isLoading && <ExecutionGraphView graph={graph} />}

      {trace && (
        <div className="glass-panel p-5">
          <p className="microlabel mb-3">Trace: one run, every record</p>
          <div className="flex flex-wrap gap-2 items-center text-sm">
            <span className={cn('chip', trace.totals.totals_agree ? 'text-emerald-400 bg-emerald-500/10 border-emerald-500/20' : 'text-amber-400 bg-amber-500/10 border-amber-500/20')}>
              {trace.totals.totals_agree ? 'Totals agree' : 'Totals differ, see below'}
            </span>
            <span className="text-surface-300">{trace.totals.tokens} {trace.totals.tokens === 1 ? 'token' : 'tokens'} · {formatCostUsd(trace.totals.cost_usd)}</span>
            <span className="text-surface-500">ledger {formatCostUsd(trace.totals.ledger_cost_usd)} · graph {formatCostUsd(trace.totals.graph_cost_usd)} · runs {formatCostUsd(trace.totals.run_cost_usd)}</span>
            {(trace.totals.excluded_error_calls ?? 0) > 0 && (
              <span className="text-surface-500">
                {trace.totals.excluded_error_calls} failed call{(trace.totals.excluded_error_calls ?? 0) === 1 ? '' : 's'}
                {' '}({trace.totals.excluded_error_tokens ?? 0} tokens) excluded from spend totals.
              </span>
            )}
          </div>
          <div className="mt-3 grid sm:grid-cols-3 gap-2 text-sm">
            <div className="rounded-lg border border-surface-700/30 p-3">
              <p className="text-surface-500 text-xs">LLM calls</p>
              <p className="text-surface-100">{trace.llm_calls.length} {trace.llm_calls.length === 1 ? 'call' : 'calls'}</p>
              {trace.llm_calls.map((c) => (
                <p key={c.id} className="text-xs text-surface-400 truncate" title={`${c.model_name} · ${c.total_tokens} tokens · ${formatCostUsd(c.cost_usd)}${c.is_error ? ' · failed, not counted in totals' : ''}${c.cost_known === false ? ' · cost unknown' : ''}`}>
                  {c.model_name} · {c.total_tokens} tokens · {formatCostUsd(c.cost_usd)}
                  {c.is_error ? ' · failed, not counted in totals' : ''}
                  {c.cost_known === false ? ' · cost unknown' : ''}
                </p>
              ))}
            </div>
            <div className="rounded-lg border border-surface-700/30 p-3">
              <p className="text-surface-500 text-xs">Runs and tool steps</p>
              <p className="text-surface-100">{trace.runs.length} {trace.runs.length === 1 ? 'run' : 'runs'} · {trace.steps.filter((s) => s.kind === 'tool').length} tool {trace.steps.filter((s) => s.kind === 'tool').length === 1 ? 'step' : 'steps'}</p>
              {trace.steps.filter((s) => s.kind === 'tool').map((s, i) => (
                <p key={i} className="text-xs text-surface-400 truncate" title={`${s.tool_name || s.name} · ${s.status}`}>
                  {s.tool_name || s.name} {s.tool_version != null ? `(v${s.tool_version})` : ''} · {s.status}
                </p>
              ))}
            </div>
            <div className="rounded-lg border border-surface-700/30 p-3">
              <p className="text-surface-500 text-xs">Telemetry events</p>
              <p className="text-surface-100">{trace.telemetry_events.length} {trace.telemetry_events.length === 1 ? 'event' : 'events'}</p>
              {trace.telemetry_events.map((e) => (
                <p key={e.id} className="text-xs text-surface-400 truncate" title={e.event_name}>{e.event_name}</p>
              ))}
            </div>
          </div>
        </div>
      )}

      {loadedExec && !graph && !isLoading && (
        <EmptyState
          icon={<RouteIcon size={24} />}
          title={graphError ? 'Could not load that graph' : 'No graph data'}
          description={graphError ? 'That ID may not match an execution in this workspace, or the server did not answer. Check the ID and try again.' : 'This execution may not have any traced nodes yet, or the ID does not match an execution in this workspace.'}
        />
      )}
    </div>
  )
}
