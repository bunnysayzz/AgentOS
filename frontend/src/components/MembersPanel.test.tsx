import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import MembersPanel, { inviteEmailError } from './MembersPanel'
import { useAuthStore } from '@/stores/authStore'

vi.mock('@/services/api', () => ({
  default: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), delete: vi.fn() },
}))

import api from '@/services/api'

function renderPanel() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  })
  return render(
    <MemoryRouter>
      <QueryClientProvider client={queryClient}>
        <MembersPanel
          workspaceId="ws-1"
          workspaceName="My Workspace"
          isPersonal={false}
          myRole="owner"
        />
      </QueryClientProvider>
    </MemoryRouter>,
  )
}

describe('MembersPanel', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    useAuthStore.setState({
      isAuthenticated: true,
      user: { id: 'u-owner', email: 'o@b.com', username: 'owner', fullName: 'Owner' } as never,
    })
  })

  it('shows loading states instead of empty members and invites (#455)', () => {
    ;(api.get as any).mockImplementation(() => new Promise(() => {}))
    renderPanel()
    expect(screen.getByText('Loading members...')).toBeInTheDocument()
    expect(screen.getByText('Loading invites...')).toBeInTheDocument()
    expect(screen.queryByText(/Members \(0\)/)).not.toBeInTheDocument()
    expect(screen.queryByText(/Pending invites \(0\)/)).not.toBeInTheDocument()
    expect(screen.queryByText(/No members yet/)).not.toBeInTheDocument()
    expect(screen.queryByText(/No pending invites/)).not.toBeInTheDocument()
  })

  it('invalid invite email gets an inline error, no silent disabled button (#537)', async () => {
    expect(inviteEmailError('not-an-email')).toMatch(/does not look like an email/)
    expect(inviteEmailError('a@b')).toMatch(/does not look like an email/)
    expect(inviteEmailError('ada@example.com')).toBe('')
    const user = userEvent.setup()
    ;(api.get as any).mockImplementation((url: string) => {
      if (url.endsWith('/members')) return Promise.resolve({ data: [{ user_id: 'u-owner', role: 'owner', username: 'owner', email: 'o@b.com' }] })
      if (url.endsWith('/team/invites')) return Promise.resolve({ data: [] })
      if (url.endsWith('/transfer')) return Promise.resolve({ data: { transfer: null } })
      return Promise.resolve({ data: [] })
    })
    renderPanel()
    const input = await screen.findByLabelText('Invite email')
    await user.type(input, 'not-an-email')
    const button = screen.getByRole('button', { name: /create invite link/i })
    expect(button).toBeEnabled()
    await user.click(button)
    const error = await screen.findByRole('alert')
    expect(error).toHaveTextContent(/does not look like an email address/)
    expect(input).toHaveAttribute('aria-invalid', 'true')
    expect(api.post).not.toHaveBeenCalled()
  })

  it('clears the one-time invite link when that invite is revoked (#455)', async () => {
    const user = userEvent.setup()
    ;(api.get as any).mockImplementation((url: string) => {
      if (url.endsWith('/members')) {
        return Promise.resolve({
          data: [{ user_id: 'u-owner', role: 'owner', username: 'owner', email: 'o@b.com' }],
        })
      }
      if (url.endsWith('/team/invites')) {
        return Promise.resolve({
          data: [{
            id: 'inv-1', email: 'ada@example.com', role: 'member', status: 'pending',
            created_at: '2026-12-26T00:00:00Z', expires_at: '2027-01-02T00:00:00Z',
          }],
        })
      }
      if (url.endsWith('/transfer')) return Promise.resolve({ data: { transfer: null } })
      return Promise.resolve({ data: [] })
    })
    ;(api.post as any).mockImplementation((url: string) => {
      if (url.endsWith('/team/invites')) {
        return Promise.resolve({ data: { id: 'inv-1', invite_token: 'tok-123' } })
      }
      return Promise.resolve({ data: {} })
    })

    renderPanel()
    expect(await screen.findByText('ada@example.com')).toBeInTheDocument()

    await user.type(screen.getByLabelText('Invite email'), 'ada@example.com')
    await user.click(screen.getByRole('button', { name: /create invite link/i }))
    expect(await screen.findByText(/\/invite\/tok-123/)).toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: /revoke/i }))
    await waitFor(() =>
      expect(screen.queryByText(/\/invite\/tok-123/)).not.toBeInTheDocument(),
    )
    expect(api.post).toHaveBeenCalledWith('/workspaces/ws-1/team/invites/inv-1/cancel')
  })
})
