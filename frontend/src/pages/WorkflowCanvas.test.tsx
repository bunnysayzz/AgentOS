import { beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Link, MemoryRouter, Route, Routes } from 'react-router-dom'
import WorkflowCanvas from './WorkflowCanvas'
import ConfirmDialog from '@/components/ConfirmDialog'
import { useCanvasStore } from '@/stores/canvas'
import api, { getWorkflowNodeTypes } from '@/services/api'
import type { NodeTypeEntry } from '@/types/canvas'
import { AGENT_ROW_PITCH } from '@/types/canvas'
import type { WF } from './WorkflowDetail'

vi.mock('@/services/api', () => ({
  default: {
    get: vi.fn().mockResolvedValue({ data: [] }),
    post: vi.fn().mockResolvedValue({ data: {} }),
    patch: vi.fn().mockResolvedValue({ data: {} }),
    delete: vi.fn().mockResolvedValue({ data: {} }),
  },
  getWorkflowNodeTypes: vi.fn(),
}))

vi.mock('@/services/graphql', () => ({
  fetchCanvasExecution: vi.fn().mockResolvedValue(null),
  runCanvasSingleNode: vi.fn(),
}))

const apiPatch = vi.mocked(api.patch)

const agentEntry: NodeTypeEntry = {
  type: 'agent',
  group: 'Agents',
  label: 'Agent',
  handles: { in: 1, out: 1 },
  required_config: [],
  config_schema: { type: 'object', properties: {} },
  engine_runner: '_run_workflow_agent',
  available: true,
}

const toolEntry: NodeTypeEntry = {
  type: 'tool',
  group: 'Data',
  label: 'Tool',
  handles: { in: 1, out: 1 },
  required_config: ['tool_id'],
  config_schema: { type: 'object', properties: {} },
  engine_runner: '_run_workflow_tool',
  available: true,
}

async function renderCanvas(workflow: WF) {
  vi.mocked(getWorkflowNodeTypes).mockResolvedValue([agentEntry, toolEntry])
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={['/canvas']}>
        <ConfirmDialog />
        <Routes>
          <Route
            path="/canvas"
            element={
              <>
                <Link to="/other">Leave page</Link>
                <WorkflowCanvas wsId="ws-1" workflow={workflow} />
              </>
            }
          />
          <Route path="/other" element={<div>Other page</div>} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  )
  await waitFor(() => expect(screen.getByTestId('workflow-canvas')).toBeInTheDocument())
  await waitFor(() => expect(screen.getByTestId('canvas-node-trigger')).toBeInTheDocument())
}

function workflowWithDag(dag: WF['dag_definition'], triggerType = 'manual'): WF {
  return {
    id: 'wf-1',
    name: 'Triage',
    status: 'draft',
    trigger_type: triggerType,
    dag_definition: dag,
    created_at: '2026-12-07T00:00:00Z',
  }
}

beforeEach(() => {
  useCanvasStore.getState().reset()
  apiPatch.mockClear()
  vi.mocked(getWorkflowNodeTypes).mockReset()
})

describe('canvas visual fixes (V)', () => {
  it('V-P1-7: palette click-add cascades by a full row pitch instead of stacking', async () => {
    await renderCanvas(workflowWithDag({ nodes: [], edges: [] }))
    fireEvent.click(screen.getByTestId('palette-node-agent'))
    fireEvent.click(screen.getByTestId('palette-node-agent'))
    fireEvent.click(screen.getByTestId('palette-node-agent'))
    const added = useCanvasStore
      .getState()
      .nodes.filter((n) => n.id !== 'trigger')
    expect(added).toHaveLength(3)
    const ys = added.map((n) => n.position.y).sort((a, b) => a - b)
    expect(ys[1] - ys[0]).toBeGreaterThanOrEqual(AGENT_ROW_PITCH)
    expect(ys[2] - ys[1]).toBeGreaterThanOrEqual(AGENT_ROW_PITCH)
  })

  it('V-P2-11: the pick-a-node banner docks above the canvas, not over it', async () => {
    await renderCanvas(
      workflowWithDag({
        nodes: [{ id: 'a', type: 'agent', name: 'A', config: { agent_id: 'a1' } }],
        edges: [{ source: 'trigger', target: 'a' }],
      }),
    )
    fireEvent.click(screen.getByTestId('add-after-trigger'))
    const banner = await screen.findByTestId('canvas-pick-node-banner')
    expect(banner).toHaveTextContent('Pick a node from the palette')
    expect(banner.closest('.react-flow')).toBeNull()
  })

  // V-P2-8 has no unit test on purpose: the minimap renders no nodes
  // in jsdom (the pane measures 0x0), so there is nothing to assert a
  // fill on. The nodeColor prop itself is typechecked and the color
  // map mirrors GROUP_BORDER.
})

describe('canvas save with a disconnected node (W-P0-2)', () => {
  it('a disconnected node warns but does not block autosave', async () => {
    await renderCanvas(
      workflowWithDag({
        nodes: [
          { id: 'a', type: 'agent', name: 'A', config: { agent_id: 'a1' } },
          { id: 'd', type: 'agent', name: 'D', config: { agent_id: 'a1' } },
        ],
        edges: [{ source: 'trigger', target: 'a' }],
      }),
    )
    await waitFor(() =>
      expect(useCanvasStore.getState().validationErrors).toEqual([]),
    )
    expect(useCanvasStore.getState().validationWarnings).toContain(
      "Node 'D': disconnected (no incoming or outgoing edges)",
    )
    // Amber warning dot on the node, no red error dot.
    expect(screen.getByTestId('node-warning-d')).toBeInTheDocument()
    expect(screen.queryByTestId('node-error-d')).not.toBeInTheDocument()
    // Make an edit so the canvas is dirty: autosave must fire (there
    // is no Save button any more) and the Saved indicator must show.
    act(() => {
      useCanvasStore.getState().updateNode('d', { name: 'D renamed' })
    })
    await waitFor(() => expect(apiPatch).toHaveBeenCalled(), { timeout: 6000 })
    await waitFor(() =>
      expect(screen.getByText('Saved', { exact: true })).toBeInTheDocument(),
    )
    expect(screen.queryByTestId('canvas-save')).not.toBeInTheDocument()
  })

  it('autosave fires 2s after a change with a disconnected node present', async () => {
    await renderCanvas(
      workflowWithDag({
        nodes: [
          { id: 'a', type: 'agent', name: 'A', config: { agent_id: 'a1' } },
          { id: 'd', type: 'agent', name: 'D', config: { agent_id: 'a1' } },
        ],
        edges: [{ source: 'trigger', target: 'a' }],
      }),
    )
    await waitFor(() =>
      expect(screen.getByTestId('canvas-node-d')).toBeInTheDocument(),
    )
    act(() => {
      useCanvasStore.getState().updateNode('d', { name: 'D renamed' })
    })
    await waitFor(() => expect(apiPatch).toHaveBeenCalled(), { timeout: 6000 })
    const body = apiPatch.mock.calls[0][1] as {
      dag_definition: { nodes: { id: string; name?: string }[] }
    }
    expect(body.dag_definition.nodes.map((n) => n.id)).toContain('d')
    await waitFor(() =>
      expect(screen.getByText('Saved', { exact: true })).toBeInTheDocument(),
    )
  })

  it('leaving with unsaved changes triggers the guard, and not once saved', async () => {
    await renderCanvas(
      workflowWithDag({
        nodes: [{ id: 'a', type: 'agent', name: 'A', config: { agent_id: 'a1' } }],
        edges: [{ source: 'trigger', target: 'a' }],
      }),
    )
    await waitFor(() =>
      expect(screen.getByTestId('canvas-node-a')).toBeInTheDocument(),
    )
    // Clean canvas: no guard.
    expect(
      window.dispatchEvent(new Event('beforeunload', { cancelable: true })),
    ).toBe(true)
    act(() => {
      useCanvasStore.getState().updateNode('a', { name: 'A renamed' })
    })
    await waitFor(() => expect(useCanvasStore.getState().dirty).toBe(true))
    // Dirty canvas: the guard fires.
    expect(
      window.dispatchEvent(new Event('beforeunload', { cancelable: true })),
    ).toBe(false)
    // Saving clears the guard again.
    await waitFor(() => expect(apiPatch).toHaveBeenCalled(), { timeout: 6000 })
    await waitFor(() => expect(useCanvasStore.getState().dirty).toBe(false))
    expect(
      window.dispatchEvent(new Event('beforeunload', { cancelable: true })),
    ).toBe(true)
  })

  it('in-app navigation is blocked while dirty until confirmed', async () => {
    await renderCanvas(
      workflowWithDag({
        nodes: [{ id: 'a', type: 'agent', name: 'A', config: { agent_id: 'a1' } }],
        edges: [{ source: 'trigger', target: 'a' }],
      }),
    )
    await waitFor(() =>
      expect(screen.getByTestId('canvas-node-a')).toBeInTheDocument(),
    )
    act(() => {
      useCanvasStore.getState().updateNode('a', { name: 'A renamed' })
    })
    await waitFor(() => expect(useCanvasStore.getState().dirty).toBe(true))
    fireEvent.click(screen.getByRole('link', { name: 'Leave page' }))
    await waitFor(() =>
      expect(screen.getByText('Leave without saving?')).toBeInTheDocument(),
    )
    // Staying keeps the canvas mounted.
    fireEvent.click(screen.getByRole('button', { name: 'Stay' }))
    expect(screen.getByTestId('workflow-canvas')).toBeInTheDocument()
    expect(screen.queryByText('Other page')).not.toBeInTheDocument()
    // Leaving anyway navigates away.
    fireEvent.click(screen.getByRole('link', { name: 'Leave page' }))
    await waitFor(() =>
      expect(screen.getByText('Leave without saving?')).toBeInTheDocument(),
    )
    fireEvent.click(screen.getByRole('button', { name: 'Leave anyway' }))
    await waitFor(() =>
      expect(screen.getByText('Other page')).toBeInTheDocument(),
    )
    expect(screen.queryByTestId('workflow-canvas')).not.toBeInTheDocument()
  })

  it('a hard error shows a dismissible autosave-paused notice and blocks autosave', async () => {
    await renderCanvas(
      workflowWithDag({
        nodes: [{ id: 't', type: 'tool', name: 'Slack', config: {} }],
        edges: [{ source: 'trigger', target: 't' }],
      }),
    )
    await waitFor(() =>
      expect(useCanvasStore.getState().validationErrors.length).toBeGreaterThan(0),
    )
    act(() => {
      useCanvasStore.getState().updateNode('t', { name: 'Slack renamed' })
    })
    await waitFor(() =>
      expect(screen.getByTestId('autosave-paused-notice')).toBeInTheDocument(),
    )
    expect(screen.getByTestId('autosave-paused-notice')).toHaveTextContent(
      'Autosave is paused',
    )
    expect(screen.queryByTestId('canvas-save')).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Dismiss' }))
    expect(screen.queryByTestId('autosave-paused-notice')).not.toBeInTheDocument()
    // No autosave while the hard error stands.
    await new Promise((r) => setTimeout(r, 2600))
    expect(apiPatch).not.toHaveBeenCalled()
  })
})
