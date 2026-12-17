import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen, waitFor, fireEvent } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import CustomMcpServers from './CustomMcpServers'

import { useAuthStore } from '@/stores/authStore'

vi.mock('@/services/api', () => ({
  default: { get: vi.fn(), post: vi.fn(), put: vi.fn(), delete: vi.fn() },
}))

import api from '@/services/api'

function renderServers(wsId: string | null, servers: unknown[] = []) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  ;(api.get as any).mockResolvedValue({ data: servers })
  return render(
    <QueryClientProvider client={qc}>
      <CustomMcpServers wsId={wsId} />
    </QueryClientProvider>,
  )
}

const SERVER = {
  id: 'srv1',
  workspace_id: 'ws1',
  name: 'Fake Search',
  url: 'https://mcp.example.com/mcp',
  transport: 'streamable-http',
  auth_type: 'none',
  has_auth_token: false,
  header_names: [],
  env_names: [],
  command: null,
  args: null,
  timeout_seconds: 15,
  enabled: true,
  tool_count: 2,
  tools: [{ name: 'search', description: 'Search the web' }, { name: 'fetch', description: 'Fetch a URL' }],
  last_tested_at: null,
  last_error: null,
}

describe('CustomMcpServers', () => {
  beforeEach(() => {
    useAuthStore.setState({ isAuthenticated: true, user: { id: 'u1', email: 'a@b.c', name: 'A', isSuperuser: true } as never })
    vi.clearAllMocks()
  })

  it('asks for a workspace when none is selected', () => {
    renderServers(null)
    expect(screen.getByText(/Pick a workspace first/)).toBeInTheDocument()
  })

  it('points a no-workspace user at creating one instead of the sidebar switcher', () => {
    // With zero workspaces there is no sidebar switcher to pick from:
    // the old hint pointed at a control that is not there.
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    ;(api.get as any).mockResolvedValue({ data: [] })
    render(
      <MemoryRouter>
        <QueryClientProvider client={qc}>
          <CustomMcpServers wsId={null} hasWorkspaces={false} />
        </QueryClientProvider>
      </MemoryRouter>,
    )
    expect(screen.getByText(/Create a workspace first/)).toBeInTheDocument()
    expect(screen.queryByText(/workspace switcher in the sidebar/)).not.toBeInTheDocument()
  })

  it('shows the empty state when the workspace has no servers', async () => {
    renderServers('ws1', [])
    await waitFor(() => {
      expect(screen.getByText(/No custom MCP servers yet/)).toBeInTheDocument()
    })
  })

  it('lists servers with their tools', async () => {
    renderServers('ws1', [SERVER])
    await waitFor(() => {
      expect(screen.getByText('Fake Search')).toBeInTheDocument()
    })
    expect(screen.getByText('search')).toBeInTheDocument()
    expect(screen.getByText('fetch')).toBeInTheDocument()
    expect(screen.getByText(/2 tools/)).toBeInTheDocument()
  })

  it('shows a loud error state when the last connection failed', async () => {
    renderServers('ws1', [{ ...SERVER, last_error: 'Could not reach the MCP server' }])
    await waitFor(() => {
      expect(screen.getByText(/Last connection failed/)).toBeInTheDocument()
    })
    expect(screen.getByText(/fail loudly until it is fixed or disabled/)).toBeInTheDocument()
  })

  it('verifies the connection before saving', async () => {
    ;(api.post as any).mockResolvedValue({
      data: { success: true, message: 'Connected: 2 tools found', tools: [{ name: 'search' }, { name: 'fetch' }] },
    })
    renderServers('ws1', [])
    await waitFor(() => {
      expect(screen.getByText(/No custom MCP servers yet/)).toBeInTheDocument()
    })
    fireEvent.click(screen.getByRole('button', { name: /Add MCP server/ }))
    fireEvent.change(screen.getByLabelText(/Name/), { target: { value: 'Fake Search' } })
    fireEvent.change(screen.getByLabelText(/Server URL/), { target: { value: 'https://mcp.example.com/mcp' } })
    fireEvent.click(screen.getByRole('button', { name: /Verify connection/ }))
    await waitFor(() => {
      expect(api.post).toHaveBeenCalledWith(
        '/workspaces/ws1/mcp-servers/verify',
        expect.objectContaining({ name: 'Fake Search', url: 'https://mcp.example.com/mcp' }),
      )
    })
    await waitFor(() => {
      expect(screen.getByText(/Connected: 2 tools found/)).toBeInTheDocument()
    })
  }, 15_000)

  it('prefills from a marketplace card and runs Verify on its own', async () => {
    ;(api.post as any).mockResolvedValue({
      data: { success: true, message: 'Connected: 1 tool found', tools: [{ name: 'fetch' }] },
    })
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    ;(api.get as any).mockResolvedValue({ data: [] })
    render(
      <QueryClientProvider client={qc}>
        <CustomMcpServers
          wsId="ws1"
          prefill={{
            name: 'Fetch',
            url: null,
            transport: 'stdio',
            auth_type: 'none',
            command: 'npx',
            args: ['-y', '@modelcontextprotocol/server-fetch'],
            env_vars: [],
          }}
        />
      </QueryClientProvider>,
    )
    expect(await screen.findByLabelText(/Name/)).toHaveValue('Fetch')
    expect(screen.getByLabelText(/Command/)).toHaveValue('npx')
    expect(await screen.findByText(/Connected: 1 tool found/)).toBeInTheDocument()
    expect(api.post).toHaveBeenCalledWith(
      '/workspaces/ws1/mcp-servers/verify',
      expect.objectContaining({ name: 'Fetch', command: 'npx' }),
    )
  })

  it('shows the env vars field for stdio and sends it in the body', async () => {
    ;(api.post as any).mockResolvedValue({
      data: { success: true, message: 'Connected: 4 tools found', tools: [{ name: 'firecrawl_search' }] },
    })
    renderServers('ws1', [])
    await waitFor(() => {
      expect(screen.getByText(/No custom MCP servers yet/)).toBeInTheDocument()
    })
    fireEvent.click(screen.getByRole('button', { name: /Add MCP server/ }))
    fireEvent.change(screen.getByLabelText(/Transport/), { target: { value: 'stdio' } })
    fireEvent.change(screen.getByLabelText(/Name/), { target: { value: 'Firecrawl' } })
    fireEvent.change(screen.getByLabelText(/Command/), { target: { value: 'npx' } })
    fireEvent.change(screen.getByLabelText(/Environment variables/), {
      target: { value: 'FIRECRAWL_API_KEY={{secrets.FIRECRAWL_API_KEY}}' },
    })
    fireEvent.click(screen.getByRole('button', { name: /Verify connection/ }))
    await waitFor(() => {
      expect(api.post).toHaveBeenCalledWith(
        '/workspaces/ws1/mcp-servers/verify',
        expect.objectContaining({
          env: { FIRECRAWL_API_KEY: '{{secrets.FIRECRAWL_API_KEY}}' },
        }),
      )
    })
  })

  it('instance servers are read-only in a workspace list', async () => {
    renderServers('ws1', [{ ...SERVER, id: 'srv-inst', workspace_id: null, name: 'Instance Search' }])
    expect(await screen.findByText('Instance Search')).toBeInTheDocument()
    expect(screen.getByText('Instance')).toBeInTheDocument()
    expect(screen.getByText(/Managed by the instance admin/)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Test' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Disable' })).not.toBeInTheDocument()
  })
})
