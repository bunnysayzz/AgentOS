import { useEffect, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { GitBranchIcon } from '@/components/Icons'
import api from '@/services/api'
import { useWorkspaceId } from '@/hooks/useWorkspaceId'
import RequireWorkspace from '@/components/RequireWorkspace'
import EmptyState from '@/components/EmptyState'
import PageHeader from '@/components/PageHeader'
import ExecutionGraphView from '@/components/ExecutionGraphView'
import { cn } from '@/utils/cn'
import type { ExecutionGraph, WorkflowExecution } from '@/types/api'

const EXECUTION_STATUS_COLORS: Record<string, string> = {
  completed: 'text-emerald-400 bg-emerald-500/10 border-emerald-500/20',
  failed: 'text-red-400 bg-red-500/10 border-red-500/20',
  running: 'text-blue-400 bg-blue-500/10 border-blue-500/20',
  pending: 'text-amber-400 bg-amber-500/10 border-amber-500/20',
  paused: 'text-surface-400 bg-surface-800 border-surface-700/30',
  awaiting_approval: 'text-primary-400 bg-primary-500/10 border-primary-500/20',
}

interface RecentExecution extends WorkflowExecution {
  workflow_name?: string | null
}

function fmtDuration(ms?: number | null) {
  if (ms == null) return null
  if (ms < 1000) return `${ms}ms`
  return `${(ms / 1000).toFixed(1)}s`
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

  const { data: recent = [], isLoading: recentLoading } = useQuery({
    queryKey: ['recent-executions', wsId],
    queryFn: () => api.get<RecentExecution[]>(`/workspaces/${wsId}/executions`).then((r) => r.data),
    enabled: !!wsId,
  })

  const { data: graph, isLoading } = useQuery({
    queryKey: ['execution-graph', wsId, loadedExec],
    queryFn: () => api.get<ExecutionGraph>(`/workspaces/${wsId}/executions/${loadedExec}/graph`).then((r) => r.data),
    enabled: !!wsId && !!loadedExec,
  })

  return (
    <div className="space-y-6">
      <PageHeader title="Execution Graphs" subtitle="Node-level execution tracing" workspacePicker />

      {/* Recent executions picker - the list the page was missing. */}
      <div className="glass-panel p-5">
        <p className="microlabel mb-3">Recent executions</p>
        {recentLoading && <p className="text-sm text-surface-500">Loading recent runs…</p>}
        {!recentLoading && recent.length === 0 && (
          <p className="text-sm text-surface-500">No executions yet in this workspace. Run a workflow, then pick it here.</p>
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
                  <span className="font-medium text-surface-100 truncate">{ex.workflow_name || 'Workflow'}</span>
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
        <input type="text" placeholder="Or paste an execution ID…" value={executionId} onChange={(e) => setExecutionId(e.target.value)} onKeyDown={(e) => { if (e.key === 'Enter') loadExec(executionId) }} className="input-field flex-1" />
        <button onClick={() => loadExec(executionId)} disabled={!executionId.trim()} className="btn-primary">Load Graph</button>
      </div>

      {isLoading && <div className="glass-panel p-12 text-center"><div className="w-8 h-8 border-2 border-primary-500/30 border-t-primary-500 rounded-full animate-spin mx-auto" /></div>}

      {graph && !isLoading && <ExecutionGraphView graph={graph} />}

      {loadedExec && !graph && !isLoading && (
        <EmptyState
          icon={<GitBranchIcon size={24} />}
          title="No graph data"
          description="This execution may not have any traced nodes yet, or the ID doesn't match an execution in this workspace."
        />
      )}
    </div>
  )
}
