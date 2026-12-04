import { useState } from 'react'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { PlusIcon, XIcon } from '@/components/Icons'
import api from '@/services/api'
import { useWorkspaceId } from '@/hooks/useWorkspaceId'
import RequireWorkspace from '@/components/RequireWorkspace'
import PageHeader from '@/components/PageHeader'
import CreateModal from '@/components/CreateModal'
import { toast } from '@/components/Toast'
import { cn } from '@/utils/cn'
import { apiErrorMessage } from '@/types/api'
import SuiteList from '@/components/evaluations/SuiteList'
import SuiteDetail from '@/components/evaluations/SuiteDetail'
import RunDetail from '@/components/evaluations/RunDetail'
import type { EvalAgent, EvalRun, EvalSuite, Regression } from '@/components/evaluations/types'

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

  const [showCreateSuite, setShowCreateSuite] = useState(false)
  const [suiteName, setSuiteName] = useState('')
  const [suiteDesc, setSuiteDesc] = useState('')
  const [selectedSuiteId, setSelectedSuiteId] = useState<string | null>(null)
  const [selectedRunId, setSelectedRunId] = useState<string | null>(null)
  const [regression, setRegression] = useState<Regression | null>(null)

  const { data: suites } = useQuery({
    queryKey: ['eval-suites', wsId],
    queryFn: () => api.get<EvalSuite[]>(`/workspaces/${wsId}/evaluations/suites`).then((r) => r.data),
    enabled: !!wsId,
  })

  const { data: agents } = useQuery({
    queryKey: ['agents', wsId],
    queryFn: () => api.get<EvalAgent[]>(`/workspaces/${wsId}/agents/`).then((r) => r.data),
    enabled: !!wsId,
  })

  const { data: runs } = useQuery({
    queryKey: ['eval-runs', wsId, selectedSuiteId],
    queryFn: () => api.get<EvalRun[]>(`/workspaces/${wsId}/evaluations/runs`, { params: { suite_id: selectedSuiteId ?? undefined } }).then((r) => r.data),
    enabled: !!wsId && !!selectedSuiteId,
  })

  const suiteList: EvalSuite[] = Array.isArray(suites) ? suites : []
  const runList: EvalRun[] = Array.isArray(runs) ? runs : []
  const agentList: EvalAgent[] = Array.isArray(agents) ? agents : []
  const selectedSuite = suiteList.find((s) => s.id === selectedSuiteId) || null
  const selectedRun = runList.find((r) => r.id === selectedRunId) || null

  const { mutateAsync: createSuite, isPending: creatingSuite } = useMutation({
    mutationFn: (d: { name: string; description?: string }) =>
      api.post<EvalSuite>(`/workspaces/${wsId}/evaluations/suites`, d).then((r) => r.data),
    onSuccess: (suite) => {
      qc.invalidateQueries({ queryKey: ['eval-suites', wsId] })
      setSuiteName('')
      setSuiteDesc('')
      setShowCreateSuite(false)
      setSelectedSuiteId(suite.id)
      setSelectedRunId(null)
      toast.success('Suite created', suite.name)
    },
    onError: (err: unknown) => toast.error('Failed to create suite', apiErrorMessage(err)),
  })

  const { mutateAsync: addTestCase, isPending: addingTc } = useMutation({
    mutationFn: (d: { input: string; expected_output?: string; criteria?: string }) =>
      api.post(`/workspaces/${wsId}/evaluations/suites/${selectedSuiteId}/test-cases`, d).then((r) => r.data),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['eval-suites', wsId] })
      toast.success('Test case added')
    },
    onError: (err: unknown) => toast.error('Failed to add test case', apiErrorMessage(err)),
  })

  const { mutateAsync: createRun, isPending: creatingRun } = useMutation({
    mutationFn: (d: { suite_id: string; agent_id?: string; model_name?: string }) =>
      api.post<EvalRun>(`/workspaces/${wsId}/evaluations/runs`, d).then((r) => r.data),
    onSuccess: (run) => {
      qc.invalidateQueries({ queryKey: ['eval-runs', wsId, selectedSuiteId] })
      setSelectedRunId(run.id)
      setRegression(null)
      toast.success('Run created', run.id.slice(0, 8))
    },
    onError: (err: unknown) => toast.error('Failed to create run', apiErrorMessage(err)),
  })

  const { mutateAsync: recordResult, isPending: recording } = useMutation({
    mutationFn: (d: { test_case_id: string; input: string; actual_output: string; score: number; judge_reasoning?: string }) =>
      api.post(`/workspaces/${wsId}/evaluations/runs/${selectedRunId}/results`, d).then((r) => r.data),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['eval-runs', wsId, selectedSuiteId] })
      toast.success('Result recorded')
    },
    onError: (err: unknown) => toast.error('Failed to record result', apiErrorMessage(err)),
  })

  const { mutate: completeRun, isPending: completing } = useMutation({
    mutationFn: () => api.post<EvalRun>(`/workspaces/${wsId}/evaluations/runs/${selectedRunId}/complete`).then((r) => r.data),
    onSuccess: (run) => {
      qc.invalidateQueries({ queryKey: ['eval-runs', wsId, selectedSuiteId] })
      setSelectedRunId(run.id)
      setRegression(null)
      toast.success('Run completed')
    },
    onError: (err: unknown) => toast.error('Failed to complete run', apiErrorMessage(err)),
  })

  const { mutate: executeRun, isPending: executingRun } = useMutation({
    mutationFn: () => api.post<EvalRun>(`/workspaces/${wsId}/evaluations/runs/${selectedRunId}/execute`).then((r) => r.data),
    onSuccess: (run) => {
      qc.invalidateQueries({ queryKey: ['eval-runs', wsId, selectedSuiteId] })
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
          <button
            onClick={() => setShowCreateSuite(!showCreateSuite)}
            className={cn('flex items-center gap-2 px-4 py-2 rounded-xl font-medium transition-all', showCreateSuite ? 'bg-surface-800 text-surface-300 border border-surface-700/50' : 'btn-primary')}
          >
            {showCreateSuite ? <XIcon size={16} /> : <PlusIcon size={16} />}
            {showCreateSuite ? 'Cancel' : 'New Suite'}
          </button>
        }
      />

      {showCreateSuite && (
        <CreateModal
          title="Create Evaluation Suite"
          onClose={() => setShowCreateSuite(false)}
          footer={
            <button
              onClick={() => { createSuite({ name: suiteName, description: suiteDesc || undefined }).catch(() => {}) }}
              disabled={!suiteName.trim() || creatingSuite}
              className="btn-primary flex items-center gap-2 flex-1 justify-center"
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
        </CreateModal>
      )}

      {/* Suites + Detail */}
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
        <SuiteList
          suites={suiteList}
          selectedSuiteId={selectedSuiteId}
          onSelect={(id) => { setSelectedSuiteId(id); setSelectedRunId(null); setRegression(null) }}
          onRefresh={() => qc.invalidateQueries({ queryKey: ['eval-suites', wsId] })}
          onNewSuite={() => setShowCreateSuite(true)}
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
