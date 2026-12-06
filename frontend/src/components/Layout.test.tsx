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

  it('signed-in user with a demo selection heals to their own workspace', async () => {
    // The demo is guest-only: a signed-in user never stays on it,
    // however the selection got there. A demo id stored while a guest,
    // or picked during an earlier signed-in session when the demo was
    // still offered, heals to the user's own workspace.
    asSignedIn()
    useWorkspaceStore.setState({ selectedWorkspaceId: 'demo-new', selectedWorkspaceName: 'Demo Workspace', selectedWorkspaceMode: 'signed-in' })
    renderLayout()

    await waitFor(() => {
      expect(useWorkspaceStore.getState().selectedWorkspaceId).toBe('ws-personal')
    })
    expect(useWorkspaceStore.getState().selectedWorkspaceName).toBe('Personal')
  })

  it('signed-in user with a demo selection carried over from guest mode lands on their own workspace', async () => {
    // Regression: the re-test browser was already signed in from an
    // earlier session (no auth flip), holding a demo selection stored
    // while a guest. The heal kept it because "selected === demo id"
    // looked like an explicit choice. The mode tag is what tells the
    // two apart: a guest-tagged demo selection is stale for a
    // signed-in user.
    asSignedIn()
    useWorkspaceStore.setState({ selectedWorkspaceId: 'demo-new', selectedWorkspaceName: 'Demo Workspace', selectedWorkspaceMode: 'guest' })
    renderLayout()

    await waitFor(() => {
      expect(useWorkspaceStore.getState().selectedWorkspaceId).toBe('ws-personal')
    })
    expect(useWorkspaceStore.getState().selectedWorkspaceName).toBe('Personal')
  })

  it('signed-in user with an untagged demo selection (stored before the mode tag existed) lands on their own workspace', async () => {
    // A selection persisted before this fix has no mode tag (null after
    // rehydrate). It cannot be proven to be an explicit signed-in
    // choice, so a demo id with no tag is treated as stale too.
    asSignedIn()
    useWorkspaceStore.setState({ selectedWorkspaceId: 'demo-new', selectedWorkspaceName: 'Demo Workspace', selectedWorkspaceMode: null })
    renderLayout()

    await waitFor(() => {
      expect(useWorkspaceStore.getState().selectedWorkspaceId).toBe('ws-personal')
    })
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

  it('signed-in render never fetches the demo and does not mutate the shared workspaces query cache', async () => {
    // Regression: the sidebar and top-bar switchers merged the demo
    // entry into the query data array in place, so the cached
    // ['workspaces'] list gained the demo id and Layout's membership
    // check treated demo as an own workspace. The heal could then never
    // fire for a demo selection at all. The demo is guest-only now, so
    // a signed-in render must not even fetch it, even with a stale
    // demo entry sitting in the cache, and the workspaces cache must
    // stay exactly the membership list.
    queryClient.setQueryData(['demo-workspace'], {
      id: 'demo-new', name: 'Demo Workspace', slug: 'demo-workspace',
      description: null, is_demo: true,
      counts: { agents: 0, workflows: 0, prompts: 0, tools: 0, memory_entries: 0, artifacts: 0 },
      published_agents: [],
    })
    asSignedIn()
    useWorkspaceStore.setState({ selectedWorkspaceId: 'ws-personal', selectedWorkspaceName: 'Personal', selectedWorkspaceMode: 'signed-in' })
    renderLayout()

    await waitFor(() => {
      expect((api.get as any).mock.calls.map((c: any[]) => c[0])).toContain('/workspaces/')
    })
    await new Promise((r) => setTimeout(r, 200))
    expect(fetchDemoWorkspace).not.toHaveBeenCalled()
    const cached = queryClient.getQueryData(['workspaces']) as { id: string }[]
    expect(Array.isArray(cached)).toBe(true)
    expect(cached.map((w) => w.id)).toEqual(['ws-personal', 'ws-copy'])
  })
})

describe('Layout document titles', () => {
  beforeEach(() => {
    queryClient.clear()
    vi.clearAllMocks()
    mockBackend()
  })

  function renderLayoutAt(path: string) {
    return render(
      <MemoryRouter initialEntries={[path]}>
        <QueryClientProvider client={queryClient}>
          <Routes>
            <Route element={<Layout />}>
              <Route path="/teams" element={<div>teams</div>} />
              <Route path="/orchestrators" element={<div>orchestrators</div>} />
              <Route path="/settings" element={<div>settings</div>} />
              <Route path="/invites" element={<div>invites</div>} />
              <Route path="/invite/:token" element={<div>invite</div>} />
              <Route path="/setup" element={<div>setup</div>} />
              <Route path="/privacy" element={<div>privacy</div>} />
              <Route path="/terms" element={<div>terms</div>} />
              <Route path="/forgot-password" element={<div>forgot</div>} />
              <Route path="/verify-email" element={<div>verify</div>} />
            </Route>
          </Routes>
        </QueryClientProvider>
      </MemoryRouter>,
    )
  }

  it.each([
    ['/teams', 'Teams'],
    ['/orchestrators', 'Orchestrators'],
    ['/settings', 'Settings'],
    ['/invites', 'Invites'],
    ['/invite/abc123', 'Accept invite'],
    ['/setup', 'Setup'],
    ['/privacy', 'Privacy'],
    ['/terms', 'Terms'],
    ['/forgot-password', 'Reset password'],
    ['/verify-email', 'Verify email'],
  ])('names the %s page in the document title', async (path, label) => {
    asGuest()
    useWorkspaceStore.setState({ selectedWorkspaceId: null, selectedWorkspaceName: null })
    renderLayoutAt(path)

    await waitFor(() => {
      expect(document.title).toBe(`${label} · AgentOS Studio`)
    })
  })
})
