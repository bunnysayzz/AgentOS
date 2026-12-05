import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import Prompts from './Prompts'
import { useWorkspaceStore } from '@/stores/workspaceStore'
import { useAuthStore } from '@/stores/authStore'

vi.mock('@/services/api', () => ({
  default: { get: vi.fn(), post: vi.fn(), delete: vi.fn(), put: vi.fn() },
}))

import api from '@/services/api'

const queryClient = new QueryClient({
  defaultOptions: { queries: { retry: false } },
})

const promptList = [
  { id: 'p1', name: 'Code Review Notes', slug: 'code-review', description: 'Review feedback', current_version: 1, created_at: '2026-08-02T10:00:00Z' },
]

function renderPrompts() {
  return render(
    <MemoryRouter>
      <QueryClientProvider client={queryClient}>
        <Prompts />
      </QueryClientProvider>
    </MemoryRouter>,
  )
}

describe('Prompts new version', () => {
  beforeEach(() => {
    useWorkspaceStore.setState({ selectedWorkspaceId: 'ws1', selectedWorkspaceName: 'Core' })
    useAuthStore.setState({ isAuthenticated: true, user: { id: 'u1', email: 'a@b.c', name: 'A', isSuperuser: false, is_superuser: false, email_verified: true } as never })
    queryClient.clear()
    vi.clearAllMocks()
    ;(api.get as any).mockImplementation((url: string) => {
      if (url === '/workspaces/ws1') return Promise.resolve({ data: { role: 'owner' } })
      if (url === '/workspaces/ws1/prompts') return Promise.resolve({ data: promptList })
      if (url === '/prompts/p1/versions') return Promise.resolve({ data: [] })
      return Promise.resolve({ data: [] })
    })
  })

  it('opens an in-app modal for a new version instead of a native prompt, and saves the typed content', async () => {
    const user = userEvent.setup()
    const nativePrompt = vi.spyOn(window, 'prompt')
    renderPrompts()

    await user.click(await screen.findByText('Code Review Notes'))
    expect(await screen.findByText('Version History')).toBeInTheDocument()

    await user.click(screen.getByText('+ New Version'))

    // In-app modal, not a native window.prompt box.
    expect(nativePrompt).not.toHaveBeenCalled()
    expect(screen.getByText('New Version')).toBeInTheDocument()
    const box = screen.getByPlaceholderText(/You are a \{\{role\}\} assistant/)
    await user.type(box, 'You are a strict reviewer.')
    await user.click(screen.getByText('Create version'))

    await waitFor(() =>
      expect(api.post).toHaveBeenCalledWith('/prompts/p1/versions', { content: 'You are a strict reviewer.' }),
    )
    expect(screen.queryByText('New Version')).not.toBeInTheDocument()
  }, 15000)

  it('cancel closes the modal without saving', async () => {
    const user = userEvent.setup()
    renderPrompts()

    await user.click(await screen.findByText('Code Review Notes'))
    await user.click(await screen.findByText('+ New Version'))
    expect(screen.getByText('New Version')).toBeInTheDocument()
    await user.click(screen.getByText('Cancel'))

    expect(screen.queryByText('New Version')).not.toBeInTheDocument()
    expect(api.post).not.toHaveBeenCalled()
  })
})
