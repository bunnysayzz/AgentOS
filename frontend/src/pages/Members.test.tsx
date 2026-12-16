import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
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

  it('shows the selected workspace members with remove controls', async () => {
    renderMembers()
    expect(await screen.findByText(/People with access to My Workspace/)).toBeInTheDocument()
    expect(await screen.findByText('ada')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /remove/i })).toBeInTheDocument()
  })
})
