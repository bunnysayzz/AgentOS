import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import InviteAccept from './InviteAccept'
import { useAuthStore } from '@/stores/authStore'

vi.mock('@/services/api', () => ({
  default: { get: vi.fn(), post: vi.fn() },
}))

import api from '@/services/api'

const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })

const preview = {
  id: 'inv-1',
  workspace_id: 'ws-1',
  workspace_name: 'Test Workspace',
  email: 'friend@example.com',
  role: 'member',
  invited_by_name: 'Test User',
  expires_at: '2026-12-12T00:00:00Z',
  created_at: '2026-12-05T00:00:00Z',
}

function renderAccept() {
  return render(
    <MemoryRouter initialEntries={['/invite/tok-abc']}>
      <QueryClientProvider client={queryClient}>
        <Routes>
          <Route path="/invite/:token" element={<InviteAccept />} />
        </Routes>
      </QueryClientProvider>
    </MemoryRouter>,
  )
}

describe('InviteAccept', () => {
  beforeEach(() => {
    queryClient.clear()
    vi.clearAllMocks()
    useAuthStore.setState({
      accessToken: 'tok', refreshToken: '', isAuthenticated: true,
      user: { id: 'u-friend', email: 'friend@example.com', username: 'friend', fullName: 'Friend' },
    })
    ;(api.get as any).mockResolvedValue({ data: preview })
    ;(api.post as any).mockResolvedValue({ data: { id: 'm-1', workspace_id: 'ws-1', user_id: 'u-friend', role: 'member' } })
  })

  it('shows the workspace and inviter, and accepts', async () => {
    renderAccept()
    expect(await screen.findByText(/Test User invited you to join/)).toBeInTheDocument()
    expect(screen.getByText('Test Workspace')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: /accept invite/i }))
    await waitFor(() => {
      expect(api.post).toHaveBeenCalledWith('/invites/tok-abc/accept')
    })
    expect(await screen.findByText(/You joined/)).toBeInTheDocument()
  })

  it('declines', async () => {
    renderAccept()
    fireEvent.click(await screen.findByRole('button', { name: /decline/i }))
    await waitFor(() => {
      expect(api.post).toHaveBeenCalledWith('/invites/tok-abc/decline')
    })
    expect(await screen.findByText(/Invite declined/)).toBeInTheDocument()
  })

  it('blocks accept when the signed-in email does not match the invite', async () => {
    useAuthStore.setState({
      accessToken: 'tok', refreshToken: '', isAuthenticated: true,
      user: { id: 'u-other', email: 'someone-else@example.com', username: 'other', fullName: 'Other' },
    })
    renderAccept()
    expect(await screen.findByText(/signed in as/)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /accept invite/i })).not.toBeInTheDocument()
  })

  it('says plainly when the link is expired', async () => {
    ;(api.get as any).mockRejectedValue({ response: { status: 410, data: { detail: 'This invite link has expired' } } })
    renderAccept()
    expect(await screen.findByText(/has expired or was already used/)).toBeInTheDocument()
  })

  it('asks signed-out users to sign in', async () => {
    useAuthStore.setState({
      accessToken: null, refreshToken: null, isAuthenticated: false, user: null, justSignedIn: false,
    })
    renderAccept()
    expect(await screen.findByText(/Sign in to accept/)).toBeInTheDocument()
    expect(api.get).not.toHaveBeenCalled()
  })
})
