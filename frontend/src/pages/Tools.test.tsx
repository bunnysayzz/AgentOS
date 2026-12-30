import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import Tools from './Tools'
import { useWorkspaceStore } from '@/stores/workspaceStore'
import { useAuthStore } from '@/stores/authStore'

vi.mock('@/services/api', () => ({
  default: { get: vi.fn(), post: vi.fn(), delete: vi.fn(), patch: vi.fn() },
}))

vi.mock('@/services/graphql', () => ({
  fetchTools: vi.fn(),
  fetchPublicTools: vi.fn(),
  fetchMcpTools: vi.fn(),
}))

import api from '@/services/api'
import { fetchMcpTools, fetchPublicTools, fetchTools } from '@/services/graphql'

const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })

const registeredTools = [
  { id: 'tool-1', name: 'Calculator', slug: 'calculator', description: 'Do math', tool_type: 'builtin', source: 'builtin', is_active: true, created_at: '2026-12-06T00:00:00Z' },
]

const mcpTools = [
  { id: 'mcp:server-1:search', slug: 'search', name: 'Fake Search: search', description: 'Search the web', tool_type: 'mcp', server_id: 'server-1', server_name: 'Fake Search', schema_definition: { type: 'object', properties: { q: { type: 'string' } } } },
  { id: 'mcp:server-1:fetch', slug: 'fetch', name: 'Fake Search: fetch', description: 'Fetch a URL', tool_type: 'mcp', server_id: 'server-1', server_name: 'Fake Search', schema_definition: { type: 'object', properties: {} } },
]

function renderTools() {
  return render(
    <MemoryRouter initialEntries={['/tools']}>
      <QueryClientProvider client={queryClient}>
        <Tools />
      </QueryClientProvider>
    </MemoryRouter>,
  )
}

describe('Tools - MCP section', () => {
  beforeEach(() => {
    useWorkspaceStore.setState({ selectedWorkspaceId: 'ws1' })
    useAuthStore.setState({ isAuthenticated: true, user: { id: 'u1', email: 'a@b.c', name: 'A', isSuperuser: true } as never })
    queryClient.clear()
    vi.clearAllMocks()
    ;(fetchTools as any).mockResolvedValue(registeredTools)
    ;(fetchMcpTools as any).mockResolvedValue(mcpTools)
    ;(fetchPublicTools as any).mockResolvedValue([])
    ;(api.get as any).mockImplementation((url: string) => {
      if (url === '/workspaces/ws1') return Promise.resolve({ data: { role: 'owner' } })
      return Promise.resolve({ data: [] })
    })
  })

  it('lists MCP tools in their own section, next to registered tools', async () => {
    renderTools()
    expect(await screen.findByText('Calculator')).toBeInTheDocument()
    expect(screen.getByText('MCP tools (2)')).toBeInTheDocument()
    expect(screen.getByText('Fake Search: search')).toBeInTheDocument()
    expect(screen.getByText(/search · mcp · Fake Search/)).toBeInTheDocument()
    expect(screen.getByText('3 tools')).toBeInTheDocument()
  })

  it('clicking an MCP tool opens its detail with a Test run box and no Edit button', async () => {
    const user = userEvent.setup()
    renderTools()
    await user.click(await screen.findByText('Fake Search: search'))
    expect(await screen.findByText('Test run')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Run test' })).toBeInTheDocument()
    expect(screen.getByText('MCP server: Fake Search')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Edit' })).not.toBeInTheDocument()
  })

  it('test run builds its form from the tool schema, no JSON textarea', async () => {
    const user = userEvent.setup()
    ;(api.post as any).mockResolvedValue({ data: { ok: true, result: 'done' } })
    renderTools()
    await user.click(await screen.findByText('Fake Search: search'))
    expect(await screen.findByText('Test run')).toBeInTheDocument()
    // The schema has one string field, q: a labeled input, not JSON.
    expect(screen.getByLabelText('q')).toBeInTheDocument()
    expect(screen.queryByLabelText(/Test run arguments/)).not.toBeInTheDocument()
    await user.type(screen.getByLabelText('q'), 'hello')
    await user.click(screen.getByRole('button', { name: 'Run test' }))
    expect(api.post).toHaveBeenCalledWith(
      '/workspaces/ws1/tools/mcp:server-1:search/execute',
      { args: { q: 'hello' } },
    )
  })

  it('test run failure shows the named server reason as plain text (#462)', async () => {
    const user = userEvent.setup()
    const detail = 'No sandbox provider is available on this host, so Python code will not run unsandboxed. Monty ships with the server and needs no key.'
    ;(api.post as any).mockRejectedValue(Object.assign(
      new Error('Request failed with status code 503'),
      { response: { status: 503, data: { detail } } },
    ))
    renderTools()
    await user.click(await screen.findByText('Fake Search: search'))
    await user.type(screen.getByLabelText('q'), 'hello')
    await user.click(screen.getByRole('button', { name: 'Run test' }))
    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent('No sandbox provider is available on this host')
    expect(alert.textContent).not.toContain('"ok"')
    expect(screen.queryByText('Test run failed')).not.toBeInTheDocument()
  })

  it('search filters the MCP section too', async () => {
    const user = userEvent.setup()
    renderTools()
    await screen.findByText('Fake Search: search')
    await user.type(screen.getByPlaceholderText('Search tools...'), 'fetch')
    expect(screen.queryByText('Fake Search: search')).not.toBeInTheDocument()
    expect(screen.getByText('Fake Search: fetch')).toBeInTheDocument()
    expect(screen.queryByText('Calculator')).not.toBeInTheDocument()
  })
})

describe('Tools - row truncation and actions', () => {
  beforeEach(() => {
    useWorkspaceStore.setState({ selectedWorkspaceId: 'ws1' })
    useAuthStore.setState({ isAuthenticated: true, user: { id: 'u1', email: 'a@b.c', name: 'A', isSuperuser: true } as never })
    queryClient.clear()
    vi.clearAllMocks()
    ;(fetchTools as any).mockResolvedValue([
      { id: 'tool-1', name: 'Write Code', slug: 'write-code', description: 'Write a code file into the workspace as a downloadable artifact', tool_type: 'builtin', source: 'builtin', is_active: true, created_at: '2026-12-06T00:00:00Z' },
    ])
    ;(fetchMcpTools as any).mockResolvedValue([])
    ;(api.get as any).mockImplementation((url: string) => {
      if (url === '/workspaces/ws1') return Promise.resolve({ data: { role: 'owner' } })
      return Promise.resolve({ data: [] })
    })
  })

  it('truncates a long description at a word boundary with an ellipsis and keeps the full text on hover', async () => {
    renderTools()
    await screen.findByText('Write Code')
    expect(screen.getByText(/write-code · builtin · Write a code file into the workspace as a downloadable…/)).toBeInTheDocument()
    expect(screen.queryByText(/downloadable artif$/)).not.toBeInTheDocument()
    const line = screen.getByText(/write-code · builtin ·/)
    expect(line.getAttribute('title')).toBe('Write a code file into the workspace as a downloadable artifact')
  })

  it('shows row actions without hovering', async () => {
    renderTools()
    await screen.findByText('Write Code')
    const edit = screen.getByRole('button', { name: 'Edit' })
    expect(edit).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Disable' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Delete tool' })).toBeInTheDocument()
    expect(edit.closest('div')?.className).not.toContain('opacity-0')
  })
})

describe('Tools - batch 14 (#495)', () => {
  beforeEach(() => {
    useWorkspaceStore.setState({ selectedWorkspaceId: 'ws1' })
    useAuthStore.setState({ isAuthenticated: true, user: { id: 'u1', email: 'a@b.c', name: 'A', isSuperuser: true } as never })
    queryClient.clear()
    vi.clearAllMocks()
    ;(fetchTools as any).mockResolvedValue([
      { id: 'tool-1', name: 'Calculator', slug: 'calculator', description: 'Do math', tool_type: 'builtin', source: 'builtin', is_active: true, config_status: 'configured', created_at: '2026-12-06T00:00:00Z' },
      { id: 'tool-2', name: 'Slack Notify', slug: 'slack-notify', description: 'Post to Slack', tool_type: 'builtin', source: 'builtin', is_active: true, config_status: 'not_configured', config_hint: 'Set webhook_url on the tool to wire it up.', created_at: '2026-12-06T00:00:00Z' },
      { id: 'tool-3', name: 'Fetcher', slug: 'fetcher', description: 'Fetch a URL', tool_type: 'http', source: 'https://example.com', is_active: true, config_status: 'configured', schema_definition: { type: 'object', properties: {} }, created_at: '2026-12-06T00:00:00Z' },
    ])
    ;(fetchMcpTools as any).mockResolvedValue([])
    ;(fetchPublicTools as any).mockResolvedValue([])
    ;(api.get as any).mockImplementation((url: string) => {
      if (url === '/workspaces/ws1') return Promise.resolve({ data: { role: 'owner' } })
      return Promise.resolve({ data: [] })
    })
  })

  it('labels a tool missing its webhook as Not configured in the list', async () => {
    renderTools()
    await screen.findByText('Slack Notify')
    expect(screen.getByText('Not configured')).toBeInTheDocument()
  })

  it('type filter narrows the list', async () => {
    const user = userEvent.setup()
    renderTools()
    await screen.findByText('Calculator')
    await user.selectOptions(screen.getByLabelText('Filter by type'), 'http')
    expect(screen.queryByText('Calculator')).not.toBeInTheDocument()
    expect(screen.getByText('Fetcher')).toBeInTheDocument()
  })

  it('duplicate button posts to the duplicate endpoint', async () => {
    const user = userEvent.setup()
    const copy = { id: 'tool-9', name: 'Calculator (copy)', slug: 'calculator-copy', tool_type: 'builtin', is_active: false, created_at: '2026-12-06T00:00:00Z' }
    const before = await (fetchTools as any)()
    ;(api.post as any).mockImplementation(async () => {
      ;(fetchTools as any).mockResolvedValue([...before, copy])
      return { data: copy }
    })
    renderTools()
    await screen.findByText('Calculator')
    const buttons = screen.getAllByRole('button', { name: 'Duplicate' })
    await user.click(buttons[0])
    expect(api.post).toHaveBeenCalledWith('/workspaces/ws1/tools/tool-1/duplicate')
    expect(await screen.findByText('Calculator (copy)')).toBeInTheDocument()
  })

  it('test run shows a readable summary with raw JSON collapsed', async () => {
    const user = userEvent.setup()
    ;(api.post as any).mockResolvedValue({ data: { ok: true, duration_ms: 42, attempts: 1, result: { ok: true, data: 'hello world' } } })
    renderTools()
    await user.click(await screen.findByText('Fetcher'))
    await user.click(await screen.findByRole('button', { name: 'Run test' }))
    const summary = await screen.findByRole('status')
    expect(summary).toHaveTextContent('Test run succeeded')
    expect(summary).toHaveTextContent('42 ms')
    expect(summary).toHaveTextContent('hello world')
    const details = screen.getByText('Raw result JSON').closest('details')
    expect(details).not.toHaveAttribute('open')
  })

  it('type filter offers every backend tool type and finds a disabled python tool (#523)', async () => {
    const user = userEvent.setup()
    ;(fetchTools as any).mockResolvedValue([
      { id: 'tool-1', name: 'Calculator', slug: 'calculator', description: 'Do math', tool_type: 'builtin', source: 'builtin', is_active: true, created_at: '2026-12-06T00:00:00Z' },
      { id: 'tool-3', name: 'Fetcher', slug: 'fetcher', description: 'Fetch a URL', tool_type: 'http', is_active: true, created_at: '2026-12-06T00:00:00Z' },
      { id: 'tool-4', name: 'Orders Summary (Python)', slug: 'starter-orders-summary', description: 'Summarize orders', tool_type: 'python', source: 'python', is_active: false, created_at: '2026-12-06T00:00:00Z' },
    ])
    renderTools()
    await screen.findByText('Calculator')
    const select = screen.getByLabelText('Filter by type') as HTMLSelectElement
    expect(Array.from(select.options).map((o) => o.value)).toEqual([
      'all', 'builtin', 'connector', 'custom', 'http', 'mcp', 'python', 'webhook',
    ])
    // Disabled python tool is hidden unfiltered, found by its type.
    expect(screen.queryByText('Orders Summary (Python)')).not.toBeInTheDocument()
    await user.selectOptions(select, 'python')
    expect(screen.getByText('Orders Summary (Python)')).toBeInTheDocument()
    expect(screen.getByText('disabled')).toBeInTheDocument()
    expect(screen.queryByText('Calculator')).not.toBeInTheDocument()
    expect(screen.queryByText('Fetcher')).not.toBeInTheDocument()
  })
})
