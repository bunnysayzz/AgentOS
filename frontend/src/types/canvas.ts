import type { Edge, Node } from '@xyflow/react'
import { PROVIDER_LABELS } from '@/components/providers/types'

/**
 * Providers the canvas knows by name. The backend LLMProvider enum is
 * the authority (170+ values); the client only needs to catch a
 * clearly bogus value before save, so the frontend's provider labels
 * are the set it checks against.
 */
export const KNOWN_MODEL_PROVIDERS = new Set(Object.keys(PROVIDER_LABELS))

export const MEMORY_MODES = new Set(['session', 'workspace', 'off'])

/** The stored DAG shape (workflow row `dag_definition`). */
export interface DagNode {
  id: string
  type: string
  name?: string
  position?: { x: number; y: number }
  config?: Record<string, unknown>
  /** Legacy ordering hint on seeded rows; edges are the source of truth. */
  depends_on?: string[]
  [key: string]: unknown
}

export interface DagEdge {
  source: string
  target: string
  /** Condition node output handle: 'true' | 'false'. Switch case label. */
  sourceHandle?: string
  /** 'true' | 'false', only from a condition node. */
  condition?: string | boolean
  label?: string
}

export interface DagNote {
  id: string
  text: string
  position?: { x: number; y: number }
}

export interface DagDefinition {
  nodes?: DagNode[]
  edges?: DagEdge[]
  notes?: DagNote[]
  /** Pinned node outputs (plan 7.5): node id -> output a test run reuses. */
  pinData?: Record<string, unknown>
  /** Declared flow-state keys (plan 6.2, C8): {key, type} entries a
      Transform node may update; templates read them as {{state.key}}. */
  state_keys?: { key: string; type: string }[]
}

/** One registry entry from GET /workflows/node-types. */
export interface NodeTypeEntry {
  type: string
  group: string | null
  label: string
  handles: {
    in?: number | null
    out?: number | null
    out_labels?: string[]
    body?: boolean
  }
  required_config: string[]
  config_schema: {
    type: string
    properties?: Record<string, Record<string, unknown>>
    required?: string[]
    description?: string
  }
  engine_runner: string | null
  available: boolean
}

export const TRIGGER_NODE_ID = 'trigger'

/** Palette group order (same order as the backend registry). */
export const GROUP_ORDER = ['Trigger', 'Agents', 'Logic', 'Data', 'Delivery', 'Control']

/** Legacy type aliases the engine accepts, mapped to canonical types. */
export const TYPE_ALIASES: Record<string, string> = {
  agent_call: 'agent',
  tool_call: 'tool',
  webhook: 'tool',
  iteration: 'loop',
  subworkflow: 'sub_workflow',
  workflow: 'sub_workflow',
  approval_gate: 'approval',
  human_input: 'approval',
}

export function canonicalType(ntype: string | null | undefined): string | null {
  if (!ntype) return null
  const lowered = ntype.toLowerCase()
  return TYPE_ALIASES[lowered] || lowered
}

/** Data carried on every canvas node. */
export interface CanvasNodeData extends Record<string, unknown> {
  nodeType: string
  group: string | null
  label: string
  name: string
  config: Record<string, unknown>
  errors: string[]
  /** Non-blocking per-node warnings (e.g. disconnected): amber dot, never a save block. */
  warnings: string[]
  /** True for the virtual trigger node (edge source only, never stored). */
  isTrigger?: boolean
  triggerType?: string
  disabled?: boolean
  /** Live run state for this node while a test run is watched (C7). */
  run?: {
    status: string
    tokens?: number | null
    cost?: number | null
    error?: string | null
    durationMs?: number | null
  }
  /**
   * Display name of the bound ref (agent, team, tool, ...), resolved
   * at render time from the workspace lists. Display-only: never
   * stored in the DAG, never part of the dirty check.
   */
  boundName?: string | null
}

export type CanvasNode = Node<CanvasNodeData, 'canvas' | 'trigger'>
export type CanvasEdge = Edge<{ label?: string; condition?: string }>

export const NODE_WIDTH = 240
export const NODE_HEIGHT = 72
// 300, not 330 (#468): trigger + 3 columns spanned ~1240 units at
// 330, so the fitted zoom in a typical pane dropped under 0.5 where
// node detail hides and seeded workflows read as flattened pills.
export const COLUMN_GAP = 300
/** Legacy single row pitch, kept for callers that only need a rough gap.
    autoLayout uses the per-type pitch below instead. */
export const ROW_GAP = 130
/**
 * Row pitch driven by measured rendered node height (V-P0-1 / U-P1-6).
 * A plain node renders ~78px tall (card + name below it). An agent node
 * is not plain: the card (~59px) plus the name below it (~19px) plus
 * the three sub-slot pills (~79px) totals ~157px, and real agent nodes
 * measure 170-190px with the sub-slot rows. The old single 130px pitch
 * stacked two agent nodes in one column on top of each other by 27-60px.
 */
export const AGENT_ROW_PITCH = 200
export const PLAIN_ROW_PITCH = 110
/**
 * Switch cards grow with their case count (V-P1-3): one handle per
 * case plus default at a 28px pitch, so a 4-handle card is 140px and
 * a 6-handle card 196px. The switch pitch covers up to 6 handles.
 */
export const SWITCH_ROW_PITCH = 200

/** Vertical space one node of this type occupies in a layout column. */
export function rowPitchForNodeType(ntype: string | null | undefined): number {
  const canonical = canonicalType(ntype)
  if (canonical === 'agent') return AGENT_ROW_PITCH
  if (canonical === 'switch') return SWITCH_ROW_PITCH
  return PLAIN_ROW_PITCH
}

/** Condition operators the backend accepts (mirrors workflow_service). */
export const CONDITION_OPERATORS = new Set([
  'equals',
  'not_equals',
  'contains',
  'not_contains',
  'starts_with',
  'ends_with',
  'greater_than',
  'less_than',
  'greater_or_equal',
  'less_or_equal',
  'is_empty',
  'is_not_empty',
])

/** Depth of each node from the trigger/start, following edges. */
export function computeDepths(nodes: DagNode[], edges: DagEdge[]): Map<string, number> {
  const depths = new Map<string, number>()
  const byTarget = new Map<string, string[]>()
  for (const e of edges) {
    const list = byTarget.get(e.target) || []
    list.push(e.source)
    byTarget.set(e.target, list)
  }
  const visiting = new Set<string>()
  const visit = (id: string): number => {
    if (depths.has(id)) return depths.get(id)!
    if (visiting.has(id)) return 0
    visiting.add(id)
    let max = -1
    for (const src of byTarget.get(id) || []) {
      if (src === TRIGGER_NODE_ID) continue
      max = Math.max(max, visit(src))
    }
    visiting.delete(id)
    const depth = max + 1
    depths.set(id, depth)
    return depth
  }
  for (const n of nodes) visit(n.id)
  return depths
}

/**
 * Layered auto-layout: trigger left, nodes in topological order left to
 * right, branches stacked vertically. Only nodes without a position get
 * one; positioned nodes keep theirs, unless their stored box overlaps
 * an already placed node (the v13 live shape: agent nodes piled at one
 * spot), in which case the later node is laid out fresh below it.
 * The vertical pitch comes from the measured rendered height of the
 * node type, so two agent nodes in one column never overlap.
 */
export function autoLayout(dag: DagDefinition): Map<string, { x: number; y: number }> {
  const nodes = dag.nodes || []
  const edges = deriveEdges(dag)
  const depths = computeDepths(nodes, edges)
  const placed = new Map<string, { x: number; y: number }>()
  // Placed boxes for the overlap check: {x, y, width, height}.
  const boxes: { x: number; y: number; w: number; h: number }[] = []
  const columnNextY = new Map<number, number>()
  const overlaps = (x: number, y: number, w: number, h: number) =>
    boxes.some((b) => x < b.x + b.w && x + w > b.x && y < b.y + b.h && y + h > b.y)
  for (const n of nodes) {
    const depth = depths.get(n.id) || 0
    const pitch = rowPitchForNodeType(n.type)
    const nextY = columnNextY.get(depth) ?? 80
    const stored = n.position
    if (
      stored &&
      typeof stored.x === 'number' &&
      typeof stored.y === 'number' &&
      !overlaps(stored.x, stored.y, NODE_WIDTH, pitch)
    ) {
      placed.set(n.id, { x: stored.x, y: stored.y })
      boxes.push({ x: stored.x, y: stored.y, w: NODE_WIDTH, h: pitch })
      columnNextY.set(depth, Math.max(nextY, stored.y + pitch))
      continue
    }
    const pos = { x: 80 + depth * COLUMN_GAP, y: nextY }
    placed.set(n.id, pos)
    boxes.push({ x: pos.x, y: pos.y, w: NODE_WIDTH, h: pitch })
    columnNextY.set(depth, nextY + pitch)
  }
  return placed
}

/**
 * Edges for the canvas. Stored edges win; a DAG without edges derives
 * them from `depends_on`, falling back to a linear chain in node order
 * (the seeded demo shape). Every node ends up connected.
 */
export function deriveEdges(dag: DagDefinition): DagEdge[] {
  const nodes = dag.nodes || []
  if (nodes.length === 0) return []
  if (dag.edges && dag.edges.length > 0) return dag.edges
  const edges: DagEdge[] = []
  const fromDepends = nodes.some((n) => (n.depends_on || []).length > 0)
  if (fromDepends) {
    const seen = new Set<string>()
    for (const n of nodes) {
      const deps = (n.depends_on || []).filter((d) => nodes.some((x) => x.id === d))
      if (deps.length === 0 && !seen.has(n.id)) {
        edges.push({ source: TRIGGER_NODE_ID, target: n.id })
      }
      for (const d of deps) edges.push({ source: d, target: n.id })
      seen.add(n.id)
    }
    return edges
  }
  edges.push({ source: TRIGGER_NODE_ID, target: nodes[0].id })
  for (let i = 1; i < nodes.length; i++) {
    edges.push({ source: nodes[i - 1].id, target: nodes[i].id })
  }
  return edges
}

/** Stored DAG -> React Flow nodes and edges. */
export function dagToFlow(
  dag: DagDefinition,
  nodeTypes: NodeTypeEntry[],
  triggerType?: string,
): { nodes: CanvasNode[]; edges: CanvasEdge[] } {
  const byType = new Map(nodeTypes.map((t) => [t.type, t]))
  const positions = autoLayout(dag)
  const edges = deriveEdges(dag)
  const nodes: CanvasNode[] = [
    {
      id: TRIGGER_NODE_ID,
      type: 'trigger',
      position: { x: -260, y: 80 },
      // Seed measured dimensions from the known rendered size (see the
      // per-node seeds below): React Flow only fits nodes it has
      // measured, and measurement lands a frame after mount.
      measured: { width: NODE_WIDTH, height: NODE_HEIGHT },
      data: {
        nodeType: 'trigger',
        group: 'Trigger',
        label: 'Trigger',
        name: triggerLabel(triggerType),
        config: {},
        errors: [],
        warnings: [],
        isTrigger: true,
        triggerType,
      },
    },
  ]
  for (const n of dag.nodes || []) {
    const canonical = canonicalType(n.type) || n.type
    const entry = byType.get(canonical)
    const pos = positions.get(n.id) || { x: 80, y: 80 }
    nodes.push({
      id: n.id,
      type: 'canvas',
      position: { x: pos.x, y: pos.y },
      // Seed measured dimensions from the known rendered size: React
      // Flow only fits nodes it has measured (getFitViewNodes drops
      // every unmeasured node from the fit bounds), and measurement
      // lands a frame after the nodes mount. A fit that runs on fresh
      // nodes (Tidy Up, or the first fit after load) would otherwise
      // see zero-width nodes and land zoomed in on the first couple.
      // The real measurement overwrites these seeds a frame later.
      measured: { width: NODE_WIDTH, height: rowPitchForNodeType(canonical) },
      data: {
        nodeType: canonical,
        group: entry?.group ?? null,
        label: entry?.label || n.type,
        name: n.name || n.id,
        config: (n.config as Record<string, unknown>) || {},
        errors: [],
        warnings: [],
      },
    })
  }
  const flowEdges: CanvasEdge[] = edges.map((e) => {
    const handle = edgeSourceHandle(e)
    return {
      id: `${e.source}:${handle || 'out'}->${e.target}`,
      source: e.source,
      target: e.target,
      sourceHandle: handle || undefined,
      targetHandle: 'in',
      type: 'canvas',
      data: {
        label: e.condition != null ? String(e.condition) : e.label,
        condition: e.condition != null ? String(e.condition) : undefined,
      },
    }
  })
  return { nodes, edges: flowEdges }
}

function triggerLabel(triggerType?: string): string {
  switch ((triggerType || 'manual').toLowerCase()) {
    case 'webhook':
      return 'Webhook trigger'
    case 'schedule':
      return 'Schedule trigger'
    case 'form':
      return 'Form trigger'
    default:
      return 'Manual trigger'
  }
}

function edgeSourceHandle(e: DagEdge): string | null {
  if (e.sourceHandle) return e.sourceHandle
  if (e.condition != null) return String(e.condition)
  // Switch and router-agent edges carry the case/scenario label; it is
  // the handle id on the source node.
  if (e.label != null) return String(e.label)
  return null
}

/** React Flow nodes and edges -> stored DAG (trigger node dropped). */
export function flowToDag(nodes: CanvasNode[], edges: CanvasEdge[]): DagDefinition {
  const dagNodes: DagNode[] = []
  for (const n of nodes) {
    if (n.id === TRIGGER_NODE_ID) continue
    dagNodes.push({
      id: n.id,
      type: n.data.nodeType,
      name: n.data.name,
      position: { x: Math.round(n.position.x), y: Math.round(n.position.y) },
      ...(Object.keys(n.data.config).length > 0 ? { config: n.data.config } : {}),
    })
  }
  const dagEdges: DagEdge[] = edges.map((e) => {
    const out: DagEdge = { source: e.source, target: e.target }
    const handle = e.sourceHandle
    if (handle === 'true' || handle === 'false') {
      out.condition = handle
    } else if (handle && handle !== 'out') {
      out.sourceHandle = handle
    }
    if (e.data?.label && !out.condition) out.label = e.data.label
    return out
  })
  return { nodes: dagNodes, edges: dagEdges }
}

/**
 * Canonical JSON: object keys sorted recursively, so two DAGs that
 * only differ in key order (a Firestore round-trip reorders map keys)
 * still compare equal. Used by the canvas 409 reconciliation: the
 * server DAG is compared against the DAG the save just sent.
 */
export function canonicalJson(value: unknown): string {
  if (value === null || typeof value !== 'object') return JSON.stringify(value) ?? 'null'
  if (Array.isArray(value)) return `[${value.map(canonicalJson).join(',')}]`
  const obj = value as Record<string, unknown>
  const keys = Object.keys(obj).sort()
  return `{${keys.map((k) => `${JSON.stringify(k)}:${canonicalJson(obj[k])}`).join(',')}}`
}

/** Deep-equal for DAG definitions, ignoring key order. */
export function sameDag(a: unknown, b: unknown): boolean {
  return canonicalJson(a) === canonicalJson(b)
}

export interface ClientValidation {
  /** DAG-level errors (block save/run). */
  errors: string[]
  /** Per-node errors, keyed by node id. */
  nodeErrors: Record<string, string[]>
  /** Per-node warnings, keyed by node id (e.g. disconnected): shown,
      never blocking. */
  nodeWarnings: Record<string, string[]>
  /** Non-blocking warnings, e.g. template refs to unknown nodes. */
  warnings: string[]
}

/**
 * Client-side mirror of the backend `validate_dag` rules that can be
 * checked without a server round-trip. The backend is authoritative on
 * save; this drives the error dots and disables Run.
 */
export function validateDagClient(
  dag: DagDefinition,
  nodeTypes: NodeTypeEntry[],
): ClientValidation {
  const errors: string[] = []
  const warnings: string[] = []
  const nodeErrors: Record<string, string[]> = {}
  const nodeWarnings: Record<string, string[]> = {}
  const nodes = dag.nodes || []
  const edges = dag.edges || []
  const byType = new Map(nodeTypes.map((t) => [t.type, t]))
  if (nodes.length === 0) {
    errors.push('DAG must have at least one node')
    return { errors, nodeErrors, nodeWarnings, warnings }
  }
  const ids = new Set<string>()
  for (const n of nodes) {
    const errs: string[] = []
    if (!n.id) errs.push('missing id')
    else if (ids.has(n.id)) errs.push(`duplicate node id: ${n.id}`)
    else ids.add(n.id)
    const canonical = canonicalType(n.type)
    const entry = canonical ? byType.get(canonical) : undefined
    if (!n.type) errs.push('missing type')
    else if (!entry) errs.push(`unknown node type '${n.type}'`)
    if (entry) {
      const cfg = (n.config as Record<string, unknown>) || {}
      for (const key of entry.required_config) {
        if (cfg[key] === undefined || cfg[key] === '' || cfg[key] === null) {
          errs.push(`missing required config: ${key}`)
        }
      }
      if (canonical === 'prompt' && !cfg.prompt_id && !cfg.prompt) {
        errs.push('prompt node needs prompt_id or an inline prompt')
      }
      if (canonical === 'agent' && !cfg.agent_id && !n.name) {
        errs.push('agent node needs agent_id or a name')
      }
      // A node whose agent was deleted after the workflow was saved:
      // a warning, never an error. The run would fail on the ghost,
      // but the workflow must still save (to fix the node by
      // rebinding or deleting it), and the amber dot plus the
      // 'agent deleted' summary say why at a glance. The backend
      // sets config.agent_deleted on agent delete and clears it when
      // the node is rebound to a live agent.
      if (canonical === 'agent' && cfg.agent_deleted === true) {
        ;(nodeWarnings[n.id] = nodeWarnings[n.id] || []).push(
          'agent was deleted - rebind this node to a live agent or delete it',
        )
        warnings.push(
          `Node '${n.name || n.id}': agent was deleted - rebind it to a live agent or delete it`,
        )
      }
      if (canonical === 'agent') {
        // C3 sub-slots: shape checks mirror the backend; the registry
        // check for tool ids runs server-side at save.
        const override = cfg.model_override
        if (override !== undefined && override !== null) {
          if (typeof override !== 'object' || Array.isArray(override)) {
            errs.push('model_override must be an object')
          } else {
            const provider = String(
              (override as Record<string, unknown>).provider || '',
            )
              .trim()
              .toLowerCase()
            if (provider && !KNOWN_MODEL_PROVIDERS.has(provider)) {
              errs.push(`unknown model provider '${provider}'`)
            }
          }
        }
        const memory = cfg.memory
        if (memory !== undefined && memory !== null) {
          if (typeof memory !== 'object' || Array.isArray(memory)) {
            errs.push('memory must be an object')
          } else {
            const mem = memory as Record<string, unknown>
            const mode = String(mem.mode || 'session').trim().toLowerCase()
            if (!MEMORY_MODES.has(mode)) {
              errs.push('memory.mode must be session, workspace or off')
            }
            const maxTurns = mem.max_turns
            if (
              maxTurns !== undefined &&
              maxTurns !== null &&
              (typeof maxTurns !== 'number' || !Number.isInteger(maxTurns) || maxTurns < 1 || maxTurns > 50)
            ) {
              errs.push('memory.max_turns must be between 1 and 50')
            }
          }
        }
        const toolIds = cfg.tool_ids
        if (
          toolIds !== undefined &&
          toolIds !== null &&
          (!Array.isArray(toolIds) || toolIds.some((t) => typeof t !== 'string'))
        ) {
          errs.push('tool_ids must be a list of tool ids')
        }
      }
      if (canonical === 'condition') {
        // Presence of `expression` is already covered by the registry
        // required_config loop above; here only the shape the backend
        // enforces: a known operator and a 'left' value.
        const expr = cfg.expression ?? cfg.condition
        if (expr !== undefined && expr !== '' && expr !== null && typeof expr === 'object') {
          const op = String(
            (expr as Record<string, unknown>).operator || 'equals',
          ).toLowerCase()
          if (!CONDITION_OPERATORS.has(op)) {
            errs.push(`condition node: unknown operator '${op}'`)
          }
          if (!('left' in (expr as Record<string, unknown>))) {
            errs.push("condition expression needs a 'left' value")
          }
        }
      }
      if (canonical === 'loop') {
        // Presence of `items`/`nodes` is already covered by the
        // registry required_config loop; the backend also needs a
        // non-empty body, which an empty array would pass above.
        const body = cfg.nodes
        if (!Array.isArray(body) || body.length === 0) {
          errs.push('loop node needs a non-empty body')
        }
      }
    }
    if (errs.length > 0) nodeErrors[n.id] = errs
  }
  for (let i = 0; i < edges.length; i++) {
    const e = edges[i]
    if (e.source && e.source !== TRIGGER_NODE_ID && !ids.has(e.source)) {
      errors.push(`Edge ${i}: source '${e.source}' not found in nodes`)
    }
    if (e.target === TRIGGER_NODE_ID) {
      errors.push(`Edge ${i}: the trigger has no input`)
    } else if (e.target && !ids.has(e.target)) {
      errors.push(`Edge ${i}: target '${e.target}' not found in nodes`)
    }
    if (e.condition != null) {
      const label = String(e.condition).toLowerCase()
      if (label !== 'true' && label !== 'false') {
        errors.push(`Edge ${i}: condition must be 'true' or 'false'`)
      } else {
        const src = nodes.find((n) => n.id === e.source)
        if (src && canonicalType(src.type) !== 'condition') {
          errors.push(`Edge ${i}: condition label only makes sense from a condition node`)
        }
      }
    }
  }
  // Cycle check (DFS over edges).
  const adjacency = new Map<string, string[]>()
  for (const e of edges) {
    if (e.source === TRIGGER_NODE_ID) continue
    const list = adjacency.get(e.source) || []
    list.push(e.target)
    adjacency.set(e.source, list)
  }
  const visiting = new Set<string>()
  const done = new Set<string>()
  let cycle = false
  const dfs = (id: string) => {
    if (cycle || done.has(id)) return
    if (visiting.has(id)) {
      cycle = true
      return
    }
    visiting.add(id)
    for (const next of adjacency.get(id) || []) dfs(next)
    visiting.delete(id)
    done.add(id)
  }
  for (const n of nodes) dfs(n.id)
  if (cycle) errors.push('DAG contains a cycle - workflows must be acyclic')
  // Connected check, same rule as the backend: with edges present, every
  // node must appear on at least one edge. A disconnected node is a
  // warning, not an error: it still saves (the backend accepts it), it
  // just never runs, and it must never strand the rest of the canvas
  // unsaved the way the old hard error did (W-P0-2).
  if (edges.length > 0) {
    const connected = new Set<string>()
    for (const e of edges) {
      if (e.source && e.source !== TRIGGER_NODE_ID) connected.add(e.source)
      if (e.target) connected.add(e.target)
    }
    const names = new Map(nodes.map((n) => [n.id, n.name || n.id]))
    for (const n of nodes) {
      if (!connected.has(n.id)) {
        ;(nodeWarnings[n.id] = nodeWarnings[n.id] || []).push(
          'disconnected (no incoming or outgoing edges)',
        )
        warnings.push(`Node '${names.get(n.id)}': disconnected (no incoming or outgoing edges)`)
      }
    }
  }
  // Template references to unknown node ids are warnings, not errors:
  // the field may appear at run time from a tool. `state.<key>` refs
  // warn when the key is not declared in state_keys (plan 6.2): flow
  // state is declared, never invented.
  const templateRe = /\{\{\s*([a-zA-Z0-9_-]+)\./g
  const stateKeyRe = /\{\{\s*state\.([a-zA-Z0-9_-]+)/g
  const declaredStateKeys = new Set(
    (dag.state_keys || [])
      .map((e) => (typeof e === 'object' && e !== null ? String((e as { key?: unknown }).key || '') : ''))
      .filter(Boolean),
  )
  const scan = (value: unknown) => {
    if (typeof value === 'string') {
      for (const m of value.matchAll(templateRe)) {
        const ref = m[1]
        if (ref !== 'trigger' && ref !== 'static' && ref !== 'state' && !ids.has(ref)) {
          warnings.push(`template references unknown node '${ref}'`)
        }
      }
      for (const m of value.matchAll(stateKeyRe)) {
        if (!declaredStateKeys.has(m[1])) {
          warnings.push(`template references undeclared state key '${m[1]}'`)
        }
      }
    } else if (Array.isArray(value)) {
      value.forEach(scan)
    } else if (value && typeof value === 'object') {
      Object.values(value as Record<string, unknown>).forEach(scan)
    }
  }
  for (const n of nodes) scan(n.config)
  return { errors, nodeErrors, nodeWarnings, warnings: [...new Set(warnings)] }
}

/** Group colour per palette group (left border on the node card). */
export const GROUP_BORDER: Record<string, string> = {
  Agents: 'border-l-blue-500',
  Logic: 'border-l-amber-500',
  Data: 'border-l-emerald-500',
  Delivery: 'border-l-purple-500',
  Control: 'border-l-red-500',
  Trigger: 'border-l-orange-500',
}
