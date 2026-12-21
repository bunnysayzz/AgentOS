import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import Memory from './Memory'
import { useAuthStore } from '@/stores/authStore'
import { useWorkspaceStore } from '@/stores/workspaceStore'

vi.mock('@/services/api', () => ({
  default: { get: vi.fn(), post: vi.fn(), delete: vi.fn() },
}))

vi.mock('@/services/graphql', () => ({
  fetchMemorySessions: vi.fn(),
  fetchMemorySessionEntries: vi.fn(),
  fetchMemorySearch: vi.fn(),
}))

import api from '@/services/api'
import { fetchMemorySessionEntries, fetchMemorySessions } from '@/services/graphql'

const queryClient = new QueryClient({
  defaultOptions: { queries: { retry: false } },
})

const sessionSummaries = [
  { session_id: 'sess-aaaa1111', entry_count: 2, first_created_at: '2026-08-02T10:00:00Z', last_created_at: '2026-08-03T10:00:00Z', agent_ids: ['agent-1'], preview: 'First message' },
  { session_id: 'sess-bbbb2222', entry_count: 1, first_created_at: '2026-08-01T10:00:00Z', last_created_at: '2026-08-01T10:00:00Z', agent_ids: [], preview: 'Older session' },
]

const agents = [
  { id: 'agent-1', name: 'Research Analyst' },
]

const sessionEntries = [
  { id: 'e1', session_id: 'sess-aaaa1111', role: 'user', content: 'First message', memory_type: 'conversation', importance_score: 0.4, created_at: '2026-08-02T10:00:00Z' },
]

function renderMemory() {
  return render(
    <MemoryRouter>
      <QueryClientProvider client={queryClient}>
        <Memory />
      </QueryClientProvider>
    </MemoryRouter>,
  )
}

describe('Memory', () => {
  beforeEach(() => {
    useWorkspaceStore.setState({ selectedWorkspaceId: 'ws1' })
    useAuthStore.setState({ isAuthenticated: true, user: { id: 'u1', email: 'a@b.c', name: 'A', isSuperuser: true } as never })
    queryClient.clear()
    vi.clearAllMocks()
  })

  it('lists sessions from the server with preview, agent, count and date, and no raw IDs', async () => {
    ;(fetchMemorySessions as any).mockResolvedValue(sessionSummaries)
    ;(api.get as any).mockImplementation((url: string) => {
      if (url.endsWith('/agents/')) return Promise.resolve({ data: agents })
      return Promise.resolve({ data: [] })
    })

    renderMemory()

    expect(await screen.findByText('First message')).toBeInTheDocument()
    expect(screen.getByText('Older session')).toBeInTheDocument()
    expect(screen.getByText(/Research Analyst · 2 entries/)).toBeInTheDocument()
    expect(screen.getByText(/No agent · 1 entry/)).toBeInTheDocument()
    // Sessions are titled by their first message and date, never by
    // ID: no raw UUID and no copy button anywhere on the row.
    expect(screen.queryByText('sess-aaaa1111')).not.toBeInTheDocument()
    expect(screen.queryByText('sess-bbbb2222')).not.toBeInTheDocument()
    expect(screen.queryByLabelText(/Copy session ID/)).not.toBeInTheDocument()
    expect(screen.getByText(/started 8\/2\/2026/)).toBeInTheDocument()
  })

  it('opens a session by clicking its row, with no importance stars', async () => {
    const user = userEvent.setup()
    ;(fetchMemorySessions as any).mockResolvedValue(sessionSummaries)
    ;(fetchMemorySessionEntries as any).mockResolvedValue(sessionEntries)
    ;(api.get as any).mockImplementation((url: string) => {
      if (url.endsWith('/agents/')) return Promise.resolve({ data: agents })
      return Promise.resolve({ data: [] })
    })

    renderMemory()

    await user.click(await screen.findByText('First message'))

    // The entry renders (row title + entry content), and the star
    // score is gone: it explained nothing and was not actionable.
    expect(screen.getAllByText('First message')).toHaveLength(2)
    expect(screen.queryByText(/★/)).not.toBeInTheDocument()
    await waitFor(() =>
      expect(fetchMemorySessionEntries).toHaveBeenCalledWith({ workspaceId: 'ws1', sessionId: 'sess-aaaa1111' }),
    )
  })

  it('shows the manual entry form even with no sessions', async () => {
    ;(fetchMemorySessions as any).mockResolvedValue([])
    ;(api.get as any).mockImplementation((url: string) => {
      if (url.endsWith('/agents/')) return Promise.resolve({ data: [] })
      return Promise.resolve({ data: [] })
    })

    renderMemory()

    expect(await screen.findByTestId('memory-empty-guidance')).toBeInTheDocument()
    expect(screen.getByText(/Save a first entry above/)).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Playground' })).toBeInTheDocument()
    expect(screen.getByText('New memory entry')).toBeInTheDocument()
    expect(screen.getByPlaceholderText(/Write something to remember/)).toBeInTheDocument()
    expect(screen.getByPlaceholderText(/Session name/)).toBeInTheDocument()
  })

  it('saves a manual entry into a named session and opens it', async () => {
    const user = userEvent.setup()
    const saved = { id: 'e-new', session_id: 'launch-notes', role: 'user', content: 'Remember the launch date', memory_type: 'conversation', created_at: '2026-12-09T10:00:00Z' }
    ;(fetchMemorySessions as any).mockResolvedValue([])
    ;(fetchMemorySessionEntries as any).mockResolvedValue([saved])
    ;(api.get as any).mockImplementation((url: string) => {
      if (url.endsWith('/agents/')) return Promise.resolve({ data: [] })
      return Promise.resolve({ data: [] })
    })
    ;(api.post as any).mockResolvedValue({ data: saved })

    renderMemory()

    await user.type(screen.getByPlaceholderText(/Session name/), 'Launch notes')
    await user.type(screen.getByPlaceholderText(/Write something to remember/), 'Remember the launch date')
    await user.click(screen.getByRole('button', { name: /Save entry/ }))

    await waitFor(() =>
      expect(api.post).toHaveBeenCalledWith('/workspaces/ws1/memory', {
        session_id: 'launch-notes', role: 'user', content: 'Remember the launch date', memory_type: 'conversation',
      }),
    )
    // The new session opens at once, showing the entry just saved.
    expect(await screen.findByText('Remember the launch date')).toBeInTheDocument()
  })

  it('shows an honest empty state when there are no sessions', async () => {
    ;(fetchMemorySessions as any).mockResolvedValue([])
    ;(api.get as any).mockImplementation((url: string) => {
      if (url.endsWith('/agents/')) return Promise.resolve({ data: [] })
      return Promise.resolve({ data: [] })
    })

    renderMemory()

    expect(await screen.findByTestId('memory-empty-guidance')).toBeInTheDocument()
    // No ID box any more: sessions are picked from the list above,
    // never pasted in.
    expect(screen.queryByPlaceholderText(/Jump to a session by ID/)).not.toBeInTheDocument()
    expect(screen.queryByText(/Session IDs are created by agent chats/)).not.toBeInTheDocument()
  })
})

