import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import AuthModeReset from './AuthModeReset'
import { useAuthStore } from '@/stores/authStore'
import { useWorkspaceStore } from '@/stores/workspaceStore'

const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })

function renderReset() {
  return render(
    <MemoryRouter>
      <QueryClientProvider client={queryClient}>
        <AuthModeReset />
      </QueryClientProvider>
    </MemoryRouter>,
  )
}

describe('AuthModeReset', () => {
  beforeEach(() => {
    queryClient.clear()
    vi.clearAllMocks()
  })

  it('sign-in clears the guest workspace selection and the cached guest data', async () => {
    useAuthStore.setState({
      accessToken: null, refreshToken: null, user: null,
      isAuthenticated: false, justSignedIn: false, signedInAt: null,
    })
    useWorkspaceStore.setState({ selectedWorkspaceId: 'demo-old', selectedWorkspaceName: 'Demo Workspace' })
    queryClient.setQueryData(['demo-workspace'], { id: 'demo-old', name: 'Demo Workspace' })
    queryClient.setQueryData(['dashboard-stats', 'demo-old'], { call_count: 5 })
    renderReset()

    // Guest mode: nothing cleared yet.
    expect(useWorkspaceStore.getState().selectedWorkspaceId).toBe('demo-old')
    expect(queryClient.getQueryData(['demo-workspace'])).toBeDefined()

    // Sign in: the flip clears both.
    useAuthStore.setState({
      accessToken: 'tok', refreshToken: '', isAuthenticated: true, justSignedIn: true,
      user: { id: 'u-1', email: 'u@example.com', username: 'user', fullName: 'User' },
      signedInAt: Date.now(),
    })

    await waitFor(() => {
      expect(useWorkspaceStore.getState().selectedWorkspaceId).toBeNull()
    })
    expect(queryClient.getQueryData(['demo-workspace'])).toBeUndefined()
    expect(queryClient.getQueryData(['dashboard-stats', 'demo-old'])).toBeUndefined()
  })

  it('sign-out clears the user workspace selection and the cached user data', async () => {
    useAuthStore.setState({
      accessToken: 'tok', refreshToken: '', isAuthenticated: true, justSignedIn: false,
      user: { id: 'u-1', email: 'u@example.com', username: 'user', fullName: 'User' },
      signedInAt: Date.now(),
    })
    useWorkspaceStore.setState({ selectedWorkspaceId: 'ws-personal', selectedWorkspaceName: 'Personal' })
    queryClient.setQueryData(['workspaces'], [{ id: 'ws-personal', name: 'Personal' }])
    queryClient.setQueryData(['dashboard-stats', 'ws-personal'], { call_count: 3 })
    renderReset()

    expect(useWorkspaceStore.getState().selectedWorkspaceId).toBe('ws-personal')

    // Sign out (any path: sidebar, timeout, Firebase sync, other tab).
    useAuthStore.setState({
      accessToken: null, refreshToken: null, user: null,
      isAuthenticated: false, justSignedIn: false, signedInAt: null,
    })

    await waitFor(() => {
      expect(useWorkspaceStore.getState().selectedWorkspaceId).toBeNull()
    })
    expect(queryClient.getQueryData(['workspaces'])).toBeUndefined()
    expect(queryClient.getQueryData(['dashboard-stats', 'ws-personal'])).toBeUndefined()
  })
})
