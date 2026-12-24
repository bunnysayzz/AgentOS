import { beforeEach, describe, expect, it, vi } from 'vitest'
import { renderHook, waitFor } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { useWorkspaceId } from './useWorkspaceId'
import { useAuthStore } from '@/stores/authStore'
import { useWorkspaceStore } from '@/stores/workspaceStore'

vi.mock('@/services/api', () => ({
  default: { get: vi.fn(), post: vi.fn() },
}))

import api from '@/services/api'

const OWN = [
  { id: 'ws-personal', name: 'Personal', slug: 'personal', is_personal: true, role: 'owner', created_at: '2026-01-01T00:00:00Z' },
  { id: 'ws-team', name: 'Team', slug: 'team', is_personal: false, role: 'member', created_at: '2026-02-01T00:00:00Z' },
]

function wrapper(initialPath = '/budget') {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return function Wrapper({ children }: { children: React.ReactNode }) {
    return (
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={[initialPath]}>
          <Routes>
            <Route path="/budget" element={<>{children}</>} />
            <Route path="/workspaces/:workspaceId/budget" element={<>{children}</>} />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>
    )
  }
}

describe('useWorkspaceId heal (#431)', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    useAuthStore.setState({
      accessToken: 'tok', isAuthenticated: true,
      user: { id: 'u1', email: 'a@b.com', username: 'a', fullName: 'A' },
    })
    ;(api.get as any).mockResolvedValue({ data: OWN })
  })

  it('heals a stale selected id to the own Personal workspace and writes it back', async () => {
    useWorkspaceStore.setState({ selectedWorkspaceId: 'ws-phantom', selectedWorkspaceMode: 'signed-in' })
    const { result } = renderHook(() => useWorkspaceId(), { wrapper: wrapper() })
    await waitFor(() => expect(result.current).toBe('ws-personal'))
    expect(useWorkspaceStore.getState().selectedWorkspaceId).toBe('ws-personal')
  })

  it('keeps a real selection untouched', async () => {
    useWorkspaceStore.setState({ selectedWorkspaceId: 'ws-team', selectedWorkspaceMode: 'signed-in' })
    const { result } = renderHook(() => useWorkspaceId(), { wrapper: wrapper() })
    await waitFor(() => expect(api.get).toHaveBeenCalled())
    expect(result.current).toBe('ws-team')
    expect(useWorkspaceStore.getState().selectedWorkspaceId).toBe('ws-team')
  })

  it('never rewrites an explicit route param', async () => {
    useWorkspaceStore.setState({ selectedWorkspaceId: 'ws-phantom', selectedWorkspaceMode: 'signed-in' })
    const { result } = renderHook(() => useWorkspaceId(), {
      wrapper: wrapper('/workspaces/ws-team/budget'),
    })
    await waitFor(() => expect(api.get).toHaveBeenCalled())
    expect(result.current).toBe('ws-team')
  })
})
