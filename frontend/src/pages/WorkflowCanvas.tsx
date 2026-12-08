import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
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
import {
  fetchCanvasExecution,
  runCanvasSingleNode,
  type CanvasExecution,
} from '@/services/graphql'
import { useCanvasStore } from '@/stores/canvas'
import { useConfirmStore } from '@/stores/confirmStore'
import { apiErrorMessage, isApiError, type WorkflowExecution } from '@/types/api'
import { toast } from '@/stores/toastStore'
import { cn } from '@/utils/cn'
import { getApiBaseUrl } from '@/utils/runtimeEnv'
import Palette from '@/components/canvas/Palette'
import ErrorBoundary from '@/components/ErrorBoundary'
import NodeInspector from '@/components/canvas/NodeInspector'
import TestDrawer from '@/components/canvas/TestDrawer'
import TemplatePicker from '@/components/canvas/TemplatePicker'
import type { CanvasTemplate } from '@/components/canvas/templates'
import { NodeCard, TriggerNode } from '@/components/canvas/NodeCard'
import { CanvasEdge } from '@/components/canvas/EdgeLabel'
import type { DagDefinition } from '@/types/canvas'
import type { WF } from './WorkflowDetail'
import { keys } from '@/api/keys'

const nodeTypes = { canvas: NodeCard, trigger: TriggerNode }
const edgeTypes = { canvas: CanvasEdge }

/** Per-trigger summary next to the badge: the URL to copy, or the curl. */
function TriggerDetails({ wsId, workflow }: { wsId: string; workflow: WF }) {
  const [copied, setCopied] = useState<string | null>(null)
  const [webhookPath, setWebhookPath] = useState<string | null>(null)
  const type = (workflow.trigger_type || 'manual').toLowerCase()

  // The webhook token is Admin-only, so the button is only offered to
  // callers who can use it. While the check loads the button stays
  // (the common admin case never flashes); once it answers false the
  // button is replaced by a note instead of a 403 toast.
  const { data: webhookAccess } = useQuery({
    queryKey: keys.webhookAccess(wsId, workflow.id),
    queryFn: () =>
      api
        .get<{ can_manage_webhook?: boolean }>(`/workspaces/${wsId}/workflows/${workflow.id}/webhook-access`)
        .then((r) => r.data),
    enabled: type === 'webhook',
    staleTime: 5 * 60_000,
  })
  const canManageWebhook = webhookAccess ? webhookAccess.can_manage_webhook !== false : true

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
        ) : canManageWebhook ? (
          <button
            type="button"
            onClick={() => getToken.mutate()}
            disabled={getToken.isPending}
            className="btn-secondary text-xs py-1 px-2"
          >
            {getToken.isPending ? 'Generating…' : 'Get webhook URL'}
          </button>
        ) : (
          <span className="text-xs text-surface-500">Webhook URL needs a workspace Admin.</span>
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
  // Below lg the palette and inspector are overlays over the canvas
  // instead of flex siblings (R-P0-1): side by side they leave the
  // canvas pane zero width at 375/768px. Toggled from the top bar
  // below lg; at lg and up both panels are always visible.
  const [paletteOpen, setPaletteOpen] = useState(false)
  const [inspectorOpen, setInspectorOpen] = useState(false)
  const [templatePickerOpen, setTemplatePickerOpen] = useState(false)
  // Which hard error the autosave-paused notice was dismissed for;
  // a new error shows it again.
  const [autosaveNoteDismissedFor, setAutosaveNoteDismissedFor] = useState<string | null>(null)
  const saveRef = useRef<() => void>(() => {})
  // Latest workflow version this tab knows about: every save sends
  // it as expected_version, and every successful PATCH (save or pin)
  // moves it to the version the server returned, so a save is never
  // based on a version this tab already overwrote.
  const versionRef = useRef(workflow.version ?? 1)
  useEffect(() => {
    if (workflow.version != null && workflow.version > versionRef.current) {
      versionRef.current = workflow.version
    }
  }, [workflow.version])

  // ── C7 run mode: a watched test run, polled every 2s until terminal.
  const [activeExecutionId, setActiveExecutionId] = useState<string | null>(null)
  const [runMode, setRunMode] = useState(false)
  const [debug, setDebug] = useState<{ executionId: string; input: Record<string, unknown> } | null>(null)
  const [rerunningNodeId, setRerunningNodeId] = useState<string | null>(null)

  const { data: activeExecution } = useQuery({
    queryKey: keys.canvasExecution(wsId, workflow.id, activeExecutionId),
    queryFn: () =>
      fetchCanvasExecution({
        workspaceId: wsId,
        workflowId: workflow.id,
        executionId: activeExecutionId as string,
      }),
    enabled: !!activeExecutionId && !!wsId && !!workflow.id,
    refetchInterval: (query) => {
      const status = (query.state.data as CanvasExecution | undefined)?.status
      return status && ['completed', 'failed', 'cancelled'].includes(status) ? false : 2000
    },
  })

  const nodes = useCanvasStore((s) => s.nodes)
  const edges = useCanvasStore((s) => s.edges)
  const dirty = useCanvasStore((s) => s.dirty)
  const validationErrors = useCanvasStore((s) => s.validationErrors)
  const validationWarnings = useCanvasStore((s) => s.validationWarnings)
  const copiedNode = useCanvasStore((s) => s.copiedNode)
  const selectedNodeId = useCanvasStore((s) => s.selectedNodeId)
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
  const copyNode = useCanvasStore((s) => s.copyNode)
  const pasteNode = useCanvasStore((s) => s.pasteNode)
  const applyTemplate = useCanvasStore((s) => s.applyTemplate)
  const selectNode = useCanvasStore((s) => s.selectNode)
  const connectNodes = useCanvasStore((s) => s.connectNodes)
  const applyAutoLayout = useCanvasStore((s) => s.applyAutoLayout)
  const undo = useCanvasStore((s) => s.undo)
  const redo = useCanvasStore((s) => s.redo)
  const markSaved = useCanvasStore((s) => s.markSaved)
  const toDag = useCanvasStore((s) => s.toDag)

  const { data: registry } = useQuery({
    queryKey: keys.workflowNodeTypes(wsId),
    queryFn: () => getWorkflowNodeTypes(wsId),
    enabled: !!wsId,
    staleTime: 5 * 60_000,
  })

  const { data: execs } = useQuery({
    queryKey: keys.wfExecutions(workflow.id),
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
      api
        .patch(`/workspaces/${wsId}/workflows/${workflow.id}`, {
          dag_definition: dag,
          expected_version: versionRef.current,
        })
        .then((r) => r.data),
    onSuccess: (data) => {
      if (typeof data?.version === 'number') versionRef.current = data.version
      markSaved()
      qc.invalidateQueries({ queryKey: keys.workflows(wsId) })
      toast.success('Canvas saved', 'The workflow DAG is updated.')
    },
    onError: (err: unknown) => {
      if (isApiError(err) && err.response?.status === 409) {
        // Another tab or user saved a newer version. Refresh the
        // workflow so the next save is based on it; the canvas keeps
        // the user's unsaved edits, it never reloads under them.
        qc.invalidateQueries({ queryKey: keys.workflows(wsId) })
        toast.error(
          'Canvas changed elsewhere',
          'Someone saved a newer version of this workflow. Reload the page, then reapply your changes.',
        )
        return
      }
      toast.error('Could not save canvas', apiErrorMessage(err))
    },
  })

  // Template apply (C8): a template built for another trigger switches
  // this workflow's trigger first, so the template's trigger refs
  // resolve; the DAG itself replaces the canvas (one undo away).
  const applyTemplateMutation = useMutation({
    mutationFn: async (template: CanvasTemplate) => {
      const mismatch =
        template.triggerType !== (workflow.trigger_type || 'manual').toLowerCase()
      if (mismatch) {
        await api.patch(`/workspaces/${wsId}/workflows/${workflow.id}`, {
          trigger_type: template.triggerType,
          ...(template.triggerConfig ? { trigger_config: template.triggerConfig } : {}),
        })
      }
      return template
    },
    onSuccess: (template) => {
      applyTemplate(template.dag, template.triggerType)
      qc.invalidateQueries({ queryKey: keys.workflows(wsId) })
      setTemplatePickerOpen(false)
      toast.success('Template applied', `"${template.name}" is on the canvas. Bind your agents, then save.`)
    },
    onError: (err: unknown) => toast.error('Could not apply template', apiErrorMessage(err)),
  })

  const save = useCallback(() => {
    if (saveMutation.isPending || validationErrors.length > 0) return
    saveMutation.mutate(toDag())
  }, [toDag, saveMutation, validationErrors])
  useEffect(() => {
    saveRef.current = save
  }, [save])

  // Autosave 2 seconds after the last change, only while the DAG is
  // client-side valid. A disconnected node is a warning, not an error,
  // so it no longer pauses autosave: valid edits save on schedule, and
  // a hard error shows the dismissible notice below instead of the
  // canvas silently sitting unsaved.
  useEffect(() => {
    if (!dirty || validationErrors.length > 0) return
    const t = setTimeout(() => saveRef.current(), 2000)
    return () => clearTimeout(t)
  }, [dirty, validationErrors, nodes, edges])

  // Leaving with unsaved changes warns instead of silently discarding
  // them (C-P2-3): refresh/close/tab-away via beforeunload, in-app
  // navigation via the router blocker below.
  useEffect(() => {
    if (!dirty) return
    const onBeforeUnload = (e: BeforeUnloadEvent) => {
      e.preventDefault()
      e.returnValue = ''
    }
    window.addEventListener('beforeunload', onBeforeUnload)
    return () => window.removeEventListener('beforeunload', onBeforeUnload)
  }, [dirty])

  // In-app navigation guard (C-P2-3). The app uses a plain BrowserRouter,
  // which has no useBlocker, and this router version dropped history.block,
  // so the guard intercepts plain left-clicks on in-app links while the
  // canvas is dirty (capture phase, before React Router sees the click).
  // Confirming navigates to the clicked link; cancelling stays put.
  // Refresh/close/tab-away is covered by the beforeunload guard above.
  const navigate = useNavigate()
  const pendingNavRef = useRef<string | null>(null)
  useEffect(() => {
    if (!dirty) return
    const onClick = (e: MouseEvent) => {
      if (e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return
      const anchor = (e.target as HTMLElement | null)?.closest?.('a[href]')
      if (!anchor) return
      const href = anchor.getAttribute('href') || ''
      if (!href.startsWith('/') || href.startsWith('//')) return
      if (anchor.getAttribute('target') === '_blank') return
      let url: URL
      try {
        url = new URL(href, window.location.origin)
      } catch {
        return
      }
      if (url.pathname === window.location.pathname && url.search === window.location.search) return
      e.preventDefault()
      e.stopPropagation()
      if (pendingNavRef.current) return
      const dest = url.pathname + url.search + url.hash
      pendingNavRef.current = dest
      useConfirmStore.getState().show({
        title: 'Leave without saving?',
        message: 'You have unsaved canvas changes. Leaving now discards them.',
        variant: 'warning',
        confirmText: 'Leave anyway',
        cancelText: 'Stay',
        onConfirm: () => {
          const target = pendingNavRef.current
          pendingNavRef.current = null
          if (target) navigate(target)
        },
        onCancel: () => {
          pendingNavRef.current = null
        },
      })
    }
    window.addEventListener('click', onClick, true)
    return () => window.removeEventListener('click', onClick, true)
  }, [dirty, navigate])

  // Keyboard: Delete removes the node, Ctrl+Z / Ctrl+Shift+Z undo/redo,
  // Ctrl+D duplicates, Ctrl+C / Ctrl+V copy/paste. There is no manual
  // save: autosave above is the only save path. Never fires inside a
  // text field.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const target = e.target as HTMLElement | null
      if (target && (target.tagName === 'INPUT' || target.tagName === 'TEXTAREA' || target.tagName === 'SELECT' || target.isContentEditable)) {
        return
      }
      const mod = e.metaKey || e.ctrlKey
      if (mod && e.key.toLowerCase() === 'z' && !e.shiftKey) {
        e.preventDefault()
        undo()
      } else if (mod && (e.key.toLowerCase() === 'y' || (e.key.toLowerCase() === 'z' && e.shiftKey))) {
        e.preventDefault()
        redo()
      } else if (mod && e.key.toLowerCase() === 'd') {
        e.preventDefault()
        const sel = useCanvasStore.getState().selectedNodeId
        if (sel) duplicateNode(sel)
      } else if (mod && e.key.toLowerCase() === 'c') {
        e.preventDefault()
        const sel = useCanvasStore.getState().selectedNodeId
        if (sel) copyNode(sel)
      } else if (mod && e.key.toLowerCase() === 'v') {
        e.preventDefault()
        pasteNode()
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
  }, [undo, redo, duplicateNode, copyNode, pasteNode, removeNode])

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
          setPaletteOpen(false)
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
      // On a narrow screen the palette is an overlay: picking a node
      // closes it so the user sees the node land on the canvas.
      setPaletteOpen(false)
    },
    [reactFlow, addNode],
  )

  const execList: WorkflowExecution[] = Array.isArray(execs) ? execs : []
  const lastRun = execList[0]
  const firstError = validationErrors[0]
  const firstWarning = validationWarnings[0]
  const showAutosaveNote =
    dirty && validationErrors.length > 0 && autosaveNoteDismissedFor !== firstError

  // ── C7 run overlay: the polled execution's per-node rows, keyed by
  // DAG node id, merged onto the store nodes for display only. The
  // store nodes are never mutated by a run.
  const runNodeById = useMemo(() => {
    const map = new Map<string, NonNullable<CanvasExecution['nodes']>[number]>()
    for (const n of activeExecution?.nodes ?? []) map.set(n.node_id, n)
    return map
  }, [activeExecution])

  const displayNodes = useMemo(() => {
    if (!runMode || runNodeById.size === 0) return nodes
    return nodes.map((n) => {
      const rn = runNodeById.get(n.id)
      if (!rn) return n
      const tokens =
        rn.prompt_tokens != null || rn.completion_tokens != null
          ? (rn.prompt_tokens ?? 0) + (rn.completion_tokens ?? 0)
          : null
      return {
        ...n,
        data: {
          ...n.data,
          run: {
            status: rn.status,
            tokens,
            cost: rn.cost_usd,
            error: rn.error_message,
            durationMs: rn.duration_ms,
          },
        },
      }
    })
  }, [nodes, runNodeById, runMode])

  // Empty canvas = only the trigger node. Used for the fitView cap
  // below and the empty-state hint: one shared check, not two.
  const isEmptyCanvas = nodes.every((n) => n.id === 'trigger')

  const runTerminal =
    !!activeExecution && ['completed', 'failed', 'cancelled'].includes(activeExecution.status)
  const runFailed = activeExecution?.status === 'failed'
  const runAwaitingApproval = activeExecution?.status === 'awaiting_approval'
  const failedNode = runFailed
    ? (activeExecution?.nodes ?? []).find((n) => n.status === 'failed')
    : undefined
  const pinnedUsed = useMemo(() => {
    const pinData = (workflow.dag_definition as { pinData?: Record<string, unknown> } | undefined)?.pinData
    if (!pinData || !activeExecution) return []
    const completed = new Set(
      (activeExecution.nodes ?? []).filter((n) => n.status === 'completed').map((n) => n.node_id),
    )
    return Object.keys(pinData).filter((id) => completed.has(id))
  }, [workflow.dag_definition, activeExecution])

  // When the watched run reaches a terminal status, refresh the
  // executions list so the Executions tab agrees with the canvas.
  const terminalRef = useRef(false)
  useEffect(() => {
    if (runTerminal && !terminalRef.current) {
      terminalRef.current = true
      qc.invalidateQueries({ queryKey: keys.wfExecutions(workflow.id) })
    }
    if (!runTerminal) terminalRef.current = false
  }, [runTerminal, qc, workflow.id])

  const startWatching = useCallback((executionId: string) => {
    setActiveExecutionId(executionId)
    setRunMode(true)
    setTestDrawerOpen(false)
    // A new run consumes the debug pin: the failed input stays in the
    // drawer editor, but the banner no longer claims it is pinned.
    setDebug(null)
  }, [])

  const stopWatching = useCallback(() => {
    setRunMode(false)
    setActiveExecutionId(null)
  }, [])

  const rerunNode = useMutation({
    mutationFn: ({ nodeId, inputOverride }: { nodeId: string; inputOverride?: Record<string, unknown> | null }) =>
      runCanvasSingleNode({
        workspaceId: wsId,
        workflowId: workflow.id,
        executionId: (activeExecution?.id || lastRun?.id) as string,
        nodeId,
        ...(inputOverride ? { inputOverride } : {}),
      }),
    onMutate: ({ nodeId }) => setRerunningNodeId(nodeId),
    onSettled: () => setRerunningNodeId(null),
    onSuccess: (execution) => {
      toast.success('Node re-run started', 'Upstream outputs are replayed, only this node onward runs.')
      startWatching(execution.id)
    },
    onError: (err: unknown) => toast.error('Re-run failed', apiErrorMessage(err)),
  })

  const approveRun = useMutation({
    mutationFn: (decision: 'approve' | 'reject') =>
      api
        .post(`/workspaces/${wsId}/workflows/${workflow.id}/executions/${activeExecutionId}/approve`, {
          decision,
        })
        .then((r) => r.data),
    onSuccess: () => {
      toast.success('Decision recorded', 'The run continues from the approval gate.')
      qc.invalidateQueries({ queryKey: keys.canvasExecution(wsId, workflow.id, activeExecutionId) })
    },
    onError: (err: unknown) => toast.error('Approval failed', apiErrorMessage(err)),
  })

  const patchPinData = useMutation({
    mutationFn: (pinData: Record<string, unknown>) => {
      const dag = toDag()
      return api
        .patch(`/workspaces/${wsId}/workflows/${workflow.id}`, {
          dag_definition: { ...dag, pinData },
          expected_version: versionRef.current,
        })
        .then((r) => r.data)
    },
    onSuccess: (data) => {
      if (typeof data?.version === 'number') versionRef.current = data.version
      qc.invalidateQueries({ queryKey: keys.workflows(wsId) })
    },
    onError: (err: unknown) => toast.error('Could not save pin', apiErrorMessage(err)),
  })

  const pinNode = useCallback(
    (nodeId: string, output: unknown) => {
      const dag = toDag()
      const pinData = { ...((dag.pinData as Record<string, unknown> | undefined) || {}), [nodeId]: output }
      patchPinData.mutate(pinData)
    },
    [toDag, patchPinData],
  )

  const unpinNode = useCallback(
    (nodeId: string) => {
      const dag = toDag()
      const pinData = { ...((dag.pinData as Record<string, unknown> | undefined) || {}) }
      delete pinData[nodeId]
      patchPinData.mutate(pinData)
    },
    [toDag, patchPinData],
  )

  const debugRun = useCallback(() => {
    if (!activeExecution) return
    const input =
      activeExecution.input_data && typeof activeExecution.input_data === 'object' && !Array.isArray(activeExecution.input_data)
        ? (activeExecution.input_data as Record<string, unknown>)
        : {}
    setDebug({ executionId: activeExecution.id, input })
    setTestDrawerOpen(true)
  }, [activeExecution])

  // The finished execution the inspector can re-run from: the watched
  // one, once terminal. It carries the per-node outputs the pin action
  // needs; older runs live on the Executions tab.
  const inspectorExecution = runTerminal && activeExecution ? activeExecution : null

  return (
    <div className="space-y-3" data-testid="workflow-canvas">
      {/* Top bar: trigger badge, dirty state, run/test, tidy up.
          Saving is autosave only: 2s after the last change. */}
      <div className="flex items-center gap-2 flex-wrap">
        <span className="text-[10px] font-semibold text-amber-400 bg-amber-500/10 border border-amber-500/20 rounded-full px-2 py-0.5 uppercase">
          {workflow.trigger_type || 'manual'} trigger
        </span>
        <TriggerDetails wsId={wsId} workflow={workflow} />
        <span className={cn('text-xs', dirty ? 'text-amber-400' : 'text-surface-500')}>
          {dirty ? '● Unsaved changes' : 'Saved'}
        </span>
        {firstError && <span className="text-xs text-red-400 truncate max-w-xs">{firstError}</span>}
        {!firstError && firstWarning && (
          <span className="text-xs text-amber-400 truncate max-w-xs" title={firstWarning}>
            {firstWarning}
          </span>
        )}
        <div className="ml-auto flex items-center gap-2">
          {/* Below lg the palette and inspector are overlays, toggled
              here; at lg and up they sit beside the canvas as usual. */}
          <button
            type="button"
            onClick={() => setPaletteOpen((v) => !v)}
            className="btn-secondary text-xs py-1.5 px-3 lg:hidden"
            aria-expanded={paletteOpen}
            data-testid="canvas-palette-toggle"
          >
            Nodes
          </button>
          <button
            type="button"
            onClick={() => setInspectorOpen((v) => !v)}
            className="btn-secondary text-xs py-1.5 px-3 lg:hidden"
            aria-expanded={inspectorOpen}
            data-testid="canvas-inspector-toggle"
          >
            Inspector
          </button>
          {lastRun && lastRun.total_cost_usd != null && (
            <span className="chip text-xs" title="Cost of the last run">
              Last run: ${Number(lastRun.total_cost_usd).toFixed(4)}
            </span>
          )}
          <button
            type="button"
            onClick={() => setTemplatePickerOpen(true)}
            disabled={!registry}
            className="btn-secondary text-xs py-1.5 px-3 disabled:opacity-40"
            title="Start from a template"
            data-testid="canvas-templates"
          >
            Templates
          </button>
          <button
            type="button"
            onClick={() => selectedNodeId && copyNode(selectedNodeId)}
            disabled={!selectedNodeId}
            className="btn-secondary text-xs py-1.5 px-3 disabled:opacity-40"
            title="Copy selected node (Ctrl+C)"
            data-testid="canvas-copy"
          >
            Copy
          </button>
          <button
            type="button"
            onClick={() => pasteNode()}
            disabled={!copiedNode}
            className="btn-secondary text-xs py-1.5 px-3 disabled:opacity-40"
            title="Paste copied node (Ctrl+V)"
            data-testid="canvas-paste"
          >
            Paste
          </button>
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
        </div>
      </div>

      {/* Autosave is paused by a hard error: say so, with the error and
          a dismiss button, instead of leaving "Unsaved changes" sitting
          there with no explanation. */}
      {showAutosaveNote && (
        <div
          className="flex items-center gap-2 rounded-xl border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-xs text-amber-300"
          data-testid="autosave-paused-notice"
          role="status"
        >
          <span>Autosave is paused until this is fixed: {firstError}</span>
          <button
            type="button"
            onClick={() => setAutosaveNoteDismissedFor(firstError ?? null)}
            className="ml-auto btn-secondary text-xs py-1 px-2"
          >
            Dismiss
          </button>
        </div>
      )}

      {/* C7 run banner: live status, totals, trace, approval, debug. */}
      {runMode && activeExecution && (
        <div
          className="flex items-center gap-3 flex-wrap rounded-xl border border-surface-700/60 bg-surface-900 px-3 py-2 text-xs"
          data-testid="canvas-run-banner"
        >
          <span
            className={cn(
              'font-medium',
              activeExecution.status === 'completed' && 'text-emerald-400',
              activeExecution.status === 'failed' && 'text-red-400',
              activeExecution.status === 'running' && 'text-amber-400',
              activeExecution.status === 'awaiting_approval' && 'text-violet-400',
              !['completed', 'failed', 'running', 'awaiting_approval'].includes(activeExecution.status) &&
                'text-surface-300',
            )}
          >
            {activeExecution.status === 'running' ? '● Running…' : `Run ${activeExecution.status}`}
            {activeExecution.is_test ? ' (test)' : ''}
          </span>
          {activeExecution.total_tokens != null && (
            <span className="text-surface-300">{activeExecution.total_tokens} tokens</span>
          )}
          {activeExecution.total_cost_usd != null && (
            <span className="text-surface-300">${Number(activeExecution.total_cost_usd).toFixed(4)}</span>
          )}
          {failedNode && (
            <span className="text-red-400 truncate max-w-md" title={failedNode.error_message || undefined}>
              {failedNode.node_name || failedNode.node_id} failed: {failedNode.error_message || 'error'}
            </span>
          )}
          {pinnedUsed.length > 0 && (
            <span className="text-violet-300" title="Pinned outputs were reused instead of running those nodes">
              Pinned output reused for: {pinnedUsed.join(', ')}
            </span>
          )}
          {runAwaitingApproval && (
            <>
              <button
                type="button"
                onClick={() => approveRun.mutate('approve')}
                disabled={approveRun.isPending}
                className="btn-primary text-xs py-1 px-3 disabled:opacity-40"
                data-testid="canvas-run-approve"
              >
                Approve
              </button>
              <button
                type="button"
                onClick={() => approveRun.mutate('reject')}
                disabled={approveRun.isPending}
                className="btn-secondary text-xs py-1 px-3 disabled:opacity-40"
                data-testid="canvas-run-reject"
              >
                Reject
              </button>
            </>
          )}
          {runFailed && (
            <button
              type="button"
              onClick={debugRun}
              className="btn-secondary text-xs py-1 px-3"
              data-testid="canvas-debug-run"
            >
              Debug this run
            </button>
          )}
          <Link
            to={`/workspaces/${wsId}/workflows/${workflow.id}?tab=executions&execution=${activeExecution.id}`}
            className="text-primary-400 hover:underline"
            data-testid="canvas-run-trace"
          >
            View trace
          </Link>
          <button type="button" onClick={stopWatching} className="btn-secondary text-xs py-1 px-3 ml-auto">
            Stop watching
          </button>
        </div>
      )}

      <div className="relative flex rounded-xl border border-surface-800 overflow-hidden bg-surface-950 h-[calc(100vh-280px)] min-h-[520px]">
        {/* The palette stays mounted in run mode, disabled: unmounting
            it widened the canvas pane by its 240px and every node
            jumped left mid-run, while the user watches them light up. */}
        <Palette
          nodeTypes={registry || []}
          onPick={pickFromPalette}
          disabled={runMode}
          overlayOpen={paletteOpen}
          onCloseOverlay={() => setPaletteOpen(false)}
        />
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
            nodes={displayNodes}
            edges={edges}
            onNodesChange={applyNodeChanges}
            onEdgesChange={applyEdgeChanges}
            onConnect={onConnect}
            onNodeClick={(_, node) => {
              selectNode(node.id)
              // On a narrow screen the inspector is an overlay: tapping
              // a node opens it so the selection is editable.
              setInspectorOpen(true)
            }}
            onPaneClick={() => selectNode(null)}
            onNodeDragStop={commitDrag}
            nodeTypes={nodeTypes}
            edgeTypes={edgeTypes}
            deleteKeyCode={null}
            fitView
            // Empty canvas: cap fitView at 1x so the lone 180px trigger
            // renders at natural size, centered, with room around it.
            // Bare fitView zoomed it to the 2x cap (~360px wide).
            // Non-empty canvases keep the 2x cap.
            fitViewOptions={{ padding: 0.2, maxZoom: isEmptyCanvas ? 1 : 2 }}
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
          {!runMode && isEmptyCanvas && (
            <div className="absolute bottom-4 left-1/2 -translate-x-1/2 z-10 pointer-events-none">
              <div className="pointer-events-auto flex items-center gap-3 rounded-full border border-surface-700/60 bg-surface-900/90 px-4 py-2 text-xs shadow-lg whitespace-nowrap">
                <span className="text-surface-300">This workflow is empty.</span>
                <button
                  type="button"
                  onClick={() => setTemplatePickerOpen(true)}
                  disabled={!registry}
                  className="text-primary-400 hover:underline font-medium disabled:opacity-40"
                  data-testid="canvas-empty-templates"
                >
                  Start from a template
                </button>
                <span className="text-surface-500">or drag a node from the palette</span>
              </div>
            </div>
          )}
          {testDrawerOpen && (
            <TestDrawer
              wsId={wsId}
              workflow={workflow}
              lastInput={
                lastRun?.input_data && typeof lastRun.input_data === 'object' && !Array.isArray(lastRun.input_data)
                  ? (lastRun.input_data as Record<string, unknown>)
                  : null
              }
              debug={debug}
              onClose={() => {
                // Closing the drawer keeps the debug pin: the user closes
                // it to fix the node, then reopens it to re-run against
                // the same pinned input. Only "Unpin input" clears it.
                setTestDrawerOpen(false)
              }}
              onRunStarted={startWatching}
              onClearDebug={() => setDebug(null)}
            />
          )}
        </div>
        {/* The inspector is wrapped on its own so a bad panel can never
            take the whole canvas down again: a crash here used to
            unmount the app and drop unsaved nodes and bindings. */}
        <ErrorBoundary
          fallback={
            <div
              className={cn(
                'w-72 shrink-0 border-l border-surface-800 bg-surface-900/50 p-4 space-y-2 overflow-y-auto',
                'max-lg:absolute max-lg:inset-y-0 max-lg:right-0 max-lg:z-30 max-lg:shadow-2xl max-lg:bg-surface-900',
                !inspectorOpen && 'max-lg:hidden',
              )}
            >
              <h3 className="font-medium text-sm">Inspector unavailable</h3>
              <p className="text-xs text-surface-500">
                The inspector panel hit an error. Your canvas is untouched, pick a node to try again.
              </p>
            </div>
          }
        >
          <NodeInspector
          wsId={wsId}
          nodeTypes={registry || []}
          overlayOpen={inspectorOpen}
          onCloseOverlay={() => setInspectorOpen(false)}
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
          runExecution={inspectorExecution}
          onRerunNode={(nodeId, inputOverride) => rerunNode.mutate({ nodeId, inputOverride })}
          rerunningNodeId={rerunningNodeId}
          pinnedOutputs={
            ((workflow.dag_definition as { pinData?: Record<string, unknown> } | undefined)?.pinData as
              | Record<string, unknown>
              | undefined) || {}
          }
          onPinNode={pinNode}
          onUnpinNode={unpinNode}
          />
        </ErrorBoundary>
      </div>
      <p className="text-[11px] text-surface-500">
        The canvas edits the stored DAG; the engine runs the same DAG. Autosave runs 2s after the last change and
        saves valid edits; a disconnected node only warns, it never blocks saving. Delete removes the selected node,
        Ctrl+D duplicates it, Ctrl+C / Ctrl+V copy and paste it.
      </p>
      {templatePickerOpen && (
        <TemplatePicker
          triggerType={workflow.trigger_type || 'manual'}
          hasNodes={nodes.some((n) => n.id !== 'trigger')}
          onApply={(template) => applyTemplateMutation.mutate(template)}
          onClose={() => setTemplatePickerOpen(false)}
        />
      )}
    </div>
  )
}
