import { formatDurationMs } from '@/utils/duration'
import { useEffect, useRef } from 'react'
import { Link, useNavigate, useParams, useSearchParams } from 'react-router-dom'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import {
  ActivityIcon, AlertTriangleIcon, ArrowLeftIcon, CheckIcon, ChevronRightIcon,
  EyeIcon, LayersIcon, PauseIcon, PlayIcon, RefreshCwIcon, StopIcon, Trash2Icon, WorkflowIcon,
} from '@/components/Icons'
import api from '@/services/api'
import { useWorkspaceId } from '@/hooks/useWorkspaceId'
import { useWorkspaceRole } from '@/hooks/useWorkspaceRole'
import { useIsGuest } from '@/utils/guest'
import { confirm } from '@/stores/confirmStore'
import RequireWorkspace from '@/components/RequireWorkspace'
import PageHeader from '@/components/PageHeader'
import EmptyState from '@/components/EmptyState'
import TabBar, { type TabItem } from '@/components/TabBar'
import { SkeletonCard } from '@/components/Skeleton'
import ExecutionGraphView from '@/components/ExecutionGraphView'
import WorkflowCanvas from '@/pages/WorkflowCanvas'
import { TriggerSettings } from '@/components/canvas/NodeInspector'
import DraftReview from '@/components/DraftReview'
import StateVariables from '@/components/StateVariables'
import { toast } from '@/stores/toastStore'
import { deletedWithUndo } from '@/utils/trash'
import { cn } from '@/utils/cn'
import { apiErrorMessage, type ExecutionGraph, type WorkflowExecution } from '@/types/api'
import { isAbortOrTimeoutError } from '@/utils/apiError'
import { keys } from '@/api/keys'
import { invalidateSpend } from '@/api/invalidateSpend'
import { prependRunToListCache } from '@/api/cachePatch'
import { formatCostUsd } from '../utils/cost'

export interface WF {
  id: string
  name: string
  description?: string
  status: string
  trigger_type?: string
  trigger_config?: {
    fields?: { name: string; type?: string; required?: boolean; options?: string[] }[]
    sample_input?: Record<string, unknown>
  } | null
  schedule_cron?: string
  schedule_timezone?: string
  version?: number
  dag_definition?: { nodes?: { id?: string; type?: string; name?: string; config?: unknown }[]; edges?: { source?: string; target?: string }[]; state_keys?: { key: string; type: string }[]; [key: string]: unknown }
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

/** Named run failure (#453): an aborted or timed out request must
 * never surface as the raw transport text ("signal is aborted
 * without reason"). The server may still have started the run, so
 * say that and point at Executions instead of inviting a re-run. */
export function workflowRunErrorMessage(err: unknown, fallback = 'The run could not be started'): string {
  if (isAbortOrTimeoutError(err)) {
    return 'The run request timed out before the server answered. It may still have started, so check Executions before running it again.'
  }
  return apiErrorMessage(err, fallback)
}

/** Run start is two short calls (create the pending execution, then
 * start it; the DAG itself runs in the background and the page
 * polls). Give them room on a cold server instead of the default
 * timeout, and never wait on the run itself here. */
export const WORKFLOW_RUN_TIMEOUT_MS = 60_000

type WorkflowTab = 'overview' | 'canvas' | 'executions'
const WORKFLOW_TABS: TabItem<WorkflowTab>[] = [
  { id: 'overview', label: 'Overview', icon: WorkflowIcon },
  { id: 'canvas', label: 'Canvas', icon: LayersIcon },
  { id: 'executions', label: 'Executions', icon: ActivityIcon },
]
const VALID_TABS: WorkflowTab[] = ['overview', 'canvas', 'executions']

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
  const { canAdmin, role } = useWorkspaceRole(wsId)
  const isGuest = useIsGuest()
  // Guest/viewer: overview and executions render, nothing mutates.
  // The canvas computes the same flag for its own controls.
  const readOnly = isGuest || role === 'viewer'
  const { id: workflowId, workspaceId: paramWsId } = useParams<{ id?: string; workspaceId?: string }>()
  const [searchParams, setSearchParams] = useSearchParams()
  const { data: workflows, isLoading } = useQuery({
    queryKey: keys.workflows(wsId),
    queryFn: () => api.get<WF[]>(`/workspaces/${wsId}/workflows/`).then((r) => r.data),
    enabled: !!wsId,
  })

  const list: WF[] = Array.isArray(workflows) ? workflows : []
  const wf = list.find((w) => w.id === workflowId)
  // C8: the canvas is the default editor for every workflow, not just
  // new ones. The steps list is gone; Overview keeps the trigger panels
  // and run stats.
  const defaultTab: WorkflowTab = 'canvas'
  const tabParam = searchParams.get('tab')
  const tab: WorkflowTab = VALID_TABS.includes(tabParam as WorkflowTab) ? (tabParam as WorkflowTab) : defaultTab
  const setTab = (t: WorkflowTab) => {
    const next = new URLSearchParams(searchParams)
    if (t === defaultTab) next.delete('tab')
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

  const { data: execs, isLoading: execsLoading } = useQuery({
    queryKey: keys.wfExecutions(workflowId),
    queryFn: () => api.get<WorkflowExecution[]>(`/workspaces/${wsId}/workflows/${workflowId}/executions`).then((r) => r.data),
    enabled: !!workflowId && !!wsId,
    // Poll while any execution is in flight so background DAG results appear.
    refetchInterval: (query) => {
      const rows: WorkflowExecution[] = query.state.data || []
      return rows.some((e) => ['pending', 'running', 'awaiting_approval'].includes(e.status)) ? 5000 : false
    },
  })

  const { data: execGraph } = useQuery({
    queryKey: keys.wfExecutionGraph(wsId, selectedExecId),
    queryFn: () => api.get<ExecutionGraph>(`/workspaces/${wsId}/executions/${selectedExecId}/graph`).then((r) => r.data),
    enabled: !!wsId && !!selectedExecId,
    refetchInterval: (query) => {
      const nodes = query.state.data?.nodes || []
      return nodes.some((n) => ['pending', 'running', 'awaiting_input'].includes(n.status)) ? 5000 : false
    },
  })

  const invalidateExecs = () => { qc.invalidateQueries({ queryKey: keys.wfExecutions(workflowId) }); invalidateSpend(qc, wsId) }
  // The started execution is a row at once (#532), not after the
  // refetch: Executions said "No executions yet" right after a run
  // whenever that refetch was slow. Invalidate still reconciles.
  const noteExecutionStarted = (execution: WorkflowExecution) => {
    if (execution?.id) {
      prependRunToListCache<WorkflowExecution>(qc, keys.wfExecutions(workflowId), {
        ...execution,
        workflow_id: execution.workflow_id ?? String(workflowId),
        status: execution.status === 'pending' ? 'running' : execution.status,
        created_at: execution.created_at ?? new Date().toISOString(),
      })
    }
    invalidateExecs()
  }

  // Async completion (#446): spend lands when the background run
  // finishes, not when it starts. Watch polled executions move into
  // a terminal state and refresh usage then too.
  const execStatusRef = useRef<Record<string, string>>({})
  useEffect(() => {
    const rows: WorkflowExecution[] = Array.isArray(execs) ? execs : []
    let completed = false
    for (const e of rows) {
      const prev = execStatusRef.current[e.id]
      if (prev && ['pending', 'running', 'awaiting_approval'].includes(prev) &&
          ['completed', 'failed', 'cancelled'].includes(e.status)) completed = true
      execStatusRef.current[e.id] = e.status
    }
    if (completed) invalidateSpend(qc, wsId)
  }, [execs, qc, wsId])

  // Async run start (#453): POST .../execute only creates the
  // PENDING execution; POST .../executions/{id}/start schedules the
  // DAG in the background. Doing both over REST with a longer
  // timeout, then polling the executions list (refetchInterval
  // above), keeps a slow or cold server from aborting the start
  // and leaving a pending row behind a raw abort toast. The old
  // code never started the execution at all.
  const startExecution = async (body: Record<string, unknown>): Promise<WorkflowExecution> => {
    const execution = await api
      .post<WorkflowExecution>(`/workspaces/${wsId}/workflows/${workflowId}/execute`, body, { timeout: WORKFLOW_RUN_TIMEOUT_MS })
      .then((r) => r.data)
    await api.post(
      `/workspaces/${wsId}/workflows/${workflowId}/executions/${execution.id}/start`,
      undefined,
      { timeout: WORKFLOW_RUN_TIMEOUT_MS },
    )
    return execution
  }

  // Test run: executes the workflow for real with test input and opens the
  // new execution's live graph. There is no server-side dry-run endpoint,
  // so this is a real smoke-test run, labelled as such - not a
  // simulated dry run. is_test lets a draft workflow test-run and
  // stubs deliver nodes, same as the canvas test drawer.
  const { mutate: testRun, isPending: testing } = useMutation({
    mutationFn: () => startExecution({ input_data: { test_run: true }, is_test: true }),
    onSuccess: (execution) => {
      noteExecutionStarted(execution)
      setTab('executions')
      setSelectedExecId(execution.id)
      toast.success('Test run started', 'Watch the live graph below as nodes complete.')
    },
    onError: (err: unknown) => toast.error('Test run failed', workflowRunErrorMessage(err)),
  })

  const { mutate: execute } = useMutation({
    mutationFn: () => startExecution({}),
    onSuccess: (execution) => noteExecutionStarted(execution),
    onError: (err: unknown) => toast.error('Execute failed', workflowRunErrorMessage(err)),
  })

  // ── Delete the whole workflow ──
  // Same endpoint as the list row; this one sits in the header so it
  // is reachable from every tab, canvas included. Admin only (the
  // API enforces it). Success lands back on the list: the detail
  // page has nothing to show for a deleted workflow.
  const { mutate: deleteWorkflow, isPending: deleting } = useMutation({
    mutationFn: () => api.delete(`/workspaces/${wsId}/workflows/${workflowId}`),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: keys.workflows(wsId) })
      qc.invalidateQueries({ queryKey: keys.dashboardStats() })
      deletedWithUndo({
        workspaceId: wsId, type: 'workflow', id: String(workflowId),
        title: 'Workflow moved to trash',
        message: 'Restore it from Trash any time. It comes back as a draft.',
        onRestored: () => {
          qc.invalidateQueries({ queryKey: keys.workflows(wsId) })
          qc.invalidateQueries({ queryKey: keys.trash(wsId) })
        },
      })
      navigate(backPath)
    },
    onError: (err: unknown) => toast.error('Could not delete workflow', apiErrorMessage(err)),
  })

  const execMutations = {
    start: useMutation({ mutationFn: (id: string) => api.post(`/workspaces/${wsId}/workflows/${workflowId}/executions/${id}/start`, undefined, { timeout: WORKFLOW_RUN_TIMEOUT_MS }).then((r) => r.data), onSuccess: invalidateExecs, onError: (err: unknown) => toast.error('Start failed', workflowRunErrorMessage(err)) }),
    pause: useMutation({ mutationFn: (id: string) => api.post(`/workspaces/${wsId}/workflows/${workflowId}/executions/${id}/pause`).then((r) => r.data), onSuccess: invalidateExecs }),
    resume: useMutation({ mutationFn: (id: string) => api.post(`/workspaces/${wsId}/workflows/${workflowId}/executions/${id}/resume`).then((r) => r.data), onSuccess: invalidateExecs }),
    cancel: useMutation({ mutationFn: (id: string) => api.post(`/workspaces/${wsId}/workflows/${workflowId}/executions/${id}/cancel`).then((r) => r.data), onSuccess: invalidateExecs }),
    approve: useMutation({ mutationFn: (id: string) => api.post(`/workspaces/${wsId}/workflows/${workflowId}/executions/${id}/approve`).then((r) => r.data), onSuccess: invalidateExecs }),
  }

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
            {canAdmin && (
              <button
                type="button"
                onClick={() => confirm.danger('Delete workflow?', `Delete "${wf.name}"? It moves to Trash and can be restored there as a draft.`, async () => deleteWorkflow(), 'Delete workflow')}
                disabled={deleting}
                className="btn-secondary flex items-center gap-2 text-sm text-red-400 hover:text-red-300"
              >
                <Trash2Icon size={14} /> {deleting ? 'Deleting…' : 'Delete'}
              </button>
            )}
          </>
        }
      />
      <TabBar tabs={WORKFLOW_TABS} active={tab} onChange={setTab} />

      {tab === 'overview' && (
        <div className="space-y-6">
          <div className="glass-panel p-5">
            <div className="flex items-center justify-between mb-3">
              <h3 className="font-medium">Trigger</h3>
              <span className="chip text-xs">{wf.trigger_type || 'manual'}</span>
            </div>
            <TriggerSettings wsId={wsId} workflow={wf} readOnly={readOnly} />
            <p className="text-sm text-surface-500 mt-4">
              Nodes are edited on the Canvas tab.
            </p>
            <button onClick={() => setTab('canvas')} className="btn-primary text-sm mt-4">
              Open canvas
            </button>
          </div>
          <StateVariables wsId={wsId} workflow={wf} readOnly={readOnly} />
          {!readOnly && (
          <DraftReview
            title="Draft and publish changes"
            draftPath={`/workspaces/${wsId}/workflows/${wf.id}/draft`}
            fields={[
              { key: 'name', label: 'Name' },
              { key: 'description', label: 'Description', type: 'textarea' },
            ]}
            onPublished={(published) => {
              if (published?.id) {
                qc.setQueryData<WF[]>(keys.workflows(wsId), (old) =>
                  Array.isArray(old)
                    ? old.map((w) => (w.id === published.id ? { ...w, ...(published as Partial<WF>), status: String(published.status ?? w.status) } : w))
                    : old,
                )
              }
              qc.invalidateQueries({ queryKey: keys.workflows(wsId) })
            }}
          />
          )}
          {execList.length > 0 && (
            <div className="grid grid-cols-2 lg:grid-cols-4 gap-4">
              <div className="card"><ActivityIcon size={18} className="text-primary-400 mb-2" /><p className="text-2xl font-bold">{execList.length}</p><p className="text-xs text-surface-500">Total Executions</p></div>
              <div className="card"><CheckIcon size={18} className="text-emerald-400 mb-2" /><p className="text-2xl font-bold">{completedCount}</p><p className="text-xs text-surface-500">Completed</p></div>
              <div className="card"><AlertTriangleIcon size={18} className={cn('mb-2', failedCount > 0 ? 'text-red-400' : 'text-surface-500')} /><p className="text-2xl font-bold">{failedCount}</p><p className="text-xs text-surface-500">Failed</p></div>
              <div className="card"><ActivityIcon size={18} className="text-amber-400 mb-2" /><p className="text-2xl font-bold">{formatDurationMs(totalDuration)}</p><p className="text-xs text-surface-500">Total Duration</p></div>
            </div>
          )}
        </div>
      )}

      {tab === 'canvas' && <WorkflowCanvas wsId={wsId} workflow={wf} />}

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
              {!readOnly && (
                <>
                  <button onClick={() => testRun()} disabled={testing} className="btn-primary flex items-center gap-2 text-sm py-1.5 px-3" title="Runs the workflow for real with test input and opens the live graph">
                    <PlayIcon size={14} />{testing ? 'Starting…' : 'Test run'}
                  </button>
                  <button onClick={() => execute()} className="btn-secondary flex items-center gap-2 text-sm py-1.5 px-3">
                    <PlayIcon size={14} />Execute
                  </button>
                </>
              )}
            </div>
          </div>
          {execsLoading ? (
            <div className="grid gap-3" aria-busy="true">
              {[1, 2, 3].map((i) => <SkeletonCard key={i} />)}
            </div>
          ) : execList.length === 0 &&
            execList.every((e) => (e.child_runs ?? []).length === 0) ? (
            <EmptyState
              icon={<WorkflowIcon size={24} />}
              title="No executions yet"
              description={readOnly
                ? 'No runs yet. Sign in with an editing role to run this workflow.'
                : 'Run a test to smoke-test this workflow end to end - the live graph opens automatically.'}
              action={readOnly ? undefined : <button onClick={() => testRun()} disabled={testing} className="btn-primary">{testing ? 'Starting…' : 'Test run'}</button>}
            />
          ) : (
            <div className="space-y-2">
              {execList.map((ex) => (
                <div
                  key={ex.id}
                  onClick={() => setSelectedExecId(ex.id)}
                  className="py-3 px-4 rounded-xl bg-surface-800/50 hover:bg-surface-800 cursor-pointer transition-all border border-transparent hover:border-surface-700/30 group"
                >
                  <div className="flex items-center justify-between">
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
                        {!readOnly && ex.status === 'pending' && (
                          <button onClick={(e) => { e.stopPropagation(); execMutations.start.mutate(ex.id) }} className="p-1.5 rounded-lg bg-emerald-500/10 text-emerald-400 hover:bg-emerald-500/20 transition-all" title="Start">
                            <PlayIcon size={12} />
                          </button>
                        )}
                        {!readOnly && ex.status === 'running' && (
                          <>
                            <button onClick={(e) => { e.stopPropagation(); execMutations.pause.mutate(ex.id) }} className="p-1.5 rounded-lg bg-amber-500/10 text-amber-400 hover:bg-amber-500/20 transition-all" title="Pause">
                              <PauseIcon />
                            </button>
                            <button onClick={(e) => { e.stopPropagation(); execMutations.cancel.mutate(ex.id) }} className="p-1.5 rounded-lg bg-red-500/10 text-red-400 hover:bg-red-500/20 transition-all" title="Cancel">
                              <StopIcon />
                            </button>
                          </>
                        )}
                        {!readOnly && ex.status === 'paused' && (
                          <button onClick={(e) => { e.stopPropagation(); execMutations.resume.mutate(ex.id) }} className="p-1.5 rounded-lg bg-emerald-500/10 text-emerald-400 hover:bg-emerald-500/20 transition-all" title="Resume">
                            <PlayIcon size={12} />
                          </button>
                        )}
                        {!readOnly && ex.status === 'awaiting_approval' && (
                          <button onClick={(e) => { e.stopPropagation(); execMutations.approve.mutate(ex.id) }} className="p-1.5 rounded-lg bg-emerald-500/10 text-emerald-400 hover:bg-emerald-500/20 transition-all" title="Approve">
                            <CheckIcon size={12} />
                          </button>
                        )}
                      </div>
                      <ChevronRightIcon size={14} className="text-surface-600" />
                    </div>
                  </div>
                  {/* Child agent runs of this execution: they carry
                      parent_run_id equal to the execution id, so they
                      used to surface only inside graph node outputs
                      and the trace endpoint, never in a runs list. */}
                  {(ex.child_runs ?? []).length > 0 && (
                    <div className="mt-2 ml-1 pl-3 space-y-1 border-l border-surface-700/40">
                      {ex.child_runs!.map((child) => (
                        <div key={child.run_id} className="flex items-center gap-2 text-xs text-surface-400">
                          <span className="chip text-xs capitalize flex-shrink-0">{child.status ?? 'unknown'}</span>
                          <span className="truncate">{child.agent_name ?? child.agent_id ?? 'agent'}</span>
                          <span className="text-surface-500 ml-auto flex-shrink-0">
                            {child.total_tokens ?? 0} tokens · {formatCostUsd(Number(child.cost_usd || 0))}
                          </span>
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              ))}
            </div>
          )}
        </div>
      )}
    </div>
  )
}
