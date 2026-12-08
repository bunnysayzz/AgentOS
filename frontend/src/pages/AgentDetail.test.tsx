import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import AgentDetail from './AgentDetail'
import { useWorkspaceStore } from '@/stores/workspaceStore'
import { useAuthStore } from '@/stores/authStore'

vi.mock('@/services/api', () => ({
  default: { get: vi.fn(), post: vi.fn(), delete: vi.fn(), patch: vi.fn() },
}))

import api from '@/services/api'

const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })

const agents = [
  { id: 'agent-1', name: 'MCP Agent', description: 'test agent', status: 'active', model_name: 'llama-3.3-70b-versatile', model_provider: 'groq', tool_ids: ['mcp:server-1:search'], created_at: '2026-12-06T00:00:00Z' },
]

const registeredTools = [
  { id: 'tool-1', name: 'Calculator', slug: 'calculator', tool_type: 'builtin', description: 'Do math' },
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
        config: { memory_mode: 'workspace', memory_enabled: true },
      }),
    )
  })
})
