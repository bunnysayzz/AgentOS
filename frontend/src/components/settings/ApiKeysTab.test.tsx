import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import ApiKeysTab from './ApiKeysTab'
import { useToastStore } from '@/stores/toastStore'
import { keys as queryKeys } from '@/api/keys'

vi.mock('@/services/api', () => ({
  default: { get: vi.fn(), post: vi.fn(), delete: vi.fn() },
}))

vi.mock('@/services/graphql', () => ({
  fetchApiKeys: vi.fn(),
}))

vi.mock('@/stores/confirmStore', () => ({
  confirm: { danger: (_title: string, _msg: string, fn: () => void) => fn() },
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
    fireEvent.click(screen.getByRole('button', { name: /Create key/ }))
    await waitFor(() => expect(screen.getByText('New API Key')).toBeInTheDocument())
  }

  it('shows the three scopes with plain language, least privilege by default', async () => {
    await openCreateForm()
    // Read + Write on, Admin off: a new key should not be able to
    // mint or revoke other keys unless someone asks for that.
    expect(screen.getByRole('checkbox', { name: /Read/ })).toBeChecked()
    expect(screen.getByRole('checkbox', { name: /Write/ })).toBeChecked()
    expect(screen.getByRole('checkbox', { name: /Admin/ })).not.toBeChecked()
    // Expiry defaults to 90 days so a forgotten key does not live forever.
    expect(screen.getByLabelText('Expiration')).toHaveValue('90')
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
    fireEvent.click(screen.getByRole('button', { name: 'Create' }))
    await waitFor(() => expect(api.post).toHaveBeenCalled())
    const [url, body] = (api.post as any).mock.calls[0]
    expect(url).toBe('/api-keys/')
    expect(body.name).toBe('CI key')
    expect(body.scopes).toEqual(['read', 'write'])
    // Default expiry is about 90 days out, sent as a real timestamp.
    const days = (new Date(body.expires_at).getTime() - Date.now()) / 86400000
    expect(days).toBeGreaterThan(89)
    expect(days).toBeLessThan(91)
    // Show-once panel: copy affordance plus the only-time warning.
    await waitFor(() => expect(screen.getByText('Save your key')).toBeInTheDocument())
    expect(screen.getByText(/only time the full key is shown/)).toBeInTheDocument()
    await waitFor(() =>
      expect(screen.getByText(/Scopes granted: Read, Write/)).toBeInTheDocument(),
    )
  })

  it('shows the just-created key in the list before the refetch lands', async () => {
    // First load: no keys. The refetch after create hangs, so only
    // the cache insert can put the new row under the show-once panel.
    ;(fetchApiKeys as any)
      .mockResolvedValueOnce([])
      .mockImplementationOnce(() => new Promise(() => {}))
    ;(api.post as any).mockResolvedValue({
      data: {
        id: '9', name: 'CI key', key_prefix: 'agos_ab12', is_active: true,
        scopes: 'read,write', last_used_at: null, expires_at: null,
        created_at: '2026-12-06T00:00:00Z', full_key: 'agos_ab12_secret',
      },
    })
    await openCreateForm()
    fireEvent.change(screen.getByPlaceholderText('e.g., Production CI'), {
      target: { value: 'CI key' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Create' }))
    await waitFor(() => expect(screen.getByText('Save your key')).toBeInTheDocument())
    // Row in the list as well as the show-once panel, no empty text.
    expect(screen.getAllByText('CI key').length).toBeGreaterThanOrEqual(2)
    expect(screen.queryByText(/No active keys/)).not.toBeInTheDocument()
    expect(screen.queryByText(/No API keys yet/)).not.toBeInTheDocument()
    const cached = queryClient.getQueryData(queryKeys.apiKeys) as Record<string, unknown>[]
    expect(cached.map((k) => k.id)).toEqual(['9'])
    expect(cached[0]).not.toHaveProperty('full_key')
  })

  it('revoking marks the key revoked before the refetch lands', async () => {
    // Refetch after revoke hangs: only the cache update can move
    // the row out of Active under the success toast (#462).
    ;(fetchApiKeys as any)
      .mockResolvedValueOnce([
        {
          id: '1', name: 'Grace key', key_prefix: 'agos_1111', is_active: true,
          scopes: 'read', last_used_at: null, expires_at: null,
          created_at: '2026-12-06T00:00:00Z',
        },
      ])
      .mockImplementationOnce(() => new Promise(() => {}))
    ;(api.delete as any).mockResolvedValue({ data: {} })
    renderPage()
    await waitFor(() => expect(screen.getByText('Grace key')).toBeInTheDocument())
    fireEvent.click(screen.getByRole('button', { name: 'Revoke' }))
    await waitFor(() => expect(screen.getByText('Revoked keys')).toBeInTheDocument())
    const cached = queryClient.getQueryData(queryKeys.apiKeys) as { is_active: boolean }[]
    expect(cached[0].is_active).toBe(false)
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
      // Live data the guide renders from: tools off the MCP server
      // and servers for the configured list.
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
    expect(screen.getAllByText(/\/graphql/).length).toBeGreaterThan(0)
    // REST is internal only: the guide never shows a REST snippet.
    expect(screen.queryByText(/\/api\/v1\//)).not.toBeInTheDocument()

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

describe('ApiKeys page layout', () => {
  beforeEach(() => {
    useToastStore.getState().clearToasts()
    queryClient.clear()
    vi.clearAllMocks()
    ;(api.get as any).mockImplementation(() => Promise.resolve({ data: [] }))
    Object.assign(navigator, {
      clipboard: { writeText: vi.fn().mockResolvedValue(undefined) },
    })
  })

  it('keys come first, one create button, no dead buttons', async () => {
    ;(fetchApiKeys as any).mockResolvedValue([
      {
        id: '1',
        name: 'CI key',
        key_prefix: 'agos_1111',
        is_active: true,
        scopes: 'read,write',
        last_used_at: null,
        expires_at: new Date(Date.now() + 90 * 86400000).toISOString(),
        created_at: '2026-12-06T00:00:00Z',
      },
      {
        id: '2',
        name: 'Old key',
        key_prefix: 'agos_2222',
        is_active: false,
        scopes: 'read',
        last_used_at: '2026-12-10T00:00:00Z',
        expires_at: null,
        created_at: '2026-12-01T00:00:00Z',
      },
    ])
    renderPage()
    await waitFor(() => expect(screen.getByText('CI key')).toBeInTheDocument())

    // Exactly one create entry point on the whole tab.
    expect(screen.getAllByRole('button', { name: /Create key/ })).toHaveLength(1)
    // The old duplicate link and the raw endpoint link are gone.
    expect(screen.queryByText('Create an API key')).not.toBeInTheDocument()
    expect(screen.queryByText(/landing page/)).not.toBeInTheDocument()

    // Keys list sits above the connect section in the document.
    const keysHeading = screen.getByRole('heading', { name: 'Your API keys' })
    const connectHeading = screen.getByRole('heading', { name: 'Connect a client' })
    expect(
      keysHeading.compareDocumentPosition(connectHeading) &
        Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy()
    expect(
      screen.getByText('CI key').compareDocumentPosition(connectHeading) &
        Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy()

    // Row metadata: masked prefix, scopes, last used, expiry, revoke.
    expect(screen.getByText(/agos_1111/)).toBeInTheDocument()
    expect(screen.getByText('Last used Never')).toBeInTheDocument()
    expect(screen.getByText(/Expires/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Revoke' })).toBeInTheDocument()

    // Revoked keys are separated under their own heading.
    expect(screen.getByText('Revoked keys')).toBeInTheDocument()
    expect(screen.getByText('Old key')).toBeInTheDocument()
    expect(screen.getByText('Revoked')).toBeInTheDocument()
    expect(screen.getByText('Never expires')).toBeInTheDocument()
  })

  it('rotated keys show a grace chip, until or ended (#457)', async () => {
    const future = new Date(Date.now() + 86400000).toISOString()
    const past = new Date(Date.now() - 86400000).toISOString()
    ;(fetchApiKeys as any).mockResolvedValue([
      {
        id: '1', name: 'In grace', key_prefix: 'agos_1111', is_active: true,
        scopes: 'read', last_used_at: null, expires_at: null,
        created_at: '2026-12-06T00:00:00Z', grace_expires_at: future,
        rotated_to: '2',
      },
      {
        id: '3', name: 'Grace over', key_prefix: 'agos_3333', is_active: true,
        scopes: 'read', last_used_at: null, expires_at: null,
        created_at: '2026-12-06T00:00:00Z', grace_expires_at: past,
        rotated_to: '4',
      },
    ])
    renderPage()
    expect(await screen.findByText(/Grace until/)).toBeInTheDocument()
    expect(screen.getByText(/Grace ended/)).toBeInTheDocument()
  })

  it('a revoked key shows no grace chip, an active one still does (#522)', async () => {
    const future = new Date(Date.now() + 86400000).toISOString()
    ;(fetchApiKeys as any).mockResolvedValue([
      {
        id: '1', name: 'Revoked in grace', key_prefix: 'agos_1111', is_active: false,
        scopes: 'read', last_used_at: null, expires_at: null,
        created_at: '2026-12-06T00:00:00Z', grace_expires_at: future,
        rotated_to: '2',
      },
      {
        id: '3', name: 'Active in grace', key_prefix: 'agos_3333', is_active: true,
        scopes: 'read', last_used_at: null, expires_at: null,
        created_at: '2026-12-06T00:00:00Z', grace_expires_at: future,
        rotated_to: '4',
      },
    ])
    renderPage()
    expect(await screen.findByText('Revoked in grace')).toBeInTheDocument()
    expect(screen.getByText('Revoked')).toBeInTheDocument()
    // Only the active key is in grace; revoke beats the grace date
    // the row still carries.
    expect(screen.getAllByText(/Grace until/)).toHaveLength(1)
  })

  it('revoking the just-created key clears the show-once reveal (#522)', async () => {
    ;(fetchApiKeys as any)
      .mockResolvedValueOnce([])
      .mockImplementation(() => new Promise(() => {}))
    ;(api.post as any).mockResolvedValue({
      data: {
        id: '9', name: 'CI key', key_prefix: 'agos_ab12', is_active: true,
        scopes: 'read,write', last_used_at: null, expires_at: null,
        created_at: '2026-12-06T00:00:00Z', full_key: 'agos_ab12_secret',
      },
    })
    ;(api.delete as any).mockResolvedValue({ data: {} })
    renderPage()
    await waitFor(() => expect(screen.getByText(/Manage API keys/)).toBeInTheDocument())
    fireEvent.click(screen.getByRole('button', { name: /Create key/ }))
    fireEvent.change(await screen.findByPlaceholderText('e.g., Production CI'), {
      target: { value: 'CI key' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Create' }))
    expect(await screen.findByText('Save your key')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Revoke' }))
    await waitFor(() => expect(screen.queryByText('Save your key')).not.toBeInTheDocument())
    expect(screen.getByText('Revoked keys')).toBeInTheDocument()
  })

  it('rotate then revoke the new key clears its reveal too (#522)', async () => {
    ;(fetchApiKeys as any)
      .mockResolvedValueOnce([
        {
          id: '1', name: 'Old key', key_prefix: 'agos_1111', is_active: true,
          scopes: 'read', last_used_at: null, expires_at: null,
          created_at: '2026-12-06T00:00:00Z',
        },
      ])
      .mockImplementation(() => new Promise(() => {}))
    ;(api.post as any).mockResolvedValue({
      data: {
        id: '2', name: 'Old key', key_prefix: 'agos_2222', is_active: true,
        scopes: 'read', last_used_at: null, expires_at: null,
        created_at: '2026-12-07T00:00:00Z', full_key: 'agos_2222_secret',
        rotated_from: '1',
      },
    })
    ;(api.delete as any).mockResolvedValue({ data: {} })
    renderPage()
    expect(await screen.findByText('Old key')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Rotate' }))
    expect(await screen.findByText('Save your key')).toBeInTheDocument()
    // The rotated-in key has its own row and Revoke button at once,
    // ahead of the old key still in grace.
    const revokeButtons = screen.getAllByRole('button', { name: 'Revoke' })
    expect(revokeButtons).toHaveLength(2)

    fireEvent.click(revokeButtons[0])
    await waitFor(() => expect(screen.queryByText('Save your key')).not.toBeInTheDocument())
    expect(api.delete).toHaveBeenCalledWith('/api-keys/2')
    expect(screen.getByText('Revoked keys')).toBeInTheDocument()
  })

  it('empty state points at the one create button instead of adding another', async () => {
    ;(fetchApiKeys as any).mockResolvedValue([])
    renderPage()
    await waitFor(() => expect(screen.getByText('No API keys yet')).toBeInTheDocument())
    expect(screen.getAllByRole('button', { name: /Create key/ })).toHaveLength(1)
  })
})
