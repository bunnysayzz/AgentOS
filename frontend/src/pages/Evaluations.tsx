import { useState } from 'react'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { PlusIcon, XIcon } from '@/components/Icons'
import api from '@/services/api'
import { fetchEvalRuns, fetchEvalSuites } from '@/services/graphql'
import { useWorkspaceId } from '@/hooks/useWorkspaceId'
import RequireWorkspace from '@/components/RequireWorkspace'
import PageHeader from '@/components/PageHeader'
import CreateModal from '@/components/CreateModal'
import { toast } from '@/stores/toastStore'
import { apiErrorMessage } from '@/types/api'
import SuiteList from '@/components/evaluations/SuiteList'
import SuiteDetail from '@/components/evaluations/SuiteDetail'
import RunDetail from '@/components/evaluations/RunDetail'
import type { EvalAgent, EvalRun, EvalSuite, Regression } from '@/components/evaluations/types'
import { keys } from '@/api/keys'
import { invalidateSpend } from '@/api/invalidateSpend'
import { SkeletonCard } from '@/components/Skeleton'
import { ListErrorCard } from '@/components/StaleBadge'
import { confirm } from '@/stores/confirmStore'
import { useWorkspaceRole } from '@/hooks/useWorkspaceRole'
import { useIsGuest } from '@/utils/guest'

export default function Evaluations() {
  const wsId = useWorkspaceId()
  return (
    <RequireWorkspace title="Evaluations" description="Select a workspace to manage evaluation suites" wsId={wsId}>
      {(wsId) => <EvaluationsContent wsId={wsId} />}
    </RequireWorkspace>
  )
}

function EvaluationsContent({ wsId }: { wsId: string }) {
  const qc = useQueryClient()
  const { canAdmin } = useWorkspaceRole(wsId)
  const isGuest = useIsGuest()

  const [showCreateSuite, setShowCreateSuite] = useState(false)
  const [suiteName, setSuiteName] = useState('')
  const [suiteDesc, setSuiteDesc] = useState('')
  const [suiteAgentId, setSuiteAgentId] = useState('')
  const [selectedSuiteId, setSelectedSuiteId] = useState<string | null>(null)
  const [selectedRunId, setSelectedRunId] = useState<string | null>(null)
  const [regression, setRegression] = useState<Regression | null>(null)

  const { data: suites, isLoading: suitesLoading, isError: suitesError, error: suitesErr, refetch: refetchSuites } = useQuery({
    queryKey: keys.evalSuites(wsId),
    queryFn: () => fetchEvalSuites({ workspaceId: wsId }),
    enabled: !!wsId,
  })

  const { data: agents } = useQuery({
    queryKey: keys.agents(wsId),
    queryFn: () => api.get<EvalAgent[]>(`/workspaces/${wsId}/agents/`).then((r) => r.data),
    enabled: !!wsId,
  })

  const { data: runs } = useQuery({
    queryKey: keys.evalRuns(wsId, selectedSuiteId),
    queryFn: () => fetchEvalRuns({ workspaceId: wsId, suiteId: selectedSuiteId ?? null }),
    enabled: !!wsId && !!selectedSuiteId,
  })

  const suiteList: EvalSuite[] = Array.isArray(suites) ? suites : []
  const runList: EvalRun[] = Array.isArray(runs) ? runs : []
  const agentList: EvalAgent[] = Array.isArray(agents) ? agents : []
  const selectedSuite = suiteList.find((s) => s.id === selectedSuiteId) || null
  const selectedRun = runList.find((r) => r.id === selectedRunId) || null

  // Cache-first writes (#455): the mutation response lands in the
  // list cache at once, so create/update/delete show immediately
  // instead of waiting for the invalidate refetch. The invalidate
  // still runs, so the server stays the source of truth.
  const upsertSuite = (suite: EvalSuite) => {
    if (!suite?.id) return
    const row: EvalSuite = {
      ...suite,
      test_cases: suite.test_cases ?? [],
      updated_at: suite.updated_at ?? suite.created_at,
    }
    qc.setQueryData<EvalSuite[]>(keys.evalSuites(wsId), (old) => {
      const list = Array.isArray(old) ? old : []
      return list.some((s) => s.id === row.id)
        ? list.map((s) => (s.id === row.id ? { ...s, ...row } : s))
        : [...list, row]
    })
  }
  const upsertRun = (run: EvalRun) => {
    if (!run?.id) return
    const row: EvalRun = { ...run, results: run.results ?? [], summary: run.summary ?? null }
    const suiteIds = [...new Set([run.suite_id, selectedSuiteId].filter(Boolean))] as string[]
    for (const suiteId of suiteIds) {
      qc.setQueryData<EvalRun[]>(keys.evalRuns(wsId, suiteId), (old) => {
        const list = Array.isArray(old) ? old : []
        return list.some((r) => r.id === row.id)
          ? list.map((r) => (r.id === row.id ? { ...r, ...row } : r))
          : [...list, row]
      })
    }
  }

  const { mutateAsync: createSuite, isPending: creatingSuite } = useMutation({
    mutationFn: (d: { name: string; description?: string; agent_id?: string }) =>
      api.post<EvalSuite>(`/workspaces/${wsId}/evaluations/suites`, d).then((r) => r.data),
    onSuccess: (suite) => {
      upsertSuite(suite)
      qc.invalidateQueries({ queryKey: keys.evalSuites(wsId) })
      setSuiteName('')
      setSuiteDesc('')
      setSuiteAgentId('')
      setShowCreateSuite(false)
      setSelectedSuiteId(suite.id)
      setSelectedRunId(null)
      toast.success('Suite created', suite.name)
    },
    onError: (err: unknown) => toast.error('Failed to create suite', apiErrorMessage(err)),
  })

  const { mutate: deleteSuite } = useMutation({
    mutationFn: (suiteId: string) =>
      api.delete(`/workspaces/${wsId}/evaluations/suites/${suiteId}`).then((r) => r.data),
    // Optimistic (#532): the suite row leaves at once instead of
    // lingering until the delete plus refetch land; it returns if
    // the delete fails.
    onMutate: async (suiteId) => {
      await qc.cancelQueries({ queryKey: keys.evalSuites(wsId) })
      const previous = qc.getQueryData<EvalSuite[]>(keys.evalSuites(wsId))
      qc.setQueryData<EvalSuite[]>(keys.evalSuites(wsId), (old) =>
        (Array.isArray(old) ? old : []).filter((s) => s.id !== suiteId),
      )
      return { previous }
    },
    onSuccess: (data, suiteId) => {
      qc.invalidateQueries({ queryKey: keys.evalSuites(wsId) })
      qc.invalidateQueries({ queryKey: keys.evalRuns(wsId, suiteId) })
      if (selectedSuiteId === suiteId) {
        setSelectedSuiteId(null)
        setSelectedRunId(null)
        setRegression(null)
      }
      const runs = Number(data?.deleted_runs ?? 0)
      toast.success('Suite deleted', runs ? `Deleted with ${runs} run${runs === 1 ? '' : 's'}.` : 'The suite was deleted.')
    },
    onError: (err: unknown, _suiteId, context) => {
      if (context?.previous) qc.setQueryData(keys.evalSuites(wsId), context.previous)
      toast.error('Failed to delete suite', apiErrorMessage(err))
    },
  })

  const { mutateAsync: addTestCase, isPending: addingTc } = useMutation({
    mutationFn: (d: { input: string; expected_output?: string; criteria?: string; code_evaluators?: unknown[] }) =>
      api.post(`/workspaces/${wsId}/evaluations/suites/${selectedSuiteId}/test-cases`, d).then((r) => r.data),
    onSuccess: (data) => {
      if (data?.test_cases && data?.id) {
        upsertSuite(data as EvalSuite)
      } else if (data?.id && selectedSuiteId) {
        qc.setQueryData<EvalSuite[]>(keys.evalSuites(wsId), (old) =>
          (Array.isArray(old) ? old : []).map((s) =>
            s.id === selectedSuiteId &&
            !(s.test_cases ?? []).some((tc) => tc.id === data.id)
              ? { ...s, test_cases: [...(s.test_cases ?? []), data] }
              : s,
          ),
        )
      }
      qc.invalidateQueries({ queryKey: keys.evalSuites(wsId) })
      toast.success('Test case added')
    },
    onError: (err: unknown) => toast.error('Failed to add test case', apiErrorMessage(err)),
  })

  const { mutateAsync: createRun, isPending: creatingRun } = useMutation({
    mutationFn: (d: { suite_id: string; agent_id?: string; model_name?: string; repeat_k?: number }) =>
      api.post<EvalRun>(`/workspaces/${wsId}/evaluations/runs`, d).then((r) => r.data),
    onSuccess: (run) => {
      upsertRun(run)
      qc.invalidateQueries({ queryKey: keys.evalRuns(wsId, selectedSuiteId) })
      setSelectedRunId(run.id)
      setRegression(null)
      toast.success('Run created', run.id.slice(0, 8))
    },
    onError: (err: unknown) => toast.error('Failed to create run', apiErrorMessage(err)),
  })

  const { mutateAsync: recordResult, isPending: recording } = useMutation({
    mutationFn: (d: { test_case_id: string; input: string; actual_output: string; score: number; judge_reasoning?: string }) =>
      api.post(`/workspaces/${wsId}/evaluations/runs/${selectedRunId}/results`, d).then((r) => r.data),
    onSuccess: (data) => {
      if (data?.results && data?.id) {
        upsertRun(data as EvalRun)
      } else if (data?.id && selectedRunId) {
        qc.setQueryData<EvalRun[]>(keys.evalRuns(wsId, selectedSuiteId), (old) =>
          (Array.isArray(old) ? old : []).map((r) =>
            r.id === selectedRunId && !(r.results ?? []).some((res) => res.id === data.id)
              ? { ...r, results: [...(r.results ?? []), data] }
              : r,
          ),
        )
      }
      qc.invalidateQueries({ queryKey: keys.evalRuns(wsId, selectedSuiteId) })
      toast.success('Result recorded')
    },
    onError: (err: unknown) => toast.error('Failed to record result', apiErrorMessage(err)),
  })

  const { mutate: completeRun, isPending: completing } = useMutation({
    mutationFn: () => api.post<EvalRun>(`/workspaces/${wsId}/evaluations/runs/${selectedRunId}/complete`).then((r) => r.data),
    onSuccess: (run) => {
      upsertRun(run)
      qc.invalidateQueries({ queryKey: keys.evalRuns(wsId, selectedSuiteId) })
      invalidateSpend(qc, wsId)
      setSelectedRunId(run.id)
      setRegression(null)
      toast.success('Run completed')
    },
    onError: (err: unknown) => toast.error('Failed to complete run', apiErrorMessage(err)),
  })

  const { mutate: executeRun, isPending: executingRun } = useMutation({
    mutationFn: () => api.post<EvalRun>(`/workspaces/${wsId}/evaluations/runs/${selectedRunId}/execute`).then((r) => r.data),
    onSuccess: (run) => {
      upsertRun(run)
      qc.invalidateQueries({ queryKey: keys.evalRuns(wsId, selectedSuiteId) })
      invalidateSpend(qc, wsId)
      setSelectedRunId(run.id)
      setRegression(null)
      toast.success('Run executed', `Pass rate ${run.summary?.pass_rate ?? 0}%`)
    },
    onError: (err: unknown) => toast.error('Auto-run failed', apiErrorMessage(err)),
  })

  const { mutate: checkRegression, isPending: checkingRegression } = useMutation({
    mutationFn: () => api.get<Regression>(`/workspaces/${wsId}/evaluations/runs/${selectedRunId}/regression`).then((r) => r.data),
    onSuccess: (data) => {
      setRegression(data)
      if (data.regression_detected) {
        toast.warning('Regression detected', data.message)
      } else {
        toast.success('No regression', data.message)
      }
    },
    onError: (err: unknown) => toast.error('Regression check failed', apiErrorMessage(err)),
  })

  return (
    <div className="space-y-6">
      <PageHeader
        title="Evaluations"
        subtitle="Suites, test cases, runs, and regression checks"
        workspacePicker
        actions={
          isGuest ? (
            <span className="text-sm text-surface-500">Sign in to create suites</span>
          ) : (
          <button
            onClick={() => setShowCreateSuite(!showCreateSuite)}
            className={showCreateSuite ? 'btn-secondary' : 'btn-primary'}
          >
            {showCreateSuite ? <XIcon size={16} /> : <PlusIcon size={16} />}
            {showCreateSuite ? 'Cancel' : 'New Suite'}
          </button>
          )
        }
      />

      {showCreateSuite && !isGuest && (
        <CreateModal
          title="Create Evaluation Suite"
          onClose={() => setShowCreateSuite(false)}
          footer={
            <button
              onClick={() => { createSuite({ name: suiteName, description: suiteDesc || undefined, agent_id: suiteAgentId || undefined }).catch(() => {}) }}
              disabled={!suiteName.trim() || creatingSuite}
              className="btn-primary flex items-center gap-2 justify-center"
            >
              {creatingSuite ? <div className="w-4 h-4 border-2 border-white/30 border-t-white rounded-full animate-spin" /> : <PlusIcon size={16} />}
              Create Suite
            </button>
          }
        >
          <div>
            <label className="block text-sm font-medium text-surface-300 mb-1.5">Name</label>
            <input
              value={suiteName}
              onChange={(e) => setSuiteName(e.target.value)}
              placeholder="e.g. Customer support quality"
              className="input-field"
            />
          </div>
          <div>
            <label className="block text-sm font-medium text-surface-300 mb-1.5">Description</label>
            <input
              value={suiteDesc}
              onChange={(e) => setSuiteDesc(e.target.value)}
              placeholder="What does this suite measure?"
              className="input-field"
            />
          </div>
          <div>
            <label className="block text-sm font-medium text-surface-300 mb-1.5">Linked agent (optional)</label>
            <select
              value={suiteAgentId}
              onChange={(e) => setSuiteAgentId(e.target.value)}
              className="select-field w-full min-w-0"
              aria-label="Linked agent for new suite"
              title={agentList.find((a) => a.id === suiteAgentId)?.name || 'No linked agent'}
            >
              <option value="">No linked agent</option>
              {agentList.map((a) => (
                <option key={a.id} value={a.id} title={a.name}>{a.name}</option>
              ))}
            </select>
            <p className="text-[11px] text-surface-500 mt-1">Runs preselect the linked agent, so the suite tests the agent it was written for.</p>
          </div>
        </CreateModal>
      )}

      {/* Suites + Detail. Loading and failure get their own states:
          without them the list rendered as "no suites yet" while
          loading and stayed that way on error, which reads as stuck
          or empty when it is neither. */}
      {suitesLoading ? (
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-6" aria-busy="true">
          <SkeletonCard />
          <SkeletonCard />
        </div>
      ) : suitesError ? (
        <ListErrorCard
          title="Could not load evaluation suites"
          error={suitesErr}
          onRetry={() => void refetchSuites()}
        />
      ) : (
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
        <SuiteList
          suites={suiteList}
          selectedSuiteId={selectedSuiteId}
          onSelect={(id) => { setSelectedSuiteId(id); setSelectedRunId(null); setRegression(null) }}
          onRefresh={() => qc.invalidateQueries({ queryKey: keys.evalSuites(wsId) })}
          onNewSuite={isGuest ? undefined : () => setShowCreateSuite(true)}
          onDeleteSuite={canAdmin ? (suite) => confirm.danger(
            'Delete suite?',
            `Delete "${suite.name}" and all its runs? This cannot be undone. Spend already recorded stays in the budget ledger.`,
            async () => deleteSuite(suite.id),
            'Delete suite',
          ) : undefined}
        />
        <SuiteDetail
          suite={selectedSuite}
          agents={agentList}
          runs={runList}
          selectedRunId={selectedRunId}
          onSelectRun={(id) => { setSelectedRunId(id); setRegression(null) }}
          onAddTestCase={addTestCase}
          addingTc={addingTc}
          onCreateRun={createRun}
          creatingRun={creatingRun}
        />
      </div>
      )}

      {/* Run detail */}
      {selectedSuite && selectedRun && (
        <RunDetail
          run={selectedRun}
          regression={regression}
          onExecute={() => executeRun()}
          executingRun={executingRun}
          onComplete={() => completeRun()}
          completing={completing}
          onCheckRegression={() => checkRegression()}
          checkingRegression={checkingRegression}
          onRecordResult={recordResult}
          recording={recording}
        />
      )}
    </div>
  )
}
