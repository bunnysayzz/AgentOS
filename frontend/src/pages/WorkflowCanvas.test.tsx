import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Link, MemoryRouter, Route, Routes } from 'react-router-dom'
import WorkflowCanvas, { afterLayoutSettles } from './WorkflowCanvas'
import ConfirmDialog from '@/components/ConfirmDialog'
import { useCanvasStore } from '@/stores/canvas'
import { useAuthStore } from '@/stores/authStore'
import { useToastStore } from '@/stores/toastStore'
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
  // Canvas editing tests run as a signed-in owner. Guests get the
  // read-only demo canvas, covered by the guest label test below.
  useAuthStore.setState({
    isAuthenticated: true,
    user: { id: 'u1', email: 'a@b.c', name: 'A', isSuperuser: true } as never,
  })
  useCanvasStore.getState().reset()
  useToastStore.getState().clearToasts()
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

  it('palette labels stay readable, minimap is small, save trigger is 36px', async () => {
    await renderCanvas(workflowWithDag({ nodes: [], edges: [] }))
    const container = document.body
    // No icon rail: the label is rendered and never hidden by a
    // narrow-width class, and the button is a full 44px row.
    const paletteButton = screen.getByTestId('palette-node-agent')
    expect(paletteButton).toHaveTextContent('Agent')
    expect(paletteButton.className).toContain('min-h-11')
    expect(paletteButton.innerHTML).not.toContain('1400px')
    expect(paletteButton.innerHTML).not.toContain('truncate')
    // Minimap carries the clean small styling hook.
    const minimap = container.querySelector('.react-flow__minimap')
    expect(minimap?.className).toContain('canvas-minimap')
    // Save trigger is a normal 36px button, not a full width pill.
    const save = screen.getByTestId('trigger-save')
    expect(save.className).toContain('h-9')
    expect(save.className).not.toContain('w-full')
    // Inspector panel is solid, not translucent pale.
    expect(container.innerHTML).not.toContain('bg-surface-900/50')
  })

  // V-P2-8 has no unit test on purpose: the minimap renders no nodes
  // in jsdom (the pane measures 0x0), so there is nothing to assert a
  // fill on. The nodeColor prop itself is typechecked and the color
  // map mirrors GROUP_BORDER.
})

describe('launch canvas fixes (17-21)', () => {
  const singleAgentDag = () => ({
    nodes: [{ id: 'a', type: 'agent', name: 'A', config: { agent_id: 'a1' } }],
    edges: [{ source: 'trigger', target: 'a' }],
  })

  it('17: the node card shows the bound agent name', async () => {
    vi.mocked(api.get).mockImplementation((url: string) =>
      Promise.resolve({
        data: url.includes('/agents/') ? [{ id: 'a1', name: 'Web Researcher' }] : [],
      }),
    )
    try {
      await renderCanvas(workflowWithDag(singleAgentDag()))
      await waitFor(() =>
        expect(screen.getByTitle('Agent · Web Researcher')).toBeInTheDocument(),
      )
    } finally {
      vi.mocked(api.get).mockReset()
      vi.mocked(api.get).mockResolvedValue({ data: [] })
    }
  })

  it('19: the + stub creates the next node connected to its source', async () => {
    await renderCanvas(workflowWithDag(singleAgentDag()))
    fireEvent.click(screen.getByTestId('add-after-a'))
    expect(await screen.findByTestId('canvas-pick-node-banner')).toBeInTheDocument()
    fireEvent.click(screen.getByTestId('palette-node-agent'))
    const state = useCanvasStore.getState()
    const added = state.nodes.filter((n) => n.id !== 'trigger' && n.id !== 'a')
    expect(added).toHaveLength(1)
    expect(state.edges.some((e) => e.source === 'a' && e.target === added[0].id)).toBe(true)
    expect(state.pendingConnectionFrom).toBeNull()
  })

  it('18: the inspector offers Add node after, which arms the connect pick', async () => {
    await renderCanvas(workflowWithDag(singleAgentDag()))
    act(() => {
      useCanvasStore.getState().selectNode('a')
    })
    fireEvent.click(await screen.findByTestId('inspector-add-after'))
    expect(useCanvasStore.getState().pendingConnectionFrom).toBe('a')
    expect(await screen.findByTestId('canvas-pick-node-banner')).toBeInTheDocument()
  })

  it('21: arrow keys nudge the selected node', async () => {
    await renderCanvas(workflowWithDag(singleAgentDag()))
    const before = useCanvasStore.getState().nodes.find((n) => n.id === 'a')!.position
    act(() => {
      useCanvasStore.getState().selectNode('a')
    })
    fireEvent.keyDown(window, { key: 'ArrowRight' })
    const moved = useCanvasStore.getState().nodes.find((n) => n.id === 'a')!.position
    expect(moved.x).toBe(before.x + 10)
    expect(moved.y).toBe(before.y)
    fireEvent.keyDown(window, { key: 'ArrowUp', shiftKey: true })
    expect(useCanvasStore.getState().nodes.find((n) => n.id === 'a')!.position.y).toBe(before.y - 1)
    // No selection: arrow keys move nothing and do not throw.
    act(() => {
      useCanvasStore.getState().selectNode(null)
    })
    fireEvent.keyDown(window, { key: 'ArrowLeft' })
    expect(useCanvasStore.getState().nodes.find((n) => n.id === 'a')!.position.x).toBe(before.x + 10)
  })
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

describe('canvas B5 fixes (uitest-b5)', () => {
  beforeEach(() => {
    vi.mocked(api.get).mockReset()
    vi.mocked(api.get).mockResolvedValue({ data: [] })
  })
  afterEach(() => {
    vi.mocked(api.get).mockReset()
    vi.mocked(api.get).mockResolvedValue({ data: [] })
  })

  const wfAtVersion = (dag: WF['dag_definition'], version: number): WF => ({
    ...workflowWithDag(dag),
    version,
  })
  const singleAgentDag = () => ({
    nodes: [{ id: 'a', type: 'agent', name: 'A', config: { agent_id: 'a1' } }],
    edges: [{ source: 'trigger', target: 'a' }],
  })
  const conflict409 = () => ({
    response: {
      status: 409,
      data: { detail: 'Workflow was updated by someone else (now version 13, your edit was based on version 12).' },
    },
  })

  it('afterLayoutSettles runs the callback after two frames, and cancel stops it', () => {
    const frames: FrameRequestCallback[] = []
    const rafSpy = vi.spyOn(window, 'requestAnimationFrame').mockImplementation((cb) => {
      frames.push(cb)
      return frames.length
    })
    const cancelSpy = vi.spyOn(window, 'cancelAnimationFrame').mockImplementation(() => {})
    try {
      const cb = vi.fn()
      afterLayoutSettles(cb)
      expect(cb).not.toHaveBeenCalled()
      frames[0](0)
      expect(cb).not.toHaveBeenCalled()
      frames[1](0)
      expect(cb).toHaveBeenCalledTimes(1)
      const cb2 = vi.fn()
      const cancel2 = afterLayoutSettles(cb2)
      cancel2()
      frames[2](0)
      expect(cb2).not.toHaveBeenCalled()
    } finally {
      rafSpy.mockRestore()
      cancelSpy.mockRestore()
    }
  })

  it('B5-3: no empty-state flash before the workflow DAG has loaded', async () => {
    let resolveRegistry!: (entries: NodeTypeEntry[]) => void
    vi.mocked(getWorkflowNodeTypes).mockImplementation(
      () => new Promise((resolve) => { resolveRegistry = resolve }),
    )
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={['/canvas']}>
          <Routes>
            <Route
              path="/canvas"
              element={<WorkflowCanvas wsId="ws-1" workflow={workflowWithDag({ nodes: [], edges: [] })} />}
            />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    )
    await waitFor(() => expect(screen.getByTestId('workflow-canvas')).toBeInTheDocument())
    // Registry still pending: the DAG has not loaded, so no empty state.
    expect(screen.queryByText('This workflow is empty.')).not.toBeInTheDocument()
    await act(async () => {
      resolveRegistry([agentEntry, toolEntry])
    })
    await waitFor(() => expect(screen.getByTestId('canvas-node-trigger')).toBeInTheDocument())
    // Now the DAG is loaded and genuinely empty: the hint shows.
    expect(screen.getByText('This workflow is empty.')).toBeInTheDocument()
  })

  it('B5-1a: a 409 whose server DAG equals the attempted save is our own save, not a conflict', async () => {
    const dag = singleAgentDag()
    await renderCanvas(wfAtVersion(dag, 12))
    await waitFor(() => expect(screen.getByTestId('canvas-node-a')).toBeInTheDocument())
    apiPatch.mockRejectedValueOnce(conflict409())
    vi.mocked(api.get).mockImplementation((url: string) => {
      if (url === '/workspaces/ws-1/workflows/wf-1') {
        const attempted = (apiPatch.mock.calls[0]?.[1] as { dag_definition: unknown } | undefined)
          ?.dag_definition
        return Promise.resolve({ data: { ...wfAtVersion(dag, 13), dag_definition: attempted } })
      }
      return Promise.resolve({ data: [] })
    })
    act(() => {
      useCanvasStore.getState().updateNode('a', { name: 'A renamed' })
    })
    await waitFor(() => expect(apiPatch).toHaveBeenCalled(), { timeout: 6000 })
    expect((apiPatch.mock.calls[0][1] as { expected_version: number }).expected_version).toBe(12)
    await waitFor(() => expect(screen.getByText('Saved', { exact: true })).toBeInTheDocument(), {
      timeout: 6000,
    })
    expect(
      useToastStore.getState().toasts.filter((t) => t.title === 'Canvas changed elsewhere'),
    ).toEqual([])
    // The reconciled version is adopted: the next save is based on 13.
    act(() => {
      useCanvasStore.getState().updateNode('a', { name: 'A renamed again' })
    })
    await waitFor(() => expect(apiPatch).toHaveBeenCalledTimes(2), { timeout: 6000 })
    expect((apiPatch.mock.calls[1][1] as { expected_version: number }).expected_version).toBe(13)
  }, 15000)

  it('B5-1b: a 409 with a different server DAG is a real conflict, and the next save uses the new version', async () => {
    const dag = singleAgentDag()
    await renderCanvas(wfAtVersion(dag, 12))
    await waitFor(() => expect(screen.getByTestId('canvas-node-a')).toBeInTheDocument())
    apiPatch.mockRejectedValueOnce(conflict409())
    vi.mocked(api.get).mockImplementation((url: string) => {
      if (url === '/workspaces/ws-1/workflows/wf-1') {
        const attempted = (apiPatch.mock.calls[0]?.[1] as
          | { dag_definition: { nodes?: unknown[]; edges?: unknown[] } }
          | undefined)?.dag_definition
        const serverDag = {
          ...(attempted ?? {}),
          nodes: [
            ...((attempted?.nodes as unknown[]) ?? []),
            { id: 'x', type: 'agent', name: 'X', position: { x: 900, y: 80 }, config: { agent_id: 'a1' } },
          ],
        }
        return Promise.resolve({ data: { ...wfAtVersion(dag, 13), dag_definition: serverDag } })
      }
      return Promise.resolve({ data: [] })
    })
    act(() => {
      useCanvasStore.getState().updateNode('a', { name: 'A renamed' })
    })
    await waitFor(() => expect(apiPatch).toHaveBeenCalled(), { timeout: 6000 })
    await waitFor(
      () =>
        expect(
          useToastStore.getState().toasts.some((t) => t.title === 'Canvas changed elsewhere'),
        ).toBe(true),
      { timeout: 6000 },
    )
    expect(screen.getByText(/Unsaved changes/)).toBeInTheDocument()
    // The version is adopted even for a real conflict, so the next
    // save does not 409 again on the stale version.
    act(() => {
      useCanvasStore.getState().updateNode('a', { name: 'A renamed again' })
    })
    await waitFor(() => expect(apiPatch).toHaveBeenCalledTimes(2), { timeout: 6000 })
    expect((apiPatch.mock.calls[1][1] as { expected_version: number }).expected_version).toBe(13)
  }, 15000)

  it('B5-1c: an edit made while a save is in flight is saved next, with the fresh version', async () => {
    const dag = singleAgentDag()
    await renderCanvas(wfAtVersion(dag, 12))
    await waitFor(() => expect(screen.getByTestId('canvas-node-a')).toBeInTheDocument())
    let resolvePatch1!: (v: { data: { version: number } }) => void
    apiPatch.mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          resolvePatch1 = resolve
        }),
    )
    act(() => {
      useCanvasStore.getState().updateNode('a', { name: 'A one' })
    })
    await waitFor(() => expect(apiPatch).toHaveBeenCalledTimes(1), { timeout: 6000 })
    // A second edit lands while the first save is still in flight.
    act(() => {
      useCanvasStore.getState().updateNode('a', { name: 'A two' })
    })
    // The re-armed timer fires while the first save is in flight: the
    // single-flight guard holds, so no duplicate PATCH goes out.
    await new Promise((r) => setTimeout(r, 2600))
    expect(apiPatch).toHaveBeenCalledTimes(1)
    await act(async () => {
      resolvePatch1({ data: { version: 13 } })
    })
    // The first save only vouched for its own DAG, so the canvas is
    // still dirty and the retry tick sends the second edit next.
    await waitFor(() => expect(apiPatch).toHaveBeenCalledTimes(2), { timeout: 6000 })
    expect((apiPatch.mock.calls[1][1] as { expected_version: number }).expected_version).toBe(13)
    const sentDag = (apiPatch.mock.calls[1][1] as { dag_definition: { nodes: { name?: string }[] } })
      .dag_definition
    expect(sentDag.nodes.map((n) => n.name)).toContain('A two')
    await waitFor(() => expect(screen.getByText('Saved', { exact: true })).toBeInTheDocument())
  }, 15000)
})
