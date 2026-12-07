import { describe, expect, it, beforeEach } from 'vitest'
import { useCanvasStore } from './canvas'
import {
  dagToFlow,
  flowToDag,
  autoLayout,
  validateDagClient,
  type DagDefinition,
  type NodeTypeEntry,
} from '@/types/canvas'

function entry(
  type: string,
  group: string,
  required_config: string[] = [],
  available = true,
): NodeTypeEntry {
  return {
    type,
    group,
    label: type[0].toUpperCase() + type.slice(1),
    handles: { in: 1, out: 1 },
    required_config,
    config_schema: { type: 'object', properties: {} },
    engine_runner: `_run_workflow_${type}`,
    available,
  }
}

const REGISTRY: NodeTypeEntry[] = [
  entry('agent', 'Agents'),
  entry('team', 'Agents'),
  entry('tool', 'Data', ['tool_id']),
  entry('prompt', 'Data'),
  entry('condition', 'Logic', ['expression']),
  entry('loop', 'Logic', ['items', 'nodes']),
  entry('transform', 'Data', ['fields']),
  entry('sub_workflow', 'Agents', ['workflow_id']),
  entry('approval', 'Control'),
  entry('orchestrator', 'Agents', ['orchestrator_id'], false),
]

const SEEDED_DAG: DagDefinition = {
  nodes: [
    { id: 'classify', name: 'Classify ticket', type: 'agent', config: { agent_id: 'a1' } },
    { id: 'respond', name: 'Draft response', type: 'agent', config: { agent_id: 'a1' }, depends_on: ['classify'] },
    { id: 'summarize', name: 'Summarize outcome', type: 'agent', config: { agent_id: 'a1' }, depends_on: ['respond'] },
  ],
}

beforeEach(() => {
  useCanvasStore.getState().reset()
})

describe('dagToFlow / flowToDag', () => {
  it('derives edges from depends_on and adds the trigger node', () => {
    const { nodes, edges } = dagToFlow(SEEDED_DAG, REGISTRY, 'manual')
    expect(nodes.map((n) => n.id)).toEqual(['trigger', 'classify', 'respond', 'summarize'])
    expect(edges.map((e) => `${e.source}->${e.target}`)).toEqual([
      'trigger->classify',
      'classify->respond',
      'respond->summarize',
    ])
    // Positions are assigned by the layered auto-layout.
    const byId = new Map(nodes.map((n) => [n.id, n.position]))
    expect(byId.get('classify')!.x).toBeLessThan(byId.get('respond')!.x)
    expect(byId.get('respond')!.x).toBeLessThan(byId.get('summarize')!.x)
  })

  it('round-trips a DAG with a condition edge and positions', () => {
    const dag: DagDefinition = {
      nodes: [
        { id: 'n1', type: 'agent', name: 'A', position: { x: 10, y: 20 }, config: { agent_id: 'a1' } },
        { id: 'n2', type: 'condition', name: 'Is it?', position: { x: 300, y: 20 }, config: { expression: { operator: 'equals', left: '{{n1.output.x}}', right: true } } },
        { id: 'n3', type: 'tool', name: 'Slack', position: { x: 590, y: 20 }, config: { tool_id: 't1' } },
      ],
      edges: [
        { source: 'trigger', target: 'n1' },
        { source: 'n1', target: 'n2' },
        { source: 'n2', target: 'n3', condition: 'true' },
      ],
    }
    const { nodes, edges } = dagToFlow(dag, REGISTRY)
    const back = flowToDag(nodes, edges)
    expect(back.nodes).toEqual(dag.nodes)
    expect(back.edges).toEqual(dag.edges)
  })

  it('keeps stored positions and lays out only the missing ones', () => {
    const dag: DagDefinition = {
      nodes: [
        { id: 'a', type: 'agent', position: { x: 111, y: 222 }, config: { agent_id: 'a1' } },
        { id: 'b', type: 'agent', config: { agent_id: 'a1' } },
      ],
      edges: [{ source: 'a', target: 'b' }],
    }
    const positions = autoLayout(dag)
    expect(positions.get('a')).toEqual({ x: 111, y: 222 })
    const b = positions.get('b')!
    expect(b.x).toBeGreaterThan(111)
  })
})

describe('validateDagClient', () => {
  it('flags an unknown type, a missing tool_id, and a cycle', () => {
    const bad: DagDefinition = {
      nodes: [
        { id: 'x', type: 'nope', name: 'X' },
        { id: 't', type: 'tool', name: 'T', config: {} },
        { id: 'a', type: 'agent', name: 'A', config: { agent_id: 'a1' } },
        { id: 'b', type: 'agent', name: 'B', config: { agent_id: 'a1' } },
      ],
      edges: [
        { source: 'trigger', target: 'x' },
        { source: 'x', target: 't' },
        { source: 't', target: 'a' },
        { source: 'a', target: 'b' },
        { source: 'b', target: 'a' },
      ],
    }
    const result = validateDagClient(bad, REGISTRY)
    expect(result.nodeErrors.x).toContain("unknown node type 'nope'")
    expect(result.nodeErrors.t).toContain('missing required config: tool_id')
    expect(result.errors).toContain('DAG contains a cycle - workflows must be acyclic')
  })

  it('flags a disconnected node and a malformed condition expression', () => {
    const dag: DagDefinition = {
      nodes: [
        { id: 'a', type: 'agent', name: 'A', config: { agent_id: 'a1' } },
        { id: 'c', type: 'condition', name: 'C', config: { expression: { operator: 'bogus' } } },
        { id: 'd', type: 'agent', name: 'D', config: { agent_id: 'a1' } },
      ],
      edges: [
        { source: 'trigger', target: 'a' },
        { source: 'a', target: 'c' },
      ],
    }
    const result = validateDagClient(dag, REGISTRY)
    expect(result.nodeErrors.d).toContain('disconnected (no incoming or outgoing edges)')
    expect(result.nodeErrors.c).toContain("condition node: unknown operator 'bogus'")
    expect(result.nodeErrors.c).toContain("condition expression needs a 'left' value")
  })

  it('flags bad agent sub-slots before save', () => {
    const dag: DagDefinition = {
      nodes: [
        { id: 'a', type: 'agent', name: 'A', config: { agent_id: 'a1', model_override: { provider: 'bogus', model: 'x' } } },
        { id: 'b', type: 'agent', name: 'B', config: { agent_id: 'a1', memory: { mode: 'sometimes' } } },
        { id: 'c', type: 'agent', name: 'C', config: { agent_id: 'a1', memory: { max_turns: 0 } } },
        { id: 'd', type: 'agent', name: 'D', config: { agent_id: 'a1', tool_ids: 'not-a-list' } },
        { id: 'e', type: 'agent', name: 'E', config: { agent_id: 'a1', model_override: { provider: 'anthropic', model: 'claude-sonnet-4-5' }, memory: { mode: 'off' }, tool_ids: [] } },
      ],
      edges: [
        { source: 'trigger', target: 'a' },
        { source: 'a', target: 'b' },
        { source: 'b', target: 'c' },
        { source: 'c', target: 'd' },
        { source: 'd', target: 'e' },
      ],
    }
    const result = validateDagClient(dag, REGISTRY)
    expect(result.nodeErrors.a).toContain("unknown model provider 'bogus'")
    expect(result.nodeErrors.b).toContain('memory.mode must be session, workspace or off')
    expect(result.nodeErrors.c).toContain('memory.max_turns must be between 1 and 50')
    expect(result.nodeErrors.d).toContain('tool_ids must be a list of tool ids')
    expect(result.nodeErrors.e).toBeUndefined()
  })

  it('passes a valid seeded DAG', () => {
    const result = validateDagClient(
      { ...SEEDED_DAG, edges: [
        { source: 'trigger', target: 'classify' },
        { source: 'classify', target: 'respond' },
        { source: 'respond', target: 'summarize' },
      ] },
      REGISTRY,
    )
    expect(result.errors).toEqual([])
    expect(result.nodeErrors).toEqual({})
  })
})

describe('canvas store', () => {
  it('loads a seeded DAG clean (not dirty, no errors)', () => {
    const s = useCanvasStore.getState()
    s.loadDag(SEEDED_DAG, REGISTRY, 'manual')
    const after = useCanvasStore.getState()
    expect(after.nodes).toHaveLength(4)
    expect(after.edges).toHaveLength(3)
    expect(after.dirty).toBe(false)
    expect(after.validationErrors).toEqual([])
  })

  it('addNode marks dirty and flags the missing tool_id', () => {
    const s = useCanvasStore.getState()
    s.loadDag(SEEDED_DAG, REGISTRY, 'manual')
    const id = useCanvasStore.getState().addNode('tool', { x: 500, y: 80 })
    expect(id).not.toBeNull()
    const after = useCanvasStore.getState()
    expect(after.dirty).toBe(true)
    expect(after.nodeErrors[id!]).toContain('missing required config: tool_id')
  })

  it('validationErrors folds node errors in, so save/run stay blocked', () => {
    const s = useCanvasStore.getState()
    s.loadDag(SEEDED_DAG, REGISTRY, 'manual')
    const id = useCanvasStore.getState().addNode('condition', { x: 500, y: 80 })
    const after = useCanvasStore.getState()
    // The condition node ships with a default expression, so the only
    // error is that it is not connected yet.
    expect(after.nodeErrors[id!]).toEqual(['disconnected (no incoming or outgoing edges)'])
    expect(after.validationErrors).toContain(
      "Node 'Condition': disconnected (no incoming or outgoing edges)",
    )
    expect(useCanvasStore.getState().connectNodes('summarize', id!)).toBe(true)
    expect(useCanvasStore.getState().validationErrors).toEqual([])
  })

  it('refuses an unavailable node type', () => {
    const s = useCanvasStore.getState()
    s.loadDag(SEEDED_DAG, REGISTRY, 'manual')
    expect(useCanvasStore.getState().addNode('orchestrator')).toBeNull()
    expect(useCanvasStore.getState().nodes).toHaveLength(4)
  })

  it('removeNode drops the node and its edges', () => {
    const s = useCanvasStore.getState()
    s.loadDag(SEEDED_DAG, REGISTRY, 'manual')
    useCanvasStore.getState().removeNode('respond')
    const after = useCanvasStore.getState()
    expect(after.nodes.map((n) => n.id)).not.toContain('respond')
    expect(after.edges.some((e) => e.source === 'respond' || e.target === 'respond')).toBe(false)
  })

  it('undo/redo round-trips an add', () => {
    const s = useCanvasStore.getState()
    s.loadDag(SEEDED_DAG, REGISTRY, 'manual')
    const id = useCanvasStore.getState().addNode('prompt', { x: 500, y: 80 })
    expect(useCanvasStore.getState().nodes).toHaveLength(5)
    useCanvasStore.getState().undo()
    expect(useCanvasStore.getState().nodes).toHaveLength(4)
    expect(useCanvasStore.getState().nodes.map((n) => n.id)).not.toContain(id)
    useCanvasStore.getState().redo()
    expect(useCanvasStore.getState().nodes).toHaveLength(5)
    expect(useCanvasStore.getState().nodes.map((n) => n.id)).toContain(id)
  })

  it('markSaved clears the dirty flag', () => {
    const s = useCanvasStore.getState()
    s.loadDag(SEEDED_DAG, REGISTRY, 'manual')
    useCanvasStore.getState().addNode('prompt', { x: 500, y: 80 })
    expect(useCanvasStore.getState().dirty).toBe(true)
    useCanvasStore.getState().markSaved()
    expect(useCanvasStore.getState().dirty).toBe(false)
  })

  it('connectNodes refuses cycles, self-links, and the trigger as a target', () => {
    const s = useCanvasStore.getState()
    s.loadDag(SEEDED_DAG, REGISTRY, 'manual')
    expect(useCanvasStore.getState().connectNodes('summarize', 'classify')).toBe(false)
    expect(useCanvasStore.getState().connectNodes('classify', 'classify')).toBe(false)
    expect(useCanvasStore.getState().connectNodes('classify', 'trigger')).toBe(false)
    // A fresh legal edge is accepted.
    const id = useCanvasStore.getState().addNode('prompt', { x: 900, y: 80 })
    expect(useCanvasStore.getState().connectNodes('summarize', id!)).toBe(true)
  })

  it('toDag drops the trigger node and keeps positions', () => {
    const s = useCanvasStore.getState()
    s.loadDag(SEEDED_DAG, REGISTRY, 'manual')
    const dag = useCanvasStore.getState().toDag()
    expect(dag.nodes!.map((n) => n.id)).toEqual(['classify', 'respond', 'summarize'])
    for (const n of dag.nodes!) {
      expect(n.position).toBeDefined()
      expect(typeof n.position!.x).toBe('number')
    }
    expect(dag.edges).toHaveLength(3)
  })

  it('copy/paste clones the node under a new id', () => {
    const s = useCanvasStore.getState()
    s.loadDag(SEEDED_DAG, REGISTRY, 'manual')
    expect(useCanvasStore.getState().copiedNode).toBeNull()
    useCanvasStore.getState().copyNode('classify')
    expect(useCanvasStore.getState().copiedNode?.id).toBe('classify')
    useCanvasStore.getState().pasteNode()
    const nodes = useCanvasStore.getState().nodes
    expect(nodes).toHaveLength(5)
    const copy = nodes.find((n) => n.data.name === 'Classify ticket copy')
    expect(copy).toBeDefined()
    expect(copy!.id).not.toBe('classify')
    expect(copy!.data.config).toEqual({ agent_id: 'a1' })
    expect(useCanvasStore.getState().dirty).toBe(true)
  })

  it('paste with nothing copied is a no-op', () => {
    const s = useCanvasStore.getState()
    s.loadDag(SEEDED_DAG, REGISTRY, 'manual')
    useCanvasStore.getState().pasteNode()
    expect(useCanvasStore.getState().nodes).toHaveLength(4)
    expect(useCanvasStore.getState().dirty).toBe(false)
  })

  it('duplicateNode copies the node in place', () => {
    const s = useCanvasStore.getState()
    s.loadDag(SEEDED_DAG, REGISTRY, 'manual')
    useCanvasStore.getState().duplicateNode('respond')
    const nodes = useCanvasStore.getState().nodes
    expect(nodes).toHaveLength(5)
    expect(nodes.some((n) => n.data.name === 'Draft response copy')).toBe(true)
  })

  it('copy/paste never touches the trigger node', () => {
    const s = useCanvasStore.getState()
    s.loadDag(SEEDED_DAG, REGISTRY, 'manual')
    useCanvasStore.getState().copyNode('trigger')
    expect(useCanvasStore.getState().copiedNode).toBeNull()
    useCanvasStore.getState().duplicateNode('trigger')
    expect(useCanvasStore.getState().nodes).toHaveLength(4)
  })

  it('toDag keeps state_keys from loadDag through saves', () => {
    const s = useCanvasStore.getState()
    s.loadDag(
      { ...SEEDED_DAG, state_keys: [{ key: 'stage', type: 'string' }] },
      REGISTRY,
      'manual',
    )
    expect(useCanvasStore.getState().toDag().state_keys).toEqual([
      { key: 'stage', type: 'string' },
    ])
  })
})

describe('validateDagClient warnings (C8)', () => {
  it('warns on an undeclared state key, not on a declared one', () => {
    const dag: DagDefinition = {
      state_keys: [{ key: 'stage', type: 'string' }],
      nodes: [
        {
          id: 't1',
          type: 'transform',
          name: 'T',
          config: { fields: [{ key: 'seen', value: '{{state.stage}} and {{state.other}}' }] },
        },
      ],
      edges: [{ source: 'trigger', target: 't1' }],
    }
    const result = validateDagClient(dag, REGISTRY)
    expect(result.errors).toEqual([])
    expect(result.warnings).toEqual(["template references undeclared state key 'other'"])
  })

  it('does not warn for trigger, static or known node refs', () => {
    const dag: DagDefinition = {
      nodes: [
        {
          id: 't1',
          type: 'transform',
          name: 'T',
          config: {
            fields: [
              { key: 'a', value: '{{trigger.form.name}}' },
              { key: 'b', value: '{{static.counter}}' },
              { key: 'c', value: '{{t1.a}}' },
            ],
          },
        },
      ],
      edges: [{ source: 'trigger', target: 't1' }],
    }
    const result = validateDagClient(dag, REGISTRY)
    expect(result.warnings).toEqual([])
  })

  it('store surfaces warnings without blocking save', () => {
    const s = useCanvasStore.getState()
    s.loadDag(
      {
        nodes: [
          {
            id: 't1',
            type: 'transform',
            name: 'T',
            config: { fields: [{ key: 'seen', value: '{{state.other}}' }] },
          },
        ],
        edges: [{ source: 'trigger', target: 't1' }],
      },
      [...REGISTRY],
      'manual',
    )
    expect(useCanvasStore.getState().validationErrors).toEqual([])
    expect(useCanvasStore.getState().validationWarnings).toEqual([
      "template references undeclared state key 'other'",
    ])
  })
})
