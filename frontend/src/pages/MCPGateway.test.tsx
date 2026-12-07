import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import MCPGateway from './MCPGateway'
import { useWorkspaceStore } from '@/stores/workspaceStore'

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
        </Routes>
      </QueryClientProvider>
    </MemoryRouter>,
  )
}

describe('MCPGateway - AgentOS server tab', () => {
  beforeEach(() => {
    useWorkspaceStore.setState({ selectedWorkspaceId: 'ws1' })
    queryClient.clear()
    vi.clearAllMocks()
    mockApiGet()
  })

  it('shows the origin-derived server URL, all 8 tools, client configs, and key/landing links', async () => {
    const mcpUrl = `${window.location.origin}/mcp`
    renderMcp(['/mcp?tab=agentos'])

    // The server URL is this deployment's own origin, never hardcoded.
    expect(await screen.findByText(mcpUrl)).toBeInTheDocument()
    expect(document.body.textContent).not.toContain('herokuapp.com')

    // All 8 live tools with their one-line descriptions. One async wait
    // for the list to load, then plain sync lookups for the rest.
    await screen.findByText('list_workspaces')
    for (const tool of TOOLS) {
      expect(screen.getByText(tool.name)).toBeInTheDocument()
      expect(screen.getByText(tool.description)).toBeInTheDocument()
    }

    // Copy-paste client configs, via the reused API key guide.
    expect(screen.getByRole('tab', { name: 'Claude Desktop' })).toBeInTheDocument()
    expect(screen.getByRole('tab', { name: 'Cursor' })).toBeInTheDocument()
    expect(screen.getByRole('tab', { name: 'Claude Code' })).toBeInTheDocument()
    expect(screen.getByRole('tab', { name: 'MCP Inspector' })).toBeInTheDocument()
    expect(screen.getByText('Claude Desktop config')).toBeInTheDocument()

    // How to get a key, and the /mcp landing page.
    const keyLink = screen.getByRole('link', { name: /Create an API key/i })
    expect(keyLink).toHaveAttribute('href', '/settings?tab=api-keys')
    const landingLink = screen.getByRole('link', { name: /Open the \/mcp landing page/i })
    expect(landingLink).toHaveAttribute('href', mcpUrl)
  }, 30_000)

  it('says plainly the AgentOS server is the other direction', async () => {
    renderMcp(['/mcp?tab=agentos'])
    expect(await screen.findByText(/other direction/)).toBeInTheDocument()
    expect(screen.getByRole('tab', { name: 'Your servers' })).toBeInTheDocument()
  })

  it('keeps spaces around the highlighted spans in the intro copy', async () => {
    renderMcp(['/mcp?tab=agentos'])
    expect(await screen.findByText(/other direction/)).toBeInTheDocument()
    // JSX strips the space at the end of a source line before an
    // element, which used to render "connectingto AgentOS" and
    // "theYour servers" in the live app.
    expect(document.body.textContent).toContain('external clients connecting to AgentOS')
    expect(document.body.textContent).toContain('live on the Your servers tab')
    expect(document.body.textContent).not.toContain('connectingto')
    expect(document.body.textContent).not.toContain('theYour')
  })
})

describe('MCPGateway - Your servers tab', () => {
  beforeEach(() => {
    useWorkspaceStore.setState({ selectedWorkspaceId: 'ws1' })
    queryClient.clear()
    vi.clearAllMocks()
    mockApiGet()
  })

  it('defaults to Your servers on plain /mcp, with the add button and the curated list', async () => {
    renderMcp(['/mcp'])

    expect(screen.getByRole('tab', { name: 'Your servers' })).toHaveAttribute('aria-selected', 'true')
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

    expect(screen.getByRole('tab', { name: 'Your servers' })).toHaveAttribute('aria-selected', 'true')
    expect(screen.queryByText('Server URL')).not.toBeInTheDocument()
  })

  it('switches to the AgentOS server tab on click', async () => {
    const user = userEvent.setup()
    renderMcp(['/mcp'])

    await user.click(screen.getByRole('tab', { name: 'AgentOS server' }))

    expect(await screen.findByText('Server URL')).toBeInTheDocument()
    expect(screen.getByRole('tab', { name: 'AgentOS server' })).toHaveAttribute('aria-selected', 'true')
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
