import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { ReactFlow, ReactFlowProvider } from '@xyflow/react'
import { NodeCard } from './NodeCard'
import NodeInspector from './NodeInspector'
import { normalizeSwitchCases } from '@/utils/switchCases'
import { useCanvasStore } from '@/stores/canvas'
import type { CanvasNode, NodeTypeEntry } from '@/types/canvas'

vi.mock('@/services/api', () => ({
  default: { get: vi.fn().mockResolvedValue({ data: [] }), post: vi.fn(), patch: vi.fn(), delete: vi.fn() },
}))

const switchEntry: NodeTypeEntry = {
  type: 'switch',
  group: 'Logic',
  label: 'Switch',
  handles: { in: 1, out: null, out_labels: ['case', 'default'] },
  required_config: ['cases'],
  config_schema: {
    type: 'object',
    properties: {
      cases: {
        type: 'array',
        items: { type: 'object', properties: { label: { type: 'string' }, expression: {} } },
      },
      default: { type: 'string' },
    },
    required: ['cases'],
  },
  engine_runner: '_run_workflow_switch',
  available: true,
}

const agentEntry: NodeTypeEntry = {
  type: 'agent',
  group: 'Agents',
  label: 'Agent',
  handles: { in: 1, out: 1 },
  required_config: ['agent_id'],
  config_schema: { type: 'object', properties: { agent_id: { type: 'string' } } },
  engine_runner: null,
  available: true,
}

function seedSwitch(cases: unknown) {
  useCanvasStore.getState().reset()
  useCanvasStore.getState().loadDag(
    {
      nodes: [
        { id: 'sw1', type: 'switch', name: 'Switch', config: { cases } },
        { id: 'a1', type: 'agent', name: 'Review Agent', config: { agent_id: 'agent-1' } },
      ],
      edges: [],
    },
    [switchEntry, agentEntry],
  )
  useCanvasStore.getState().selectNode('sw1')
}

function renderInspector() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <NodeInspector
          wsId="ws-1"
          nodeTypes={[switchEntry, agentEntry]}
          workflow={{ id: 'wf-1', name: 'Triage', status: 'draft', trigger_type: 'manual' }}
        />
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

function switchNode(cases: unknown): CanvasNode {
  return {
    id: 'sw1',
    type: 'canvas',
    position: { x: 100, y: 100 },
    data: {
      nodeType: 'switch',
      group: 'Logic',
      label: 'switch',
      name: 'Switch',
      config: { cases },
      errors: [],
      warnings: [],
    },
  }
}

describe('W-P0-1 repro', () => {
  beforeEach(() => {
    useCanvasStore.getState().reset()
  })

  it('(b) NodeCard renders a switch node whose cases is a JSON object', () => {
    render(
      <ReactFlowProvider>
        <div style={{ width: 1200, height: 600 }}>
          <ReactFlow
            nodes={[switchNode({})]}
            edges={[]}
            nodeTypes={{ canvas: NodeCard }}
            colorMode="dark"
            fitView
          />
        </div>
      </ReactFlowProvider>,
    )
    expect(screen.getByTestId('canvas-node-sw1')).toBeInTheDocument()
  })

  it('(b) NodeCard renders a switch node whose cases is a label map', () => {
    render(
      <ReactFlowProvider>
        <div style={{ width: 1200, height: 600 }}>
          <ReactFlow
            nodes={[switchNode({ approved: 'x', rejected: 'y' })]}
            edges={[]}
            nodeTypes={{ canvas: NodeCard }}
            colorMode="dark"
            fitView
          />
        </div>
      </ReactFlowProvider>,
    )
    expect(screen.getByTestId('canvas-node-sw1')).toBeInTheDocument()
    expect(screen.getByTestId('source-sw1-approved')).toBeInTheDocument()
    expect(screen.getByTestId('source-sw1-rejected')).toBeInTheDocument()
    expect(screen.getByTestId('source-sw1-default')).toBeInTheDocument()
  })

  it('(a) clicking How this works and back does not crash the inspector', async () => {
    const user = userEvent.setup()
    seedSwitch([{ label: 'approved', expression: 'x' }])
    renderInspector()
    expect(screen.getByTestId('inspector-field-cases')).toBeInTheDocument()
    await user.click(screen.getByTestId('inspector-help-tab'))
    expect(screen.getByTestId('canvas-help')).toBeInTheDocument()
    await user.click(screen.getByRole('tab', { name: 'Inspector' }))
    expect(screen.getByTestId('inspector-field-cases')).toBeInTheDocument()
    // Canvas state survived the round trip: agent binding still there.
    expect(useCanvasStore.getState().nodes.find((n) => n.id === 'a1')?.data.config).toEqual({
      agent_id: 'agent-1',
    })
  })

  it('(b) typing a JSON object into Switch Cases does not crash', () => {
    seedSwitch([])
    renderInspector()
    const field = screen.getByTestId('inspector-field-cases')
    // The placeholder shows the array form that actually works, not "{}".
    expect(field).toHaveAttribute('placeholder', '[{"label": "approved", "expression": "..."}]')
    fireEvent.change(field, { target: { value: '{"approved": "{{trigger.x}}"}' } })
    expect(screen.getByTestId('inspector-field-cases')).toBeInTheDocument()
    expect(useCanvasStore.getState().nodes.find((n) => n.id === 'sw1')?.data.config?.cases).toEqual([
      { label: 'approved', expression: '{{trigger.x}}' },
    ])
    // The agent binding on the other node survived the edit.
    expect(useCanvasStore.getState().nodes.find((n) => n.id === 'a1')?.data.config).toEqual({
      agent_id: 'agent-1',
    })
  })

  it('(b) typing a JSON array into Switch Cases still works', () => {
    seedSwitch([])
    renderInspector()
    const field = screen.getByTestId('inspector-field-cases')
    fireEvent.change(field, { target: { value: '[{"label": "approved", "expression": "x"}]' } })
    expect(useCanvasStore.getState().nodes.find((n) => n.id === 'sw1')?.data.config?.cases).toEqual([
      { label: 'approved', expression: 'x' },
    ])
  })

  it('(b) typing a bare {} into Switch Cases does not crash', () => {
    seedSwitch([{ label: 'approved', expression: 'x' }])
    renderInspector()
    const field = screen.getByTestId('inspector-field-cases')
    fireEvent.change(field, { target: { value: '{}' } })
    expect(screen.getByTestId('inspector-field-cases')).toBeInTheDocument()
    expect(useCanvasStore.getState().nodes.find((n) => n.id === 'sw1')?.data.config?.cases).toEqual([])
  })
})

describe('normalizeSwitchCases', () => {
  it('passes an array through, mapping condition to expression', () => {
    expect(
      normalizeSwitchCases([
        { label: 'a', condition: 'x' },
        { label: 'b', expression: 'y' },
        'junk',
        { label: '' },
      ]),
    ).toEqual([
      { label: 'a', condition: 'x', expression: 'x' },
      { label: 'b', expression: 'y' },
    ])
  })

  it('wraps a single case object and converts a label map', () => {
    expect(normalizeSwitchCases({ label: 'a', expression: 'x' })).toEqual([{ label: 'a', expression: 'x' }])
    expect(normalizeSwitchCases({ approved: 'x', rejected: 'y' })).toEqual([
      { label: 'approved', expression: 'x' },
      { label: 'rejected', expression: 'y' },
    ])
  })

  it('returns [] for an empty object and for non-objects', () => {
    expect(normalizeSwitchCases({})).toEqual([])
    expect(normalizeSwitchCases('nope')).toEqual([])
    expect(normalizeSwitchCases(undefined)).toEqual([])
  })
})
