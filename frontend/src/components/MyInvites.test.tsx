import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import MyInvites from './MyInvites'

import { useAuthStore } from '@/stores/authStore'

vi.mock('@/services/api', () => ({
  default: { get: vi.fn(), post: vi.fn(), delete: vi.fn() },
}))

vi.mock('@/services/graphql', () => ({
  fetchMyInvites: vi.fn(),
}))

import api from '@/services/api'
import { fetchMyInvites } from '@/services/graphql'

const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })

const invite = {
  id: 'inv-1', workspace_id: 'ws-9', workspace_name: 'Acme',
  email: 'a@b.c', role: 'member', created_at: '2026-12-01T00:00:00Z',
}

function renderInvites() {
  return render(
    <MemoryRouter>
      <QueryClientProvider client={queryClient}>
        <MyInvites emptyText="No pending invites." />
      </QueryClientProvider>
    </MemoryRouter>,
  )
}

describe('MyInvites onward link', () => {
  beforeEach(() => {
    useAuthStore.setState({ isAuthenticated: true, user: { id: 'u1', email: 'a@b.c', name: 'A', isSuperuser: true } as never })
    queryClient.clear()
    vi.clearAllMocks()
    ;(api.post as any).mockResolvedValue({ data: { ok: true } })
  })

  it('shows an Open workspace link to the joined workspace after accepting', async () => {
    const user = userEvent.setup()
    // The accepted invite leaves the list on refresh: first fetch has
    // it, refetches after accept come back empty.
    let calls = 0
    ;(fetchMyInvites as any).mockImplementation(() => {
      calls += 1
      return Promise.resolve(calls === 1 ? [invite] : [])
    })
    renderInvites()

    await user.click(await screen.findByRole('button', { name: /accept/i }))

    const link = await screen.findByRole('link', { name: 'Open workspace' })
    expect(link).toHaveAttribute('href', '/workspaces/ws-9')
    expect(screen.getByText('You joined Acme.')).toBeInTheDocument()
  })

  it('shows no onward link before anything is accepted', async () => {
    ;(fetchMyInvites as any).mockResolvedValue([invite])
    renderInvites()

    await screen.findByRole('button', { name: /accept/i })
    expect(screen.queryByRole('link', { name: 'Open workspace' })).not.toBeInTheDocument()
  })
})
