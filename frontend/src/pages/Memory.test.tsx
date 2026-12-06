import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import Memory from './Memory'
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
    useWorkspaceStore.setState({ selectedWorkspaceId: 'ws1', selectedWorkspaceName: 'Core' })
    queryClient.clear()
    vi.clearAllMocks()
  })

  it('lists sessions from the server with preview, agent, count and full ID', async () => {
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
    // Full IDs are visible (copyable), not truncated to 12 chars.
    expect(screen.getByText('sess-aaaa1111')).toBeInTheDocument()
    expect(screen.getByText('sess-bbbb2222')).toBeInTheDocument()
    expect(screen.getByLabelText('Copy session ID sess-aaaa1111')).toBeInTheDocument()
    // Sessions exist, so the hint may point at the list above.
    expect(screen.getByText(/Pick a session above/)).toBeInTheDocument()
  })

  it('opens a session by clicking its row and shows importance stars', async () => {
    const user = userEvent.setup()
    ;(fetchMemorySessions as any).mockResolvedValue(sessionSummaries)
    ;(fetchMemorySessionEntries as any).mockResolvedValue(sessionEntries)
    ;(api.get as any).mockImplementation((url: string) => {
      if (url.endsWith('/agents/')) return Promise.resolve({ data: agents })
      return Promise.resolve({ data: [] })
    })

    renderMemory()

    await user.click(await screen.findByText('First message'))

    expect(await screen.findByText(/★ 0.4/)).toBeInTheDocument()
    await waitFor(() =>
      expect(fetchMemorySessionEntries).toHaveBeenCalledWith({ workspaceId: 'ws1', sessionId: 'sess-aaaa1111' }),
    )
  })

  it('shows an honest empty state when there are no sessions', async () => {
    ;(fetchMemorySessions as any).mockResolvedValue([])
    ;(api.get as any).mockImplementation((url: string) => {
      if (url.endsWith('/agents/')) return Promise.resolve({ data: [] })
      return Promise.resolve({ data: [] })
    })

    renderMemory()

    expect(await screen.findByText(/No sessions yet/)).toBeInTheDocument()
    expect(screen.getByPlaceholderText(/Jump to a session by ID/)).toBeInTheDocument()
    expect(screen.getByText(/Session IDs are created by agent chats/)).toBeInTheDocument()
    // No session list exists in the empty state, so the hint must not
    // tell the user to pick a session above.
    expect(screen.queryByText(/Pick a session above/)).not.toBeInTheDocument()
    expect(screen.getByText(/No sessions here yet/)).toBeInTheDocument()
  })
})
