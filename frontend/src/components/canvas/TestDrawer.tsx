import { useState } from 'react'
import { useMutation } from '@tanstack/react-query'
import api from '@/services/api'
import { apiErrorMessage, type WorkflowExecution } from '@/types/api'
import { toast } from '@/components/Toast'

/**
 * C2 stub: the trigger input JSON editor and the Run button. The live
 * overlay (node lighting, per-node tokens/cost) lands in C7. A run
 * started here is a real run through the existing execute endpoint.
 */
export default function TestDrawer({
  wsId,
  workflowId,
  onClose,
}: {
  wsId: string
  workflowId: string
  onClose: () => void
}) {
  const [inputJson, setInputJson] = useState('{}')
  const [jsonError, setJsonError] = useState<string | null>(null)
  const [lastRun, setLastRun] = useState<WorkflowExecution | null>(null)

  const run = useMutation({
    mutationFn: (inputData: Record<string, unknown>) =>
      api
        .post<WorkflowExecution>(`/workspaces/${wsId}/workflows/${workflowId}/execute`, { input_data: inputData })
        .then((r) => r.data),
    onSuccess: (execution) => {
      setLastRun(execution)
      toast.success('Test run started', 'This is a real run; watch it on the Executions tab.')
    },
    onError: (err: unknown) => toast.error('Test run failed', apiErrorMessage(err)),
  })

  const startRun = () => {
    let parsed: Record<string, unknown>
    try {
      parsed = JSON.parse(inputJson || '{}')
      if (parsed === null || typeof parsed !== 'object' || Array.isArray(parsed)) {
        throw new Error('must be a JSON object')
      }
    } catch (e) {
      setJsonError(e instanceof Error ? e.message : 'Invalid JSON')
      return
    }
    setJsonError(null)
    run.mutate(parsed)
  }

  return (
    <div
      className="absolute right-0 top-0 bottom-0 w-80 border-l border-surface-800 bg-surface-900 shadow-xl p-4 space-y-4 overflow-y-auto z-20"
      data-testid="test-drawer"
    >
      <div className="flex items-center justify-between">
        <h3 className="font-medium">Run / Test</h3>
        <button
          type="button"
          onClick={onClose}
          className="text-surface-400 hover:text-white text-sm"
          aria-label="Close test drawer"
        >
          ✕
        </button>
      </div>
      <p className="text-xs text-surface-500">
        This starts a real run with the input below. It spends real budget and writes a real run record.
      </p>
      <label className="block">
        <span className="text-xs font-medium text-surface-300">Trigger input (JSON)</span>
        <textarea
          value={inputJson}
          onChange={(e) => setInputJson(e.target.value)}
          rows={8}
          className="input-field w-full mt-1 py-1.5 text-sm font-mono"
          data-testid="test-drawer-input"
        />
      </label>
      {jsonError && <p className="text-xs text-red-400">{jsonError}</p>}
      <button
        type="button"
        onClick={startRun}
        disabled={run.isPending}
        className="btn-primary w-full"
        data-testid="test-drawer-run"
      >
        {run.isPending ? 'Starting…' : 'Run'}
      </button>
      {lastRun && (
        <div className="rounded-lg border border-surface-700/50 bg-surface-800/50 px-3 py-2 text-xs">
          <p className="text-surface-300">
            Run started: <span className="font-mono">{lastRun.id.slice(0, 12)}…</span>
          </p>
          <p className="text-surface-500 mt-1">Status: {lastRun.status} — see the Executions tab for the live graph.</p>
        </div>
      )}
    </div>
  )
}
