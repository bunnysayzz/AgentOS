import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import MCPGateway from './MCPGateway'
import { useWorkspaceStore } from '@/stores/workspaceStore'

import { useAuthStore } from '@/stores/authStore'

vi.mock('@/services/api', () => ({
  default: { get: vi.fn(), post: vi.fn(), delete: vi.fn() },
}))

import api from '@/services/api'

const queryClient = new QueryClient({
  defaultOptions: { queries: { retry: false } },
})

// The 8 tools the live MCP server exposes, in server order.
const TOOLS = [
  { name: 'list_workspaces', description: 'List the caller workspaces.' },
  { name: 'list_agents', description: 'List agents in a workspace.' },
  { name: 'run_agent', description: 'Run an agent by name and wait for its output.' },
  { name: 'list_tools', description: 'List registered tools.' },
  { name: 'execute_tool', description: 'Execute a registered tool by name.' },
  { name: 'chat', description: 'Send a chat message through the LLM gateway.' },
  { name: 'memory_search', description: 'Search a workspace memory by keyword.' },
  { name: 'memory_store', description: 'Store a memory entry in a workspace.' },
]

const MARKETPLACE = [
  {
    id: 'fetch',
    name: 'Fetch',
    description: 'Fetch any URL and convert it to markdown for reading by an agent.',
    command: 'npx',
    args: ['-y', '@modelcontextprotocol/server-fetch'],
    env_vars: [],
    homepage: 'https://github.com/modelcontextprotocol/servers/tree/main/src/fetch',
    category: 'data',
    url: null,
    transport: 'stdio',
    auth_type: 'none',
    tools: ['fetch'],
  },
]

function mockApiGet() {
  ;(api.get as any).mockImplementation((url: string) => {
    if (url.endsWith('/mcp/tools')) return Promise.resolve({ data: TOOLS })
    if (url.endsWith('/mcp/marketplace')) return Promise.resolve({ data: MARKETPLACE })
    return Promise.resolve({ data: [] })
  })
}

function renderMcp(initialEntries: string[]) {
  return render(
    <MemoryRouter initialEntries={initialEntries}>
      <QueryClientProvider client={queryClient}>
        <Routes>
          <Route path="/mcp" element={<MCPGateway />} />
          <Route path="/playground" element={<div>Playground page</div>} />
          <Route path="/providers" element={<div>Providers page</div>} />
          <Route path="/telemetry" element={<div>Telemetry page</div>} />
          <Route path="/settings" element={<div>Settings page</div>} />
        </Routes>
      </QueryClientProvider>
    </MemoryRouter>,
  )
}

describe('MCPGateway - AgentOS server moved to Settings', () => {
  beforeEach(() => {
    useAuthStore.setState({ isAuthenticated: true, user: { id: 'u1', email: 'a@b.c', name: 'A', isSuperuser: true } as never })
    useWorkspaceStore.setState({ selectedWorkspaceId: 'ws1' })
    queryClient.clear()
    vi.clearAllMocks()
    mockApiGet()
  })

  it('redirects ?tab=agentos to Settings API Keys', async () => {
    renderMcp(['/mcp?tab=agentos'])
    expect(await screen.findByText('Settings page')).toBeInTheDocument()
  })

  it('has no AgentOS server tab, and points to Settings for that direction', async () => {
    renderMcp(['/mcp'])
    expect(screen.queryByRole('tab', { name: 'AgentOS server' })).not.toBeInTheDocument()
    const link = screen.getByRole('link', { name: /Settings > API Keys/ })
    expect(link).toHaveAttribute('href', '/settings?tab=api-keys')
    expect(await screen.findByText('Best open-source servers')).toBeInTheDocument()
  })
})

describe('MCPGateway - Your servers tab', () => {
  beforeEach(() => {
    useAuthStore.setState({ isAuthenticated: true, user: { id: 'u1', email: 'a@b.c', name: 'A', isSuperuser: true } as never })
    useWorkspaceStore.setState({ selectedWorkspaceId: 'ws1' })
    queryClient.clear()
    vi.clearAllMocks()
    mockApiGet()
  })

  it('defaults to Your servers on plain /mcp, with the add button and the curated list', async () => {
    renderMcp(['/mcp'])

    expect(screen.queryByRole('tab', { name: 'Your servers' })).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Add MCP server/ })).toBeInTheDocument()
    expect(await screen.findByText('Best open-source servers')).toBeInTheDocument()
    expect(await screen.findByText('Fetch')).toBeInTheDocument()
    expect(screen.getByText('fetch')).toBeInTheDocument()
  })

  it('does not read "0 available" while the marketplace is still loading', async () => {
    ;(api.get as any).mockImplementation((url: string) => {
      if (url.endsWith('/mcp/marketplace')) return new Promise(() => {})
      if (url.endsWith('/mcp/tools')) return Promise.resolve({ data: TOOLS })
      return Promise.resolve({ data: [] })
    })
    renderMcp(['/mcp'])

    expect(await screen.findByText('Best open-source servers')).toBeInTheDocument()
    expect(screen.queryByText(/\d+ available/)).not.toBeInTheDocument()
  })

  it('falls back to Your servers for an unknown ?tab= value', async () => {
    renderMcp(['/mcp?tab=nope'])

    expect(screen.queryByRole('tab', { name: 'Your servers' })).not.toBeInTheDocument()
    expect(screen.queryByText('Server URL')).not.toBeInTheDocument()
  })

  it('redirects old tabs to their new homes instead of a blank page', async () => {
    renderMcp(['/mcp?tab=chat'])
    expect(await screen.findByText('Playground page')).toBeInTheDocument()
  })

  it('redirects old models/calls/costs tabs to their new homes', async () => {
    const { unmount } = renderMcp(['/mcp?tab=models'])
    expect(await screen.findByText('Providers page')).toBeInTheDocument()
    unmount()
    queryClient.clear()
    renderMcp(['/mcp?tab=calls'])
    expect(await screen.findByText('Telemetry page')).toBeInTheDocument()
  })

  it('one-click Add prefills the form and runs Verify Connection', async () => {
    const user = userEvent.setup()
    ;(api.post as any).mockResolvedValue({
      data: { success: true, message: 'Connected: 1 tool found', tools: [{ name: 'fetch' }] },
    })
    renderMcp(['/mcp'])

    await screen.findByText('Best open-source servers')
    await user.click(await screen.findByRole('button', { name: 'Add' }))

    // Form opens in place, prefilled from the curated card.
    expect(screen.getByLabelText(/Name/)).toHaveValue('Fetch')
    expect(screen.getByLabelText(/Command/)).toHaveValue('npx')
    expect(screen.getByLabelText(/Arguments/)).toHaveValue('-y @modelcontextprotocol/server-fetch')

    // Verify ran on its own: the prefill was complete, no token needed.
    expect(await screen.findByText(/Connected: 1 tool found/)).toBeInTheDocument()
    expect(api.post).toHaveBeenCalledWith(
      '/workspaces/ws1/mcp-servers/verify',
      expect.objectContaining({ name: 'Fetch', command: 'npx', transport: 'stdio' }),
    )
  }, 15_000)
})
