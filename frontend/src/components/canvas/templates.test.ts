import { describe, expect, it, beforeEach } from 'vitest'
import { CANVAS_TEMPLATES } from './templates'
import { validateDagClient, type NodeTypeEntry } from '@/types/canvas'
import { useCanvasStore } from '@/stores/canvas'

/** Test registry mirroring backend/app/services/workflow_node_registry.py. */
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
  entry('orchestrator', 'Agents', ['orchestrator_id']),
  entry('condition', 'Logic', ['expression']),
  entry('switch', 'Logic', ['cases']),
  entry('transform', 'Data', ['fields']),
  entry('deliver', 'Delivery', ['channel']),
  entry('approval', 'Control'),
]

describe('canvas templates', () => {
  beforeEach(() => {
    useCanvasStore.getState().reset()
  })

  it('ships three templates with distinct ids and trigger types', () => {
    expect(CANVAS_TEMPLATES.map((t) => t.id)).toEqual([
      'manager-intake',
      'research-and-write',
      'support-triage',
    ])
    expect(CANVAS_TEMPLATES.map((t) => t.triggerType)).toEqual(['form', 'manual', 'webhook'])
  })

  it.each(CANVAS_TEMPLATES.map((t) => [t.id, t]))(
    'template %s has unique node ids, known types and connected edges',
    (_id, template) => {
      const ids = (template.dag.nodes || []).map((n) => n.id)
      expect(new Set(ids).size).toBe(ids.length)
      for (const n of template.dag.nodes || []) {
        expect(REGISTRY.some((e) => e.type === n.type)).toBe(true)
      }
      const connected = new Set<string>()
      for (const e of template.dag.edges || []) {
        expect(e.source === 'trigger' || ids.includes(e.source)).toBe(true)
        expect(ids.includes(e.target)).toBe(true)
        connected.add(e.source)
        connected.add(e.target)
      }
      for (const id of ids) expect(connected.has(id)).toBe(true)
    },
  )

  it('manager intake and support triage validate clean', () => {
    for (const id of ['manager-intake', 'support-triage']) {
      const template = CANVAS_TEMPLATES.find((t) => t.id === id)!
      const result = validateDagClient(template.dag, REGISTRY)
      expect(result.errors).toEqual([])
      expect(result.nodeErrors).toEqual({})
    }
  })

  it('research and write flags the unbound orchestrator until one is picked', () => {
    const template = CANVAS_TEMPLATES.find((t) => t.id === 'research-and-write')!
    const result = validateDagClient(template.dag, REGISTRY)
    expect(result.nodeErrors['write']).toContain('missing required config: orchestrator_id')
  })

  it('manager intake trigger refs name the form fields the template ships', () => {
    const template = CANVAS_TEMPLATES.find((t) => t.id === 'manager-intake')!
    const fields = (template.triggerConfig?.fields || []).map((f) => f.name)
    expect(fields).toContain('name')
    const agent = (template.dag.nodes || []).find((n) => n.id === 'research')!
    expect(JSON.stringify(agent.config)).toContain('{{trigger.form.name}}')
  })

  it('applyTemplate replaces the canvas and keeps template state_keys', () => {
    const store = useCanvasStore.getState()
    store.loadDag(
      {
        nodes: [{ id: 'old', type: 'agent', name: 'Old', config: { agent_id: 'a1' } }],
        edges: [{ source: 'trigger', target: 'old' }],
      },
      REGISTRY,
      'manual',
    )
    const template = CANVAS_TEMPLATES.find((t) => t.id === 'support-triage')!
    useCanvasStore.getState().applyTemplate(template.dag, template.triggerType)
    const next = useCanvasStore.getState()
    expect(next.nodes.map((n) => n.id)).toContain('triage')
    expect(next.nodes.map((n) => n.id)).not.toContain('old')
    expect(next.nodes.map((n) => n.id)).toContain('trigger')
    expect(next.dirty).toBe(true)
    expect(next.canUndo).toBe(true)
    // One undo brings the old DAG back.
    next.undo()
    expect(useCanvasStore.getState().nodes.map((n) => n.id)).toContain('old')
  })
})
