import { useCallback, useEffect, useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  Background,
  BackgroundVariant,
  Controls,
  MiniMap,
  ReactFlow,
  ReactFlowProvider,
  useReactFlow,
  type Connection,
} from '@xyflow/react'
import '@xyflow/react/dist/style.css'
import { PlayIcon } from '@/components/Icons'
import api, { getWorkflowNodeTypes } from '@/services/api'
import { useCanvasStore } from '@/stores/canvas'
import { apiErrorMessage, type WorkflowExecution } from '@/types/api'
import { toast } from '@/components/Toast'
import { cn } from '@/utils/cn'
import { getApiBaseUrl } from '@/utils/runtimeEnv'
import Palette from '@/components/canvas/Palette'
import NodeInspector from '@/components/canvas/NodeInspector'
import TestDrawer from '@/components/canvas/TestDrawer'
import { NodeCard, TriggerNode } from '@/components/canvas/NodeCard'
import { CanvasEdge } from '@/components/canvas/EdgeLabel'
import type { DagDefinition } from '@/types/canvas'
import type { WF } from './WorkflowDetail'

const nodeTypes = { canvas: NodeCard, trigger: TriggerNode }
const edgeTypes = { canvas: CanvasEdge }

/** Per-trigger summary next to the badge: the URL to copy, or the curl. */
function TriggerDetails({ wsId, workflow }: { wsId: string; workflow: WF }) {
  const [copied, setCopied] = useState<string | null>(null)
  const [webhookPath, setWebhookPath] = useState<string | null>(null)
  const type = (workflow.trigger_type || 'manual').toLowerCase()

  const getToken = useMutation({
    mutationFn: () =>
      api
        .get<{ webhook_path?: string }>(`/workspaces/${wsId}/workflows/${workflow.id}/webhook-token`)
        .then((r) => r.data),
    onSuccess: (data) => setWebhookPath(data.webhook_path || ''),
    onError: (err: unknown) => toast.error('Webhook URL', apiErrorMessage(err, 'Could not load webhook URL (Admin role required)')),
  })

  const copy = async (key: string, text: string) => {
    try {
      await navigator.clipboard.writeText(text)
      setCopied(key)
      setTimeout(() => setCopied(null), 1500)
    } catch {
      /* clipboard unavailable */
    }
  }

  if (type === 'webhook') {
    const url = webhookPath ? `${window.location.origin}${webhookPath}` : ''
    return (
      <>
        {webhookPath ? (
          <>
            <code className="font-mono text-xs text-surface-300 truncate max-w-xs" title={url}>
              {url}
            </code>
            <button type="button" onClick={() => copy('webhook', url)} className="btn-secondary text-xs py-1 px-2">
              {copied === 'webhook' ? '✓ Copied' : 'Copy URL'}
            </button>
            <button
              type="button"
              onClick={() => copy('webhook-test', `${url}?test=1`)}
              className="btn-secondary text-xs py-1 px-2"
              title="Test URL: fires a test execution, works for drafts too"
            >
              {copied === 'webhook-test' ? '✓ Copied' : 'Copy test URL'}
            </button>
          </>
        ) : (
          <button
            type="button"
            onClick={() => getToken.mutate()}
            disabled={getToken.isPending}
            className="btn-secondary text-xs py-1 px-2"
          >
            {getToken.isPending ? 'Generating…' : 'Get webhook URL'}
          </button>
        )}
      </>
    )
  }
  if (type === 'form') {
    const url = `${window.location.origin}/workflows/${workflow.id}/form`
    return (
      <>
        <code className="font-mono text-xs text-surface-300 truncate max-w-xs" title={url}>
          {url}
        </code>
        <button type="button" onClick={() => copy('form', url)} className="btn-secondary text-xs py-1 px-2">
          {copied === 'form' ? '✓ Copied' : 'Copy form URL'}
        </button>
        <a href={url} target="_blank" rel="noreferrer" className="btn-secondary text-xs py-1 px-2">
          Open form
        </a>
      </>
    )
  }
  if (type === 'schedule') {
    return (
      <code className="font-mono text-xs text-primary-400">
        {workflow.schedule_cron}
        {workflow.schedule_timezone ? ` (${workflow.schedule_timezone})` : ''}
      </code>
    )
  }
  const curl = `curl -X POST ${getApiBaseUrl()}/workspaces/${wsId}/workflows/${workflow.id}/execute -H "Authorization: Bearer $AGENTOS_API_KEY" -H "Content-Type: application/json" -d '{"input_data": {}}'`
  return (
    <button type="button" onClick={() => copy('curl', curl)} className="btn-secondary text-xs py-1 px-2" title={curl}>
      {copied === 'curl' ? '✓ Copied' : 'Copy curl'}
    </button>
  )
}

export default function WorkflowCanvas({ wsId, workflow }: { wsId: string; workflow: WF }) {
  return (
    <ReactFlowProvider>
      <WorkflowCanvasInner wsId={wsId} workflow={workflow} />
    </ReactFlowProvider>
  )
}

function WorkflowCanvasInner({ wsId, workflow }: { wsId: string; workflow: WF }) {
  const qc = useQueryClient()
  const reactFlow = useReactFlow()
  const wrapperRef = useRef<HTMLDivElement>(null)
  const [testDrawerOpen, setTestDrawerOpen] = useState(false)
  const saveRef = useRef<() => void>(() => {})

  const nodes = useCanvasStore((s) => s.nodes)
  const edges = useCanvasStore((s) => s.edges)
  const dirty = useCanvasStore((s) => s.dirty)
  const validationErrors = useCanvasStore((s) => s.validationErrors)
  const canUndo = useCanvasStore((s) => s.canUndo)
  const canRedo = useCanvasStore((s) => s.canRedo)
  const pendingConnectionFrom = useCanvasStore((s) => s.pendingConnectionFrom)
  const loadDag = useCanvasStore((s) => s.loadDag)
  const setNodeTypes = useCanvasStore((s) => s.setNodeTypes)
  const applyNodeChanges = useCanvasStore((s) => s.applyNodeChanges)
  const applyEdgeChanges = useCanvasStore((s) => s.applyEdgeChanges)
  const commitDrag = useCanvasStore((s) => s.commitDrag)
  const addNode = useCanvasStore((s) => s.addNode)
  const removeNode = useCanvasStore((s) => s.removeNode)
  const duplicateNode = useCanvasStore((s) => s.duplicateNode)
  const selectNode = useCanvasStore((s) => s.selectNode)
  const connectNodes = useCanvasStore((s) => s.connectNodes)
  const applyAutoLayout = useCanvasStore((s) => s.applyAutoLayout)
  const undo = useCanvasStore((s) => s.undo)
  const redo = useCanvasStore((s) => s.redo)
  const markSaved = useCanvasStore((s) => s.markSaved)
  const toDag = useCanvasStore((s) => s.toDag)

  const { data: registry } = useQuery({
    queryKey: ['workflow-node-types', wsId],
    queryFn: () => getWorkflowNodeTypes(wsId),
    enabled: !!wsId,
    staleTime: 5 * 60_000,
  })

  const { data: execs } = useQuery({
    queryKey: ['wf-executions', workflow.id],
    queryFn: () =>
      api
        .get<WorkflowExecution[]>(`/workspaces/${wsId}/workflows/${workflow.id}/executions`)
        .then((r) => r.data),
    enabled: !!workflow.id && !!wsId,
  })

  // Load the DAG once the registry is in (positions are computed for
  // nodes that have none). Reloads only when the workflow changes.
  const loadedForRef = useRef<string | null>(null)
  useEffect(() => {
    if (!registry || loadedForRef.current === workflow.id) return
    loadedForRef.current = workflow.id
    loadDag((workflow.dag_definition as DagDefinition) || { nodes: [], edges: [] }, registry, workflow.trigger_type)
  }, [registry, workflow.id, workflow.dag_definition, workflow.trigger_type, loadDag])
  useEffect(() => {
    if (registry) setNodeTypes(registry)
  }, [registry, setNodeTypes])

  const saveMutation = useMutation({
    mutationFn: (dag: DagDefinition) =>
      api.patch(`/workspaces/${wsId}/workflows/${workflow.id}`, { dag_definition: dag }).then((r) => r.data),
    onSuccess: () => {
      markSaved()
      qc.invalidateQueries({ queryKey: ['workflows', wsId] })
      toast.success('Canvas saved', 'The workflow DAG is updated.')
    },
    onError: (err: unknown) => toast.error('Could not save canvas', apiErrorMessage(err)),
  })

  const save = useCallback(() => {
    if (saveMutation.isPending || validationErrors.length > 0) return
    saveMutation.mutate(toDag())
  }, [toDag, saveMutation, validationErrors])
  useEffect(() => {
    saveRef.current = save
  }, [save])

  // Autosave 2 seconds after the last change, only while the DAG is
  // client-side valid. An invalid DAG never reaches the server: the
  // top bar shows the first error and the node cards show theirs.
  useEffect(() => {
    if (!dirty || validationErrors.length > 0) return
    const t = setTimeout(() => saveRef.current(), 2000)
    return () => clearTimeout(t)
  }, [dirty, validationErrors, nodes, edges])

  // Keyboard: Delete removes the node, Ctrl+Z / Ctrl+Shift+Z undo/redo,
  // Ctrl+D duplicates, Ctrl+S saves. Never fires inside a text field.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const target = e.target as HTMLElement | null
      if (target && (target.tagName === 'INPUT' || target.tagName === 'TEXTAREA' || target.tagName === 'SELECT' || target.isContentEditable)) {
        return
      }
      const mod = e.metaKey || e.ctrlKey
      if (mod && e.key.toLowerCase() === 's') {
        e.preventDefault()
        saveRef.current()
      } else if (mod && e.key.toLowerCase() === 'z' && !e.shiftKey) {
        e.preventDefault()
        undo()
      } else if (mod && (e.key.toLowerCase() === 'y' || (e.key.toLowerCase() === 'z' && e.shiftKey))) {
        e.preventDefault()
        redo()
      } else if (mod && e.key.toLowerCase() === 'd') {
        e.preventDefault()
        const sel = useCanvasStore.getState().selectedNodeId
        if (sel) duplicateNode(sel)
      } else if (e.key === 'Delete' || e.key === 'Backspace') {
        const sel = useCanvasStore.getState().selectedNodeId
        if (sel) {
          e.preventDefault()
          removeNode(sel)
        }
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [undo, redo, duplicateNode, removeNode])

  const onConnect = useCallback(
    (connection: Connection) => {
      if (!connection.source || !connection.target) return
      connectNodes(connection.source, connection.target, connection.sourceHandle)
    },
    [connectNodes],
  )

  const onDrop = useCallback(
    (e: React.DragEvent) => {
      e.preventDefault()
      const type = e.dataTransfer.getData('application/agentos-node-type')
      if (!type) return
      const position = reactFlow.screenToFlowPosition({ x: e.clientX, y: e.clientY })
      addNode(type, position)
    },
    [reactFlow, addNode],
  )

  const pickFromPalette = useCallback(
    (type: string) => {
      const state = useCanvasStore.getState()
      const fromId = state.pendingConnectionFrom
      if (fromId) {
        // Connect mode: put the new node just right of its source so the
        // edge reads left to right and nothing stacks on the trigger.
        const from = state.nodes.find((n) => n.id === fromId)
        if (from) {
          addNode(type, { x: from.position.x + 300, y: from.position.y })
          return
        }
      }
      // Plain add: pane centre, nudged per node so repeated clicks never
      // stack nodes on top of each other (fitView centres the first node).
      const el = wrapperRef.current
      const centre = el
        ? reactFlow.screenToFlowPosition({ x: el.clientWidth / 2, y: el.clientHeight / 2 })
        : { x: 80, y: 80 }
      const nudge = (state.nodes.length % 5) * 40
      addNode(type, { x: centre.x + nudge, y: centre.y + nudge })
    },
    [reactFlow, addNode],
  )

  const execList: WorkflowExecution[] = Array.isArray(execs) ? execs : []
  const lastRun = execList[0]
  const firstError = validationErrors[0]

  return (
    <div className="space-y-3" data-testid="workflow-canvas">
      {/* Top bar: trigger badge, dirty state, save, run/test, tidy up. */}
      <div className="flex items-center gap-2 flex-wrap">
        <span className="text-[10px] font-semibold text-amber-400 bg-amber-500/10 border border-amber-500/20 rounded-full px-2 py-0.5 uppercase">
          {workflow.trigger_type || 'manual'} trigger
        </span>
        <TriggerDetails wsId={wsId} workflow={workflow} />
        <span className={cn('text-xs', dirty ? 'text-amber-400' : 'text-surface-500')}>
          {dirty ? '● Unsaved changes' : 'Saved'}
        </span>
        {firstError && <span className="text-xs text-red-400 truncate max-w-xs">{firstError}</span>}
        <div className="ml-auto flex items-center gap-2">
          {lastRun && lastRun.total_cost_usd != null && (
            <span className="chip text-xs" title="Cost of the last run">
              Last run: ${Number(lastRun.total_cost_usd).toFixed(4)}
            </span>
          )}
          <button
            type="button"
            onClick={undo}
            disabled={!canUndo}
            className="btn-secondary text-xs py-1.5 px-3 disabled:opacity-40"
            title="Undo (Ctrl+Z)"
          >
            Undo
          </button>
          <button
            type="button"
            onClick={redo}
            disabled={!canRedo}
            className="btn-secondary text-xs py-1.5 px-3 disabled:opacity-40"
            title="Redo (Ctrl+Shift+Z)"
          >
            Redo
          </button>
          <button
            type="button"
            onClick={applyAutoLayout}
            className="btn-secondary text-xs py-1.5 px-3"
            title="Auto-arrange nodes"
          >
            Tidy Up
          </button>
          <button
            type="button"
            onClick={() => setTestDrawerOpen(true)}
            disabled={validationErrors.length > 0}
            className="btn-secondary flex items-center gap-1.5 text-xs py-1.5 px-3 disabled:opacity-40"
            title={validationErrors.length > 0 ? firstError : 'Run this workflow with test input'}
            data-testid="canvas-run-test"
          >
            <PlayIcon size={13} /> Run / Test
          </button>
          <button
            type="button"
            onClick={() => save()}
            disabled={!dirty || validationErrors.length > 0 || saveMutation.isPending}
            title={validationErrors.length > 0 ? firstError : 'Save the canvas DAG'}
            className="btn-primary text-xs py-1.5 px-3 disabled:opacity-40"
            data-testid="canvas-save"
          >
            {saveMutation.isPending ? 'Saving…' : 'Save'}
          </button>
        </div>
      </div>

      <div className="flex rounded-xl border border-surface-800 overflow-hidden bg-surface-950 h-[calc(100vh-280px)] min-h-[520px]">
        <Palette nodeTypes={registry || []} onPick={pickFromPalette} />
        <div
          ref={wrapperRef}
          className="flex-1 relative min-w-0"
          onDrop={onDrop}
          onDragOver={(e) => {
            e.preventDefault()
            e.dataTransfer.dropEffect = 'move'
          }}
        >
          <ReactFlow
            nodes={nodes}
            edges={edges}
            onNodesChange={applyNodeChanges}
            onEdgesChange={applyEdgeChanges}
            onConnect={onConnect}
            onNodeClick={(_, node) => selectNode(node.id)}
            onPaneClick={() => selectNode(null)}
            onNodeDragStop={commitDrag}
            nodeTypes={nodeTypes}
            edgeTypes={edgeTypes}
            deleteKeyCode={null}
            fitView
            fitViewOptions={{ padding: 0.2 }}
            colorMode="dark"
            proOptions={{ hideAttribution: false }}
          >
            <Background variant={BackgroundVariant.Dots} gap={20} size={1} />
            <Controls position="bottom-left" />
            <MiniMap position="bottom-right" pannable zoomable />
          </ReactFlow>
          {pendingConnectionFrom && (
            <p className="absolute top-3 left-1/2 -translate-x-1/2 text-xs bg-primary-500/15 border border-primary-500/40 text-primary-300 rounded-full px-3 py-1.5 z-10">
              Pick a node from the palette to connect it after the selected node
            </p>
          )}
          {testDrawerOpen && (
            <TestDrawer wsId={wsId} workflowId={workflow.id} onClose={() => setTestDrawerOpen(false)} />
          )}
        </div>
        <NodeInspector
          wsId={wsId}
          nodeTypes={registry || []}
          workflow={{
            id: workflow.id,
            name: workflow.name,
            status: workflow.status,
            trigger_type: workflow.trigger_type,
            trigger_config: workflow.trigger_config,
            schedule_cron: workflow.schedule_cron,
            schedule_timezone: workflow.schedule_timezone,
            version: workflow.version,
          }}
        />
      </div>
      <p className="text-[11px] text-surface-500">
        The canvas edits the stored DAG; the engine runs the same DAG. Save is explicit (Ctrl+S) with autosave 2s after
        the last change. Delete removes the selected node, Ctrl+D duplicates it.
      </p>
    </div>
  )
}
