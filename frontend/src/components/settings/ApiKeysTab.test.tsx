import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import ApiKeysTab from './ApiKeysTab'
import { useToastStore } from '@/components/Toast'

vi.mock('@/services/api', () => ({
  default: { get: vi.fn(), post: vi.fn(), delete: vi.fn() },
}))

import api from '@/services/api'

const queryClient = new QueryClient({
  defaultOptions: { queries: { retry: false } },
})

function renderPage() {
  return render(
    <MemoryRouter>
      <QueryClientProvider client={queryClient}>
        <ApiKeysTab />
      </QueryClientProvider>
    </MemoryRouter>,
  )
}

describe('ApiKeys connect guide', () => {
  beforeEach(() => {
    useToastStore.getState().clearToasts()
    queryClient.clear()
    vi.clearAllMocks()
    ;(api.get as any).mockImplementation((url: string) => {
      // Live data the guide renders from: tools off the MCP server,
      // models for the curl example, servers for the configured list.
      if (url === '/mcp/tools') {
        return Promise.resolve({
          data: [
            { name: 'list_workspaces', description: 'List workspaces (id, name, slug, description)' },
            { name: 'list_agents', description: 'List agents in a workspace' },
            { name: 'run_agent', description: 'Run an agent by name with input, wait for the result' },
            { name: 'list_tools', description: 'List tools in a workspace (or all, with no workspace)' },
            { name: 'execute_tool', description: 'Run a tool by name with params' },
            { name: 'chat', description: 'One chat completion' },
            { name: 'memory_search', description: 'Search workspace memory' },
            { name: 'memory_store', description: 'Store a memory entry in a workspace' },
          ],
        })
      }
      if (url === '/mcp/models') {
        return Promise.resolve({
          data: {
            models: [{ id: 'openai/gpt-4o', provider: 'openai', model_name: 'gpt-4o', is_active: true }],
            total: 1,
          },
        })
      }
      if (url === '/mcp/servers') {
        return Promise.resolve({ data: [] })
      }
      return Promise.resolve({ data: [] })
    })
    Object.assign(navigator, {
      clipboard: { writeText: vi.fn().mockResolvedValue(undefined) },
    })
  })

  it('shows the connect guide with live URLs and a key placeholder', async () => {
    renderPage()
    await waitFor(() => expect(screen.getByText('Connect an AI agent')).toBeInTheDocument())

    // Steps are listed.
    expect(screen.getByText(/Create a key above/)).toBeInTheDocument()
    expect(screen.getByText(/Paste it into your agent/)).toBeInTheDocument()

    // Default tab is Claude Desktop: config uses the live origin and
    // the YOUR_API_KEY placeholder when no key was just created.
    const origin = window.location.origin
    expect(
      screen.getAllByText(new RegExp(origin.replace(/[.*+?^${}()|[\]\\]/g, '\\$&') + '/mcp')),
    ).not.toHaveLength(0)
    expect(screen.getAllByText(/YOUR_API_KEY/).length).toBeGreaterThan(0)

    // The 8 real MCP tools are listed (fetched live, so wait for them).
    await waitFor(() => expect(screen.getByText('list_workspaces')).toBeInTheDocument())
    expect(screen.getByText('run_agent')).toBeInTheDocument()
    expect(screen.getByText('memory_store')).toBeInTheDocument()
  })

  it('switching tabs shows the curl and Python snippets', async () => {
    renderPage()
    await waitFor(() => expect(screen.getByText('Connect an AI agent')).toBeInTheDocument())

    await waitFor(() => expect(screen.getByText('list_workspaces')).toBeInTheDocument())
    fireEvent.click(screen.getByRole('tab', { name: 'curl' }))
    expect(screen.getAllByText(/X-API-Key/).length).toBeGreaterThan(0)
    expect(screen.getAllByText(/\/api\/v1\/mcp\/chat\/completions/).length).toBeGreaterThan(0)

    fireEvent.click(screen.getByRole('tab', { name: 'Python' }))
    expect(screen.getByText(/streamable_http_client/)).toBeInTheDocument()
    expect(screen.getByText(/call_tool\("list_workspaces"/)).toBeInTheDocument()
  })

  it('copy button writes the snippet to the clipboard', async () => {
    renderPage()
    await waitFor(() => expect(screen.getByText('Connect an AI agent')).toBeInTheDocument())

    fireEvent.click(screen.getAllByTitle('Copy Claude Desktop config')[0])
    await waitFor(() =>
      expect(navigator.clipboard.writeText).toHaveBeenCalledWith(
        expect.stringContaining('/mcp'),
      ),
    )
  })
})
