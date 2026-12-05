import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, waitFor } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import Layout from './Layout'
import { useAuthStore } from '@/stores/authStore'
import { useWorkspaceStore } from '@/stores/workspaceStore'

vi.mock('@/services/api', () => ({
  default: { get: vi.fn(), post: vi.fn() },
}))

vi.mock('@/services/demo', () => ({
  fetchSetupStatus: vi.fn(),
  fetchDemoWorkspace: vi.fn(),
}))

import api from '@/services/api'
import { fetchSetupStatus, fetchDemoWorkspace } from '@/services/demo'

const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })

const OWN_WORKSPACES = [
  { id: 'ws-personal', name: 'Personal' },
  { id: 'ws-copy', name: 'Demo Workspace' },
]

function renderLayout() {
  return render(
    <MemoryRouter initialEntries={['/']}>
      <QueryClientProvider client={queryClient}>
        <Routes>
          <Route element={<Layout />}>
            <Route path="/" element={<div>dashboard</div>} />
          </Route>
        </Routes>
      </QueryClientProvider>
    </MemoryRouter>,
  )
}

function mockBackend() {
  ;(api.get as any).mockImplementation((url: string) => {
    if (url === '/workspaces/') {
      return Promise.resolve({ data: OWN_WORKSPACES })
    }
    return Promise.resolve({ data: [] })
  })
  ;(fetchSetupStatus as any).mockResolvedValue({ instance_name: 'AgentOS Studio', instance_tagline: '' })
  ;(fetchDemoWorkspace as any).mockResolvedValue({
    id: 'demo-new',
    name: 'Demo Workspace',
    slug: 'demo-workspace',
    description: null,
    is_demo: true,
    counts: { agents: 0, workflows: 0, prompts: 0, tools: 0, memory_entries: 0, artifacts: 0 },
    published_agents: [],
  })
}

function asGuest() {
  useAuthStore.setState({
    accessToken: null, refreshToken: null, user: null,
    isAuthenticated: false, justSignedIn: false, signedInAt: null,
  })
}

function asSignedIn() {
  useAuthStore.setState({
    accessToken: 'tok', refreshToken: '', isAuthenticated: true, justSignedIn: false,
    user: { id: 'u-1', email: 'u@example.com', username: 'user', fullName: 'User' },
    signedInAt: Date.now(),
  })
}

describe('Layout workspace defaults', () => {
  beforeEach(() => {
    queryClient.clear()
    vi.clearAllMocks()
    mockBackend()
  })

  it('guest with a stale Personal selection is moved to the demo workspace', async () => {
    asGuest()
    useWorkspaceStore.setState({ selectedWorkspaceId: 'ws-personal', selectedWorkspaceName: 'Personal' })
    renderLayout()

    await waitFor(() => {
      expect(useWorkspaceStore.getState().selectedWorkspaceId).toBe('demo-new')
    })
    expect(useWorkspaceStore.getState().selectedWorkspaceName).toBe('Demo Workspace')
  })

  it('guest with a stale demo id (rotated by the hourly reset) is moved to the current demo', async () => {
    asGuest()
    useWorkspaceStore.setState({ selectedWorkspaceId: 'demo-old', selectedWorkspaceName: 'Demo Workspace' })
    renderLayout()

    await waitFor(() => {
      expect(useWorkspaceStore.getState().selectedWorkspaceId).toBe('demo-new')
    })
  })

  it('signed-in user with no selection lands on their own workspace, not a demo copy', async () => {
    asSignedIn()
    useWorkspaceStore.setState({ selectedWorkspaceId: null, selectedWorkspaceName: null })
    renderLayout()

    await waitFor(() => {
      expect(useWorkspaceStore.getState().selectedWorkspaceId).toBe('ws-personal')
    })
  })

  it('signed-in user with a stale selection is healed to their own workspace', async () => {
    asSignedIn()
    useWorkspaceStore.setState({ selectedWorkspaceId: 'ws-deleted', selectedWorkspaceName: 'Deleted' })
    renderLayout()

    await waitFor(() => {
      expect(useWorkspaceStore.getState().selectedWorkspaceId).toBe('ws-personal')
    })
  })

  it('signed-in user who explicitly switched to the demo workspace stays there', async () => {
    asSignedIn()
    useWorkspaceStore.setState({ selectedWorkspaceId: 'demo-new', selectedWorkspaceName: 'Demo Workspace' })
    renderLayout()

    // Let every query settle, then confirm nothing yanked the user out.
    await waitFor(() => {
      expect(useWorkspaceStore.getState().selectedWorkspaceId).toBe('demo-new')
    })
    await new Promise((r) => setTimeout(r, 200))
    expect(useWorkspaceStore.getState().selectedWorkspaceId).toBe('demo-new')
  })

  it('guest never fires the user-only workspace list request', async () => {
    asGuest()
    useWorkspaceStore.setState({ selectedWorkspaceId: null, selectedWorkspaceName: null })
    renderLayout()

    await waitFor(() => {
      expect(useWorkspaceStore.getState().selectedWorkspaceId).toBe('demo-new')
    })
    const urls = (api.get as any).mock.calls.map((c: any[]) => c[0])
    expect(urls).not.toContain('/workspaces/')
  })
})
