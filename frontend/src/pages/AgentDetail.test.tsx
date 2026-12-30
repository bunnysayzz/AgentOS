import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import AgentDetail from './AgentDetail'
import { useWorkspaceStore } from '@/stores/workspaceStore'
import { useAuthStore } from '@/stores/authStore'
import { useConfirmStore } from '@/stores/confirmStore'

vi.mock('@/services/api', () => ({
  default: { get: vi.fn(), post: vi.fn(), delete: vi.fn(), patch: vi.fn() },
}))

vi.mock('@/services/graphql', () => ({
  fetchOrchestrators: vi.fn(),
}))

vi.mock('@/components/ChatInterface', () => ({
  default: () => <div>chat-stub</div>,
}))

import api from '@/services/api'
import { fetchOrchestrators } from '@/services/graphql'

const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })

const agents = [
  { id: 'agent-1', name: 'MCP Agent', description: 'test agent', status: 'active', model_name: 'llama-3.3-70b-versatile', model_provider: 'groq', tool_ids: ['mcp:server-1:search'], created_at: '2026-12-06T00:00:00Z' },
]

const registeredTools = [
  { id: 'tool-1', name: 'Calculator', slug: 'calculator', tool_type: 'builtin', description: 'Do math' },
  { id: 'tool-2', name: 'Web Search', slug: 'web-search', tool_type: 'builtin', description: 'Search the web' },
]

const mcpTools = [
  { id: 'mcp:server-1:search', slug: 'search', name: 'Fake Search: search', description: 'Search the web', tool_type: 'mcp', server_id: 'server-1', server_name: 'Fake Search', schema_definition: { type: 'object', properties: { q: { type: 'string' } } } },
  { id: 'mcp:server-1:fetch', slug: 'fetch', name: 'Fake Search: fetch', description: 'Fetch a URL', tool_type: 'mcp', server_id: 'server-1', server_name: 'Fake Search', schema_definition: { type: 'object', properties: {} } },
]

function renderDetail() {
  return render(
    <MemoryRouter initialEntries={['/workspaces/ws1/agents/agent-1?tab=tools']}>
      <Routes>
        <Route
          path="/workspaces/:workspaceId/agents/:id"
          element={
            <QueryClientProvider client={queryClient}>
              <AgentDetail />
            </QueryClientProvider>
          }
        />
      </Routes>
    </MemoryRouter>,
  )
}

describe('AgentDetail - MCP tools live on the Tools page, not the picker', () => {
  beforeEach(() => {
    useWorkspaceStore.setState({ selectedWorkspaceId: 'ws1' })
    useAuthStore.setState({ isAuthenticated: true, user: { id: 'u1', email: 'a@b.c', name: 'A' } as never })
    queryClient.clear()
    vi.clearAllMocks()
    ;(api.get as any).mockImplementation((url: string) => {
      if (url === '/workspaces/ws1/agents/') return Promise.resolve({ data: agents })
      if (url === '/workspaces/ws1/tools') return Promise.resolve({ data: registeredTools })
      if (url === '/workspaces/ws1/mcp-tools') return Promise.resolve({ data: mcpTools })
      return Promise.resolve({ data: [] })
    })
    ;(api.patch as any).mockResolvedValue({ data: {} })
    ;(fetchOrchestrators as any).mockResolvedValue([])
  })

  it('shows a bound MCP tool in Assigned; unbound MCP tools are not offered here', async () => {
    renderDetail()
    expect(await screen.findByText('Assigned Tools (1)')).toBeInTheDocument()
    expect(screen.getByText('Fake Search: search')).toBeInTheDocument()
    expect(screen.getByText('Calculator')).toBeInTheDocument()
    // MCP tools live on the Tools page now: the unbound one is not in
    // the picker, and the tab links there instead.
    expect(screen.queryByText('Fake Search: fetch')).not.toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Tools page' })).toHaveAttribute('href', '/tools')
    expect(screen.queryByText('No tools assigned yet. Add your first tool below.')).not.toBeInTheDocument()
    // No orchestrator membership when the agent is in none.
    expect(screen.queryByText(/Orchestrators \(/)).not.toBeInTheDocument()
  })

  it('assigning a registered tool patches the agent with its id', async () => {
    const user = userEvent.setup()
    renderDetail()
    await user.click(await screen.findByRole('button', { name: /Calculator/ }))
    expect(api.patch).toHaveBeenCalledWith(
      '/workspaces/ws1/agents/agent-1',
      { tool_ids: ['mcp:server-1:search', 'tool-1'] },
    )
  })

  it('assigning two tools in a row keeps both, and the count moves at once', async () => {
    // Launch-squad issue 14: Web Search then Web Extract in one
    // batch lost the first tool, the second PATCH overwrote it.
    // Issue 15: the Assigned count sat stale until a reload.
    // The mocked server here keeps whatever the last PATCH sent,
    // the way the real backend does, so a lost assign shows up.
    const user = userEvent.setup()
    let savedToolIds: string[] = []
    ;(api.get as any).mockImplementation((url: string) => {
      if (url === '/workspaces/ws1/agents/') return Promise.resolve({ data: [{ ...agents[0], tool_ids: savedToolIds }] })
      if (url === '/workspaces/ws1/tools') return Promise.resolve({ data: registeredTools })
      if (url === '/workspaces/ws1/mcp-tools') return Promise.resolve({ data: mcpTools })
      return Promise.resolve({ data: [] })
    })
    ;(api.patch as any).mockImplementation((_url: string, body: { tool_ids?: string[] }) => {
      if (body?.tool_ids) savedToolIds = body.tool_ids
      return Promise.resolve({ data: {} })
    })
    renderDetail()
    expect(await screen.findByText('Assigned Tools (0)')).toBeInTheDocument()
    await user.click(await screen.findByRole('button', { name: /Calculator/ }))
    // Count moves with the click, no reload or refetch wait.
    expect(await screen.findByText('Assigned Tools (1)')).toBeInTheDocument()
    await user.click(await screen.findByRole('button', { name: /Web Search/ }))
    expect(await screen.findByText('Assigned Tools (2)')).toBeInTheDocument()
    // The second PATCH carries both tools, not just the second one.
    await waitFor(() =>
      expect(api.patch).toHaveBeenLastCalledWith('/workspaces/ws1/agents/agent-1', {
        tool_ids: ['tool-1', 'tool-2'],
      }),
    )
    // And the refetch after both assigns still shows both.
    expect(screen.getByText('Assigned Tools (2)')).toBeInTheDocument()
  })

  it('edit button reopens the form prefilled and saves name plus memory mode', async () => {
    const user = userEvent.setup()
    renderDetail()
    await screen.findByText('Assigned Tools (1)')
    await user.click(screen.getByRole('button', { name: 'Edit' }))
    // Prefilled from the loaded agent; memory is off (no config yet).
    expect(screen.getByDisplayValue('MCP Agent')).toBeInTheDocument()
    expect(screen.getByDisplayValue('test agent')).toBeInTheDocument()
    expect(screen.getByDisplayValue('llama-3.3-70b-versatile')).toBeInTheDocument()
    expect(screen.getByDisplayValue('Off - no memory')).toBeInTheDocument()
    await user.clear(screen.getByDisplayValue('MCP Agent'))
    await user.type(screen.getByPlaceholderText('My Agent'), 'Renamed Agent')
    await user.selectOptions(screen.getByLabelText('Memory'), 'workspace')
    await user.click(screen.getByRole('button', { name: 'Save changes' }))
    await waitFor(() =>
      expect(api.patch).toHaveBeenCalledWith('/workspaces/ws1/agents/agent-1', {
        name: 'Renamed Agent',
        description: 'test agent',
        system_prompt: '',
        model_name: 'llama-3.3-70b-versatile',
        // No prompt bound: follow latest (null pin).
        prompt_version: null,
        prompt_label: null,
        config: { memory_mode: 'workspace', memory_enabled: true, knowledge_enabled: false },
      }),
    )
  })

  it('edit form saves budget envelope fields into agent config', async () => {
    const user = userEvent.setup()
    renderDetail()
    await screen.findByText('Assigned Tools (1)')
    await user.click(screen.getByRole('button', { name: 'Edit' }))
    await user.click(screen.getByTestId('edit-envelope-enabled'))
    await user.type(screen.getByLabelText('Downgrade at (% of cap)'), '80')
    await user.type(screen.getByLabelText('Fallback provider'), 'mistral')
    await user.type(screen.getByLabelText('Fallback model'), 'open-mistral-nemo')
    await user.click(screen.getByTestId('edit-envelope-partial'))
    await user.click(screen.getByRole('button', { name: 'Save changes' }))
    await waitFor(() =>
      expect(api.patch).toHaveBeenCalledWith(
        '/workspaces/ws1/agents/agent-1',
        expect.objectContaining({
          config: expect.objectContaining({
            budget_envelope: {
              enabled: true,
              downgrade_at_pct: 80,
              fallback_model: 'open-mistral-nemo',
              fallback_provider: 'mistral',
              partial_at_cap: true,
            },
          }),
        }),
      ),
    )
  })

  it('shows a Delete button on fresh load for an admin, and confirming deletes the agent', async () => {
    const user = userEvent.setup()
    // Owner role, so the Admin-gated Delete button renders.
    ;(api.get as any).mockImplementation((url: string) => {
      if (url === '/workspaces/ws1') return Promise.resolve({ data: { role: 'owner' } })
      if (url === '/workspaces/ws1/agents/') return Promise.resolve({ data: agents })
      if (url === '/workspaces/ws1/tools') return Promise.resolve({ data: registeredTools })
      if (url === '/workspaces/ws1/mcp-tools') return Promise.resolve({ data: mcpTools })
      return Promise.resolve({ data: [] })
    })
    renderDetail()
    // Present on fresh load, next to Edit, once the agent row loads.
    const deleteButton = await screen.findByRole('button', { name: 'Delete' })
    expect(deleteButton).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Edit' })).toBeInTheDocument()
    await user.click(deleteButton)
    // Confirm dialog (global store): confirm it and the delete goes out.
    const options = useConfirmStore.getState().options
    expect(options?.title).toBe('Delete agent?')
    // Launch-squad issue 2: the confirm button must say the same
    // thing on every agent delete, not "Confirm" on some dialogs.
    expect(options?.confirmText).toBe('Delete Agent')
    await options?.onConfirm()
    await waitFor(() =>
      expect(api.delete).toHaveBeenCalledWith('/workspaces/ws1/agents/agent-1'),
    )
  })

  it('shows which orchestrators the agent belongs to, with its role in each', async () => {
    ;(fetchOrchestrators as any).mockResolvedValue([
      {
        id: 'orch-1', name: 'Support Triage Orchestrator', supervisor_agent_id: 'agent-1',
        members: [{ agent_id: 'agent-2', agent_name: 'Other', role: 'member' }],
        strategy: 'supervisor', max_handoffs: 10, max_retries_per_member: 1,
        created_at: '2026-12-06T00:00:00Z',
      },
      {
        id: 'orch-2', name: 'Review Flow', supervisor_agent_id: 'agent-9',
        members: [{ agent_id: 'agent-1', agent_name: 'MCP Agent', role: 'member' }],
        strategy: 'sequential', max_handoffs: 10, max_retries_per_member: 1,
        created_at: '2026-12-06T00:00:00Z',
      },
      {
        id: 'orch-3', name: 'Unrelated Flow', supervisor_agent_id: 'agent-9',
        members: [{ agent_id: 'agent-2', agent_name: 'Other', role: 'member' }],
        strategy: 'parallel', max_handoffs: 10, max_retries_per_member: 1,
        created_at: '2026-12-06T00:00:00Z',
      },
    ])
    renderDetail()
    expect(await screen.findByText('Orchestrators (2)')).toBeInTheDocument()
    // Supervisor in one, member in the other; the unrelated one stays out.
    expect(screen.getByRole('link', { name: 'Support Triage Orchestrator' }))
      .toHaveAttribute('href', '/workspaces/ws1/orchestrators?selected=orch-1')
    expect(screen.getByRole('link', { name: 'Review Flow' }))
      .toHaveAttribute('href', '/workspaces/ws1/orchestrators?selected=orch-2')
    expect(screen.getByText('supervisor')).toBeInTheDocument()
    expect(screen.getByText('member')).toBeInTheDocument()
    expect(screen.queryByText('Unrelated Flow')).not.toBeInTheDocument()
  })
})

describe('AgentDetail - /agents/new is a create entry point, not an agent id', () => {
  beforeEach(() => {
    useWorkspaceStore.setState({ selectedWorkspaceId: 'ws1' })
    useAuthStore.setState({ isAuthenticated: true, user: { id: 'u1', email: 'a@b.c', name: 'A' } as never })
    queryClient.clear()
    vi.clearAllMocks()
    ;(api.get as any).mockImplementation((url: string) => {
      if (url === '/workspaces/ws1/agents/') return Promise.resolve({ data: agents })
      if (url === '/workspaces/ws1/tools') return Promise.resolve({ data: registeredTools })
      if (url === '/workspaces/ws1/mcp-tools') return Promise.resolve({ data: mcpTools })
      return Promise.resolve({ data: [] })
    })
    ;(fetchOrchestrators as any).mockResolvedValue([])
  })

  it('redirects /agents/new to the create form instead of "Agent not found"', async () => {
    // B4: /agents/new rendered "Agent not found in this workspace."
    // because the detail route treated "new" as an agent id. The route
    // table redirects it before this page mounts; this guard is the
    // backstop for a stale link or a future route change.
    render(
      <MemoryRouter initialEntries={['/workspaces/ws1/agents/new']}>
        <Routes>
          <Route
            path="/workspaces/:workspaceId/agents/:id"
            element={
              <QueryClientProvider client={queryClient}>
                <AgentDetail />
              </QueryClientProvider>
            }
          />
          <Route path="/workspaces/:workspaceId/agents" element={<div>agents-list-marker</div>} />
        </Routes>
      </MemoryRouter>,
    )
    expect(await screen.findByText('agents-list-marker')).toBeInTheDocument()
    expect(screen.queryByText('Agent not found in this workspace.')).not.toBeInTheDocument()
  })
})


describe('AgentDetail - activate, pause and the delete race', () => {
  function mockAgent(status: string, role = 'owner') {
    // Stateful like the real server: a status PATCH sticks, so the
    // refetch after the mutation does not resurrect the old status.
    let current = status
    ;(api.patch as any).mockImplementation((_url: string, body: { status?: string }) => {
      if (body?.status) current = body.status
      return Promise.resolve({ data: {} })
    })
    ;(api.get as any).mockImplementation((url: string) => {
      if (url === '/workspaces/ws1') return Promise.resolve({ data: { role } })
      if (url === '/workspaces/ws1/agents/')
        return Promise.resolve({ data: [{ ...agents[0], status: current }] })
      if (url === '/workspaces/ws1/tools') return Promise.resolve({ data: registeredTools })
      if (url === '/workspaces/ws1/mcp-tools') return Promise.resolve({ data: mcpTools })
      return Promise.resolve({ data: [] })
    })
  }

  function renderChat() {
    return render(
      <MemoryRouter initialEntries={['/workspaces/ws1/agents/agent-1']}>
        <Routes>
          <Route
            path="/workspaces/:workspaceId/agents/:id"
            element={
              <QueryClientProvider client={queryClient}>
                <AgentDetail />
              </QueryClientProvider>
            }
          />
        </Routes>
      </MemoryRouter>,
    )
  }

  beforeEach(() => {
    useWorkspaceStore.setState({ selectedWorkspaceId: 'ws1' })
    useAuthStore.setState({ isAuthenticated: true, user: { id: 'u1', email: 'a@b.c', name: 'A' } as never })
    queryClient.clear()
    vi.clearAllMocks()
    ;(api.patch as any).mockResolvedValue({ data: {} })
    ;(fetchOrchestrators as any).mockResolvedValue([])
  })

  it('a draft agent shows Activate plus a chat banner, and activating patches status', async () => {
    const user = userEvent.setup()
    mockAgent('draft')
    renderChat()
    // Header control and the chat-tab banner both offer the fix.
    expect(await screen.findByRole('button', { name: 'Activate' })).toBeInTheDocument()
    expect(screen.getByText(/This agent is draft, so it cannot run yet/)).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Activate agent' }))
    await waitFor(() =>
      expect(api.patch).toHaveBeenCalledWith('/workspaces/ws1/agents/agent-1', { status: 'active' }),
    )
    // Optimistic: banner goes and the header flips to Pause at once.
    expect(await screen.findByRole('button', { name: 'Pause' })).toBeInTheDocument()
    expect(screen.queryByText(/cannot run yet/)).not.toBeInTheDocument()
  })

  it('an active agent shows Pause, and pausing patches status and brings the banner back', async () => {
    const user = userEvent.setup()
    mockAgent('active')
    renderChat()
    await user.click(await screen.findByRole('button', { name: 'Pause' }))
    await waitFor(() =>
      expect(api.patch).toHaveBeenCalledWith('/workspaces/ws1/agents/agent-1', { status: 'paused' }),
    )
    expect(await screen.findByText(/This agent is paused, so it cannot run yet/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Activate' })).toBeInTheDocument()
  })

  it('a viewer gets the banner but no Activate control', async () => {
    mockAgent('draft', 'viewer')
    renderChat()
    expect(await screen.findByText(/A workspace member needs to activate it/)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Activate' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Activate agent' })).not.toBeInTheDocument()
  })

  it('deleting never flashes Agent not found while the delete is in flight', async () => {
    const user = userEvent.setup()
    mockAgent('active')
    // Delete stays in flight: the optimistic cache removal happens,
    // the success navigation has not.
    ;(api.delete as any).mockImplementation(() => new Promise(() => {}))
    renderDetail()
    await user.click(await screen.findByRole('button', { name: 'Delete' }))
    await useConfirmStore.getState().options?.onConfirm()
    expect(await screen.findByText('Deleting agent...')).toBeInTheDocument()
    expect(screen.queryByText('Agent not found in this workspace.')).not.toBeInTheDocument()
  })
})

describe('AgentDetail - executions refetch after chat (#523)', () => {
  beforeEach(() => {
    useWorkspaceStore.setState({ selectedWorkspaceId: 'ws1' })
    useAuthStore.setState({ isAuthenticated: true, user: { id: 'u1', email: 'a@b.c', name: 'A' } as never })
    queryClient.clear()
    vi.clearAllMocks()
    ;(fetchOrchestrators as any).mockResolvedValue([])
  })

  it('opening Executions refetches instead of serving the pre-chat empty cache', async () => {
    const user = userEvent.setup()
    let executionCalls = 0
    let runCalls = 0
    ;(api.get as any).mockImplementation((url: string) => {
      if (url === '/workspaces/ws1/agents/') return Promise.resolve({ data: agents })
      if (url === '/workspaces/ws1/tools') return Promise.resolve({ data: registeredTools })
      if (url === '/workspaces/ws1/mcp-tools') return Promise.resolve({ data: [] })
      if (url === '/workspaces/ws1/agents/agent-1/executions') {
        executionCalls += 1
        // First read (Chat tab mount, before the chat run): empty.
        // The tab-open refetch sees the run the chat just made.
        return Promise.resolve({
          data: executionCalls === 1
            ? []
            : [{ id: 'exec-1', status: 'completed', total_tokens: 12, cost_usd: 0.0001, created_at: '2026-12-30T10:00:00Z', output_data: { response: 'chat answer' } }],
        })
      }
      if (url === '/workspaces/ws1/agents/agent-1/runs') {
        runCalls += 1
        return Promise.resolve({
          data: {
            runs: [{
              run_id: 'run-1', status: 'completed', trigger_source: 'manual',
              input: 'hello from chat', created_at: '2026-12-30T10:00:00Z',
              usage: { prompt_tokens: 5, completion_tokens: 7, total_tokens: 12, cost_usd: 0.0001 },
            }],
          },
        })
      }
      if (url.endsWith('/trifecta')) {
        return Promise.resolve({ data: { verdict: 'none', advice: '', mitigations: [], legs: { private_data: { tools: [] }, untrusted_content: { tools: [] }, egress_or_state_change: { tools: [] } } } })
      }
      if (url.endsWith('/lessons')) return Promise.resolve({ data: { lessons: [] } })
      if (url.endsWith('/self-review')) return Promise.resolve({ data: { items: [] } })
      return Promise.resolve({ data: [] })
    })
    ;(api.post as any).mockResolvedValue({ data: {} })
    render(
      <MemoryRouter initialEntries={['/workspaces/ws1/agents/agent-1']}>
        <Routes>
          <Route
            path="/workspaces/:workspaceId/agents/:id"
            element={
              <QueryClientProvider client={queryClient}>
                <AgentDetail />
              </QueryClientProvider>
            }
          />
        </Routes>
      </MemoryRouter>,
    )
    expect(await screen.findByText('chat-stub')).toBeInTheDocument()
    await waitFor(() => expect(executionCalls).toBe(1))
    await user.click(screen.getByRole('tab', { name: /Executions/ }))
    expect(await screen.findByText('hello from chat')).toBeInTheDocument()
    expect(screen.getByText('chat answer')).toBeInTheDocument()
    expect(screen.queryByText(/No executions or runs yet/)).not.toBeInTheDocument()
    expect(screen.queryByText(/No runs yet/)).not.toBeInTheDocument()
    expect(executionCalls).toBeGreaterThan(1)
    expect(runCalls).toBeGreaterThan(0)
  })
})
