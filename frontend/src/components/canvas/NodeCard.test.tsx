import { describe, expect, it } from 'vitest'
import { render, screen } from '@testing-library/react'
import { ReactFlow, ReactFlowProvider } from '@xyflow/react'
import { NodeCard, TriggerNode } from './NodeCard'
import { CanvasEdge } from './EdgeLabel'
import type { CanvasNode, CanvasNodeData, CanvasEdge as CanvasEdgeType } from '@/types/canvas'

function renderFlow(nodes: CanvasNode[], edges: CanvasEdgeType[] = []) {
  return render(
    <ReactFlowProvider>
      <div style={{ width: 1200, height: 600 }}>
        <ReactFlow
          nodes={nodes}
          edges={edges}
          nodeTypes={{ canvas: NodeCard, trigger: TriggerNode }}
          edgeTypes={{ canvas: CanvasEdge }}
          colorMode="dark"
          fitView
        />
      </div>
    </ReactFlowProvider>,
  )
}

function node(
  id: string,
  nodeType: string,
  name: string,
  config: Record<string, unknown> = {},
  errors: string[] = [],
  run?: { status: string; tokens?: number | null; cost?: number | null; error?: string | null; durationMs?: number | null },
  dataExtra: Partial<CanvasNodeData> = {},
): CanvasNode {
  return {
    id,
    type: 'canvas',
    position: { x: 100, y: 100 },
    data: {
      nodeType,
      group: nodeType === 'tool' ? 'Data' : nodeType === 'condition' ? 'Logic' : 'Agents',
      label: nodeType,
      name,
      config,
      errors,
      warnings: [],
      run,
      ...dataExtra,
    },
  }
}

function classTokens(el: HTMLElement): string[] {
  return el.className.split(/\s+/)
}

describe('NodeCard', () => {
  it('renders each available C2 node type with its name', () => {
    renderFlow([
      node('a1', 'agent', 'Research Analyst', { agent_id: 'a1' }),
      node('t1', 'team', 'Support Team', { team_id: 't1' }),
      node('tool1', 'tool', 'Slack', { tool_id: 'tool-1' }),
      node('p1', 'prompt', 'Brief', { prompt_id: 'p1' }),
      node('c1', 'condition', 'Is a manager?', { expression: { operator: 'equals', left: '{{a1.output.x}}', right: true } }),
      node('l1', 'loop', 'For each ticket', { items: '{{trigger.tickets}}', nodes: [{ id: 'x', type: 'agent' }] }),
      node('s1', 'sub_workflow', 'Weekly Digest', { workflow_id: 'w1' }),
      node('ap1', 'approval', 'Manager approval', { message: 'Approve?' }),
    ])
    for (const name of ['Research Analyst', 'Support Team', 'Slack', 'Brief', 'Is a manager?', 'For each ticket', 'Weekly Digest', 'Manager approval']) {
      // V-P1-1: the name renders once per node, inside the card header.
      // The old caption below the node repeated it.
      expect(screen.getAllByText(name)).toHaveLength(1)
    }
  })

  it('shows an error dot on a tool node missing tool_id', () => {
    renderFlow([node('tool1', 'tool', 'Slack', {}, ['missing required config: tool_id'])])
    expect(screen.getByTestId('node-error-tool1')).toBeInTheDocument()
    expect(screen.getByTestId('node-error-tool1')).toHaveTextContent('!')
  })

  it('shows the configured summary for a bound agent and unconfigured for an empty one', () => {
    renderFlow([
      node('a1', 'agent', 'Bound', { agent_id: 'a1' }),
      node('a2', 'agent', 'Empty', {}),
    ])
    // The status line reads "<label> · <summary>"; the title holds the
    // exact line shown.
    expect(screen.getByTitle('agent · agent bound')).toBeInTheDocument()
    expect(screen.getByTitle('agent · no agent bound')).toBeInTheDocument()
  })

  it('shows the bound agent name on the node instead of the bare summary', () => {
    renderFlow([
      node('a1', 'agent', 'Bound', { agent_id: 'a1' }, [], undefined, { boundName: 'Web Researcher' }),
      node('a2', 'agent', 'Unresolved', { agent_id: 'a2' }),
    ])
    expect(screen.getByTitle('agent · Web Researcher')).toBeInTheDocument()
    expect(screen.getByTitle('agent · Web Researcher')).toHaveTextContent('agent · Web Researcher')
    // No name resolved yet: the summary stays as the fallback.
    expect(screen.getByTitle('agent · agent bound')).toBeInTheDocument()
    expect(screen.queryByTitle('agent · a2')).not.toBeInTheDocument()
  })

  it('renders model, memory, and tools sub-node chips on an agent node', () => {
    renderFlow([
      node('a1', 'agent', 'Research Analyst', { agent_id: 'a1' }),
      node('a2', 'agent', 'Overridden', {
        agent_id: 'a2',
        model_override: { provider: 'anthropic', model: 'claude-sonnet-4-5' },
        memory: { mode: 'off' },
        tool_ids: [],
      }),
      node('t1', 'tool', 'Slack', { tool_id: 'tool-1' }),
    ])
    // Unset slots fall back to the agent row's values.
    expect(screen.getByTestId('subslot-model-a1')).toHaveTextContent('agent default')
    expect(screen.getByTestId('subslot-memory-a1')).toHaveTextContent('agent default')
    expect(screen.getByTestId('subslot-tools-a1')).toHaveTextContent('agent default')
    // Set slots show their values. The model pill shows the model
    // name in full (V-P2-2); the provider rides in the tooltip.
    expect(screen.getByTestId('subslot-model-a2')).toHaveTextContent('claude-sonnet-4-5')
    expect(screen.getByTestId('subslot-model-a2')).toHaveAttribute('title', 'anthropic / claude-sonnet-4-5')
    expect(screen.getByTestId('subslot-memory-a2')).toHaveTextContent('off')
    expect(screen.getByTestId('subslot-tools-a2')).toHaveTextContent('none')
    // Sub-slots are agent-only: a tool node has none.
    expect(screen.queryByTestId('subslots-t1')).not.toBeInTheDocument()
  })

  it('renders the trigger node with its lightning badge and no error', () => {
    renderFlow([
      {
        id: 'trigger',
        type: 'trigger',
        position: { x: 0, y: 100 },
        data: {
          nodeType: 'trigger',
          group: 'Trigger',
          label: 'Trigger',
          name: 'Manual trigger',
          config: {},
          errors: [],
          warnings: [],
          isTrigger: true,
          triggerType: 'manual',
        },
      },
      node('a1', 'agent', 'Research Analyst', { agent_id: 'a1' }),
    ])
    expect(screen.getByTestId('canvas-node-trigger')).toBeInTheDocument()
    expect(screen.getByText('Manual trigger')).toBeInTheDocument()
    // V-P2-4: one trigger line only. The old "manual trigger" line
    // inside the card and the floating "Trigger" caption below it are
    // gone.
    expect(screen.queryByText('manual trigger')).not.toBeInTheDocument()
    expect(screen.queryByText('Trigger')).not.toBeInTheDocument()
  })

  it('renders true/false labels on a condition node and its edges', () => {
    renderFlow(
      [
        node('a1', 'agent', 'Research Analyst', { agent_id: 'a1' }),
        node('c1', 'condition', 'Is a manager?', { expression: { operator: 'equals', left: '{{a1.output.x}}', right: true } }),
        node('t1', 'tool', 'Add to channel', { tool_id: 'tool-1' }),
        node('t2', 'tool', 'Update profile', { tool_id: 'tool-2' }),
      ],
      [
        { id: 'trigger:out->a1', source: 'trigger', target: 'a1', type: 'canvas', data: {} },
        { id: 'a1:out->c1', source: 'a1', target: 'c1', type: 'canvas', data: {} },
        { id: 'c1:true->t1', source: 'c1', target: 't1', sourceHandle: 'true', type: 'canvas', data: { label: 'true', condition: 'true' } },
        { id: 'c1:false->t2', source: 'c1', target: 't2', sourceHandle: 'false', type: 'canvas', data: { label: 'false', condition: 'false' } },
      ],
    )
    expect(screen.getByTestId('source-c1-true')).toBeInTheDocument()
    expect(screen.getByTestId('source-c1-false')).toBeInTheDocument()
    expect(screen.getAllByText('true').length).toBeGreaterThan(0)
    expect(screen.getAllByText('false').length).toBeGreaterThan(0)
  })

  it('renders one labelled output handle per switch case plus default', () => {
    renderFlow([
      node('s1', 'switch', 'Size switch', {
        cases: [
          { label: 'big', expression: { operator: 'equals', left: '{{input.size}}', right: 'big' } },
          { label: 'small', expression: { operator: 'equals', left: '{{input.size}}', right: 'small' } },
        ],
      }),
    ])
    expect(screen.getByTestId('source-s1-big')).toBeInTheDocument()
    expect(screen.getByTestId('source-s1-small')).toBeInTheDocument()
    expect(screen.getByTestId('source-s1-default')).toBeInTheDocument()
    expect(screen.getByTitle('switch · cases: big, small')).toBeInTheDocument()
  })

  it('shows the configured summary for each new C4 node type', () => {
    renderFlow([
      node('o1', 'orchestrator', 'Fusion Flow', { orchestrator_id: 'o1' }),
      node('m1', 'merge', 'Join branches', { mode: 'zip' }),
      node('t1', 'transform', 'Set fields', { fields: [{ key: 'greeting', value: 'hi' }] }),
      node('w1', 'wait', 'Pause', { seconds: 60 }),
      node('d1', 'deliver', 'Notify', { channel: 'slack', target: 'https://hooks.slack.com/x' }),
      node('g1', 'guardrail', 'Spend cap', { max_cost_usd: 0.5, max_tokens: 1000 }),
    ])
    expect(screen.getByTitle('orchestrator · orchestrator bound')).toBeInTheDocument()
    expect(screen.getByTitle('merge · mode: zip')).toBeInTheDocument()
    expect(screen.getByTitle('transform · sets greeting')).toBeInTheDocument()
    expect(screen.getByTitle('wait · wait 60s')).toBeInTheDocument()
    expect(screen.getByTitle('deliver · channel: slack')).toBeInTheDocument()
    expect(screen.getByTitle('guardrail · $0.5 cap, 1000 tokens')).toBeInTheDocument()
  })

  it('C7: shows tokens and cost on a completed node', () => {
    renderFlow([
      node('a1', 'agent', 'Research', { agent_id: 'a1' }, [], {
        status: 'completed',
        tokens: 120,
        cost: 0.0016,
      }),
    ])
    const runLine = screen.getByTestId('node-run-a1')
    expect(runLine).toHaveTextContent('completed')
    expect(runLine).toHaveTextContent('120 tok')
    expect(runLine).toHaveTextContent('$0.0016')
    expect(screen.getByTestId('canvas-node-a1')).toHaveAttribute('data-run-status', 'completed')
  })

  it('C7: shows the error on a failed node', () => {
    renderFlow([
      node('a1', 'agent', 'Research', { agent_id: 'a1' }, [], {
        status: 'failed',
        error: "Agent 'Research' not found in workspace",
      }),
    ])
    expect(screen.getByTestId('node-run-a1')).toHaveTextContent(
      "Failed: Agent 'Research' not found in workspace",
    )
    expect(screen.getByTestId('canvas-node-a1')).toHaveAttribute('data-run-status', 'failed')
  })

  it('C7: pulses the ring on a running node', () => {
    renderFlow([
      node('a1', 'agent', 'Research', { agent_id: 'a1' }, [], { status: 'running' }),
    ])
    expect(screen.getByTestId('node-run-a1')).toHaveTextContent('running')
    expect(screen.getByTestId('canvas-node-a1').className).toContain('animate-pulse')
  })

  it('C8: shows a duplicate button per node', () => {
    renderFlow([node('a1', 'agent', 'Research', { agent_id: 'a1' })])
    expect(screen.getByTestId('duplicate-a1')).toBeInTheDocument()
    expect(screen.getByTestId('duplicate-a1')).toHaveAttribute('aria-label', 'Duplicate Research')
    expect(screen.getByTestId('delete-a1')).toBeInTheDocument()
  })

  it('V-P2-1: disabled, unconfigured, and stale nodes each look different', () => {
    renderFlow([
      node('d1', 'tool', 'Disabled tool', { tool_id: 't1' }, [], undefined, { disabled: true }),
      node('u1', 'tool', 'Unset tool', {}),
      node('s1', 'tool', 'Stale tool', { tool_id: 't1' }, [], undefined, {
        warnings: ['disconnected (no incoming or outgoing edges)'],
      }),
      node('h1', 'tool', 'Healthy tool', { tool_id: 't1' }),
    ])
    expect(classTokens(screen.getByTestId('canvas-node-d1'))).toContain('border-dashed')
    expect(classTokens(screen.getByTestId('canvas-node-u1'))).toContain('opacity-60')
    expect(classTokens(screen.getByTestId('canvas-node-s1'))).toContain('border-l-amber-400')
    const healthy = classTokens(screen.getByTestId('canvas-node-h1'))
    expect(healthy).not.toContain('border-dashed')
    expect(healthy).not.toContain('opacity-60')
    expect(healthy).not.toContain('border-l-amber-400')
  })

  it('V-P0-2 / V-P1-3: switch labels stay inside the node and handles spread out', () => {
    renderFlow([
      node('s1', 'switch', 'Size switch', {
        cases: [
          { label: 'needs_manager_approval', expression: { operator: 'equals', left: '{{input.size}}', right: 'big' } },
          { label: 'small', expression: { operator: 'equals', left: '{{input.size}}', right: 'small' } },
          { label: 'medium', expression: { operator: 'equals', left: '{{input.size}}', right: 'medium' } },
        ],
      }),
    ])
    // 3 cases + default = 4 handles, card grows to 5 * 28px so the
    // handles sit 28px apart instead of touching on a 59px card.
    expect(screen.getByTestId('canvas-node-s1').style.minHeight).toBe('140px')
    const label = screen.getByTitle('needs_manager_approval')
    expect(classTokens(label)).toContain('truncate')
    expect(classTokens(label)).toContain('max-w-[40px]')
  })

  it('V-P2-9: node controls show on a selected node, not only on hover', () => {
    const selected = node('a1', 'agent', 'Research', { agent_id: 'a1' })
    renderFlow([{ ...selected, selected: true }, node('a2', 'agent', 'Other', { agent_id: 'a2' })])
    expect(classTokens(screen.getByTestId('duplicate-a1'))).toContain('opacity-100')
    expect(classTokens(screen.getByTestId('delete-a1'))).toContain('opacity-100')
    expect(classTokens(screen.getByTestId('add-after-a1'))).toContain('opacity-100')
    expect(classTokens(screen.getByTestId('duplicate-a2'))).not.toContain('opacity-100')
  })
})
