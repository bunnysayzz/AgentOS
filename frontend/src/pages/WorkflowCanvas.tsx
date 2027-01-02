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
  type CanvasExecution,
} from '@/services/graphql'
import { isAbortOrTimeoutError } from '@/utils/apiError'
import { useCanvasStore } from '@/stores/canvas'
import { useConfirmStore } from '@/stores/confirmStore'
import { useUIStore } from '@/stores/uiStore'
import { apiErrorMessage, type WorkflowExecution } from '@/types/api'
import { toast } from '@/stores/toastStore'
import { cn } from '@/utils/cn'
import { getApiBaseUrl } from '@/utils/runtimeEnv'
import Palette from '@/components/canvas/Palette'
import StateVariables from '@/components/StateVariables'
import ErrorBoundary from '@/components/ErrorBoundary'
import NodeInspector from '@/components/canvas/NodeInspector'
import TestDrawer from '@/components/canvas/TestDrawer'
import TemplatePicker from '@/components/canvas/TemplatePicker'
import type { CanvasTemplate } from '@/components/canvas/templates'
import { NodeCard, TriggerNode } from '@/components/canvas/NodeCard'
import { CanvasEdge } from '@/components/canvas/EdgeLabel'
import { boundRefName, useRefOptions } from '@/components/canvas/refOptions'
import { NODE_WIDTH, rowPitchForNodeType, sameDag, type DagDefinition } from '@/types/canvas'
import type { WF } from './WorkflowDetail'
import { keys } from '@/api/keys'
import { upsertInListCache } from '@/api/cachePatch'
import { useIsGuest } from '@/utils/guest'
import { useWorkspaceRole } from '@/hooks/useWorkspaceRole'
import { formatCostUsd } from '../utils/cost'

const nodeTypes = { canvas: NodeCard, trigger: TriggerNode }
const edgeTypes = { canvas: CanvasEdge }

/** Minimap node colors mirror the group left-border colors (V-P2-8),
    so the minimap reads as a small copy of the canvas. */
const MINIMAP_NODE_COLORS: Record<string, string> = {
  Agents: '#3b82f6',
  Logic: '#f59e0b',
  Data: '#10b981',
  Delivery: '#a855f7',
  Control: '#ef4444',
  Trigger: '#f97316',
}

/** Width below which the palette collapses to icons and the inspector
    floats as an overlay (V-P1-9). Kept in sync with the
    lg:max-[1400px] classes on those panels; below lg the responsive
    overlay drawers own them instead. */
const NARROW_CANVAS_QUERY = '(max-width: 1400px)'

/** Half the minimap footprint (168x112 + 12px margin), in screen px.
 * Centring a new node shifts the viewport centre by this much so
 * the node lands left/up of pane centre, clear of the minimap
 * corner that otherwise intercepts its clicks and handle drags
 * (#462). On narrow panes the minimap is hidden and the shift is
 * harmless: the node sits slightly off centre, still visible. */
export const MINIMAP_CLEARANCE_X = 96
export const MINIMAP_CLEARANCE_Y = 68

/**
 * Run a callback after the browser has laid out and measured the new
 * nodes. The first frame lets React commit; the second runs after
 * ResizeObserver has delivered the nodes' measured sizes, so a
 * fitView in the callback sees every node instead of only the ones
 * measured so far. Returns a cancel function.
 */
export function afterLayoutSettles(cb: () => void): () => void {
  let cancelled = false
  let raf2 = 0
  const raf1 = requestAnimationFrame(() => {
    if (cancelled) return
    raf2 = requestAnimationFrame(() => {
      if (!cancelled) cb()
    })
  })
  return () => {
    cancelled = true
    cancelAnimationFrame(raf1)
    cancelAnimationFrame(raf2)
  }
}

/** Fit padding in px (#535). Percentage padding shrank with the
 * pane, so on first open the trigger node at the left edge sat
 * clipped under the palette edge. A fixed 64px left reserve keeps
 * the first node fully inside at every pane width. The minimap
 * variant also reserves its corner plus the attribution line
 * under it, so fitted nodes never land under either. */
/** Lowest zoom the canvas allows (#550). The old 0.6 floor meant
 * Fit View could not fit a wide graph at all: it centred the
 * overflow, the trigger sat behind the palette, the right nodes
 * behind the inspector, and zoom-out was already disabled. Fit has
 * to be able to go as low as the graph needs; node labels already
 * hide below 0.7x, so a fitted wide graph reads as a map, and
 * zooming back in is one click. 0.15 fits a chain about four times
 * the pane width; wider than that pans, with the trigger clamped
 * inside the pane by fitViewToGraph. */
export const CANVAS_MIN_ZOOM = 0.15
export const CANVAS_FIT_MAX_ZOOM = 1.1

/** The zoom Fit View needs for these bounds in this pane, clamped
 * to the canvas range. Pure so the wide-graph case is unit tested
 * instead of eyeballed (#550). */
export function fitZoomForBounds(
  bounds: { width: number; height: number },
  pane: { width: number; height: number },
  padding: { top: number; left: number; right: number; bottom: number },
): number {
  const availW = Math.max(1, pane.width - padding.left - padding.right)
  const availH = Math.max(1, pane.height - padding.top - padding.bottom)
  const zoom = Math.min(availW / Math.max(1, bounds.width), availH / Math.max(1, bounds.height))
  return Math.min(CANVAS_FIT_MAX_ZOOM, Math.max(CANVAS_MIN_ZOOM, zoom))
}

export function canvasFitPadding(minimapOpen: boolean) {
  return minimapOpen
    ? { top: 48, left: 64, right: 212, bottom: 168 }
    : { top: 48, left: 64, right: 64, bottom: 48 }
}

/** React Flow only fits measured nodes; fitting before measurement
 * drops unmeasured nodes from the bounds and the viewport lands
 * clipped (#535). The fit waits for every node to report a size. */
export function allNodesMeasured(
  nodes: { measured?: { width?: number; height?: number } }[],
): boolean {
  return nodes.length > 0 && nodes.every((n) => (n.measured?.width ?? 0) > 0 && (n.measured?.height ?? 0) > 0)
}


/** Where a palette click-add lands (#453): centred on the visible
 * viewport, cascading around the centre (centre, one row up, one
 * row down, ...) instead of stepping down from the centre, which
 * put the 4th and 5th node 600-800px below centre and below the
 * fold. ``existingCount`` includes the trigger node. */
export function paletteAddPosition(
  centre: { x: number; y: number },
  existingCount: number,
  pitch: number,
  existing: { x: number; y: number }[] = [],
): { x: number; y: number } {
  const offsets = [0, -1, 1, -2, 2]
  const step = offsets[Math.max(0, existingCount - 1) % offsets.length]
  const pos = {
    x: centre.x - NODE_WIDTH / 2,
    y: centre.y - pitch / 2 + step * pitch,
  }
  // Never land on an existing node (#488): on a fresh workflow the
  // trigger sits at the viewport centre, so the first palette add
  // landed exactly on top of it. Shift right (reading order) until
  // the new card clears every existing one.
  const overlaps = (p: { x: number; y: number }) =>
    existing.some(
      (e) => Math.abs(e.x - p.x) < NODE_WIDTH && Math.abs(e.y - p.y) < pitch,
    )
  let guard = 0
  while (overlaps(pos) && guard < 20) {
    pos.x += NODE_WIDTH + 60
    guard += 1
  }
  return pos
}

/** Named run failure (#453): never the raw abort text. */
export function canvasRunErrorMessage(err: unknown, fallback = 'The run could not be started'): string {
  if (isAbortOrTimeoutError(err)) {
    return 'The run request timed out before the server answered. It may still have started, so check the run list before running it again.'
  }
  return apiErrorMessage(err, fallback)
}

/** Per-trigger summary next to the badge: the URL to copy, or the curl. */
function TriggerDetails({ wsId, workflow, readOnly = false }: { wsId: string; workflow: WF; readOnly?: boolean }) {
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
    enabled: type === 'webhook' && !readOnly,
    staleTime: 5 * 60_000,
  })
  const canManageWebhook = !readOnly && (webhookAccess ? webhookAccess.can_manage_webhook !== false : true)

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

interface DagDiffNode { id: string; name: string; type?: string; position_only?: boolean }
interface CanvasDraftChange {
  field: string
  before: unknown
  after: unknown
  line_diff?: string[]
  dag_diff?: {
    nodes_added: DagDiffNode[]
    nodes_removed: DagDiffNode[]
    nodes_changed: DagDiffNode[]
    edges_added: string[]
    edges_removed: string[]
    settings_changed: boolean
  }
}
interface CanvasDraftReview {
  has_draft: boolean
  draft: { fields: Record<string, unknown>; updated_at?: string } | null
  live: Record<string, unknown>
  changes: CanvasDraftChange[]
  live_version: number
  stale_base: boolean
}

function draftChangeLines(change: CanvasDraftChange): string[] {
  if (change.dag_diff) {
    const d = change.dag_diff
    const lines: string[] = []
    for (const n of d.nodes_added) lines.push(`+ Node added: ${n.name} (${n.type || 'node'})`)
    for (const n of d.nodes_removed) lines.push(`- Node removed: ${n.name} (${n.type || 'node'})`)
    for (const n of d.nodes_changed) {
      lines.push(n.position_only ? `~ Node moved: ${n.name}` : `~ Node changed: ${n.name} (${n.type || 'node'})`)
    }
    for (const e of d.edges_added) lines.push(`+ Edge added: ${e}`)
    for (const e of d.edges_removed) lines.push(`- Edge removed: ${e}`)
    if (d.settings_changed) lines.push('~ DAG settings changed (pins / state keys)')
    return lines.length ? lines : ['Canvas layout changed']
  }
  const fmt = (v: unknown) =>
    v === null || v === undefined || v === '' ? '(empty)' : typeof v === 'string' ? v : JSON.stringify(v)
  return [`${fmt(change.before)} -> ${fmt(change.after)}`]
}

/** Diff-before-publish panel: what publish will change, from the
    server review of the stored draft against live. */
function CanvasDraftPanel({
  review,
  onPublish,
  onDiscard,
  onClose,
  publishing,
  discarding,
  publishError,
}: {
  review: CanvasDraftReview
  onPublish: () => void
  onDiscard: () => void
  onClose: () => void
  publishing: boolean
  discarding: boolean
  publishError?: string | null
}) {
  return (
    <div
      className="rounded-xl border border-amber-500/30 bg-amber-500/5 px-4 py-3 space-y-3"
      data-testid="canvas-draft-diff"
      role="region"
      aria-label="Review draft changes before publishing"
    >
      <div className="flex flex-wrap items-center gap-2">
        <h3 className="text-sm font-medium">Review before publishing</h3>
        <span className="text-xs text-surface-500">
          Live is v{review.live_version}. Runs and triggers keep using live until you publish.
        </span>
        <button type="button" onClick={onClose} className="btn-secondary h-9 px-3 text-[13px] ml-auto">
          Keep editing
        </button>
      </div>
      {review.stale_base && (
        <p className="text-xs text-amber-400">
          The live version changed after this draft was started. This diff is against current live; check it before publishing.
        </p>
      )}
      {review.changes.length === 0 ? (
        <p className="text-sm text-surface-400">Draft matches live. Nothing would change.</p>
      ) : (
        <div className="space-y-2">
          {review.changes.map((change) => (
            <div key={change.field} className="rounded-lg bg-surface-800/50 p-3">
              <p className="text-xs font-medium text-surface-300 capitalize">
                {change.field === 'dag_definition' ? 'Canvas (nodes and edges)' : change.field.replace(/_/g, ' ')}
              </p>
              <ul className="mt-1 space-y-0.5 text-xs font-mono text-surface-300">
                {draftChangeLines(change).map((line) => (
                  <li key={line} className="break-words">{line}</li>
                ))}
              </ul>
            </div>
          ))}
        </div>
      )}
      {publishError && (
        <p className="text-sm text-red-300" role="alert" data-testid="canvas-publish-error">
          Could not publish: {publishError} Your draft is still saved. Fix the problem and publish again.
        </p>
      )}
      {review.changes.length === 0 && (
        <p className="text-sm text-surface-400">
          Publish is disabled because the draft matches the live workflow. Edit a node first, then review again.
        </p>
      )}
      <div className="flex flex-wrap items-center gap-2">
        <button
          type="button"
          onClick={onPublish}
          disabled={publishing || review.changes.length === 0}
          aria-busy={publishing}
          className="btn-primary h-9 px-3 text-[13px] disabled:opacity-50"
          data-testid="canvas-draft-publish"
        >
          {publishing ? (
            <span className="inline-flex items-center gap-2">
              <span className="w-3.5 h-3.5 border-2 border-white/30 border-t-white rounded-full animate-spin" aria-hidden="true" />
              Publishing…
            </span>
          ) : 'Publish draft'}
        </button>
        {publishing && <span className="text-xs text-surface-400" aria-live="polite">Publishing the draft, please wait.</span>}
        <button
          type="button"
          onClick={onDiscard}
          disabled={discarding}
          className="btn-secondary h-9 px-3 text-[13px] text-red-400 disabled:opacity-50"
          data-testid="canvas-draft-discard"
        >
          {discarding ? 'Discarding…' : 'Discard draft'}
        </button>
      </div>
    </div>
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
  const isGuest = useIsGuest()
  const { role } = useWorkspaceRole(wsId)
  // Role is null while loading, so only a known viewer (or a guest) is
  // read-only. Treating loading as read-only flashed the palette off
  // for owners on every canvas open.
  const readOnly = isGuest || role === 'viewer'
  const qc = useQueryClient()
  const reactFlow = useReactFlow()
  const wrapperRef = useRef<HTMLDivElement>(null)
  const [testDrawerOpen, setTestDrawerOpen] = useState(false)
  // Minimap collapsed by default (#462): open, it sits bottom-right
  // over the graph and intercepts clicks and handle drags on any
  // node under it, including after the test drawer closes and the
  // minimap slides back into the corner. The toggle keeps the
  // overview one click away without covering nodes by default.
  const [minimapOpen, setMinimapOpen] = useState(false)
  // Below lg the palette and inspector are overlays over the canvas
  // instead of flex siblings (R-P0-1): side by side they leave the
  // canvas pane zero width at 375/768px. Toggled from the top bar
  // below lg; at lg and up both panels are always visible.
  const [paletteOpen, setPaletteOpen] = useState(false)
  const [inspectorOpen, setInspectorOpen] = useState(false)
  const [templatePickerOpen, setTemplatePickerOpen] = useState(false)
  const [statePanelOpen, setStatePanelOpen] = useState(false)
  // V-P1-10: the canvas follows the app theme (uiStore), not a
  // hardcoded dark mode, so dots, edges, controls, and minimap match
  // the light theme instead of floating dark on white.
  const theme = useUIStore((s) => s.theme)
  // Whether the inspector floats as an overlay (narrow screens).
  // The minimap shifts left while it is open, so the overlay does
  // not cover it. The overlay only shows while open below 1400px.
  const [narrowCanvas, setNarrowCanvas] = useState(false)
  useEffect(() => {
    // jsdom (unit tests) has no matchMedia: narrow stays false there
    // and the minimap keeps its default spot.
    if (typeof window.matchMedia !== 'function') return
    const mq = window.matchMedia(NARROW_CANVAS_QUERY)
    const onChange = () => setNarrowCanvas(mq.matches)
    onChange()
    if (mq.addEventListener) mq.addEventListener('change', onChange)
    else mq.addListener(onChange)
    return () => {
      if (mq.removeEventListener) mq.removeEventListener('change', onChange)
      else mq.removeListener(onChange)
    }
  }, [])
  // V-P1-6: fit the viewport to the graph after a template apply,
  // Tidy Up, or the initial load. The flag is consumed by the effect
  // below once the new nodes have rendered and been measured, so
  // fitView measures the new graph, not the old one.
  const fitOnNextNodesRef = useRef(false)
  // Fit floor is CANVAS_MIN_ZOOM (#550): the old 0.6 floor could
  // not fit a wide chain, so fitView centred the overflow and the
  // trigger sat behind the palette. After fitting, still clamp the
  // viewport left edge as a belt-and-braces guard: the leftmost
  // node always lands inside the pane, overflow pans right instead
  // of hiding the start of the chain.
  // Padding reserves the minimap corner only while it is open: it
  // starts closed, and reserving 196px for a hidden panel shrank
  // every fitted graph for nothing.
  const fitViewToGraph = useCallback(() => {
    void reactFlow
      .fitView({
        padding: canvasFitPadding(minimapOpen),
        maxZoom: CANVAS_FIT_MAX_ZOOM,
        minZoom: CANVAS_MIN_ZOOM,
      })
      .then(() => {
        const nodesNow = reactFlow.getNodes()
        if (nodesNow.length === 0) return
        const leftmost = Math.min(...nodesNow.map((n) => n.position.x))
        const vp = reactFlow.getViewport()
        const minX = 64 - leftmost * vp.zoom
        if (vp.x < minX) {
          reactFlow.setViewport({ x: minX, y: vp.y, zoom: vp.zoom })
        }
      })
  }, [reactFlow, minimapOpen])
  // Which hard error the autosave-paused notice was dismissed for;
  // a new error shows it again.
  const [autosaveNoteDismissedFor, setAutosaveNoteDismissedFor] = useState<string | null>(null)
  const saveRef = useRef<() => void>(() => {})
  // Bumps whenever a save settles with dirty edits left behind, so
  // the autosave effect below re-arms its timer for them.
  const [saveRetryTick, setSaveRetryTick] = useState(0)
  // Canvas draft (#376): edits autosave to the server draft, never
  // to live. Publish (after the diff) is the only path onto live;
  // discard reloads the live DAG. Non-DAG draft fields (trigger,
  // name from the detail page) ride along via merge saves.
  const draftPath = `/workspaces/${wsId}/workflows/${workflow.id}/draft`
  const draftQueryKey = useMemo(
    () => keys.domainInWorkspace('draft-review', draftPath),
    [draftPath],
  )
  const [draftFields, setDraftFields] = useState<Record<string, unknown>>({})
  const [reviewOpen, setReviewOpen] = useState(false)
  const pendingDraftFieldsRef = useRef<Record<string, unknown>>({})
  // A save in flight right now (synchronous ref, not React state).
  // The autosave timer can re-arm while a save is in flight, and
  // saveMutation.isPending only flips after a re-render, so two
  // save() calls before that re-render would both pass the state
  // guard and PUT the draft twice.
  const saveInFlightRef = useRef(false)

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
  // Whether the DAG has loaded: the store starts with no nodes, which
  // reads as empty until loadDag runs, so the empty state is gated on
  // this instead of flashing on every load.
  const dagLoaded = useCanvasStore((s) => s.loaded)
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
  const nudgeNode = useCanvasStore((s) => s.nudgeNode)
  const setPendingConnectionFrom = useCanvasStore((s) => s.setPendingConnectionFrom)
  const connectNodes = useCanvasStore((s) => s.connectNodes)
  const applyAutoLayout = useCanvasStore((s) => s.applyAutoLayout)
  const undo = useCanvasStore((s) => s.undo)
  const redo = useCanvasStore((s) => s.redo)
  const markSaved = useCanvasStore((s) => s.markSaved)
  const updateExtraDag = useCanvasStore((s) => s.updateExtraDag)
  const extraDag = useCanvasStore((s) => s.extraDag)
  const toDag = useCanvasStore((s) => s.toDag)

  // V-P1-6: fit the viewport to the graph after a template apply,
  // Tidy Up, or the initial load. The fit is deferred until the new
  // nodes have been laid out and measured: React Flow only fits nodes
  // it has measured, and a fit that runs on fresh node objects drops
  // every unmeasured node from its bounds, so the viewport lands
  // zoomed in on the first couple of nodes. The flag stays set until
  // the deferred fit actually runs, so a second nodes change just
  // reschedules it for the newer graph.
  useEffect(() => {
    if (!fitOnNextNodesRef.current) return
    let frames = 0
    let raf = 0
    let cancelled = false
    const tryFit = () => {
      if (cancelled) return
      frames += 1
      // Bounded wait for measurement (#535): fitting unmeasured
      // nodes clipped the trigger on first open. After about a
      // second, fit anyway rather than never fitting.
      if (allNodesMeasured(reactFlow.getNodes()) || frames > 60) {
        fitOnNextNodesRef.current = false
        fitViewToGraph()
        return
      }
      raf = requestAnimationFrame(tryFit)
    }
    const cancel = afterLayoutSettles(tryFit)
    return () => {
      cancelled = true
      cancelAnimationFrame(raf)
      cancel()
    }
  }, [nodes, fitViewToGraph, reactFlow])

  const {
    data: registry,
    isLoading: registryLoading,
    isError: registryError,
    refetch: refetchRegistry,
  } = useQuery({
    queryKey: keys.workflowNodeTypes(wsId),
    queryFn: () => getWorkflowNodeTypes(wsId),
    enabled: !!wsId,
    staleTime: 5 * 60_000,
    retry: 2,
  })

  const { data: execs } = useQuery({
    queryKey: keys.wfExecutions(workflow.id),
    queryFn: () =>
      api
        .get<WorkflowExecution[]>(`/workspaces/${wsId}/workflows/${workflow.id}/executions`)
        .then((r) => r.data),
    enabled: !!workflow.id && !!wsId,
  })

  // The server draft, if any. Guests/viewers cannot read it (Member+
  // endpoint): guests skip the query, viewers get an error and fall
  // back to the live DAG read-only.
  const draftQuery = useQuery({
    queryKey: draftQueryKey,
    queryFn: () => api.get<CanvasDraftReview>(draftPath).then((r) => r.data),
    enabled: !isGuest && !!wsId && !!workflow.id,
  })
  const draftReview =
    draftQuery.data && !Array.isArray(draftQuery.data) ? draftQuery.data : undefined
  const hasDraft = !!draftReview?.has_draft

  const saveDraftFields = useCallback(
    async (fields: Record<string, unknown>) => {
      const review = await api
        .put<CanvasDraftReview>(draftPath, { fields, merge: true })
        .then((r) => r.data)
      qc.setQueryData(draftQueryKey, review)
      return review
    },
    [draftPath, draftQueryKey, qc],
  )

  // Load the DAG once the registry and the draft check are in
  // (positions are computed for nodes that have none). An existing
  // draft DAG loads instead of live, so reopening the canvas resumes
  // the unpublished work; live stays what runs. Reloads only when
  // the workflow changes.
  const loadedForRef = useRef<string | null>(null)
  useEffect(() => {
    if (!registry || loadedForRef.current === workflow.id) return
    if (!isGuest && !draftQuery.isFetched) return
    loadedForRef.current = workflow.id
    const fields = draftReview?.has_draft ? draftReview.draft?.fields || {} : {}
    const { dag_definition: draftDag, ...rest } = fields
    setDraftFields(rest)
    pendingDraftFieldsRef.current = {}
    loadDag(
      (draftDag as DagDefinition) ||
        (workflow.dag_definition as DagDefinition) || { nodes: [], edges: [] },
      registry,
      (fields.trigger_type as string) || workflow.trigger_type,
    )
    // Fit the freshly loaded graph once it renders: the mount-time
    // fitView ran on an empty canvas (no nodes yet), so without this
    // the viewport stays at the default zoom showing only the first
    // couple of nodes.
    fitOnNextNodesRef.current = true
  }, [registry, workflow.id, workflow.dag_definition, workflow.trigger_type, loadDag, isGuest, draftQuery.isFetched, draftReview])
  useEffect(() => {
    if (registry) setNodeTypes(registry)
  }, [registry, setNodeTypes])

  const saveMutation = useMutation({
    mutationFn: (dag: DagDefinition) =>
      saveDraftFields({ ...pendingDraftFieldsRef.current, dag_definition: dag }),
    onSuccess: (_review, dag) => {
      // A save only vouches for the DAG it sent: edits made while it
      // was in flight stay dirty, and the autosave below sends them
      // next. Marking the current nodes saved unconditionally would
      // silently drop those edits.
      if (sameDag(toDag(), dag)) markSaved()
      saveInFlightRef.current = false
      if (useCanvasStore.getState().dirty) setSaveRetryTick((t) => t + 1)
    },
    onError: (err: unknown) => {
      saveInFlightRef.current = false
      if (useCanvasStore.getState().dirty) setSaveRetryTick((t) => t + 1)
      toast.error('Could not save draft', apiErrorMessage(err))
    },
  })

  // Template apply (C8): a template built for another trigger puts
  // that trigger in the draft too, so the template's trigger refs
  // resolve on publish; live trigger and DAG stay untouched. The DAG
  // itself replaces the canvas (one undo away) and saves as draft.
  const applyTemplateMutation = useMutation({
    mutationFn: async (template: CanvasTemplate) => template,
    onSuccess: async (template) => {
      if (readOnly) return
      const effectiveTrigger =
        (draftFields.trigger_type as string) || workflow.trigger_type || 'manual'
      const mismatch = template.triggerType !== effectiveTrigger.toLowerCase()
      if (mismatch) {
        const triggerFields = {
          trigger_type: template.triggerType,
          ...(template.triggerConfig ? { trigger_config: template.triggerConfig } : {}),
        }
        pendingDraftFieldsRef.current = { ...pendingDraftFieldsRef.current, ...triggerFields }
        setDraftFields((prev) => ({ ...prev, ...triggerFields }))
      }
      applyTemplate(template.dag, template.triggerType)
      // V-P1-6: a freshly applied template can land off-screen with
      // the old viewport. Fit to the new graph once it renders.
      fitOnNextNodesRef.current = true
      setTemplatePickerOpen(false)
      const dag = toDag()
      try {
        await saveDraftFields({ ...pendingDraftFieldsRef.current, dag_definition: dag })
        if (sameDag(toDag(), dag)) markSaved()
        toast.success('Template applied to draft', `"${template.name}" is on the canvas. Bind your agents, then review and publish.`)
      } catch (err) {
        toast.error('Template is on the canvas but the draft save failed', apiErrorMessage(err))
      }
    },
    onError: (err: unknown) => toast.error('Could not apply template', apiErrorMessage(err)),
  })

  // Trigger edits from the inspector save to the draft (merge), so
  // the live trigger keeps firing as before until publish.
  const saveTriggerDraft = useCallback(
    async (patch: Record<string, unknown>) => {
      pendingDraftFieldsRef.current = { ...pendingDraftFieldsRef.current, ...patch }
      setDraftFields((prev) => ({ ...prev, ...patch }))
      await saveDraftFields(patch)
    },
    [saveDraftFields],
  )

  const [publishError, setPublishError] = useState<string | null>(null)
  const publishDraft = useMutation({
    mutationFn: () => api.post(`${draftPath}/publish`).then((r) => r.data),
    onMutate: () => setPublishError(null),
    onSuccess: (data: Partial<WF>) => {
      setPublishError(null)
      setReviewOpen(false)
      setDraftFields({})
      pendingDraftFieldsRef.current = {}
      markSaved()
      // Patch from the publish response at once (#499): the banner
      // and header read cached draft/list data, and invalidation
      // alone left the page reading draft/unpublished until a
      // refetch landed (or a reload, when it failed).
      qc.setQueryData<CanvasDraftReview>(draftQueryKey, (old) =>
        old
          ? { ...old, has_draft: false, draft: null, changes: [], live_version: data?.version ?? old.live_version }
          : old,
      )
      if (data?.id) {
        upsertInListCache<WF>(qc, keys.workflows(wsId), {
          ...workflow,
          ...data,
          id: data.id,
          name: data.name ?? workflow.name,
          status: data.status ?? 'active',
          created_at: data.created_at ?? workflow.created_at,
        })
      }
      qc.invalidateQueries({ queryKey: draftQueryKey })
      qc.invalidateQueries({ queryKey: keys.workflows(wsId) })
      toast.success('Draft published', 'The live workflow now uses the canvas you reviewed.')
    },
    onError: (err: unknown) => {
      // Inline in the panel, not only a toast (#488): a missed toast
      // read as "Publish does nothing".
      setPublishError(apiErrorMessage(err))
      toast.error('Could not publish draft', apiErrorMessage(err))
    },
  })

  const discardDraft = useMutation({
    mutationFn: () => api.delete(draftPath).then((r) => r.data),
    onSuccess: () => {
      setReviewOpen(false)
      setDraftFields({})
      pendingDraftFieldsRef.current = {}
      qc.setQueryData<CanvasDraftReview>(draftQueryKey, (old) =>
        old ? { ...old, has_draft: false, draft: null, changes: [] } : old,
      )
      if (registry) {
        loadDag(
          (workflow.dag_definition as DagDefinition) || { nodes: [], edges: [] },
          registry,
          workflow.trigger_type,
        )
        fitOnNextNodesRef.current = true
      }
      qc.invalidateQueries({ queryKey: draftQueryKey })
      toast.success('Draft discarded', 'Live was never touched; the canvas shows the live workflow again.')
    },
    onError: (err: unknown) => toast.error('Could not discard draft', apiErrorMessage(err)),
  })

  const confirmDiscardDraft = useCallback(() => {
    useConfirmStore.getState().show({
      title: 'Discard draft?',
      message: 'The unpublished canvas changes are deleted. The live workflow stays exactly as it is.',
      variant: 'warning',
      confirmText: 'Discard draft',
      cancelText: 'Keep draft',
      onConfirm: () => discardDraft.mutate(),
    })
  }, [discardDraft])

  // Review first, publish second: flush any unsaved edits into the
  // draft, refetch the server diff, then show it. Publish only
  // happens from inside that panel.
  const openReview = useCallback(async () => {
    try {
      if (useCanvasStore.getState().dirty) {
        const dag = toDag()
        await saveDraftFields({ ...pendingDraftFieldsRef.current, dag_definition: dag })
        if (sameDag(toDag(), dag)) markSaved()
      }
      await draftQuery.refetch()
      setReviewOpen(true)
    } catch (err) {
      toast.error('Could not load the draft diff', apiErrorMessage(err))
    }
  }, [toDag, saveDraftFields, markSaved, draftQuery])


  const save = useCallback(() => {
    if (readOnly) return
    // The ref is the real single-flight guard (synchronous); isPending
    // is React state and only flips after a re-render.
    if (saveInFlightRef.current || saveMutation.isPending || validationErrors.length > 0) return
    saveInFlightRef.current = true
    saveMutation.mutate(toDag())
  }, [toDag, saveMutation, validationErrors, readOnly])
  useEffect(() => {
    saveRef.current = save
  }, [save])

  // Draft autosave 2 seconds after the last change, only while the DAG is
  // client-side valid. A disconnected node is a warning, not an error,
  // so it no longer pauses autosave: valid edits save on schedule, and
  // a hard error shows the dismissible notice below instead of the
  // canvas silently sitting unsaved.
  useEffect(() => {
    if (readOnly || !dirty || validationErrors.length > 0) return
    const t = setTimeout(() => saveRef.current(), 2000)
    return () => clearTimeout(t)
    // saveRetryTick re-arms the timer when a save settles with dirty
    // edits left behind (edits made while it was in flight, or a save
    // that bailed on the single-flight guard).
  }, [dirty, validationErrors, nodes, edges, saveRetryTick])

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
  // Ctrl+D duplicates, Ctrl+C / Ctrl+V copy/paste, arrow keys nudge the
  // selected node (10px, 1px with Shift). There is no manual save:
  // autosave above is the only save path. Never fires inside a text field.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (readOnly) return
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
      } else if (e.key.startsWith('Arrow')) {
        const sel = useCanvasStore.getState().selectedNodeId
        if (sel) {
          e.preventDefault()
          const step = e.shiftKey ? 1 : 10
          const dx = e.key === 'ArrowLeft' ? -step : e.key === 'ArrowRight' ? step : 0
          const dy = e.key === 'ArrowUp' ? -step : e.key === 'ArrowDown' ? step : 0
          nudgeNode(sel, dx, dy)
        }
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [undo, redo, duplicateNode, copyNode, pasteNode, removeNode, nudgeNode, readOnly])

  const onConnect = useCallback(
    (connection: Connection) => {
      if (readOnly) return
      if (!connection.source || !connection.target) return
      connectNodes(connection.source, connection.target, connection.sourceHandle)
    },
    [connectNodes, readOnly],
  )

  const onDrop = useCallback(
    (e: React.DragEvent) => {
      e.preventDefault()
      if (readOnly) return
      const type = e.dataTransfer.getData('application/agentos-node-type')
      if (!type) return
      const hadPending = !!useCanvasStore.getState().pendingConnectionFrom
      const position = reactFlow.screenToFlowPosition({ x: e.clientX, y: e.clientY })
      const id = addNode(type, position)
      if (!id && hadPending) {
        toast.error('Could not connect', 'The node to connect after is gone. Pick a node on the canvas and try again.')
      }
    },
    [reactFlow, addNode, readOnly],
  )

  const pickFromPalette = useCallback(
    (type: string) => {
      if (readOnly) return
      const state = useCanvasStore.getState()
      const fromId = state.pendingConnectionFrom
      if (fromId) {
        // Connect mode: put the new node just right of its source so the
        // edge reads left to right and nothing stacks on the trigger.
        // Then centre the viewport on it (#453): right of a source at
        // the pane edge is off-screen otherwise.
        const from = state.nodes.find((n) => n.id === fromId)
        if (from) {
          const position = { x: from.position.x + 300, y: from.position.y }
          addNode(type, position)
          afterLayoutSettles(() => {
            const zoom = reactFlow.getZoom() || 1
            reactFlow.setCenter(
              position.x + NODE_WIDTH / 2 + MINIMAP_CLEARANCE_X / zoom,
              position.y + rowPitchForNodeType(type) / 2 + MINIMAP_CLEARANCE_Y / zoom,
              { zoom, duration: 200 },
            )
          })
          setPaletteOpen(false)
          return
        }
        // The source is gone (deleted after the `+` click): a plain
        // add here would strand a disconnected node, so add nothing.
        setPendingConnectionFrom(null)
        toast.error('Could not connect', 'The node to connect after is gone. Pick a node on the canvas and try again.')
        return
      }
      // Plain add: visible viewport centre, cascading around it by
      // a full row pitch per node (V-P1-7, #453). Stepping only
      // down from the centre put later nodes below the fold; the
      // cascade stays around the centre and setCenter then puts
      // the new node in the middle of the pane either way.
      const el = wrapperRef.current
      // screenToFlowPosition takes client coordinates. Passing the pane
      // width alone ignored the sidebar and palette offsets, so the new
      // node landed left, under the palette. Use the pane centre in
      // client space, shifted right when the palette overlays it.
      const rect = el?.getBoundingClientRect()
      const centre = rect
        ? reactFlow.screenToFlowPosition({
            x: rect.left + rect.width / 2,
            y: rect.top + rect.height / 2,
          })
        : { x: 80, y: 80 }
      const pitch = rowPitchForNodeType(type)
      const position = paletteAddPosition(centre, state.nodes.length, pitch, state.nodes.map((n) => n.position))
      addNode(type, position)
      afterLayoutSettles(() => {
        const zoom = reactFlow.getZoom() || 1
        reactFlow.setCenter(
          position.x + NODE_WIDTH / 2 + MINIMAP_CLEARANCE_X / zoom,
          position.y + pitch / 2 + MINIMAP_CLEARANCE_Y / zoom,
          { zoom, duration: 200 },
        )
      })
      // On a narrow screen the palette is an overlay: picking a node
      // closes it so the user sees the node land on the canvas.
      setPaletteOpen(false)
    },
    [reactFlow, addNode, setPendingConnectionFrom, readOnly],
  )

  // Tidy Up (V-P1-6): re-lay the graph out, then fit the viewport to
  // it, so the graph never ends up off-screen after the rearrangement.
  const tidyUp = useCallback(() => {
    if (readOnly) return
    applyAutoLayout()
    fitOnNextNodesRef.current = true
  }, [applyAutoLayout, readOnly])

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

  // Bound-ref names for the node cards (issue 17): the same workspace
  // lists the inspector pickers read, shared through the query cache,
  // so no extra requests. Merged at render time only, never into the
  // stored DAG.
  const refOptions = useRefOptions(wsId)

  const displayNodes = useMemo(() => {
    return nodes.map((n) => {
      // Node cards hide their add/duplicate/delete buttons when the
      // canvas is read-only; the flag rides in node data.
      if (readOnly && !(n.data as { readOnly?: boolean }).readOnly) {
        n = { ...n, data: { ...n.data, readOnly: true } }
      }
      const boundName = boundRefName(n.data.nodeType, n.data.config || {}, refOptions)
      const rn = runMode ? runNodeById.get(n.id) : undefined
      if (!boundName && !rn) return n
      const tokens =
        rn && (rn.prompt_tokens != null || rn.completion_tokens != null)
          ? (rn.prompt_tokens ?? 0) + (rn.completion_tokens ?? 0)
          : null
      return {
        ...n,
        data: {
          ...n.data,
          ...(boundName ? { boundName } : {}),
          ...(rn
            ? {
                run: {
                  status: rn.status,
                  tokens,
                  cost: rn.cost_usd,
                  error: rn.error_message,
                  durationMs: rn.duration_ms,
                },
              }
            : {}),
        },
      }
    })
  }, [nodes, runNodeById, runMode, refOptions, readOnly])

  // Empty canvas = only the trigger node. Used for the fitView cap
  // below and the empty-state hint: one shared check, not two.
  const isEmptyCanvas = nodes.every((n) => n.id === 'trigger')

  // The minimap sits bottom-right, directly under the test drawer
  // (320px) and under the inspector when it floats as an overlay
  // below 1400px (320px). Shift it left of whichever panel is open,
  // so opening Run/Test never hides it. The inspector overlay only
  // shows while open at every narrow width now; treating it as
  // always open panned selected nodes left under the palette.
  const inspectorOverlayOpen = narrowCanvas && inspectorOpen
  // Clicking a node opens its inspector (onNodeClick below). A
  // selection-change effect also opened it for palette picks, and
  // the overlay pan then pushed existing nodes under the palette
  // and minimap, so programmatic selection stays panel-free.
  // The run drawer is a flex sibling now (#535), so only the
  // floating inspector can cover the minimap corner.
  const minimapClearance = inspectorOverlayOpen ? 336 : 0
  const minimapStyle = minimapClearance > 0 ? { right: minimapClearance } : undefined

  // When the inspector floats as an overlay (narrow canvas), a node
  // selected near the right edge ends up under the panel, with its `+`
  // stub unreachable. Pan just far enough to bring the node's right
  // edge back into the visible strip; zoom and vertical position stay
  // put. Runs only on selection / overlay change, never mid-drag.
  useEffect(() => {
    if (!inspectorOverlayOpen || !selectedNodeId) return
    const node = useCanvasStore.getState().nodes.find((n) => n.id === selectedNodeId)
    const el = wrapperRef.current
    if (!node || !el) return
    const vp = reactFlow.getViewport()
    const nodeRight = (node.position.x + NODE_WIDTH) * vp.zoom + vp.x
    const visibleRight = el.clientWidth - 320
    const overflow = nodeRight - visibleRight
    if (overflow <= 0) return
    // Never pan the leftmost node under the palette (#550): the
    // unclamped pan clipped the trigger ("anual trigger") after a
    // palette add opened the inspector on a narrow canvas.
    const leftmost = Math.min(
      ...useCanvasStore.getState().nodes.map((n) => n.position.x),
    )
    const minX = 8 - leftmost * vp.zoom
    reactFlow.setViewport({
      x: Math.max(minX, vp.x - overflow - 8),
      y: vp.y,
      zoom: vp.zoom,
    })
  }, [selectedNodeId, inspectorOverlayOpen, reactFlow])

  const runTerminal =
    !!activeExecution && ['completed', 'failed', 'cancelled'].includes(activeExecution.status)
  const runFailed = activeExecution?.status === 'failed'
  const runAwaitingApproval = activeExecution?.status === 'awaiting_approval'
  const failedNode = runFailed
    ? (activeExecution?.nodes ?? []).find((n) => n.status === 'failed')
    : undefined
  const pinnedUsed = useMemo(() => {
    const pinData = extraDag.pinData as Record<string, unknown> | undefined
    if (!pinData || !activeExecution) return []
    const completed = new Set(
      (activeExecution.nodes ?? []).filter((n) => n.status === 'completed').map((n) => n.node_id),
    )
    return Object.keys(pinData).filter((id) => completed.has(id))
  }, [extraDag, activeExecution])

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
    // REST twin with a longer timeout (#453): the GraphQL client
    // aborts at 10s, which on a cold server killed the start and
    // toasted the raw abort text. The re-run itself is async on
    // the server; startWatching polls it to terminal.
    mutationFn: ({ nodeId, inputOverride }: { nodeId: string; inputOverride?: Record<string, unknown> | null }) =>
      api
        .post<WorkflowExecution>(
          `/workspaces/${wsId}/workflows/${workflow.id}/executions/${(activeExecution?.id || lastRun?.id) as string}/nodes/${nodeId}/rerun`,
          inputOverride ? { input_override: inputOverride } : {},
          { timeout: 60_000 },
        )
        .then((r) => r.data),
    onMutate: ({ nodeId }) => setRerunningNodeId(nodeId),
    onSettled: () => setRerunningNodeId(null),
    onSuccess: (execution) => {
      toast.success('Node re-run started', 'Upstream outputs are replayed, only this node onward runs.')
      startWatching(execution.id)
    },
    onError: (err: unknown) => toast.error('Re-run failed', canvasRunErrorMessage(err, 'The re-run could not be started')),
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
    onError: (err: unknown) => toast.error('Approval failed', canvasRunErrorMessage(err, 'The decision could not be recorded')),
  })

  // Pins live in the DAG, so they save into the draft like every
  // other canvas edit; publishing carries them onto live.
  const patchPinData = useMutation({
    mutationFn: (pinData: Record<string, unknown>) =>
      saveDraftFields({
        ...pendingDraftFieldsRef.current,
        dag_definition: { ...toDag(), pinData },
      }),
    onSuccess: (_review, pinData) => {
      updateExtraDag({ pinData })
    },
    onError: (err: unknown) => toast.error('Could not save pin to draft', apiErrorMessage(err)),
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

  // Opening the run drawer closes the inspector overlay (#535):
  // below lg both are overlays on the right edge and stacked, the
  // drawer covering the inspector. At lg and up the drawer is a
  // flex sibling and the inspector overlay clears it by margin.
  const openTestDrawer = useCallback(() => {
    if (typeof window !== 'undefined' && window.innerWidth < 1024) {
      setInspectorOpen(false)
    }
    setTestDrawerOpen(true)
  }, [])

  const debugRun = useCallback(() => {
    if (!activeExecution) return
    const input =
      activeExecution.input_data && typeof activeExecution.input_data === 'object' && !Array.isArray(activeExecution.input_data)
        ? (activeExecution.input_data as Record<string, unknown>)
        : {}
    setDebug({ executionId: activeExecution.id, input })
    openTestDrawer()
  }, [activeExecution, openTestDrawer])

  // The finished execution the inspector can re-run from: the watched
  // one, once terminal. It carries the per-node outputs the pin action
  // needs; older runs live on the Executions tab.
  const inspectorExecution = runTerminal && activeExecution ? activeExecution : null

  return (
    // V-P1-8: a flex column whose height is the viewport minus the
    // fixed chrome above this page (detail header, tabs, page padding).
    // The canvas shell below is flex-1, so when the toolbar above it
    // wraps to two rows the shell shrinks instead of pushing the
    // minimap and controls below the fold, which the old fixed
    // h-[calc(100vh-280px)] on the shell itself did.
    <div
      className="flex flex-col gap-3 h-[calc(100dvh-260px)] min-h-[420px] w-full min-w-0"
      data-testid="workflow-canvas"
    >
      {/* Top bar: trigger badge, dirty state, run/test, tidy up.
          Saving is autosave only: 2s after the last change. */}
      <div className="flex items-center gap-2 flex-wrap">
        <span className="text-[10px] font-semibold text-amber-400 bg-amber-500/10 border border-amber-500/20 rounded-full px-2 py-0.5 uppercase">
          {workflow.trigger_type || 'manual'} trigger
        </span>
        <TriggerDetails wsId={wsId} workflow={workflow} readOnly={readOnly} />
        <span className={cn('text-xs', dirty && !readOnly ? 'text-amber-400' : 'text-surface-500')}>
          {readOnly
            ? isGuest ? 'Read-only demo. Sign in to edit this workflow.' : 'Read-only. Your role cannot edit this workflow.'
            : dirty
              ? '● Unsaved draft changes'
              : hasDraft
                ? 'Draft saved, not published'
                : 'Saved'}
        </span>
        {/* V-P2-12: the first error is the thing the user needs to read,
            so it wraps to two lines instead of truncating behind a
            tooltip. */}
        {firstError && (
          <span className="text-xs text-red-400 break-words line-clamp-2 max-w-md" title={firstError}>
            {firstError}
          </span>
        )}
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
            disabled={readOnly}
            className="btn-secondary h-9 px-3 text-[13px] lg:hidden disabled:opacity-50"
            aria-expanded={paletteOpen}
            data-testid="canvas-palette-toggle"
          >
            Nodes
          </button>
          <button
            type="button"
            onClick={() => setInspectorOpen((v) => !v)}
            className="btn-secondary h-9 px-3 text-[13px] min-[1401px]:hidden"
            aria-expanded={inspectorOpen}
            data-testid="canvas-inspector-toggle"
          >
            {inspectorOpen ? 'Hide inspector' : 'Show inspector'}
          </button>
          {lastRun && lastRun.total_cost_usd != null && (
            <span className="chip text-xs" title="Cost of the last run">
              Last run: {formatCostUsd(Number(lastRun.total_cost_usd))}
            </span>
          )}
          <button
            type="button"
            onClick={() => setStatePanelOpen((v) => !v)}
            className="btn-secondary h-9 px-3 text-[13px]"
            aria-expanded={statePanelOpen}
            data-testid="canvas-state-toggle"
          >
            State
          </button>
          <button
            type="button"
            onClick={() => setTemplatePickerOpen(true)}
            disabled={readOnly || !registry}
            className="btn-secondary h-9 px-3 text-[13px] disabled:opacity-50"
            title="Start from a template"
            data-testid="canvas-templates"
          >
            Templates
          </button>
          <button
            type="button"
            onClick={() => selectedNodeId && copyNode(selectedNodeId)}
            disabled={readOnly || !selectedNodeId}
            className="btn-secondary h-9 px-3 text-[13px] disabled:opacity-50"
            title="Copy selected node (Ctrl+C)"
            data-testid="canvas-copy"
          >
            Copy
          </button>
          <button
            type="button"
            onClick={() => pasteNode()}
            disabled={readOnly || !copiedNode}
            className="btn-secondary h-9 px-3 text-[13px] disabled:opacity-50"
            title="Paste copied node (Ctrl+V)"
            data-testid="canvas-paste"
          >
            Paste
          </button>
          <button
            type="button"
            onClick={undo}
            disabled={readOnly || !canUndo}
            className="btn-secondary h-9 px-3 text-[13px] disabled:opacity-50"
            title="Undo (Ctrl+Z)"
          >
            Undo
          </button>
          <button
            type="button"
            onClick={redo}
            disabled={readOnly || !canRedo}
            className="btn-secondary h-9 px-3 text-[13px] disabled:opacity-50"
            title="Redo (Ctrl+Shift+Z)"
          >
            Redo
          </button>
          <button
            type="button"
            onClick={tidyUp}
            disabled={readOnly}
            className="btn-secondary h-9 px-3 text-[13px] disabled:opacity-50"
            title="Auto-arrange nodes"
          >
            Tidy Up
          </button>
          {!readOnly && (
            <button
              type="button"
              onClick={() => void openReview()}
              disabled={(!hasDraft && !dirty) || validationErrors.length > 0}
              className="btn-primary h-9 px-3 text-[13px] disabled:opacity-50"
              title="See the diff against live, then publish"
              data-testid="canvas-review-publish"
            >
              Review &amp; publish
            </button>
          )}
          {!readOnly && hasDraft && (
            <button
              type="button"
              onClick={confirmDiscardDraft}
              disabled={discardDraft.isPending}
              className="btn-secondary h-9 px-3 text-[13px] text-red-400 disabled:opacity-50"
              title="Delete the unpublished draft; live stays untouched"
              data-testid="canvas-discard-draft"
            >
              Discard draft
            </button>
          )}
          <button
            type="button"
            onClick={openTestDrawer}
            disabled={readOnly || validationErrors.length > 0}
            className="btn-secondary flex items-center gap-1.5 h-9 px-3 text-[13px] disabled:opacity-50"
            title={validationErrors.length > 0 ? firstError : 'Run this workflow with test input'}
            data-testid="canvas-run-test"
          >
            <PlayIcon size={13} /> Run / Test
          </button>
        </div>
      </div>

      {!readOnly && (hasDraft || dirty) && !reviewOpen && (
        <div
          className="flex items-center gap-2 flex-wrap rounded-xl border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-xs text-amber-300"
          data-testid="canvas-draft-banner"
          role="status"
        >
          <span>
            Unpublished draft: canvas edits save to the draft. Runs, triggers and
            Run / Test keep using the live version until you review the diff and publish.
          </span>
          {draftReview?.stale_base && (
            <span>Live changed since this draft started; the review diff is against current live.</span>
          )}
        </div>
      )}
      {!readOnly && reviewOpen && draftReview && (
        <CanvasDraftPanel
          review={draftReview}
          onPublish={() => publishDraft.mutate()}
          onDiscard={confirmDiscardDraft}
          onClose={() => setReviewOpen(false)}
          publishing={publishDraft.isPending}
          discarding={discardDraft.isPending}
          publishError={publishError}
        />
      )}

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
              // V-P1-11: the 400 steps are unreadable on white in light
              // mode; the canvas-label classes use the 600 steps there.
              activeExecution.status === 'completed' && 'canvas-label-emerald',
              activeExecution.status === 'failed' && 'canvas-label-red',
              activeExecution.status === 'running' && 'canvas-label-amber',
              activeExecution.status === 'awaiting_approval' && 'canvas-label-violet',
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
            <span className="text-surface-300">{formatCostUsd(Number(activeExecution.total_cost_usd))}</span>
          )}
          {failedNode && (
            // V-P2-12: the failure reason wraps to two lines at full
            // width instead of truncating behind a tooltip.
            <span className="canvas-label-red break-words line-clamp-2 w-full" title={failedNode.error_message || undefined}>
              {failedNode.node_name || failedNode.node_id} failed: {failedNode.error_message || 'error'}
            </span>
          )}
          {pinnedUsed.length > 0 && (
            <span className="canvas-label-violet" title="Pinned outputs were reused instead of running those nodes">
              Pinned output reused for: {pinnedUsed.join(', ')}
            </span>
          )}
          {!readOnly && runAwaitingApproval && (
            <>
              <button
                type="button"
                onClick={() => approveRun.mutate('approve')}
                disabled={approveRun.isPending}
                className="btn-primary h-9 px-3 text-[13px] disabled:opacity-50"
                data-testid="canvas-run-approve"
              >
                Approve
              </button>
              <button
                type="button"
                onClick={() => approveRun.mutate('reject')}
                disabled={approveRun.isPending}
                className="btn-secondary h-9 px-3 text-[13px] disabled:opacity-50"
                data-testid="canvas-run-reject"
              >
                Reject
              </button>
            </>
          )}
          {!readOnly && runFailed && (
            <button
              type="button"
              onClick={debugRun}
              className="btn-secondary h-9 px-3 text-[13px]"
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
          <button type="button" onClick={stopWatching} className="btn-secondary h-9 px-3 text-[13px] ml-auto">
            Stop watching
          </button>
        </div>
      )}

      {/* V-P2-11: the "pick a node" hint docks as a slim bar above the
          canvas pane instead of floating over canvas content at
          top-center, where it covered any node near there. Same text,
          so the canvas e2e spec still finds it. */}
      {!readOnly && pendingConnectionFrom && (
        <div
          className="flex items-center justify-center rounded-xl border border-primary-500/40 bg-primary-500/15 px-3 py-2 text-xs text-primary-300"
          data-testid="canvas-pick-node-banner"
        >
          Pick a node from the palette to connect it after the selected node
        </div>
      )}

      {statePanelOpen && (
        <div data-testid="canvas-state-panel">
          <StateVariables wsId={wsId} workflow={workflow} compact readOnly={readOnly} />
        </div>
      )}
      <div className="relative flex flex-1 min-h-0 rounded-xl border border-surface-600 overflow-hidden bg-surface-950">
        {/* The palette stays mounted in run mode, disabled: unmounting
            it widened the canvas pane by its 288px and every node
            jumped left mid-run, while the user watches them light up. */}
        <Palette
          nodeTypes={registry || []}
          onPick={pickFromPalette}
          disabled={runMode || readOnly}
          readOnly={readOnly}
          overlayOpen={paletteOpen}
          onCloseOverlay={() => setPaletteOpen(false)}
          loading={registryLoading}
          error={registryError}
          onRetry={() => void refetchRegistry()}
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
            nodesDraggable={!readOnly}
            nodesConnectable={!readOnly}
            onNodeClick={(_, node) => {
              // Below lg the inspector overlay and the run drawer
              // share the right edge (#535): picking a node swaps
              // to the inspector instead of stacking them.
              if (testDrawerOpen && typeof window !== 'undefined' && window.innerWidth < 1024) {
                setTestDrawerOpen(false)
              }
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
            // minZoom is CANVAS_MIN_ZOOM so the first fit can
            // actually fit a wide graph (#550). Padding reserves
            // the minimap corner only while the minimap is open.
            fitViewOptions={{
              padding: canvasFitPadding(minimapOpen),
              maxZoom: isEmptyCanvas ? 1 : CANVAS_FIT_MAX_ZOOM,
              minZoom: CANVAS_MIN_ZOOM,
            }}
            // V-P1-10: the flow follows the app theme instead of
            // hardcoding dark, so dots, edges, controls, and the
            // minimap match the light theme. V-P2-6: labels drop out
            // below 0.7x. The floor is CANVAS_MIN_ZOOM (#550) so
            // Fit View and zoom-out can reach a whole wide graph;
            // below 0.7x it reads as a map, not as 5px text.
            colorMode={theme}
            minZoom={CANVAS_MIN_ZOOM}
            proOptions={{ hideAttribution: false }}
          >
            <Background
              variant={BackgroundVariant.Dots}
              gap={20}
              size={1}
              color={theme === 'light' ? '#d4d4d8' : '#262626'}
            />
            <Controls
              position="bottom-left"
              // The stock fit button calls fitView with no padding
              // and no left clamp, which put the trigger behind
              // the palette on wide graphs (#550). Route it
              // through the same fit as open/template/tidy.
              onFitView={fitViewToGraph}
            />
            {minimapOpen && (
            <MiniMap
              position="bottom-right"
              pannable
              zoomable
              // Small and clean: the default 200x150 block with hard
              // square nodes dominated the corner. Rounded nodes, a
              // soft mask, and hidden on small screens where it only
              // covers the graph.
              className="canvas-minimap max-lg:hidden"
              nodeBorderRadius={6}
              nodeStrokeWidth={2}
              maskColor={theme === 'light' ? 'rgba(244,244,245,0.7)' : 'rgba(9,9,11,0.7)'}
              bgColor={theme === 'light' ? '#ffffff' : '#111113'}
              nodeColor={(node) => {
                const group = (node.data as { group?: unknown } | undefined)?.group
                return MINIMAP_NODE_COLORS[typeof group === 'string' ? group : ''] || '#64748b'
              }}
              style={{ width: 168, height: 112, ...minimapStyle }}
            />
            )}
          </ReactFlow>
          <button
            type="button"
            onClick={() => setMinimapOpen((open) => !open)}
            aria-expanded={minimapOpen}
            className={`absolute right-3 z-10 max-lg:hidden rounded-lg border border-surface-600 bg-surface-900/90 px-2.5 py-1.5 text-xs text-surface-300 hover:text-surface-100 ${minimapOpen ? 'bottom-[176px]' : 'bottom-8'}`}
            style={minimapClearance > 0 ? { right: minimapClearance + 12 } : undefined}
          >
            {minimapOpen ? 'Hide minimap' : 'Minimap'}
          </button>
          {!runMode && dagLoaded && isEmptyCanvas && (
            // V-P2-10: the pill wraps and caps at the pane width instead
            // of a single nowrap line that clipped at the edges, and
            // only the pill itself takes pointer events, so it never
            // blocks clicks on a node near bottom-center.
            <div className="absolute bottom-4 inset-x-0 z-10 pointer-events-none flex justify-center px-4">
              <div className="pointer-events-auto flex flex-wrap items-center justify-center gap-3 rounded-2xl border border-surface-700/60 bg-surface-900/90 px-4 py-2 text-xs shadow-lg text-center max-w-full">
                <span className="text-surface-300">This workflow is empty.</span>
                <button
                  type="button"
                  onClick={() => setTemplatePickerOpen(true)}
                  disabled={readOnly || !registry}
                  className="text-primary-400 hover:underline font-medium disabled:opacity-40"
                  data-testid="canvas-empty-templates"
                >
                  Start from a template
                </button>
                <span className="text-surface-500">{readOnly ? 'Sign in with an editing role to add nodes.' : 'or drag a node from the palette'}</span>
              </div>
            </div>
          )}
        </div>
        {/* Run drawer as a flex sibling of the canvas pane (#535):
            absolutely positioned inside the pane it covered the
            inspector overlay on narrow screens. As a sibling it
            shrinks the pane instead of overlapping anything; the
            lg to 1400px margin clears the floating inspector. */}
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
            readOnly={readOnly}
            className={inspectorOverlayOpen ? 'lg:max-[1400px]:mr-80' : undefined}
          />
        )}
        {/* The inspector is wrapped on its own so a bad panel can never
            take the whole canvas down again: a crash here used to
            unmount the app and drop unsaved nodes and bindings. */}
        <ErrorBoundary
          fallback={
            <div
              className={cn(
                // V-P2-13: surface-600 keeps the panel edge visible in
                // light mode, where surface-800 is nearly white.
                'w-80 max-w-[85vw] shrink-0 border-l border-surface-600 bg-surface-900 p-4 space-y-2 overflow-y-auto',
                'max-lg:absolute max-lg:inset-y-0 max-lg:right-0 max-lg:z-30 max-lg:shadow-2xl max-lg:bg-surface-900',
                // V-P1-9: from lg to 1400px the panel floats as an
                // overlay instead of squeezing the canvas.
                'lg:max-[1400px]:absolute lg:max-[1400px]:inset-y-0 lg:max-[1400px]:right-0 lg:max-[1400px]:z-30 lg:max-[1400px]:shadow-2xl',
                !inspectorOpen && 'max-[1400px]:hidden',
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
          onAddNodeAfter={(id) => {
            // The inspector never sits under itself: the add control
            // here stays reachable when the canvas `+` stub is covered
            // by this panel at the right edge. Below lg the palette is
            // an overlay too, so open it for the pick.
            setPendingConnectionFrom(id)
            setPaletteOpen(true)
          }}
          workflow={{
            id: workflow.id,
            name: workflow.name,
            status: workflow.status,
            trigger_type: (draftFields.trigger_type as string) || workflow.trigger_type,
            trigger_config:
              (draftFields.trigger_config as WF['trigger_config']) || workflow.trigger_config,
            schedule_cron: (draftFields.schedule_cron as string) || workflow.schedule_cron,
            schedule_timezone:
              (draftFields.schedule_timezone as string) || workflow.schedule_timezone,
            version: workflow.version,
          }}
          onSaveTrigger={saveTriggerDraft}
          readOnly={readOnly}
          runExecution={inspectorExecution}
          onRerunNode={(nodeId, inputOverride) => rerunNode.mutate({ nodeId, inputOverride })}
          rerunningNodeId={rerunningNodeId}
          pinnedOutputs={
            (extraDag.pinData as Record<string, unknown> | undefined) || {}
          }
          onPinNode={pinNode}
          onUnpinNode={unpinNode}
          />
        </ErrorBoundary>
      </div>
      <p className="text-[11px] text-surface-500 shrink-0">
        {readOnly
          ? 'Read-only canvas. Select a node to inspect it; sign in with an editing role to change this workflow.'
          : 'Canvas edits autosave to a draft 2s after the last change; the engine keeps running the live DAG until you review the diff and publish. A disconnected node only warns, it never blocks saving. Delete removes the selected node, Ctrl+D duplicates it, Ctrl+C / Ctrl+V copy and paste it, arrow keys nudge it (Shift for 1px).'}
      </p>
      {!readOnly && templatePickerOpen && (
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
