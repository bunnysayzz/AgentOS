import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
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

function mockApiGet() {
  ;(api.get as any).mockImplementation((url: string) => {
    if (url.endsWith('/mcp/tools')) return Promise.resolve({ data: TOOLS })
    if (url.endsWith('/mcp/models'))
      return Promise.resolve({
        data: { models: [{ id: 'm1', provider: 'openai', model_name: 'gpt-4o-mini', is_active: true }] },
      })
    return Promise.resolve({ data: [] })
  })
}

function renderMcp(initialEntries: string[]) {
  return render(
    <MemoryRouter initialEntries={initialEntries}>
      <QueryClientProvider client={queryClient}>
        <MCPGateway />
      </QueryClientProvider>
    </MemoryRouter>,
  )
}

describe('MCPGateway - MCP Server tab', () => {
  beforeEach(() => {
    useWorkspaceStore.setState({ selectedWorkspaceId: 'ws1', selectedWorkspaceName: 'Core' })
    queryClient.clear()
    vi.clearAllMocks()
    mockApiGet()
  })

  it('shows the origin-derived server URL, all 8 tools, client configs, and key/landing links', async () => {
    const mcpUrl = `${window.location.origin}/mcp`
    renderMcp(['/mcp?tab=server'])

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
  }, 10_000)

  it('defaults to the Chat tab on plain /mcp and switches to the server tab on click', async () => {
    const user = userEvent.setup()
    renderMcp(['/mcp'])

    // Old default kept: Chat is selected, the server section is not shown.
    expect(screen.getByRole('tab', { name: 'Chat' })).toHaveAttribute('aria-selected', 'true')
    expect(screen.queryByText('Server URL')).not.toBeInTheDocument()

    await user.click(screen.getByRole('tab', { name: 'MCP Server' }))

    expect(await screen.findByText('Server URL')).toBeInTheDocument()
    expect(screen.getByRole('tab', { name: 'MCP Server' })).toHaveAttribute('aria-selected', 'true')
  })

  it('falls back to Chat for an unknown ?tab= value', async () => {
    renderMcp(['/mcp?tab=nope'])

    expect(screen.getByRole('tab', { name: 'Chat' })).toHaveAttribute('aria-selected', 'true')
    expect(screen.queryByText('Server URL')).not.toBeInTheDocument()
  })
})
