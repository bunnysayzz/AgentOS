import { create } from 'zustand'
import type { EdgeChange, NodeChange } from '@xyflow/react'
import {
  dagToFlow,
  flowToDag,
  validateDagClient,
  autoLayout,
  rowPitchForNodeType,
  TRIGGER_NODE_ID,
  type CanvasNode,
  type CanvasEdge,
  type ClientValidation,
  type DagDefinition,
  type NodeTypeEntry,
} from '@/types/canvas'

export interface GraphSnapshot {
  nodes: CanvasNode[]
  edges: CanvasEdge[]
}

const HISTORY_LIMIT = 50

function snapshot(nodes: CanvasNode[], edges: CanvasEdge[]): GraphSnapshot {
  return {
    nodes: structuredClone(nodes),
    edges: structuredClone(edges),
  }
}

function snapshotKey(nodes: CanvasNode[], edges: CanvasEdge[]): string {
  return JSON.stringify({
    nodes: [...nodes]
      .sort((a, b) => a.id.localeCompare(b.id))
      .map((n) => ({
        id: n.id,
        type: n.data.nodeType,
        name: n.data.name,
        x: n.position.x,
        y: n.position.y,
        config: n.data.config,
      })),
    edges: [...edges]
      .sort((a, b) => a.id.localeCompare(b.id))
      .map((e) => ({ s: e.source, t: e.target, h: e.sourceHandle || '' })),
  })
}

let nodeCounter = 0

export function nextNodeId(): string {
  nodeCounter += 1
  return `node-${Date.now().toString(36)}-${nodeCounter}`
}

/**
 * Regenerate ids for the nested nodes a node carries in its config
 * (loop bodies: config.nodes / config.edges). Duplicating a loop used
 * to clone its body ids verbatim, so the copy's body collided with
 * the original's. Every nested id gets a fresh one, and the edges
 * and depends_on refs that point at them are remapped, recursively
 * for loops nested inside loops.
 */
function regenerateNestedIds(config: Record<string, unknown>): Record<string, unknown> {
  const body = config.nodes
  if (!Array.isArray(body)) return config
  const remap = new Map<string, string>()
  for (const n of body) {
    if (n && typeof n === 'object' && typeof (n as Record<string, unknown>).id === 'string') {
      remap.set((n as Record<string, unknown>).id as string, nextNodeId())
    }
  }
  const nextNodes = body.map((n) => {
    if (!n || typeof n !== 'object') return n
    const node = n as Record<string, unknown>
    const oldId = typeof node.id === 'string' ? node.id : ''
    let next: Record<string, unknown> = {
      ...node,
      ...(oldId && remap.has(oldId) ? { id: remap.get(oldId) } : {}),
    }
    const nested = node.config as Record<string, unknown> | undefined
    if (nested && Array.isArray(nested.nodes)) {
      next = { ...next, config: regenerateNestedIds(nested) }
    }
    if (Array.isArray(node.depends_on)) {
      next = {
        ...next,
        depends_on: (node.depends_on as unknown[]).map((d) =>
          typeof d === 'string' && remap.has(d) ? remap.get(d) : d,
        ),
      }
    }
    return next
  })
  const nextEdges = Array.isArray(config.edges)
    ? (config.edges as unknown[]).map((e) => {
        if (!e || typeof e !== 'object') return e
        const edge = e as Record<string, unknown>
        return {
          ...edge,
          ...(typeof edge.source === 'string' && remap.has(edge.source)
            ? { source: remap.get(edge.source) }
            : {}),
          ...(typeof edge.target === 'string' && remap.has(edge.target)
            ? { target: remap.get(edge.target) }
            : {}),
        }
      })
    : config.edges
  return { ...config, nodes: nextNodes, edges: nextEdges }
}

export interface CanvasStore {
  nodes: CanvasNode[]
  edges: CanvasEdge[]
  selectedNodeId: string | null
  /** Which sub-slot section the inspector should show (C3): set when a
      sub-node chip on an agent node is clicked, cleared on selection change. */
  selectedSubSlot: 'model' | 'memory' | 'tools' | null
  /** DAG-level validation errors (block save/run). */
  validationErrors: string[]
  /** Non-blocking validation warnings (unknown template refs,
      undeclared state keys, disconnected nodes): shown, never blocking. */
  validationWarnings: string[]
  /** Node copied with Ctrl+C / the copy button, for paste (C8). */
  copiedNode: CanvasNode | null
  nodeErrors: Record<string, string[]>
  /** Per-node non-blocking warnings, keyed by node id. */
  nodeWarnings: Record<string, string[]>
  dirty: boolean
  /** True once loadDag has run for the current workflow. The canvas
      starts with no nodes, which reads as empty until the DAG loads;
      the empty state is gated on this so it never flashes on load. */
  loaded: boolean
  /** Node id whose `+` stub was clicked; the palette connects from it. */
  pendingConnectionFrom: string | null
  /** Registry entries loaded for the current workspace (for validation). */
  nodeTypes: NodeTypeEntry[]
  canUndo: boolean
  canRedo: boolean
  /** DAG-level keys the flow editor does not own (pinData, state_keys):
      kept from loadDag and merged back by toDag, so a canvas save never
      wipes them (C7 pinned outputs, plan 7.5). */
  extraDag: Record<string, unknown>

  loadDag: (dag: DagDefinition, nodeTypes: NodeTypeEntry[], triggerType?: string) => void
  setNodeTypes: (nodeTypes: NodeTypeEntry[]) => void
  applyNodeChanges: (changes: NodeChange<CanvasNode>[]) => void
  applyEdgeChanges: (changes: EdgeChange<CanvasEdge>[]) => void
  commitDrag: () => void
  addNode: (type: string, position?: { x: number; y: number }) => string | null
  removeNode: (id: string) => void
  duplicateNode: (id: string) => void
  copyNode: (id: string) => void
  pasteNode: () => void
  /** Replace the canvas with a template DAG (C8): layered positions
      from the C1 auto-layout, template state_keys kept in extraDag. */
  applyTemplate: (dag: DagDefinition, triggerType?: string) => void
  updateNode: (id: string, patch: { name?: string; config?: Record<string, unknown> }) => void
  connectNodes: (source: string, target: string, sourceHandle?: string | null) => boolean
  selectNode: (id: string | null) => void
  /** Arrow-key nudge: move the node by dx/dy flow units. One history
      entry per press, so each nudge is one undo step. */
  nudgeNode: (id: string, dx: number, dy: number) => void
  setSelectedSubSlot: (slot: 'model' | 'memory' | 'tools' | null) => void
  setPendingConnectionFrom: (id: string | null) => void
  applyAutoLayout: () => void
  undo: () => void
  redo: () => void
  markSaved: () => void
  /** Merge DAG-level keys (pinData) without touching nodes/edges or dirty. */
  updateExtraDag: (patch: Record<string, unknown>) => void
  toDag: () => DagDefinition
  reset: () => void
}

function withNodeState(
  nodes: CanvasNode[],
  nodeErrors: Record<string, string[]>,
  nodeWarnings: Record<string, string[]>,
): CanvasNode[] {
  return nodes.map((n) => {
    const errs = n.id === TRIGGER_NODE_ID ? [] : nodeErrors[n.id] || []
    const warns = n.id === TRIGGER_NODE_ID ? [] : nodeWarnings[n.id] || []
    if (n.data.errors === errs && n.data.warnings === warns) return n
    return { ...n, data: { ...n.data, errors: errs, warnings: warns } }
  })
}

/**
 * validationErrors is the single gate for save/run/autosave: global
 * errors plus per-node errors, named by node so the top bar reads
 * like the backend's messages. nodeErrors stays separate for the
 * per-node error dots.
 */
function combinedErrors(result: ClientValidation, nodes: CanvasNode[]): string[] {
  const names = new Map(nodes.map((n) => [n.id, n.data?.name || n.id]))
  const nodeErrs = Object.entries(result.nodeErrors).flatMap(([id, errs]) =>
    errs.map((e) => `Node '${names.get(id) || id}': ${e}`),
  )
  return [...result.errors, ...nodeErrs]
}

export const useCanvasStore = create<CanvasStore>()((set, get) => {
  // History lives in closure variables, never in the zustand state, so
  // it cannot leak into snapshots or the saved DAG.
  let past: GraphSnapshot[] = []
  let future: GraphSnapshot[] = []
  let savedKey: string | null = null

  const pushHistory = () => {
    past = [...past, snapshot(get().nodes, get().edges)].slice(-HISTORY_LIMIT)
    future = []
  }

  const refresh = (
    nodes: CanvasNode[],
    edges: CanvasEdge[],
    opts: { history?: boolean; saved?: boolean } = {},
  ) => {
    const { nodeTypes } = get()
    if (opts.history) pushHistory()
    const result = validateDagClient(flowToDag(nodes, edges), nodeTypes)
    const stamped = withNodeState(nodes, result.nodeErrors, result.nodeWarnings)
    const key = snapshotKey(stamped, edges)
    if (opts.saved) savedKey = key
    set({
      nodes: stamped,
      edges,
      validationErrors: combinedErrors(result, nodes),
      validationWarnings: result.warnings,
      nodeErrors: result.nodeErrors,
      nodeWarnings: result.nodeWarnings,
      dirty: savedKey === null ? false : key !== savedKey,
      canUndo: past.length > 0,
      canRedo: future.length > 0,
    })
  }

  const applyValidation = (nodes: CanvasNode[], edges: CanvasEdge[]) => {
    const result = validateDagClient(flowToDag(nodes, edges), get().nodeTypes)
    const key = snapshotKey(nodes, edges)
    set({
      nodes: withNodeState(nodes, result.nodeErrors, result.nodeWarnings),
      edges,
      validationErrors: combinedErrors(result, nodes),
      validationWarnings: result.warnings,
      nodeErrors: result.nodeErrors,
      nodeWarnings: result.nodeWarnings,
      dirty: savedKey === null ? false : key !== savedKey,
      canUndo: past.length > 0,
      canRedo: future.length > 0,
    })
  }

  return {
    nodes: [],
    edges: [],
    selectedNodeId: null,
    selectedSubSlot: null,
    validationErrors: [],
    validationWarnings: [],
    copiedNode: null,
    nodeErrors: {},
    nodeWarnings: {},
    dirty: false,
    loaded: false,
    pendingConnectionFrom: null,
    nodeTypes: [],
    canUndo: false,
    canRedo: false,
    extraDag: {},

    loadDag: (dag, nodeTypes, triggerType) => {
      past = []
      future = []
      const { nodes, edges } = dagToFlow(dag, nodeTypes, triggerType)
      // Everything in the DAG that is not nodes/edges (pinData,
      // state_keys, ...) rides along untouched through saves.
      const extra: Record<string, unknown> = { ...(dag as Record<string, unknown>) }
      delete extra.nodes
      delete extra.edges
      const result = validateDagClient(flowToDag(nodes, edges), nodeTypes)
      const stamped = withNodeState(nodes, result.nodeErrors, result.nodeWarnings)
      savedKey = snapshotKey(stamped, edges)
      set({
        nodes: stamped,
        edges,
        extraDag: extra,
        nodeTypes,
        selectedNodeId: null,
        pendingConnectionFrom: null,
        validationErrors: combinedErrors(result, nodes),
        validationWarnings: result.warnings,
        nodeErrors: result.nodeErrors,
        nodeWarnings: result.nodeWarnings,
        dirty: false,
        loaded: true,
        canUndo: false,
        canRedo: false,
      })
    },

    setNodeTypes: (nodeTypes) => {
      const { nodes, edges } = get()
      const result = validateDagClient(flowToDag(nodes, edges), nodeTypes)
      set({
        nodeTypes,
        validationErrors: combinedErrors(result, nodes),
        validationWarnings: result.warnings,
        nodeErrors: result.nodeErrors,
        nodeWarnings: result.nodeWarnings,
        nodes: withNodeState(nodes, result.nodeErrors, result.nodeWarnings),
      })
    },

    applyNodeChanges: (changes) => {
      const { nodes, edges } = get()
      let next = nodes
      for (const ch of changes) {
        if (ch.type === 'position' && ch.position) {
          next = next.map((n) => (n.id === ch.id ? { ...n, position: ch.position! } : n))
        } else if (ch.type === 'select') {
          next = next.map((n) => (n.id === ch.id ? { ...n, selected: ch.selected } : n))
          if (ch.selected) set({ selectedNodeId: ch.id })
          else if (get().selectedNodeId === ch.id) set({ selectedNodeId: null })
        } else if (ch.type === 'remove') {
          const id = ch.id
          if (id === TRIGGER_NODE_ID) continue
          refresh(
            next.filter((n) => n.id !== id),
            edges.filter((e) => e.source !== id && e.target !== id),
            { history: true },
          )
          if (get().selectedNodeId === id) set({ selectedNodeId: null })
          return
        }
      }
      // Position/selection changes never push history; a drag commits
      // one history entry on drag end (commitDrag).
      const key = snapshotKey(next, edges)
      set({ nodes: next, dirty: savedKey === null ? false : key !== savedKey })
    },

    applyEdgeChanges: (changes) => {
      const { nodes, edges } = get()
      let next = edges
      let structural = false
      for (const ch of changes) {
        if (ch.type === 'select') {
          next = next.map((e) => (e.id === ch.id ? { ...e, selected: ch.selected } : e))
        } else if (ch.type === 'remove') {
          structural = true
          next = next.filter((e) => e.id !== ch.id)
        }
      }
      if (structural) refresh(nodes, next, { history: true })
      else set({ edges: next })
    },

    commitDrag: () => {
      // A drag just ended: record one history entry for the move.
      const { nodes, edges } = get()
      const prev = past[past.length - 1]
      const key = snapshotKey(nodes, edges)
      const prevKey = prev ? snapshotKey(prev.nodes, prev.edges) : null
      if (prevKey === key) return
      past = [...past, snapshot(nodes, edges)].slice(-HISTORY_LIMIT)
      future = []
      set({ canUndo: past.length > 0, canRedo: false, dirty: savedKey === null ? false : key !== savedKey })
    },

    addNode: (type, position) => {
      const { nodes, edges, nodeTypes, pendingConnectionFrom } = get()
      const entry = nodeTypes.find((t) => t.type === type)
      if (!entry || !entry.available) return null
      // Connect-after is atomic: the node is created connected to its
      // source, or not created at all. A stale pending source (deleted
      // after the `+` click) used to fall through to a plain add, which
      // left a disconnected node on the canvas with no edge.
      if (pendingConnectionFrom && !nodes.some((n) => n.id === pendingConnectionFrom)) {
        set({ pendingConnectionFrom: null })
        return null
      }
      const id = nextNodeId()
      // Default spot steps down by a full row pitch for the type, so a
      // fresh node never lands on top of the previous one (V-P0-1).
      const pos = position || { x: 80, y: 80 + nodes.length * rowPitchForNodeType(type) }
      // Defaults that keep a fresh node saveable where the backend
      // allows it: a condition needs an expression, a loop needs items.
      // Tool/prompt/sub-workflow still need a ref picked in the
      // inspector, which validation flags until then.
      const defaultConfig: Record<string, unknown> =
        type === 'condition'
          ? { expression: { operator: 'equals', left: '', right: '' } }
          : type === 'loop'
            ? { items: [], nodes: [] }
            : {}
      const node: CanvasNode = {
        id,
        type: 'canvas',
        position: pos,
        data: {
          nodeType: type,
          group: entry.group,
          label: entry.label,
          name: entry.label,
          config: defaultConfig,
          errors: [],
          warnings: [],
        },
      }
      let nextEdges = edges
      if (pendingConnectionFrom) {
        nextEdges = [
          ...edges,
          {
            id: `${pendingConnectionFrom}:out->${id}`,
            source: pendingConnectionFrom,
            target: id,
            targetHandle: 'in',
            type: 'canvas',
            data: {},
          },
        ]
      }
      refresh([...nodes, node], nextEdges, { history: true })
      set({ selectedNodeId: id, pendingConnectionFrom: null })
      return id
    },

    removeNode: (id) => {
      if (id === TRIGGER_NODE_ID) return
      const { nodes, edges } = get()
      refresh(
        nodes.filter((n) => n.id !== id),
        edges.filter((e) => e.source !== id && e.target !== id),
        { history: true },
      )
      if (get().selectedNodeId === id) set({ selectedNodeId: null })
    },

    duplicateNode: (id) => {
      const { nodes, edges } = get()
      const src = nodes.find((n) => n.id === id)
      if (!src || src.id === TRIGGER_NODE_ID) return
      const copyId = nextNodeId()
      const copy: CanvasNode = {
        ...structuredClone(src),
        id: copyId,
        // One full row pitch below the original, so the copy never covers
        // it (the old +40,+40 hid ~80% of the original). A copy has no
        // edges of its own, so it lands disconnected: that is a warning
        // now, not a save block, and the copy saves as-is.
        position: { x: src.position.x, y: src.position.y + rowPitchForNodeType(src.data.nodeType) },
        selected: false,
        data: {
          ...structuredClone(src.data),
          name: `${src.data.name} copy`,
          // Nested ids (loop body nodes) get fresh ids too, or the
          // copy's body collides with the original's on save.
          config: regenerateNestedIds(structuredClone(src.data.config)),
        },
      }
      refresh([...nodes, copy], edges, { history: true })
      set({ selectedNodeId: copyId })
    },

    copyNode: (id) => {
      const src = get().nodes.find((n) => n.id === id)
      if (!src || src.id === TRIGGER_NODE_ID) return
      set({ copiedNode: structuredClone(src) })
    },

    pasteNode: () => {
      const { nodes, edges, copiedNode } = get()
      if (!copiedNode) return
      const copyId = nextNodeId()
      const copy: CanvasNode = {
        ...structuredClone(copiedNode),
        id: copyId,
        position: { x: copiedNode.position.x, y: copiedNode.position.y + rowPitchForNodeType(copiedNode.data.nodeType) },
        selected: false,
        data: {
          ...structuredClone(copiedNode.data),
          name: `${copiedNode.data.name} copy`,
          // Nested ids (loop body nodes) get fresh ids too, or the
          // paste's body collides with the original's on save.
          config: regenerateNestedIds(structuredClone(copiedNode.data.config)),
        },
      }
      refresh([...nodes, copy], edges, { history: true })
      set({ selectedNodeId: copyId })
    },

    applyTemplate: (dag, triggerType) => {
      const { nodeTypes, extraDag } = get()
      const { nodes, edges } = dagToFlow(dag, nodeTypes, triggerType)
      // A template replaces the canvas; the previous DAG is one undo away.
      refresh(nodes, edges, { history: true })
      set({
        selectedNodeId: null,
        pendingConnectionFrom: null,
        // Template-level keys (state_keys) ride in extraDag so a save
        // keeps them; pinData and anything else already there survives.
        extraDag: {
          ...extraDag,
          ...(dag.state_keys ? { state_keys: dag.state_keys } : {}),
        },
      })
    },

    updateNode: (id, patch) => {
      const { nodes, edges } = get()
      const next = nodes.map((n) =>
        n.id === id
          ? {
              ...n,
              data: {
                ...n.data,
                ...(patch.name !== undefined ? { name: patch.name } : {}),
                ...(patch.config !== undefined ? { config: patch.config } : {}),
              },
            }
          : n,
      )
      refresh(next, edges, { history: true })
    },

    connectNodes: (source, target, sourceHandle) => {
      const { nodes, edges } = get()
      if (source === target) return false
      if (target === TRIGGER_NODE_ID) return false
      if (!nodes.some((n) => n.id === source) || !nodes.some((n) => n.id === target)) return false
      // Refuse cycles: no path may already run target -> source.
      const adjacency = new Map<string, string[]>()
      for (const e of edges) {
        const list = adjacency.get(e.source) || []
        list.push(e.target)
        adjacency.set(e.source, list)
      }
      const stack = [target]
      const seen = new Set<string>()
      while (stack.length > 0) {
        const cur = stack.pop()!
        if (cur === source) return false
        if (seen.has(cur)) continue
        seen.add(cur)
        for (const next of adjacency.get(cur) || []) stack.push(next)
      }
      const handle = sourceHandle || 'out'
      const edgeId = `${source}:${handle}->${target}`
      if (edges.some((e) => e.id === edgeId)) return false
      const srcNode = nodes.find((n) => n.id === source)
      const isCondition = srcNode?.data.nodeType === 'condition'
      // Switch and router-agent edges carry the case/scenario label:
      // the handle id is the label, and flowToDag writes it as
      // edge.label so the backend routes on it.
      const isLabelledSource =
        srcNode?.data.nodeType === 'switch' ||
        (srcNode?.data.nodeType === 'agent' &&
          Boolean((srcNode.data.config as Record<string, unknown> | undefined)?.router))
      const edge: CanvasEdge = {
        id: edgeId,
        source,
        target,
        sourceHandle: handle === 'out' ? undefined : handle,
        targetHandle: 'in',
        type: 'canvas',
        data:
          isCondition && (handle === 'true' || handle === 'false')
            ? { label: handle, condition: handle }
            : isLabelledSource && handle !== 'out'
              ? { label: handle }
              : {},
      }
      refresh(nodes, [...edges, edge], { history: true })
      return true
    },

    selectNode: (id) => set({ selectedNodeId: id, selectedSubSlot: null }),

    nudgeNode: (id, dx, dy) => {
      if (id === TRIGGER_NODE_ID) return
      const { nodes, edges } = get()
      if (!nodes.some((n) => n.id === id)) return
      const next = nodes.map((n) =>
        n.id === id ? { ...n, position: { x: n.position.x + dx, y: n.position.y + dy } } : n,
      )
      refresh(next, edges, { history: true })
    },

    setSelectedSubSlot: (slot) => set({ selectedSubSlot: slot }),

    setPendingConnectionFrom: (id) => set({ pendingConnectionFrom: id }),

    applyAutoLayout: () => {
      const { nodes, edges } = get()
      const dag = flowToDag(nodes, edges)
      // Force a fresh layout for every node (drop stored positions).
      const positions = autoLayout({ ...dag, nodes: (dag.nodes || []).map((n) => ({ ...n, position: undefined })) })
      const next = nodes.map((n) => {
        if (n.id === TRIGGER_NODE_ID) return n
        const pos = positions.get(n.id)
        return pos ? { ...n, position: pos } : n
      })
      refresh(next, edges, { history: true })
    },

    undo: () => {
      if (past.length === 0) return
      const { nodes, edges } = get()
      const prev = past[past.length - 1]
      past = past.slice(0, -1)
      future = [snapshot(nodes, edges), ...future]
      const key = snapshotKey(prev.nodes, prev.edges)
      set({
        nodes: prev.nodes,
        edges: prev.edges,
        dirty: savedKey === null ? false : key !== savedKey,
        canUndo: past.length > 0,
        canRedo: future.length > 0,
      })
      applyValidation(prev.nodes, prev.edges)
    },

    redo: () => {
      if (future.length === 0) return
      const { nodes, edges } = get()
      const next = future[0]
      future = future.slice(1)
      past = [...past, snapshot(nodes, edges)]
      const key = snapshotKey(next.nodes, next.edges)
      set({
        nodes: next.nodes,
        edges: next.edges,
        dirty: savedKey === null ? false : key !== savedKey,
        canUndo: past.length > 0,
        canRedo: future.length > 0,
      })
      applyValidation(next.nodes, next.edges)
    },

    markSaved: () => {
      const { nodes, edges } = get()
      savedKey = snapshotKey(nodes, edges)
      set({ dirty: false })
    },

    updateExtraDag: (patch) => set({ extraDag: { ...get().extraDag, ...patch } }),

    toDag: () => ({ ...get().extraDag, ...flowToDag(get().nodes, get().edges) }),

    reset: () => {
      past = []
      future = []
      savedKey = null
      set({
        nodes: [],
        edges: [],
        selectedNodeId: null,
        selectedSubSlot: null,
        validationErrors: [],
        validationWarnings: [],
        copiedNode: null,
        nodeErrors: {},
        nodeWarnings: {},
        dirty: false,
        loaded: false,
        pendingConnectionFrom: null,
        nodeTypes: [],
        extraDag: {},
        canUndo: false,
        canRedo: false,
      })
    },
  }
})
