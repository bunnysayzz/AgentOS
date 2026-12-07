import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import ApiKeysTab from './ApiKeysTab'
import { useToastStore } from '@/stores/toastStore'

vi.mock('@/services/api', () => ({
  default: { get: vi.fn(), post: vi.fn(), delete: vi.fn() },
}))

vi.mock('@/services/graphql', () => ({
  fetchApiKeys: vi.fn(),
}))

import api from '@/services/api'
import { fetchApiKeys } from '@/services/graphql'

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

describe('API key scopes', () => {
  beforeEach(() => {
    useToastStore.getState().clearToasts()
    queryClient.clear()
    vi.clearAllMocks()
    ;(api.get as any).mockImplementation(() => Promise.resolve({ data: [] }))
    Object.assign(navigator, {
      clipboard: { writeText: vi.fn().mockResolvedValue(undefined) },
    })
  })

  async function openCreateForm() {
    renderPage()
    await waitFor(() => expect(screen.getByText(/Manage API keys/)).toBeInTheDocument())
    fireEvent.click(screen.getAllByRole('button', { name: /Create Key/ })[0])
    await waitFor(() => expect(screen.getByText('New API Key')).toBeInTheDocument())
  }

  it('shows the three scopes with plain language, all checked by default', async () => {
    await openCreateForm()
    for (const name of [/Read/, /Write/, /Admin/]) {
      expect(screen.getByRole('checkbox', { name })).toBeChecked()
    }
    expect(screen.getByText(/View workspaces, agents, runs, and costs/)).toBeInTheDocument()
    expect(screen.getByText(/Create and run things, including agent runs and chats/)).toBeInTheDocument()
    expect(screen.getByText(/Manage members, budgets, and other API keys/)).toBeInTheDocument()
  })

  it('creating a key sends the selected scopes', async () => {
    ;(api.post as any).mockResolvedValue({
      data: {
        id: '1',
        name: 'CI key',
        key_prefix: 'agos_ab12',
        is_active: true,
        scopes: 'read,write',
        last_used_at: null,
        expires_at: null,
        created_at: '2026-12-06T00:00:00Z',
        full_key: 'agos_ab12_secret',
      },
    })
    await openCreateForm()
    fireEvent.change(screen.getByPlaceholderText('e.g., Production CI'), {
      target: { value: 'CI key' },
    })
    fireEvent.click(screen.getByRole('checkbox', { name: /Admin/ }))
    fireEvent.click(screen.getByRole('button', { name: 'Create' }))
    await waitFor(() =>
      expect(api.post).toHaveBeenCalledWith('/api-keys/', {
        name: 'CI key',
        scopes: ['read', 'write'],
      }),
    )
    await waitFor(() =>
      expect(screen.getByText('Scopes granted: Read, Write')).toBeInTheDocument(),
    )
  })

  it('lists each key with its scopes', async () => {
    ;(fetchApiKeys as any).mockResolvedValue([
      {
        id: '1',
        name: 'Read key',
        key_prefix: 'agos_1111',
        is_active: true,
        scopes: 'read,write',
        last_used_at: null,
        expires_at: null,
        created_at: '2026-12-06T00:00:00Z',
      },
      {
        id: '2',
        name: 'Legacy key',
        key_prefix: 'agos_2222',
        is_active: true,
        scopes: null,
        last_used_at: null,
        expires_at: null,
        created_at: '2026-12-06T00:00:00Z',
      },
    ])
    renderPage()
    await waitFor(() => expect(screen.getByText('Scopes: Read, Write')).toBeInTheDocument())
    expect(screen.getByText('Scopes: Full access')).toBeInTheDocument()
  })

  it('shows a "Your API keys" heading above the key list, including revoked keys', async () => {
    ;(fetchApiKeys as any).mockResolvedValue([
      {
        id: '1',
        name: 'test',
        key_prefix: 'agos_9999',
        is_active: false,
        scopes: 'read',
        last_used_at: null,
        expires_at: null,
        created_at: '2026-12-06T00:00:00Z',
      },
    ])
    renderPage()
    await waitFor(() => expect(screen.getByText('test')).toBeInTheDocument())
    expect(screen.getByText('Revoked')).toBeInTheDocument()
    const heading = screen.getByRole('heading', { name: 'Your API keys' })
    expect(heading).toBeInTheDocument()
    // The heading sits above the key card in the document.
    expect(
      heading.compareDocumentPosition(screen.getByText('test')) &
        Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy()
  })
})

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

  it('snippets wrap at word boundaries instead of breaking words mid-word', async () => {
    renderPage()
    await waitFor(() => expect(screen.getByText('Connect an AI agent')).toBeInTheDocument())

    // "Tell your agent" is prose: it must wrap on word boundaries, so
    // "workspace" never splits across lines.
    const pre = screen.getByText(/Connect to my AgentOS MCP server/).closest('pre')
    expect(pre).not.toBeNull()
    expect(pre!.className).toContain('break-words')
    expect(pre!.className).not.toContain('break-all')
  })

  it('tool names sit in a fixed column so descriptions align', async () => {
    renderPage()
    await waitFor(() => expect(screen.getByText('list_workspaces')).toBeInTheDocument())

    const row = screen.getByText('list_workspaces').closest('li')
    expect(row).not.toBeNull()
    expect(row!.className).toContain('grid-cols-[11rem_minmax(0,1fr)]')
  })
})
