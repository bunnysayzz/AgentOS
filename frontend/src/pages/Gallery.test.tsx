import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import Gallery from './Gallery'
import { useAuthStore } from '@/stores/authStore'
import { useWorkspaceStore } from '@/stores/workspaceStore'

vi.mock('@/services/api', () => ({
  default: { get: vi.fn(), post: vi.fn() },
}))

vi.mock('@/services/graphql', () => ({
  fetchGalleryAgents: vi.fn(),
}))

import api from '@/services/api'
import { fetchGalleryAgents } from '@/services/graphql'

const queryClient = new QueryClient({
  defaultOptions: { queries: { retry: false } },
})

const publishedAgents = [
  {
    id: 'agent-1',
    name: 'PR Summarizer',
    description: 'Drafts pull-request summaries from diffs.',
    system_prompt: 'Summarize the changes in this diff.',
    model_provider: 'openai',
    model_name: 'gpt-4o-mini',
    status: 'active',
    author_username: 'dev',
    workspace_name: 'Core',
    published_at: '2026-08-01T00:00:00Z',
  },
]

function renderGallery(initialEntries = ['/gallery']) {
  return render(
    <MemoryRouter initialEntries={initialEntries}>
      <QueryClientProvider client={queryClient}>
        <Routes>
          <Route path="/gallery" element={<Gallery />} />
          <Route path="/login" element={<div>login-marker</div>} />
          <Route path="/agents" element={<div>agents-marker</div>} />
          <Route path="/agents/:id" element={<div>agent-detail-marker</div>} />
        </Routes>
      </QueryClientProvider>
    </MemoryRouter>,
  )
}

describe('Gallery', () => {
  beforeEach(() => {
    useAuthStore.setState({
      accessToken: null,
      refreshToken: null,
      user: null,
      isAuthenticated: false,
    })
    useWorkspaceStore.setState({ selectedWorkspaceId: 'ws-selected' })
    queryClient.clear()
    vi.clearAllMocks()
    ;(fetchGalleryAgents as any).mockResolvedValue(publishedAgents)
  })

  it('renders published agents from the public gallery', async () => {
    renderGallery()

    expect(await screen.findByText('PR Summarizer')).toBeInTheDocument()
    expect(screen.getByText(/Drafts pull-request summaries/)).toBeInTheDocument()
    expect(screen.getByText(/@dev/)).toBeInTheDocument()
    expect(screen.getByText('gpt-4o-mini')).toBeInTheDocument()
    expect(fetchGalleryAgents).toHaveBeenCalled()
  })

  it('opens the detail modal with the system prompt', async () => {
    const user = userEvent.setup()
    renderGallery()

    await user.click(await screen.findByText('PR Summarizer'))

    expect(screen.getByText('System prompt')).toBeInTheDocument()
    expect(screen.getByText(/Summarize the changes in this diff/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /sign in to clone/i })).toBeInTheDocument()
    // Footer actions use the shared button scale, never flex-1
    // pills that wrap long labels into tall blobs.
    for (const name of [/^chat$/i, /sign in to clone/i, /^cancel$/i]) {
      const btn = screen.getByRole('button', { name })
      expect(btn.className).toMatch(/btn-(primary|secondary)/)
      expect(btn.className).not.toContain('flex-1')
      expect(btn.className).not.toContain('py-2.5')
    }
  })

  it('card button opens the detail modal instead of cloning, guests sign in from there', async () => {
    const user = userEvent.setup()
    renderGallery()

    await user.click(await screen.findByRole('button', { name: /view details/i }))

    expect(screen.getByText('System prompt')).toBeInTheDocument()
    expect(screen.getByText(/Summarize the changes in this diff/)).toBeInTheDocument()
    expect(api.post).not.toHaveBeenCalled()

    await user.click(screen.getByRole('button', { name: /sign in to clone/i }))
    expect(await screen.findByText('login-marker')).toBeInTheDocument()
    expect(api.post).not.toHaveBeenCalled()
  })

  it('clones the agent into the workspace when signed in, from the modal', async () => {
    useAuthStore.setState({
      accessToken: 't',
      refreshToken: '',
      user: { id: 'u1', email: 'a@b.com', username: 'a', fullName: 'A' },
      isAuthenticated: true,
    })
    ;(api.post as any).mockResolvedValue({
      data: { id: 'clone-1', name: 'PR Summarizer' },
    })

    const user = userEvent.setup()
    renderGallery()

    await user.click(await screen.findByRole('button', { name: /view details/i }))
    expect(screen.getByText('System prompt')).toBeInTheDocument()
    expect(api.post).not.toHaveBeenCalled()

    await user.click(screen.getByRole('button', { name: /^clone$/i }))

    await waitFor(() => expect(api.post).toHaveBeenCalledWith('/gallery/agent-1/clone', { workspace_id: 'ws-selected' }))
    // Clone lands on the new agent's real detail route
    expect(await screen.findByText('agent-detail-marker')).toBeInTheDocument()
  })

  it('shows an empty state when nothing is published yet', async () => {
    ;(fetchGalleryAgents as any).mockResolvedValue([])

    renderGallery()

    expect(await screen.findByText('No agents published yet')).toBeInTheDocument()
  })
})
