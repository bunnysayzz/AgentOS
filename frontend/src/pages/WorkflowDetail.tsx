import { useState } from 'react'
import { Link, useNavigate, useParams, useSearchParams } from 'react-router-dom'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import {
  ActivityIcon, AlertTriangleIcon, ArrowLeftIcon, CheckIcon, ChevronRightIcon,
  EyeIcon, PauseIcon, PlayIcon, RefreshCwIcon, StopIcon, WorkflowIcon,
} from '@/components/Icons'
import api from '@/services/api'
import { useWorkspaceId } from '@/hooks/useWorkspaceId'
import RequireWorkspace from '@/components/RequireWorkspace'
import PageHeader from '@/components/PageHeader'
import EmptyState from '@/components/EmptyState'
import TabBar, { type TabItem } from '@/components/TabBar'
import { SkeletonCard } from '@/components/Skeleton'
import ExecutionGraphView from '@/components/ExecutionGraphView'
import WorkflowStepsEditor, { dagToSteps, stepsToDag, type WorkflowStep } from '@/components/WorkflowStepsEditor'
import { useWorkspaceRole } from '@/hooks/useWorkspaceRole'
import { toast } from '@/components/Toast'
import { cn } from '@/utils/cn'
import { apiErrorMessage, type ExecutionGraph, type WorkflowExecution } from '@/types/api'

export interface WF {
  id: string
  name: string
  description?: string
  status: string
  trigger_type?: string
  schedule_cron?: string
  dag_definition?: { nodes?: { id?: string; type?: string; name?: string; config?: unknown }[]; edges?: { source?: string; target?: string }[] }
  created_at: string
}

export const WORKFLOW_STATUS_COLORS: Record<string, string> = {
  completed: 'text-emerald-400 bg-emerald-500/10 border-emerald-500/20',
  failed: 'text-red-400 bg-red-500/10 border-red-500/20',
  running: 'text-blue-400 bg-blue-500/10 border-blue-500/20',
  pending: 'text-amber-400 bg-amber-500/10 border-amber-500/20',
  paused: 'text-surface-400 bg-surface-800 border-surface-700/30',
  awaiting_approval: 'text-primary-400 bg-primary-500/10 border-primary-500/20',
}

function WebhookPanel({ wsId, workflowId }: { wsId: string; workflowId: string }) {
  const [token, setToken] = useState<string | null>(null)
  const [copied, setCopied] = useState(false)

  const getToken = useMutation({
    mutationFn: () => api.get<{ webhook_path?: string }>(`/workspaces/${wsId}/workflows/${workflowId}/webhook-token`).then((r) => r.data),
    onSuccess: (data) => setToken(data.webhook_path || ''),
    onError: (err: unknown) => toast.error('Webhook token', apiErrorMessage(err, 'Could not load webhook URL (Admin role required)')),
  })

  const copy = async () => {
    if (!token) return
    const url = `${window.location.origin}${token}`
    try {
      await navigator.clipboard.writeText(url)
      setCopied(true)
      setTimeout(() => setCopied(false), 1500)
    } catch { /* clipboard unavailable */ }
  }

  return (
    <div className="glass-panel p-4">
      <div className="flex items-center justify-between flex-wrap gap-3">
        <div className="min-w-0">
          <p className="text-sm font-medium flex items-center gap-2">
            <span className="text-[10px] font-semibold text-amber-400 bg-amber-500/10 border border-amber-500/20 rounded-full px-2 py-0.5">WEBHOOK</span>
            Inbound trigger URL
          </p>
          <p className="text-xs text-surface-500 mt-1 break-all font-mono">
            {token ? `${window.location.origin}${token}` : 'Generate a token to get the URL. POST any JSON body to it to fire this workflow.'}
          </p>
        </div>
        <div className="flex items-center gap-2 flex-shrink-0">
          {!token && (
            <button onClick={() => getToken.mutate()} disabled={getToken.isPending} className="btn-primary text-xs py-1.5 px-3">
              {getToken.isPending ? 'Generating…' : 'Generate URL'}
            </button>
          )}
          {token && (
            <button onClick={copy} className="btn-secondary text-xs py-1.5 px-3">
              {copied ? '✓ Copied' : 'Copy URL'}
            </button>
          )}
        </div>
      </div>
    </div>
  )
}

type WorkflowTab = 'overview' | 'executions'
const WORKFLOW_TABS: TabItem<WorkflowTab>[] = [
  { id: 'overview', label: 'Overview', icon: WorkflowIcon },
  { id: 'executions', label: 'Executions', icon: ActivityIcon },
]
const VALID_TABS: WorkflowTab[] = ['overview', 'executions']

export default function WorkflowDetail() {
  const wsId = useWorkspaceId()
  return (
    <RequireWorkspace title="Workflows" description="Select a workspace to view workflows" wsId={wsId}>
      {(wsId) => <WorkflowDetailContent wsId={wsId} />}
    </RequireWorkspace>
  )
}

function WorkflowDetailContent({ wsId }: { wsId: string }) {
  const qc = useQueryClient()
  const navigate = useNavigate()
  const { id: workflowId, workspaceId: paramWsId } = useParams<{ id?: string; workspaceId?: string }>()
  const [searchParams, setSearchParams] = useSearchParams()
  const { canWrite } = useWorkspaceRole(wsId)
  const [editingSteps, setEditingSteps] = useState(false)
  const [steps, setSteps] = useState<WorkflowStep[]>([])
  const tabParam = searchParams.get('tab')
  const tab: WorkflowTab = VALID_TABS.includes(tabParam as WorkflowTab) ? (tabParam as WorkflowTab) : 'overview'
  const setTab = (t: WorkflowTab) => {
    const next = new URLSearchParams(searchParams)
    if (t === 'overview') next.delete('tab')
    else next.set('tab', t)
    setSearchParams(next, { replace: true })
  }
  const selectedExecId = searchParams.get('execution')
  const setSelectedExecId = (id: string | null) => {
    const next = new URLSearchParams(searchParams)
    if (id) next.set('execution', id)
    else next.delete('execution')
    setSearchParams(next, { replace: true })
  }
  const backPath = paramWsId ? `/workspaces/${paramWsId}/workflows` : '/workflows'

  const { data: workflows, isLoading } = useQuery({
    queryKey: ['workflows', wsId],
    queryFn: () => api.get<WF[]>(`/workspaces/${wsId}/workflows/`).then((r) => r.data),
    enabled: !!wsId,
  })

  const { data: execs } = useQuery({
    queryKey: ['wf-executions', workflowId],
    queryFn: () => api.get<WorkflowExecution[]>(`/workspaces/${wsId}/workflows/${workflowId}/executions`).then((r) => r.data),
    enabled: !!workflowId && !!wsId,
    // Poll while any execution is in flight so background DAG results appear.
    refetchInterval: (query) => {
      const rows: WorkflowExecution[] = query.state.data || []
      return rows.some((e) => ['pending', 'running', 'awaiting_approval'].includes(e.status)) ? 5000 : false
    },
  })

  const { data: execGraph } = useQuery({
    queryKey: ['wf-execution-graph', wsId, selectedExecId],
    queryFn: () => api.get<ExecutionGraph>(`/workspaces/${wsId}/executions/${selectedExecId}/graph`).then((r) => r.data),
    enabled: !!wsId && !!selectedExecId,
    refetchInterval: (query) => {
      const nodes = query.state.data?.nodes || []
      return nodes.some((n) => ['pending', 'running', 'awaiting_input'].includes(n.status)) ? 5000 : false
    },
  })

  const invalidateExecs = () => qc.invalidateQueries({ queryKey: ['wf-executions', workflowId] })

  // Test run: executes the workflow for real with test input and opens the
  // new execution's live graph. There is no server-side dry-run endpoint
  // (POST …/execute only takes input_data), so this is a real smoke-test
  // run, labelled as such - not a simulated dry run.
  const { mutate: testRun, isPending: testing } = useMutation({
    mutationFn: () => api.post<WorkflowExecution>(`/workspaces/${wsId}/workflows/${workflowId}/execute`, { input_data: { test_run: true } }).then((r) => r.data),
    onSuccess: (execution) => {
      invalidateExecs()
      setTab('executions')
      setSelectedExecId(execution.id)
      toast.success('Test run started', 'Watch the live graph below as nodes complete.')
    },
    onError: (err: unknown) => toast.error('Test run failed', apiErrorMessage(err)),
  })

  const { mutate: execute } = useMutation({
    mutationFn: () => api.post<WorkflowExecution>(`/workspaces/${wsId}/workflows/${workflowId}/execute`).then((r) => r.data),
    onSuccess: () => invalidateExecs(),
    onError: (err: unknown) => toast.error('Execute failed', apiErrorMessage(err)),
  })

  const { mutate: saveSteps, isPending: savingSteps } = useMutation({
    mutationFn: (dag: ReturnType<typeof stepsToDag>) => api.patch<WF>(`/workspaces/${wsId}/workflows/${workflowId}`, { dag_definition: dag }).then((r) => r.data),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['workflows', wsId] })
      setEditingSteps(false)
      toast.success('Steps saved', 'The workflow DAG is updated.')
    },
    onError: (err: unknown) => toast.error('Could not save steps', apiErrorMessage(err)),
  })

  const execMutations = {
    start: useMutation({ mutationFn: (id: string) => api.post(`/workspaces/${wsId}/workflows/${workflowId}/executions/${id}/start`).then((r) => r.data), onSuccess: invalidateExecs }),
    pause: useMutation({ mutationFn: (id: string) => api.post(`/workspaces/${wsId}/workflows/${workflowId}/executions/${id}/pause`).then((r) => r.data), onSuccess: invalidateExecs }),
    resume: useMutation({ mutationFn: (id: string) => api.post(`/workspaces/${wsId}/workflows/${workflowId}/executions/${id}/resume`).then((r) => r.data), onSuccess: invalidateExecs }),
    cancel: useMutation({ mutationFn: (id: string) => api.post(`/workspaces/${wsId}/workflows/${workflowId}/executions/${id}/cancel`).then((r) => r.data), onSuccess: invalidateExecs }),
    approve: useMutation({ mutationFn: (id: string) => api.post(`/workspaces/${wsId}/workflows/${workflowId}/executions/${id}/approve`).then((r) => r.data), onSuccess: invalidateExecs }),
  }

  const list: WF[] = Array.isArray(workflows) ? workflows : []
  const execList: WorkflowExecution[] = Array.isArray(execs) ? execs : []

  if (isLoading) {
    return (
      <div className="space-y-6">
        <div className="h-5 w-32 bg-surface-800 rounded animate-pulse" />
        <div className="h-8 w-64 bg-surface-800 rounded animate-pulse" />
        <div className="grid gap-3">{[1, 2, 3].map((i) => <SkeletonCard key={i} />)}</div>
      </div>
    )
  }

  const wf = list.find((w) => w.id === workflowId)
  if (!wf) {
    return (
      <div className="space-y-4">
        <button onClick={() => navigate(backPath)} className="inline-flex items-center gap-1.5 text-sm text-surface-400 hover:text-surface-200 transition-colors">
          <ArrowLeftIcon size={14} />Back to workflows
        </button>
        <p className="text-surface-400">Workflow not found in this workspace.</p>
      </div>
    )
  }

  // ── Execution Detail View (shared read-only graph) ──
  if (selectedExecId) {
    const ex = execList.find((e) => e.id === selectedExecId)
    return (
      <div className="space-y-6">
        <button onClick={() => setSelectedExecId(null)} className="inline-flex items-center gap-1.5 text-sm text-surface-400 hover:text-surface-200">
          <ArrowLeftIcon size={14} />Back to executions
        </button>
        <div className="flex items-start justify-between flex-wrap gap-3">
          <div>
            <h1 className="text-xl font-bold">Execution Detail</h1>
            <p className="text-xs text-surface-500 font-mono mt-1">{selectedExecId}</p>
          </div>
          <div className="flex items-center gap-2">
            <Link
              to={`/workspaces/${wsId}/graphs?execution=${encodeURIComponent(selectedExecId)}`}
              className="inline-flex items-center gap-1.5 text-xs font-medium px-3 py-1.5 rounded-lg border border-surface-700/50 text-surface-300 hover:text-white hover:border-surface-600 transition-colors"
            >
              Open full graph
            </Link>
            {ex && <span className={cn('chip', WORKFLOW_STATUS_COLORS[ex.status] || 'text-surface-400')}>{ex.status}</span>}
          </div>
        </div>
        {!ex ? (
          <p className="text-surface-400 text-sm">Execution not found for this workflow.</p>
        ) : execGraph ? (
          <ExecutionGraphView graph={execGraph} />
        ) : (
          <EmptyState
            icon={<WorkflowIcon size={24} />}
            title="No graph data yet"
            description="This execution has no traced nodes yet - the graph appears here as nodes start running."
          />
        )}
      </div>
    )
  }

  const completedCount = execList.filter((e) => e.status === 'completed').length
  const failedCount = execList.filter((e) => e.status === 'failed').length
  const totalDuration = execList.reduce((s, e) => s + (e.duration_ms || 0), 0)

  return (
    <div className="space-y-6">
      <button onClick={() => navigate(backPath)} className="inline-flex items-center gap-1.5 text-sm text-surface-400 hover:text-surface-200 transition-colors">
        <ArrowLeftIcon size={14} />Back to workflows
      </button>
      <PageHeader
        title={wf.name}
        subtitle={wf.description || 'No description'}
        actions={
          <>
            <span className={cn('chip', wf.status === 'active' ? 'text-emerald-400 bg-emerald-500/10' : 'text-surface-400')}>{wf.status}</span>
            <span className="chip text-xs">{wf.trigger_type || 'manual'}</span>
          </>
        }
      />
      <TabBar tabs={WORKFLOW_TABS} active={tab} onChange={setTab} />

      {tab === 'overview' && (
        <div className="space-y-6">
          {wf.trigger_type === 'webhook' && (
            <WebhookPanel wsId={wsId} workflowId={wf.id} />
          )}
          {wf.trigger_type === 'schedule' && (
            <div className="glass-panel p-4 text-sm flex flex-wrap items-center gap-x-3 gap-y-1">
              <span className="text-[10px] font-semibold text-amber-400 bg-amber-500/10 border border-amber-500/20 rounded-full px-2 py-0.5">SCHEDULE</span>
              <span className="text-surface-500">Cron:</span>
              <code className="font-mono text-primary-400">{wf.schedule_cron || '-'}</code>
              <span className="text-xs text-surface-500">runs while the service is online (checked every 60s)</span>
            </div>
          )}
          {wf.trigger_type !== 'webhook' && wf.trigger_type !== 'schedule' && (
            <div className="glass-panel p-5">
              <h3 className="font-medium mb-1">Manual trigger</h3>
              <p className="text-sm text-surface-500">
                This workflow runs when you start it from here. Switch to the Executions tab to run a test or view past runs.
              </p>
              <button onClick={() => testRun()} disabled={testing} className="btn-primary flex items-center gap-2 text-sm mt-4">
                <PlayIcon size={14} />{testing ? 'Starting test run…' : 'Test run'}
              </button>
            </div>
          )}
          <div className="glass-panel p-5">
            <div className="flex items-center justify-between mb-3">
              <h3 className="font-medium">Steps</h3>
              {canWrite && !editingSteps && (
                <button
                  onClick={() => { setSteps(dagToSteps(wf.dag_definition)); setEditingSteps(true) }}
                  className="btn-secondary text-xs py-1.5 px-3"
                >
                  Edit steps
                </button>
              )}
            </div>
            {editingSteps ? (
              <div className="space-y-4">
                <WorkflowStepsEditor steps={steps} onChange={setSteps} wsId={wsId || undefined} />
                <div className="flex gap-2">
                  <button onClick={() => setEditingSteps(false)} className="btn-secondary flex-1">Cancel</button>
                  <button onClick={() => saveSteps(stepsToDag(steps))} disabled={savingSteps} className="btn-primary flex-1">
                    {savingSteps ? 'Saving…' : 'Save steps'}
                  </button>
                </div>
              </div>
            ) : (
              (() => {
                const shown = dagToSteps(wf.dag_definition)
                if (shown.length === 0) {
                  return <p className="text-sm text-surface-500">No steps yet. {canWrite ? 'Use Edit steps to add the first one.' : ''}</p>
                }
                return (
                  <ol className="space-y-2">
                    {shown.map((s, i) => (
                      <li key={s.id} className="flex items-center gap-3 py-2 px-3 rounded-xl bg-surface-800/50">
                        <span className="text-xs font-semibold text-surface-500 w-5 flex-shrink-0">{i + 1}.</span>
                        <span className="text-[10px] font-semibold uppercase px-2 py-0.5 rounded-full border border-surface-600/50 text-surface-400 flex-shrink-0">{s.type}</span>
                        <span className="text-sm font-medium truncate">{s.name}</span>
                      </li>
                    ))}
                  </ol>
                )
              })()
            )}
          </div>
          {execList.length > 0 && (
            <div className="grid grid-cols-2 md:grid-cols-4 gap-4">
              <div className="card"><ActivityIcon size={18} className="text-primary-400 mb-2" /><p className="text-2xl font-bold">{execList.length}</p><p className="text-xs text-surface-500">Total Executions</p></div>
              <div className="card"><CheckIcon size={18} className="text-emerald-400 mb-2" /><p className="text-2xl font-bold">{completedCount}</p><p className="text-xs text-surface-500">Completed</p></div>
              <div className="card"><AlertTriangleIcon size={18} className={cn('mb-2', failedCount > 0 ? 'text-red-400' : 'text-surface-500')} /><p className="text-2xl font-bold">{failedCount}</p><p className="text-xs text-surface-500">Failed</p></div>
              <div className="card"><ActivityIcon size={18} className="text-amber-400 mb-2" /><p className="text-2xl font-bold">{totalDuration}ms</p><p className="text-xs text-surface-500">Total Duration</p></div>
            </div>
          )}
        </div>
      )}

      {tab === 'executions' && (
        <div className="glass-panel p-5">
          <div className="flex items-center justify-between mb-3 flex-wrap gap-2">
            <h3 className="font-medium flex items-center gap-2"><ActivityIcon size={16} />Executions</h3>
            <div className="flex items-center gap-2">
              <button
                onClick={() => invalidateExecs()}
                className="p-1.5 rounded-lg text-surface-500 hover:text-surface-300 hover:bg-surface-800 transition-all"
                title="Refresh"
              >
                <RefreshCwIcon size={14} />
              </button>
              <button onClick={() => testRun()} disabled={testing} className="btn-primary flex items-center gap-2 text-sm py-1.5 px-3" title="Runs the workflow for real with test input and opens the live graph">
                <PlayIcon size={14} />{testing ? 'Starting…' : 'Test run'}
              </button>
              <button onClick={() => execute()} className="btn-secondary flex items-center gap-2 text-sm py-1.5 px-3">
                <PlayIcon size={14} />Execute
              </button>
            </div>
          </div>
          {execList.length === 0 ? (
            <EmptyState
              icon={<WorkflowIcon size={24} />}
              title="No executions yet"
              description="Run a test to smoke-test this workflow end to end - the live graph opens automatically."
              action={<button onClick={() => testRun()} disabled={testing} className="btn-primary">{testing ? 'Starting…' : 'Test run'}</button>}
            />
          ) : (
            <div className="space-y-2">
              {execList.map((ex) => (
                <div
                  key={ex.id}
                  onClick={() => setSelectedExecId(ex.id)}
                  className="flex items-center justify-between py-3 px-4 rounded-xl bg-surface-800/50 hover:bg-surface-800 cursor-pointer transition-all border border-transparent hover:border-surface-700/30 group"
                >
                  <div className="flex items-center gap-3 min-w-0">
                    <span className={cn('chip text-xs capitalize flex-shrink-0', WORKFLOW_STATUS_COLORS[ex.status] || 'text-surface-400')}>{ex.status}</span>
                    {ex.workflow_version != null && (
                      <span className="chip text-xs flex-shrink-0" title="Workflow version this run was frozen at">v{ex.workflow_version}</span>
                    )}
                    <span className="text-xs text-surface-500 font-mono truncate hidden sm:inline">{ex.id.slice(0, 12)}...</span>
                  </div>
                  <div className="flex items-center gap-3 flex-shrink-0">
                    <div className="text-right text-xs text-surface-500 hidden sm:block">
                      {ex.created_at?.slice(0, 10)}
                    </div>
                    <div className="flex items-center gap-1 opacity-0 group-hover:opacity-100 transition-opacity">
                      <button
                        onClick={(e) => { e.stopPropagation(); setSelectedExecId(ex.id) }}
                        className="p-1.5 rounded-lg text-surface-500 hover:text-primary-400 hover:bg-primary-500/10 transition-all"
                        title="View graph"
                      >
                        <EyeIcon size={12} />
                      </button>
                      {ex.status === 'pending' && (
                        <button onClick={(e) => { e.stopPropagation(); execMutations.start.mutate(ex.id) }} className="p-1.5 rounded-lg bg-emerald-500/10 text-emerald-400 hover:bg-emerald-500/20 transition-all" title="Start">
                          <PlayIcon size={12} />
                        </button>
                      )}
                      {ex.status === 'running' && (
                        <>
                          <button onClick={(e) => { e.stopPropagation(); execMutations.pause.mutate(ex.id) }} className="p-1.5 rounded-lg bg-amber-500/10 text-amber-400 hover:bg-amber-500/20 transition-all" title="Pause">
                            <PauseIcon />
                          </button>
                          <button onClick={(e) => { e.stopPropagation(); execMutations.cancel.mutate(ex.id) }} className="p-1.5 rounded-lg bg-red-500/10 text-red-400 hover:bg-red-500/20 transition-all" title="Cancel">
                            <StopIcon />
                          </button>
                        </>
                      )}
                      {ex.status === 'paused' && (
                        <button onClick={(e) => { e.stopPropagation(); execMutations.resume.mutate(ex.id) }} className="p-1.5 rounded-lg bg-emerald-500/10 text-emerald-400 hover:bg-emerald-500/20 transition-all" title="Resume">
                          <PlayIcon size={12} />
                        </button>
                      )}
                      {ex.status === 'awaiting_approval' && (
                        <button onClick={(e) => { e.stopPropagation(); execMutations.approve.mutate(ex.id) }} className="p-1.5 rounded-lg bg-emerald-500/10 text-emerald-400 hover:bg-emerald-500/20 transition-all" title="Approve">
                          <CheckIcon size={12} />
                        </button>
                      )}
                    </div>
                    <ChevronRightIcon size={14} className="text-surface-600" />
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>
      )}
    </div>
  )
}
