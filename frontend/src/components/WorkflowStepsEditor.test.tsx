import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import WorkflowStepsEditor, { dagToSteps, stepsToDag, type WorkflowStep } from './WorkflowStepsEditor'

vi.mock('@/services/api', () => ({
  default: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), delete: vi.fn() },
}))

import api from '@/services/api'

const queryClient = new QueryClient({
  defaultOptions: { queries: { retry: false } },
})

function renderEditor(steps: WorkflowStep[], onChange: (s: WorkflowStep[]) => void, wsId = 'ws-1') {
  return render(
    <QueryClientProvider client={queryClient}>
      <WorkflowStepsEditor steps={steps} onChange={onChange} wsId={wsId} />
    </QueryClientProvider>,
  )
}

beforeEach(() => {
  vi.clearAllMocks()
  queryClient.clear()
  ;(api.get as unknown as ReturnType<typeof vi.fn>).mockImplementation((url: string) => {
    if (url.endsWith('/agents/')) return Promise.resolve({ data: [{ id: 'agent-1', name: 'Research' }] })
    if (url.endsWith('/mcp-servers')) return Promise.resolve({ data: [{ id: 'srv-1', name: 'Fake Search', enabled: true, tools: [{ name: 'search' }] }] })
    if (url.endsWith('/prompts')) return Promise.resolve({ data: [{ id: 'prompt-1', name: 'Brief' }] })
    if (url.endsWith('/tools')) return Promise.resolve({ data: [{ id: 'tool-1', name: 'Calculator' }] })
    return Promise.resolve({ data: [] })
  })
})

describe('stepsToDag / dagToSteps', () => {
  it('builds a linear chain of nodes and edges', () => {
    const steps: WorkflowStep[] = [
      { id: 'step-1', type: 'agent', name: 'Research', config: '' },
      { id: 'step-2', type: 'tool', name: 'Slack', config: '{"channel": "#general"}' },
    ]
    const dag = stepsToDag(steps)
    expect(dag).toEqual({
      nodes: [
        { id: 'step-1', type: 'agent', name: 'Research' },
        { id: 'step-2', type: 'tool', name: 'Slack', config: { channel: '#general' } },
      ],
      edges: [{ source: 'step-1', target: 'step-2' }],
    })
    expect(dagToSteps(dag)).toEqual([
      { id: 'step-1', type: 'agent', name: 'Research', config: '' },
      { id: 'step-2', type: 'tool', name: 'Slack', config: '{\n  "channel": "#general"\n}' },
    ])
  })

  it('returns null for no named steps and an empty list for a missing DAG', () => {
    expect(stepsToDag([{ id: 'step-1', type: 'agent', name: '  ', config: '' }])).toBeNull()
    expect(dagToSteps(null)).toEqual([])
    expect(dagToSteps({ nodes: [] })).toEqual([])
  })

  it('binds a picked step by id in the node config, merging with JSON config', () => {
    const steps: WorkflowStep[] = [
      { id: 'step-1', type: 'agent', name: 'Research', config: '', refId: 'agent-1' },
      { id: 'step-2', type: 'tool', name: 'Calculator', config: '{"expression": "2+2"}', refId: 'tool-1' },
      { id: 'step-3', type: 'tool', name: 'search', config: '', refId: 'mcp:srv-1:search' },
      { id: 'step-4', type: 'prompt', name: 'Brief', config: '', refId: 'prompt-1' },
    ]
    const dag = stepsToDag(steps)
    expect(dag?.nodes).toEqual([
      { id: 'step-1', type: 'agent', name: 'Research', config: { agent_id: 'agent-1' } },
      { id: 'step-2', type: 'tool', name: 'Calculator', config: { expression: '2+2', tool_id: 'tool-1' } },
      { id: 'step-3', type: 'tool', name: 'search', config: { tool_id: 'mcp:srv-1:search' } },
      { id: 'step-4', type: 'prompt', name: 'Brief', config: { prompt_id: 'prompt-1' } },
    ])
  })

  it('reads the id binding back out of the config on load', () => {
    const dag = {
      nodes: [
        { id: 'step-1', type: 'tool', name: 'Calculator', config: { expression: '2+2', tool_id: 'tool-1' } },
        { id: 'step-2', type: 'agent', name: 'Research', config: { agent_id: 'agent-1' } },
      ],
    }
    expect(dagToSteps(dag)).toEqual([
      { id: 'step-1', type: 'tool', name: 'Calculator', config: '{\n  "expression": "2+2"\n}', refId: 'tool-1' },
      { id: 'step-2', type: 'agent', name: 'Research', config: '', refId: 'agent-1' },
    ])
  })

  it('round-trips retries and on-error policy through the node config', () => {
    const steps: WorkflowStep[] = [
      { id: 'step-1', type: 'tool', name: 'Flaky', config: '', retries: 2, onError: 'continue' },
      { id: 'step-2', type: 'tool', name: 'Plain', config: '', onError: 'continue_with_default' },
    ]
    const dag = stepsToDag(steps)
    expect(dag?.nodes).toEqual([
      {
        id: 'step-1', type: 'tool', name: 'Flaky',
        config: { retry: { max_attempts: 3 }, on_error: 'continue' },
      },
      {
        id: 'step-2', type: 'tool', name: 'Plain',
        config: { on_error: 'continue_with_default' },
      },
    ])
    expect(dagToSteps(dag)).toEqual([
      { id: 'step-1', type: 'tool', name: 'Flaky', config: '', retries: 2, onError: 'continue' },
      { id: 'step-2', type: 'tool', name: 'Plain', config: '', onError: 'continue_with_default' },
    ])
  })
})

describe('WorkflowStepsEditor', () => {
  it('adds, reorders and removes steps', () => {
    let steps: WorkflowStep[] = []
    const onChange = vi.fn((next: WorkflowStep[]) => { steps = next })
    const { rerender } = render(
      <QueryClientProvider client={queryClient}>
        <WorkflowStepsEditor steps={steps} onChange={onChange} />
      </QueryClientProvider>,
    )

    fireEvent.click(screen.getByRole('button', { name: /add step/i }))
    expect(onChange).toHaveBeenCalledWith([{ id: 'step-1', type: 'agent', name: '', config: '' }])

    steps = [{ id: 'step-1', type: 'agent', name: 'First', config: '' }, { id: 'step-2', type: 'tool', name: 'Second', config: '' }]
    rerender(
      <QueryClientProvider client={queryClient}>
        <WorkflowStepsEditor steps={steps} onChange={onChange} />
      </QueryClientProvider>,
    )
    fireEvent.click(screen.getAllByTitle('Move down')[0])
    expect(steps[0].name).toBe('Second')
    fireEvent.click(screen.getAllByTitle('Remove step')[1])
    expect(steps).toHaveLength(1)
  })

  it('picks a tool from the list instead of a typed name, including MCP tools', async () => {
    let steps: WorkflowStep[] = [{ id: 'step-1', type: 'tool', name: '', config: '' }]
    const onChange = vi.fn((next: WorkflowStep[]) => { steps = next })
    renderEditor(steps, onChange)

    await screen.findByRole('option', { name: 'Calculator' })
    await screen.findByRole('option', { name: 'search (Fake Search)' })

    fireEvent.change(screen.getByLabelText('Step 1 tool'), { target: { value: 'tool-1' } })
    expect(onChange).toHaveBeenCalledWith([
      { id: 'step-1', type: 'tool', name: 'Calculator', config: '', refId: 'tool-1' },
    ])

    fireEvent.change(screen.getByLabelText('Step 1 tool'), { target: { value: 'mcp:srv-1:search' } })
    expect(onChange).toHaveBeenCalledWith([
      { id: 'step-1', type: 'tool', name: 'search', config: '', refId: 'mcp:srv-1:search' },
    ])
  })

  it('keeps a legacy typed name as an option instead of dropping it', async () => {
    const steps: WorkflowStep[] = [{ id: 'step-1', type: 'tool', name: 'Old Tool', config: '' }]
    renderEditor(steps, vi.fn())
    await waitFor(() => {
      expect(screen.getByRole('option', { name: 'Old Tool (not found)' })).toBeInTheDocument()
    })
  })

  it('picks an agent and a prompt from their lists', async () => {
    let steps: WorkflowStep[] = [
      { id: 'step-1', type: 'agent', name: '', config: '' },
      { id: 'step-2', type: 'prompt', name: '', config: '' },
    ]
    const onChange = vi.fn((next: WorkflowStep[]) => { steps = next })
    renderEditor(steps, onChange)

    await screen.findByRole('option', { name: 'Research' })
    fireEvent.change(screen.getByLabelText('Step 1 agent'), { target: { value: 'agent-1' } })
    expect(onChange).toHaveBeenCalledWith([
      { id: 'step-1', type: 'agent', name: 'Research', config: '', refId: 'agent-1' },
      { id: 'step-2', type: 'prompt', name: '', config: '' },
    ])

    await screen.findByRole('option', { name: 'Brief' })
    fireEvent.change(screen.getByLabelText('Step 2 prompt'), { target: { value: 'prompt-1' } })
    expect(steps[1]).toEqual({ id: 'step-2', type: 'prompt', name: 'Brief', config: '', refId: 'prompt-1' })
  })
})
