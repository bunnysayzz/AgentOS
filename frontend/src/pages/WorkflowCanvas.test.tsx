import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Link, MemoryRouter, Route, Routes } from 'react-router-dom'
import WorkflowCanvas, { afterLayoutSettles, allNodesMeasured, CANVAS_MIN_ZOOM, canvasFitPadding, canvasRunErrorMessage, fitZoomForBounds, paletteAddPosition } from './WorkflowCanvas'
import { jsonFieldPlaceholder } from '@/components/canvas/NodeInspector'
import { workflowRunErrorMessage } from './WorkflowDetail'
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
    put: vi.fn().mockResolvedValue({
      data: { has_draft: true, draft: { fields: {} }, live: {}, changes: [], live_version: 1, stale_base: false },
    }),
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
const apiPut = vi.mocked(api.put)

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
  apiPut.mockClear()
  vi.mocked(api.post).mockClear()
  vi.mocked(api.delete).mockClear()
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
    // Minimap is collapsed by default so it never covers a node
    // (#462); the toggle opens it with the clean small styling.
    expect(container.querySelector('.react-flow__minimap')).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: 'Minimap' }))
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
    await waitFor(() => expect(apiPut).toHaveBeenCalled(), { timeout: 6000 })
    await waitFor(() =>
      expect(screen.getByText('Draft saved, not published', { exact: true })).toBeInTheDocument(),
    )
    // The live workflow is never PATCHed by a canvas edit.
    expect(apiPatch).not.toHaveBeenCalled()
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
    await waitFor(() => expect(apiPut).toHaveBeenCalled(), { timeout: 6000 })
    expect(apiPut.mock.calls[0][0]).toBe('/workspaces/ws-1/workflows/wf-1/draft')
    const body = apiPut.mock.calls[0][1] as {
      merge: boolean
      fields: { dag_definition: { nodes: { id: string; name?: string }[] } }
    }
    expect(body.merge).toBe(true)
    expect(body.fields.dag_definition.nodes.map((n) => n.id)).toContain('d')
    await waitFor(() =>
      expect(screen.getByText('Draft saved, not published', { exact: true })).toBeInTheDocument(),
    )
    // The live workflow is never PATCHed by a canvas edit.
    expect(apiPatch).not.toHaveBeenCalled()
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
    // Saving the draft clears the guard again.
    await waitFor(() => expect(apiPut).toHaveBeenCalled(), { timeout: 6000 })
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
    expect(apiPut).not.toHaveBeenCalled()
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

  it('an edit made while a draft save is in flight is saved next', async () => {
    const dag = singleAgentDag()
    await renderCanvas(wfAtVersion(dag, 12))
    await waitFor(() => expect(screen.getByTestId('canvas-node-a')).toBeInTheDocument())
    let resolvePut1!: (v: { data: unknown }) => void
    apiPut.mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          resolvePut1 = resolve as never
        }),
    )
    act(() => {
      useCanvasStore.getState().updateNode('a', { name: 'A one' })
    })
    await waitFor(() => expect(apiPut).toHaveBeenCalledTimes(1), { timeout: 6000 })
    // A second edit lands while the first save is still in flight.
    act(() => {
      useCanvasStore.getState().updateNode('a', { name: 'A two' })
    })
    // The re-armed timer fires while the first save is in flight: the
    // single-flight guard holds, so no duplicate PUT goes out.
    await new Promise((r) => setTimeout(r, 2600))
    expect(apiPut).toHaveBeenCalledTimes(1)
    await act(async () => {
      resolvePut1({
        data: { has_draft: true, draft: { fields: {} }, live: {}, changes: [], live_version: 12, stale_base: false },
      })
    })
    // The first save only vouched for its own DAG, so the canvas is
    // still dirty and the retry tick sends the second edit next.
    await waitFor(() => expect(apiPut).toHaveBeenCalledTimes(2), { timeout: 6000 })
    const sentDag = (apiPut.mock.calls[1][1] as { fields: { dag_definition: { nodes: { name?: string }[] } } })
      .fields.dag_definition
    expect(sentDag.nodes.map((n) => n.name)).toContain('A two')
    expect(apiPatch).not.toHaveBeenCalled()
    await waitFor(() =>
      expect(screen.getByText('Draft saved, not published', { exact: true })).toBeInTheDocument(),
    )
  }, 15000)
})

describe('canvas draft (#376)', () => {
  const liveDag = () => ({
    nodes: [{ id: 'a', type: 'agent', name: 'Live A', config: { agent_id: 'a1' } }],
    edges: [{ source: 'trigger', target: 'a' }],
  })
  const draftDag = () => ({
    nodes: [
      { id: 'a', type: 'agent', name: 'Draft A', config: { agent_id: 'a1' } },
      { id: 'c', type: 'agent', name: 'Escalate', config: { agent_id: 'a3' } },
    ],
    edges: [
      { source: 'trigger', target: 'a' },
      { source: 'a', target: 'c' },
    ],
  })
  const reviewWithDraft = () => ({
    has_draft: true,
    draft: { fields: { dag_definition: draftDag() }, updated_at: '2026-12-21T00:00:00Z' },
    live: { dag_definition: liveDag() },
    changes: [
      {
        field: 'dag_definition',
        before: { nodes: 1, edges: 1 },
        after: { nodes: 2, edges: 2 },
        dag_diff: {
          nodes_added: [{ id: 'c', name: 'Escalate', type: 'agent' }],
          nodes_removed: [],
          nodes_changed: [{ id: 'a', name: 'Draft A', type: 'agent', position_only: false }],
          edges_added: ['a -> c'],
          edges_removed: [],
          settings_changed: false,
        },
      },
    ],
    live_version: 3,
    stale_base: false,
  })

  function mockDraftReview(getReview: () => unknown) {
    vi.mocked(api.get).mockImplementation((url: string) =>
      Promise.resolve({ data: url.endsWith('/draft') ? getReview() : [] }),
    )
  }
  afterEach(() => {
    vi.mocked(api.get).mockReset()
    vi.mocked(api.get).mockResolvedValue({ data: [] })
  })

  it('reopening the canvas resumes the draft DAG, not live', async () => {
    mockDraftReview(reviewWithDraft)
    await renderCanvas(workflowWithDag(liveDag()))
    await waitFor(() => expect(screen.getByTestId('canvas-node-c')).toBeInTheDocument())
    expect(useCanvasStore.getState().nodes.find((n) => n.id === 'a')?.data.name).toBe('Draft A')
    expect(screen.getByTestId('canvas-draft-banner')).toHaveTextContent('Unpublished draft')
    expect(screen.getByText('Draft saved, not published', { exact: true })).toBeInTheDocument()
    expect(apiPatch).not.toHaveBeenCalled()
  })

  it('review shows the node/edge diff, then publish applies the draft', async () => {
    let published = false
    mockDraftReview(() =>
      published
        ? { has_draft: false, draft: null, live: {}, changes: [], live_version: 4, stale_base: false }
        : reviewWithDraft(),
    )
    vi.mocked(api.post).mockImplementation(() => {
      published = true
      return Promise.resolve({ data: { ...workflowWithDag(draftDag()), version: 4 } })
    })
    await renderCanvas(workflowWithDag(liveDag()))
    await waitFor(() => expect(screen.getByTestId('canvas-node-c')).toBeInTheDocument())
    fireEvent.click(screen.getByTestId('canvas-review-publish'))
    const panel = await screen.findByTestId('canvas-draft-diff')
    expect(panel).toHaveTextContent('+ Node added: Escalate (agent)')
    expect(panel).toHaveTextContent('~ Node changed: Draft A (agent)')
    expect(panel).toHaveTextContent('+ Edge added: a -> c')
    expect(panel).toHaveTextContent('Runs and triggers keep using live until you publish')
    // Nothing published yet: the diff comes first.
    expect(api.post).not.toHaveBeenCalled()
    fireEvent.click(screen.getByTestId('canvas-draft-publish'))
    await waitFor(() =>
      expect(api.post).toHaveBeenCalledWith('/workspaces/ws-1/workflows/wf-1/draft/publish'),
    )
    await waitFor(() => expect(screen.queryByTestId('canvas-draft-diff')).not.toBeInTheDocument())
    await waitFor(() => expect(screen.queryByTestId('canvas-draft-banner')).not.toBeInTheDocument())
    expect(apiPatch).not.toHaveBeenCalled()
  })

  it('discard deletes the draft and puts the live DAG back', async () => {
    let discarded = false
    mockDraftReview(() =>
      discarded
        ? { has_draft: false, draft: null, live: {}, changes: [], live_version: 3, stale_base: false }
        : reviewWithDraft(),
    )
    vi.mocked(api.delete).mockImplementation(() => {
      discarded = true
      return Promise.resolve({ data: { discarded: true } })
    })
    await renderCanvas(workflowWithDag(liveDag()))
    await waitFor(() => expect(screen.getByTestId('canvas-node-c')).toBeInTheDocument())
    fireEvent.click(screen.getByTestId('canvas-discard-draft'))
    const dialog = await screen.findByRole('alertdialog', { name: 'Discard draft?' })
    fireEvent.click(within(dialog).getByRole('button', { name: 'Discard draft' }))
    await waitFor(() =>
      expect(api.delete).toHaveBeenCalledWith('/workspaces/ws-1/workflows/wf-1/draft'),
    )
    await waitFor(() =>
      expect(useCanvasStore.getState().nodes.some((n) => n.id === 'c')).toBe(false),
    )
    expect(useCanvasStore.getState().nodes.find((n) => n.id === 'a')?.data.name).toBe('Live A')
    expect(useCanvasStore.getState().dirty).toBe(false)
    expect(apiPatch).not.toHaveBeenCalled()
  })
})

describe('guest canvas is read-only (#427)', () => {
  it('disables or hides every mutating control', async () => {
    useAuthStore.setState({ isAuthenticated: false, user: null })
    await renderCanvas(
      workflowWithDag({
        nodes: [{ id: 'a', type: 'agent', name: 'A', config: { agent_id: 'a1' } }],
        edges: [{ source: 'trigger', target: 'a' }],
        state_keys: [{ key: 'stage', type: 'string' }],
      }),
    )
    await waitFor(() => expect(screen.getByTestId('canvas-node-a')).toBeInTheDocument())
    expect(screen.getByText(/Read-only demo/)).toBeInTheDocument()
    // Top bar
    expect(screen.getByTestId('canvas-templates')).toBeDisabled()
    expect(screen.getByTestId('canvas-copy')).toBeDisabled()
    expect(screen.getByTestId('canvas-paste')).toBeDisabled()
    expect(screen.getByRole('button', { name: 'Undo' })).toBeDisabled()
    expect(screen.getByRole('button', { name: 'Redo' })).toBeDisabled()
    expect(screen.getByRole('button', { name: 'Tidy Up' })).toBeDisabled()
    expect(screen.getByTestId('canvas-run-test')).toBeDisabled()
    expect(screen.queryByTestId('canvas-review-publish')).not.toBeInTheDocument()
    // Palette (add node)
    expect(screen.getByTestId('palette-node-agent')).toBeDisabled()
    // Node card + trigger add/duplicate/delete are gone
    expect(screen.queryByTestId('add-after-a')).not.toBeInTheDocument()
    expect(screen.queryByTestId('duplicate-a')).not.toBeInTheDocument()
    expect(screen.queryByTestId('delete-a')).not.toBeInTheDocument()
    expect(screen.queryByTestId('add-after-trigger')).not.toBeInTheDocument()
    // Trigger settings: no save, type locked, nothing PATCHed
    expect(screen.queryByTestId('trigger-save')).not.toBeInTheDocument()
    expect(screen.getByTestId('trigger-type-select')).toBeDisabled()
    // State variables panel
    fireEvent.click(screen.getByTestId('canvas-state-toggle'))
    expect(await screen.findByTestId('state-variables')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Add variable/ })).toBeDisabled()
    expect(screen.getByRole('button', { name: /Save state variables/ })).toBeDisabled()
    expect(screen.getByLabelText('State variable 1 name')).toBeDisabled()
    // Inspector for a selected node
    act(() => {
      useCanvasStore.getState().selectNode('a')
    })
    expect(await screen.findByTestId('inspector-node-name')).toBeDisabled()
    expect(screen.queryByTestId('inspector-add-after')).not.toBeInTheDocument()
    expect(apiPatch).not.toHaveBeenCalled()
    expect(apiPut).not.toHaveBeenCalled()
  })
})

describe('workflow run and placement (#453)', () => {
  it('palette add cascades around the viewport centre, not below the fold', () => {
    const centre = { x: 500, y: 400 }
    const pitch = AGENT_ROW_PITCH
    // existingCount includes the trigger: first add is centred.
    const positions = [1, 2, 3, 4, 5].map((count) => paletteAddPosition(centre, count, pitch))
    expect(positions[0].y + pitch / 2).toBe(centre.y)
    for (const pos of positions) {
      // Every landing spot stays within two rows of the centre.
      expect(Math.abs(pos.y + pitch / 2 - centre.y)).toBeLessThanOrEqual(2 * pitch)
    }
    const ys = positions.slice(0, 3).map((p) => p.y).sort((a, b) => a - b)
    expect(ys[1] - ys[0]).toBeGreaterThanOrEqual(pitch)
    expect(ys[2] - ys[1]).toBeGreaterThanOrEqual(pitch)
  })

  it('palette add never lands on the centred trigger (#488)', () => {
    const centre = { x: 500, y: 400 }
    const pitch = AGENT_ROW_PITCH
    const trigger = { x: centre.x - 120, y: centre.y - pitch / 2 }
    const pos = paletteAddPosition(centre, 1, pitch, [trigger])
    expect(Math.abs(pos.x - trigger.x)).toBeGreaterThanOrEqual(240)
  })

  it('transform fields placeholder shows the key/value shape (#488)', () => {
    expect(jsonFieldPlaceholder('transform', 'fields', 'array')).toContain('"key"')
    expect(jsonFieldPlaceholder('form', 'fields', 'array')).toContain('"name"')
  })

  it('abort errors get a named message, never the raw abort text', () => {
    const abort = new Error('signal is aborted without reason')
    abort.name = 'AbortError'
    for (const message of [canvasRunErrorMessage(abort), workflowRunErrorMessage(abort)]) {
      expect(message).toContain('timed out')
      expect(message).not.toContain('signal is aborted')
    }
    // A real server detail still passes through.
    const server = { response: { data: { detail: 'Workflow is paused' } } }
    expect(workflowRunErrorMessage(server)).toBe('Workflow is paused')
  })

  it('approval placeholder is approvers, not condition JSON', () => {
    expect(jsonFieldPlaceholder('approval', 'approvers', 'array')).toBe('["approver@example.com"]')
    expect(jsonFieldPlaceholder('switch', 'cases', 'array')).toContain('expression')
    expect(jsonFieldPlaceholder('agent', 'tools_requiring_approval', 'array')).toBe('["tool-id"]')
    expect(jsonFieldPlaceholder('loop', 'nodes', 'array')).toBe('[]')
  })
})


describe('canvas fit on open (#535)', () => {
  it('reserves fixed left padding so the trigger is not clipped', () => {
    expect(canvasFitPadding(false).left).toBeGreaterThanOrEqual(64)
    expect(canvasFitPadding(true).left).toBeGreaterThanOrEqual(64)
    // Minimap corner plus attribution stay clear of fitted nodes.
    expect(canvasFitPadding(true).right).toBeGreaterThan(168)
    expect(canvasFitPadding(true).bottom).toBeGreaterThan(112)
  })

  it('fit zoom can go below the old 0.6 floor so wide graphs fit (#550)', () => {
    // A wide chain: 2400px of graph in an 1100px pane. At the old
    // 0.6 floor it overflowed both sides; fit must land near 0.4.
    const padding = canvasFitPadding(false)
    const zoom = fitZoomForBounds({ width: 2400, height: 300 }, { width: 1100, height: 700 }, padding)
    expect(zoom).toBeLessThan(0.6)
    expect(2400 * zoom).toBeLessThanOrEqual(1100 - padding.left - padding.right + 1)
    expect(CANVAS_MIN_ZOOM).toBeLessThanOrEqual(zoom)
    // Small graphs still cap at the fit max, never zoom to fill.
    expect(fitZoomForBounds({ width: 200, height: 100 }, { width: 1100, height: 700 }, padding)).toBe(1.1)
    // Absurdly wide graphs stop at the floor instead of vanishing.
    expect(fitZoomForBounds({ width: 20000, height: 300 }, { width: 1100, height: 700 }, padding)).toBe(CANVAS_MIN_ZOOM)
  })

  it('waits for measured nodes before fitting', () => {
    expect(allNodesMeasured([])).toBe(false)
    expect(allNodesMeasured([{ measured: { width: 180, height: 60 } }, {}])).toBe(false)
    expect(
      allNodesMeasured([
        { measured: { width: 180, height: 60 } },
        { measured: { width: 180, height: 60 } },
      ]),
    ).toBe(true)
  })
})
