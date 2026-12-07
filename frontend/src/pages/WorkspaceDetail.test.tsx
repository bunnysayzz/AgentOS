import { beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen, within, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import WorkspaceDetail from './WorkspaceDetail'
import Workspaces from './Workspaces'
import { useWorkspaceList } from '@/api/workspaces'
import { useAuthStore } from '@/stores/authStore'
import { useWorkspaceStore } from '@/stores/workspaceStore'
import { useConfirmStore } from '@/stores/confirmStore'

vi.mock('@/services/api', () => ({
  default: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), delete: vi.fn() },
}))

vi.mock('@/services/demo', () => ({
  fetchDemoWorkspace: vi.fn(),
  fetchSetupStatus: vi.fn(),
}))

import api from '@/services/api'
import { fetchDemoWorkspace } from '@/services/demo'

const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })

function renderDetail() {
  return render(
    <MemoryRouter initialEntries={['/workspaces/ws-1']}>
      <Routes>
        <Route
          path="/workspaces/:workspaceId"
          element={
            <QueryClientProvider client={queryClient}>
              <WorkspaceDetail />
            </QueryClientProvider>
          }
        />
      </Routes>
    </MemoryRouter>,
  )
}

function mockBackend(overrides: { role?: string | null; members?: any[] } = {}) {
  const { role = 'owner', members = [] } = overrides
  ;(api.get as any).mockImplementation((url: string) => {
    if (url === '/workspaces/ws-1') {
      return Promise.resolve({ data: { id: 'ws-1', name: 'My Workspace', description: null, role } })
    }
    if (url === '/workspaces/ws-1/members') {
      return Promise.resolve({ data: members })
    }
    if (url === '/users/lookup') {
      return Promise.resolve({ data: { id: 'u-friend', email: 'friend@example.com', username: 'friend' } })
    }
    return Promise.resolve({ data: [] })
  })
}

describe('WorkspaceDetail - members', () => {
  beforeEach(() => {
    queryClient.clear()
    vi.clearAllMocks()
    // These tests simulate a signed-in owner: guests never see the
    // members section or the rename control.
    useAuthStore.setState({
      accessToken: 'tok', refreshToken: '', isAuthenticated: true,
      user: { id: 'u-owner', email: 'o@b.com', username: 'owner', fullName: 'Owner' },
    })

    mockBackend({
      members: [
        { user_id: 'u-owner', role: 'owner', username: 'jonoliver', email: 'jonoliver@ubermail.fun', created_at: '2026-01-01T00:00:00Z' },
        { user_id: 'u-2', role: 'member', username: 'ada', email: 'ada@example.com', created_at: '2026-01-01T00:00:00Z' },
      ],
    })
  })

  it('shows the real role chip and locks the owner role', async () => {
    renderDetail()

    // The chip must show "Owner", not the old hardcoded "member".
    // (Scoped to span.chip - the role <option> also reads "Owner".)
    expect(await screen.findByText('Owner', { selector: 'span.chip' })).toBeInTheDocument()

    // Owner's role selector is disabled and shows Owner; member's is editable.
    const selects = screen.getAllByRole('combobox')
    const ownerSelect = selects.find((s) => (s as HTMLSelectElement).value === 'owner') as HTMLSelectElement
    expect(ownerSelect).toBeDisabled()
    const memberSelect = selects.find((s) => (s as HTMLSelectElement).value === 'member') as HTMLSelectElement
    expect(memberSelect).not.toBeDisabled()
  })

  it('adds a member by email: looks up the user then sends a lowercase role', async () => {
    ;(api.post as any).mockResolvedValue({ data: { user_id: 'u-friend', role: 'member' } })

    const user = userEvent.setup()
    renderDetail()

    await user.click(await screen.findByRole('button', { name: /^add$/i }))
    const modal = await screen.findByTestId('add-member-modal')

    await user.type(within(modal).getByPlaceholderText('team@example.com'), 'friend@example.com')
    await user.click(within(modal).getByRole('button', { name: /^add$/i }))

    await waitFor(() => {
      // Resolved the email via lookup, then POSTed with the resolved id and a
      // LOWERCASE role (the uppercase payload used to 422 silently).
      expect(api.get).toHaveBeenCalledWith('/users/lookup', { params: { email: 'friend@example.com' } })
      expect(api.post).toHaveBeenCalledWith('/workspaces/ws-1/members', {
        user_id: 'u-friend',
        role: 'member',
      })
    })
  })

  it('accepts a raw UUID directly without a lookup (even with {braces})', async () => {
    ;(api.post as any).mockResolvedValue({ data: { user_id: 'ed0dffdf-bf32-4655-bf95-7caacb9b6383', role: 'member' } })

    const user = userEvent.setup()
    renderDetail()

    await user.click(await screen.findByRole('button', { name: /^add$/i }))
    const modal = await screen.findByTestId('add-member-modal')

    // user.type would interpret {…} as key syntax - set the value directly.
    fireEvent.change(within(modal).getByPlaceholderText('team@example.com'), {
      target: { value: '{ed0dffdf-bf32-4655-bf95-7caacb9b6383}' },
    })
    await user.click(within(modal).getByRole('button', { name: /^add$/i }))

    await waitFor(() => {
      expect(api.get).not.toHaveBeenCalledWith('/users/lookup', expect.anything())
      expect(api.post).toHaveBeenCalledWith('/workspaces/ws-1/members', {
        user_id: 'ed0dffdf-bf32-4655-bf95-7caacb9b6383',
        role: 'member',
      })
    })
  })

  it('shows a clear error when the email has no account', async () => {
    ;(api.get as any).mockImplementation((url: string) => {
      if (url === '/workspaces/ws-1') return Promise.resolve({ data: { id: 'ws-1', name: 'My Workspace', role: 'owner' } })
      if (url === '/workspaces/ws-1/members') return Promise.resolve({ data: [] })
      if (url === '/users/lookup') {
        return Promise.reject({ response: { status: 404, data: { detail: 'No account found with that email' } } })
      }
      return Promise.resolve({ data: [] })
    })

    const user = userEvent.setup()
    renderDetail()

    await user.click(await screen.findByRole('button', { name: /^add$/i }))
    const modal = await screen.findByTestId('add-member-modal')

    await user.type(within(modal).getByPlaceholderText('team@example.com'), 'ghost@example.com')
    await user.click(within(modal).getByRole('button', { name: /^add$/i }))

    expect(await within(modal).findByText(/no account found with that email/i)).toBeInTheDocument()
    expect(api.post).not.toHaveBeenCalled()
  })
})

describe('WorkspaceDetail - rename & delete sync', () => {
  beforeEach(() => {
    queryClient.clear()
    vi.clearAllMocks()
    // These tests simulate a signed-in owner: guests never see the
    // members section or the rename control.
    useAuthStore.setState({
      accessToken: 'tok', refreshToken: '', isAuthenticated: true,
      user: { id: 'u-owner', email: 'o@b.com', username: 'owner', fullName: 'Owner' },
    })

    // Start selected so we can prove rename keeps it in sync.
    useWorkspaceStore.setState({ selectedWorkspaceId: 'ws-1' })

    let currentName = 'My Workspace'
    ;(api.get as any).mockImplementation((url: string) => {
      if (url === '/workspaces/ws-1') {
        return Promise.resolve({ data: { id: 'ws-1', name: currentName, description: null, role: 'owner' } })
      }
      if (url === '/workspaces/ws-1/members') {
        return Promise.resolve({ data: [] })
      }
      return Promise.resolve({ data: [] })
    })
    ;(api.patch as any).mockImplementation((url: string, body: any) => {
      if (url === '/workspaces/ws-1') {
        currentName = body.name
        return Promise.resolve({ data: { id: 'ws-1', name: body.name, description: null, role: 'owner' } })
      }
      return Promise.resolve({ data: {} })
    })
    ;(api.delete as any).mockResolvedValue({})
    ;(api.post as any).mockResolvedValue({ data: {} })
  })

  it('renames inline and keeps the shared store in sync', async () => {
    const user = userEvent.setup()
    renderDetail()

    expect(await screen.findByText('My Workspace', { selector: 'h1' })).toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: /rename workspace/i }))
    const input = screen.getByLabelText('Workspace name')
    await user.clear(input)
    await user.type(input, 'Renamed Workspace')
    await user.click(screen.getByRole('button', { name: /save name/i }))

    await waitFor(() => {
      expect(api.patch).toHaveBeenCalledWith('/workspaces/ws-1', { name: 'Renamed Workspace' })
    })
    // The name is derived from the workspace list now, not stored: the
    // rename invalidates the list, so the switcher re-reads the new
    // name from the refetched list.
    await waitFor(() => {
      expect(api.get).toHaveBeenCalledWith('/workspaces/')
    })
    expect(await screen.findByText('Renamed Workspace', { selector: 'h1' })).toBeInTheDocument()
  })

  it('deletes after confirm, clearing the stored selection', async () => {
    const user = userEvent.setup()
    renderDetail()

    await user.click(await screen.findByRole('button', { name: /delete workspace/i }))

    const { options } = useConfirmStore.getState()
    expect(options?.title).toMatch(/Delete Workspace/i)

    await act(async () => {
      await options?.onConfirm()
    })

    await waitFor(() => {
      expect(api.delete).toHaveBeenCalledWith('/workspaces/ws-1')
    })
    expect(useWorkspaceStore.getState().selectedWorkspaceId).toBeNull()
  })
})

describe('WorkspaceDetail - delete refreshes the list', () => {
  // Stands in for Layout's sidebar switcher, which subscribes to the
  // same ['workspaces'] key while the detail page is open.
  function SidebarProbe() {
    const list = useWorkspaceList()
    return <div data-testid="sidebar-count">{list.length}</div>
  }

  beforeEach(() => {
    queryClient.clear()
    vi.clearAllMocks()
    useAuthStore.setState({
      accessToken: 'tok', refreshToken: '', isAuthenticated: true,
      user: { id: 'u-owner', email: 'o@b.com', username: 'owner', fullName: 'Owner' },
    })
    useWorkspaceStore.setState({ selectedWorkspaceId: 'ws-new' })
  })

  it('deleted workspace disappears from /workspaces even when the list refetch fails', async () => {
    // Regression: the list used to depend entirely on the invalidation
    // refetch, so on a slow dyno the deleted row sat in the list until
    // a manual reload. The row is dropped from the cache on success
    // now, and the refetch still runs so the server stays the source
    // of truth.
    const personal = { id: 'ws-1', name: 'Personal', slug: 'personal', role: 'owner', is_personal: true, created_at: '2026-01-01T00:00:00Z' }
    const fresh = { id: 'ws-new', name: 'UI Test 7 Dec', slug: 'ui-test-7-dec', role: 'owner', is_personal: false, created_at: '2026-01-01T00:00:00Z' }
    let deleted = false
    ;(api.get as any).mockImplementation((url: string) => {
      if (url === '/workspaces/') {
        if (deleted) return Promise.reject({ response: { status: 500, data: { detail: 'boom' } } })
        return Promise.resolve({ data: [personal, fresh] })
      }
      if (url === '/workspaces/ws-new') {
        return Promise.resolve({ data: { id: 'ws-new', name: 'UI Test 7 Dec', description: null, role: 'owner' } })
      }
      return Promise.resolve({ data: [] })
    })
    ;(api.delete as any).mockImplementation(async () => {
      deleted = true
      return {}
    })

    const user = userEvent.setup()
    render(
      <MemoryRouter initialEntries={['/workspaces/ws-new']}>
        <QueryClientProvider client={queryClient}>
          <SidebarProbe />
          <Routes>
            <Route path="/workspaces" element={<Workspaces />} />
            <Route path="/workspaces/:workspaceId" element={<WorkspaceDetail />} />
          </Routes>
        </QueryClientProvider>
      </MemoryRouter>,
    )

    expect(await screen.findByText('UI Test 7 Dec', { selector: 'h1' })).toBeInTheDocument()
    await waitFor(() => expect(screen.getByTestId('sidebar-count')).toHaveTextContent('2'))

    await user.click(await screen.findByRole('button', { name: /delete workspace/i }))
    const { options } = useConfirmStore.getState()
    expect(options?.title).toMatch(/Delete Workspace/i)
    await act(async () => {
      await options?.onConfirm()
    })

    await waitFor(() => {
      expect(api.delete).toHaveBeenCalledWith('/workspaces/ws-new')
    })

    // The delete lands on /workspaces: the deleted row must be gone
    // and the count must read 1, with no reload.
    await waitFor(() => expect(screen.getByText('1 workspace')).toBeInTheDocument(), { timeout: 5000 })
    expect(screen.queryByText('UI Test 7 Dec')).not.toBeInTheDocument()
    expect(screen.getByText('Personal')).toBeInTheDocument()
  })
})

describe('WorkspaceDetail - overview stats', () => {
  beforeEach(() => {
    queryClient.clear()
    vi.clearAllMocks()
    useAuthStore.setState({
      accessToken: 'tok', refreshToken: '', isAuthenticated: true,
      user: { id: 'u-owner', email: 'o@b.com', username: 'owner', fullName: 'Owner' },
    })
    ;(api.get as any).mockImplementation((url: string) => {
      if (url === '/workspaces/ws-1') {
        return Promise.resolve({ data: { id: 'ws-1', name: 'My Workspace', description: null, role: 'owner', member_count: 2 } })
      }
      if (url === '/workspaces/ws-1/members') {
        return Promise.resolve({ data: [] })
      }
      if (url === '/workspaces/ws-1/stats') {
        return Promise.resolve({ data: { agent_count: 4, workflow_count: 3, prompt_count: 3, tool_count: 5, artifact_count: 1, secret_count: 2, member_count: 2 } })
      }
      return Promise.resolve({ data: [] })
    })
  })

  it('shows real counts from the stats endpoint, not dashes', async () => {
    // Regression: the cards hardcoded "-" for agents/workflows/secrets
    // and showed 0 members for guests - next to content that exists.
    renderDetail()

    await waitFor(() => {
      expect(screen.getByTestId('stat-agents')).toHaveTextContent('4')
      expect(screen.getByTestId('stat-workflows')).toHaveTextContent('3')
      expect(screen.getByTestId('stat-members')).toHaveTextContent('2')
      expect(screen.getByTestId('stat-secrets')).toHaveTextContent('2')
    })
    expect(api.get).toHaveBeenCalledWith('/workspaces/ws-1/stats')
  })

  it('treats a signed-in viewer without a membership as a read-only guest', async () => {
    // A workspace detail with no role (non-member view) must not show
    // member UI (Add member button and all) that 403s.
    mockBackend({ role: null, members: [] })
    renderDetail()

    await waitFor(() => {
      expect(screen.getByText('My Workspace')).toBeInTheDocument()
    })
    expect(screen.getByText('Guest')).toBeInTheDocument()
    expect(screen.queryByText(/Members \(/)).not.toBeInTheDocument()
  })
})

describe('WorkspaceDetail - domain tabs', () => {
  beforeEach(() => {
    queryClient.clear()
    vi.clearAllMocks()
    useAuthStore.setState({
      accessToken: 'tok', refreshToken: '', isAuthenticated: true,
      user: { id: 'u-owner', email: 'o@b.com', username: 'owner', fullName: 'Owner' },
    })
    mockBackend({ members: [] })
  })

  it('links the six scoped twins: teams, orchestrators, evaluations, ab-testing, iac, graphs', async () => {
    renderDetail()

    await screen.findByText('My Workspace')
    const tabs: [string, string][] = [
      ['Teams', '/workspaces/ws-1/teams'],
      ['Orchestrators', '/workspaces/ws-1/orchestrators'],
      ['Evaluations', '/workspaces/ws-1/evaluations'],
      ['A/B Testing', '/workspaces/ws-1/ab-testing'],
      ['Infrastructure', '/workspaces/ws-1/iac'],
      ['Graphs', '/workspaces/ws-1/graphs'],
    ]
    for (const [label, href] of tabs) {
      expect(screen.getByRole('link', { name: label })).toHaveAttribute('href', href)
    }
  })
})

describe('WorkspaceDetail - team invites', () => {
  beforeEach(() => {
    queryClient.clear()
    vi.clearAllMocks()
    useAuthStore.setState({
      accessToken: 'tok', refreshToken: '', isAuthenticated: true,
      user: { id: 'u-owner', email: 'o@b.com', username: 'owner', fullName: 'Owner' },
    })
    ;(api.get as any).mockImplementation((url: string) => {
      if (url === '/workspaces/ws-1') {
        return Promise.resolve({ data: { id: 'ws-1', name: 'My Workspace', description: null, role: 'owner' } })
      }
      if (url === '/workspaces/ws-1/members') {
        return Promise.resolve({ data: [] })
      }
      if (url === '/workspaces/ws-1/team/invites') {
        return Promise.resolve({ data: [{ id: 'inv-1', email: 'pending@example.com', role: 'member', status: 'pending', created_at: '2026-12-05T00:00:00Z' }] })
      }
      return Promise.resolve({ data: [] })
    })
  })

  it('lists pending invites and sends one by email', async () => {
    ;(api.post as any).mockResolvedValue({ data: { id: 'inv-2', email: 'new@example.com', role: 'viewer', status: 'pending' } })
    const user = userEvent.setup()
    renderDetail()

    expect(await screen.findByText('pending@example.com')).toBeInTheDocument()
    expect(screen.getByText(/Pending invites \(1\)/)).toBeInTheDocument()

    await user.type(screen.getByLabelText('Invite email'), 'new@example.com')
    await user.click(screen.getByRole('button', { name: /send invite/i }))

    await waitFor(() => {
      expect(api.post).toHaveBeenCalledWith('/workspaces/ws-1/team/invites', { email: 'new@example.com', role: 'member' })
    })
  })

  it('shows the copyable invite link after creating one, and says plainly no email is sent', async () => {
    ;(api.post as any).mockResolvedValue({ data: { id: 'inv-2', email: 'new@example.com', role: 'member', status: 'pending', invite_token: 'tok-abc', expires_at: '2026-12-12T00:00:00Z' } })
    const user = userEvent.setup()
    renderDetail()

    await user.type(await screen.findByLabelText('Invite email'), 'new@example.com')
    await user.click(screen.getByRole('button', { name: /send invite/i }))

    expect(await screen.findByText('Invite link, copy it now. It is only shown once.')).toBeInTheDocument()
    expect(screen.getByText(/\/invite\/tok-abc/)).toBeInTheDocument()
    expect(screen.getByText(/No email is sent/)).toBeInTheDocument()
  })

  it('shows the expiry on pending invites', async () => {
    ;(api.get as any).mockImplementation((url: string) => {
      if (url === '/workspaces/ws-1') {
        return Promise.resolve({ data: { id: 'ws-1', name: 'My Workspace', description: null, role: 'owner' } })
      }
      if (url === '/workspaces/ws-1/team/invites') {
        return Promise.resolve({ data: [{ id: 'inv-1', email: 'pending@example.com', role: 'member', status: 'pending', created_at: '2026-12-05T00:00:00Z', expires_at: '2026-12-12T00:00:00Z' }] })
      }
      return Promise.resolve({ data: [] })
    })
    renderDetail()
    expect(await screen.findByText(/expires 2026-12-12/)).toBeInTheDocument()
  })

  it('members who cannot invite see a disabled note, not the form', async () => {
    ;(api.get as any).mockImplementation((url: string) => {
      if (url === '/workspaces/ws-1') {
        return Promise.resolve({ data: { id: 'ws-1', name: 'My Workspace', description: null, role: 'member' } })
      }
      return Promise.resolve({ data: [] })
    })
    renderDetail()
    expect(await screen.findByText(/Only owners and admins can invite teammates/)).toBeInTheDocument()
    expect(screen.queryByLabelText('Invite email')).not.toBeInTheDocument()
  })

  it('cancels a pending invite', async () => {
    ;(api.post as any).mockResolvedValue({ data: { status: 'cancelled' } })
    const user = userEvent.setup()
    renderDetail()

    await user.click(await screen.findByRole('button', { name: /cancel/i }))

    await waitFor(() => {
      expect(api.post).toHaveBeenCalledWith('/workspaces/ws-1/team/invites/inv-1/cancel')
    })
  })
})

function LocationDisplay() {
  const location = useLocation()
  return <div data-testid="location">{location.pathname}</div>
}

function renderStaleDetail() {
  return render(
    <MemoryRouter initialEntries={['/workspaces/ws-stale']}>
      <LocationDisplay />
      <Routes>
        <Route
          path="/workspaces/:workspaceId"
          element={
            <QueryClientProvider client={queryClient}>
              <WorkspaceDetail />
            </QueryClientProvider>
          }
        />
      </Routes>
    </MemoryRouter>,
  )
}

const DEMO_WS = {
  id: 'demo-new',
  name: 'Demo Workspace',
  slug: 'demo-workspace',
  description: null,
  is_demo: true,
  counts: { agents: 0, workflows: 0, prompts: 0, tools: 0, memory_entries: 0, artifacts: 0 },
  published_agents: [],
}

describe('WorkspaceDetail - stale id redirects instead of a dead end', () => {
  beforeEach(() => {
    queryClient.clear()
    vi.clearAllMocks()
    useWorkspaceStore.setState({ selectedWorkspaceId: 'ws-stale' })
  })

  function mockStaleBackend(ownList: { id: string; name: string }[]) {
    ;(api.get as any).mockImplementation((url: string) => {
      if (url === '/workspaces/ws-stale') {
        return Promise.reject({ response: { status: 404, data: { detail: 'Workspace not found' } } })
      }
      if (url === '/workspaces/demo-new') {
        return Promise.resolve({ data: { id: 'demo-new', name: 'Demo Workspace', is_demo: true } })
      }
      if (url === '/workspaces/ws-personal') {
        return Promise.resolve({ data: { id: 'ws-personal', name: 'Personal' } })
      }
      if (url === '/workspaces/') {
        return Promise.resolve({ data: ownList })
      }
      return Promise.resolve({ data: [] })
    })
  }

  it('guest with a stale id lands on the current demo workspace', async () => {
    useAuthStore.setState({
      accessToken: null, refreshToken: null, user: null,
      isAuthenticated: false, justSignedIn: false, signedInAt: null,
    })
    ;(fetchDemoWorkspace as any).mockResolvedValue(DEMO_WS)
    mockStaleBackend([])
    renderStaleDetail()

    await waitFor(() => {
      expect(screen.getByTestId('location')).toHaveTextContent('/workspaces/demo-new')
    })
  })

  it('guest with a stale id and no demo workspace lands on the list', async () => {
    useAuthStore.setState({
      accessToken: null, refreshToken: null, user: null,
      isAuthenticated: false, justSignedIn: false, signedInAt: null,
    })
    ;(fetchDemoWorkspace as any).mockRejectedValue({ response: { status: 403 } })
    mockStaleBackend([])
    renderStaleDetail()

    await waitFor(() => {
      expect(screen.getByTestId('location')).toHaveTextContent(/^\/workspaces$/)
    })
  })

  it('signed-in user with a stale id lands on their own workspace', async () => {
    useAuthStore.setState({
      accessToken: 'tok', refreshToken: '', isAuthenticated: true, justSignedIn: false,
      user: { id: 'u-1', email: 'u@example.com', username: 'user', fullName: 'User' },
      signedInAt: Date.now(),
    })
    ;(fetchDemoWorkspace as any).mockResolvedValue(DEMO_WS)
    mockStaleBackend([{ id: 'ws-personal', name: 'Personal' }])
    renderStaleDetail()

    await waitFor(() => {
      expect(screen.getByTestId('location')).toHaveTextContent('/workspaces/ws-personal')
    })
  })

  it('signed-in user with a stale id and no workspaces lands on the list', async () => {
    useAuthStore.setState({
      accessToken: 'tok', refreshToken: '', isAuthenticated: true, justSignedIn: false,
      user: { id: 'u-1', email: 'u@example.com', username: 'user', fullName: 'User' },
      signedInAt: Date.now(),
    })
    ;(fetchDemoWorkspace as any).mockResolvedValue(DEMO_WS)
    mockStaleBackend([])
    renderStaleDetail()

    await waitFor(() => {
      expect(screen.getByTestId('location')).toHaveTextContent(/^\/workspaces$/)
    })
  })
})
