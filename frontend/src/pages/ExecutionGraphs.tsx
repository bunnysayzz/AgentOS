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
import type { ExecutionGraph } from '@/types/api'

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

  const { data: graph, isLoading } = useQuery({
    queryKey: ['execution-graph', wsId, loadedExec],
    queryFn: () => api.get<ExecutionGraph>(`/workspaces/${wsId}/executions/${loadedExec}/graph`).then((r) => r.data),
    enabled: !!wsId && !!loadedExec,
  })

  return (
    <div className="space-y-6">
      <PageHeader title="Execution Graphs" subtitle="Node-level execution tracing" workspacePicker />

      <div className="flex gap-2">
        <input type="text" placeholder="Paste an execution ID or open one from Workflows..." value={executionId} onChange={(e) => setExecutionId(e.target.value)} onKeyDown={(e) => { if (e.key === 'Enter') loadExec(executionId) }} className="input-field flex-1" />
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
