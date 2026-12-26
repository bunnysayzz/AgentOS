import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import Members from './Members'
import { useAuthStore } from '@/stores/authStore'
import { useWorkspaceStore } from '@/stores/workspaceStore'

vi.mock('@/services/api', () => ({
  default: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), delete: vi.fn() },
}))

import api from '@/services/api'

const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })

function renderMembers() {
  return render(
    <MemoryRouter initialEntries={['/members']}>
      <Routes>
        <Route
          path="/members"
          element={
            <QueryClientProvider client={queryClient}>
              <Members />
            </QueryClientProvider>
          }
        />
      </Routes>
    </MemoryRouter>,
  )
}

describe('Members page', () => {
  beforeEach(() => {
    queryClient.clear()
    vi.clearAllMocks()
    useAuthStore.setState({
      accessToken: 'tok', refreshToken: '', isAuthenticated: true,
      user: { id: 'u-owner', email: 'o@b.com', username: 'owner', fullName: 'Owner' },
    })
    useWorkspaceStore.setState({ selectedWorkspaceId: 'ws-1' })
    ;(api.get as any).mockImplementation((url: string) => {
      if (url === '/workspaces/ws-1') {
        return Promise.resolve({ data: { id: 'ws-1', name: 'My Workspace', role: 'owner', is_personal: false } })
      }
      if (url === '/workspaces/ws-1/members') {
        return Promise.resolve({
          data: [
            { user_id: 'u-owner', role: 'owner', username: 'owner', email: 'o@b.com' },
            { user_id: 'u-2', role: 'member', username: 'ada', email: 'ada@example.com' },
          ],
        })
      }
      return Promise.resolve({ data: [] })
    })
  })

  it('transfer is multi-step, never one click', async () => {
    renderMembers()
    fireEvent.click(await screen.findByRole('button', { name: /make owner/i }))
    expect(await screen.findByText(/Step 1 of 3/)).toBeInTheDocument()
    expect(screen.getByText(/never instant/i)).toBeInTheDocument()
    expect(screen.getByLabelText(/revoke my api keys/i)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /continue/i }))
    expect(await screen.findByText(/Step 2 of 3/)).toBeInTheDocument()
    const continueBtn = screen.getByRole('button', { name: /continue/i })
    expect(continueBtn).toBeDisabled()
    fireEvent.change(screen.getByLabelText(/type workspace name/i), { target: { value: 'My Workspace' } })
    fireEvent.change(screen.getByLabelText(/type new owner email/i), { target: { value: 'ada@example.com' } })
    expect(continueBtn).not.toBeDisabled()
    // No transfer call has been made by opening or stepping the modal.
    expect(api.post).not.toHaveBeenCalledWith(
      '/workspaces/ws-1/transfer', expect.anything())
  })

  it('load failure shows error and retry, never not-a-member (#462)', async () => {
    ;(api.get as any).mockRejectedValue(new Error('Daily quota exhausted. Your data is back at 13:30 IST.'))
    renderMembers()
    expect(await screen.findByText(/could not load this workspace/i)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Retry' })).toBeInTheDocument()
    expect(screen.queryByText(/not a member of this workspace/i)).not.toBeInTheDocument()
  })

  it('shows the selected workspace members with remove controls', async () => {
    renderMembers()
    expect(await screen.findByText(/People with access to My Workspace/)).toBeInTheDocument()
    expect(await screen.findByText('ada')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /remove/i })).toBeInTheDocument()
  })
})
