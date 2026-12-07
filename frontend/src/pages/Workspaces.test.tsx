import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, useLocation } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { useToastStore } from '@/stores/toastStore'
import Workspaces from './Workspaces'
import { useAuthStore } from '@/stores/authStore'

vi.mock('@/services/api', () => ({
  default: { get: vi.fn(), post: vi.fn() },
}))

import api from '@/services/api'

const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })

function renderList() {
  return render(
    <MemoryRouter>
      <QueryClientProvider client={queryClient}>
        <Workspaces />
      </QueryClientProvider>
    </MemoryRouter>,
  )
}

describe('Workspaces - role chip', () => {
  beforeEach(() => {
    // These tests simulate a signed-in user (the list/create flow is
    // auth-only); guests see the single demo-workspace card instead.
    useAuthStore.setState({
      accessToken: 'tok', refreshToken: '', isAuthenticated: true,
      user: { id: 'u1', email: 'a@b.com', username: 'a', fullName: 'A' },
    })
    queryClient.clear()
    vi.clearAllMocks()
  })

  it('capitalizes the role chip so the creator shows Owner, not lowercase owner', async () => {
    ;(api.get as any).mockResolvedValue({
      data: [
        { id: 'ws-1', name: 'My Workspace', slug: 'my-workspace', role: 'owner', is_personal: false, created_at: '2026-01-01T00:00:00Z' },
        { id: 'ws-2', name: 'Team Space', slug: 'team-space', role: 'member', is_personal: false, created_at: '2026-01-01T00:00:00Z' },
      ],
    })

    renderList()

    await waitFor(() => {
      expect(screen.getByText('My Workspace')).toBeInTheDocument()
    })

    // The raw lowercase value from the API must be displayed capitalized.
    expect(screen.getByText('Owner')).toBeInTheDocument()
    expect(screen.getByText('Member')).toBeInTheDocument()
    expect(screen.queryByText('owner')).not.toBeInTheDocument()
    expect(screen.queryByText('member')).not.toBeInTheDocument()
  })

  it('never shows the demo workspace card for a signed-in user, and never fetches it', async () => {
    // The demo is guest-only: a signed-in user sees only their own
    // workspaces, and the page must not even fire the demo query for
    // them, even when the demo exists.
    ;(api.get as any).mockImplementation((url: string) => {
      if (url === '/demo/workspace') {
        return Promise.resolve({
          data: {
            id: 'demo-1', name: 'Demo Workspace', slug: 'demo', is_demo: true,
            counts: { agents: 4, workflows: 3, prompts: 3, tools: 5, memory_entries: 3, artifacts: 1 },
            published_agents: [],
          },
        })
      }
      return Promise.resolve({
        data: [
          { id: 'ws-1', name: 'My Workspace', slug: 'my-workspace', role: 'owner', is_personal: true, created_at: '2026-01-01T00:00:00Z' },
        ],
      })
    })

    renderList()

    await waitFor(() => {
      expect(screen.getByText('My Workspace')).toBeInTheDocument()
    })
    expect(screen.queryByText('Demo Workspace')).not.toBeInTheDocument()
    expect(screen.queryByText('Read-only demo')).not.toBeInTheDocument()
    expect((api.get as any).mock.calls.map((c: unknown[]) => c[0])).not.toContain('/demo/workspace')
    // The heading counts only the own list: one card means "1 workspace".
    expect(screen.getByText('1 workspace')).toBeInTheDocument()
  })

  it('shows the demo workspace card for a guest', async () => {
    // Guests have no workspace list: the demo card is their only card.
    useAuthStore.setState({
      accessToken: null, refreshToken: null, user: null,
      isAuthenticated: false, justSignedIn: false, signedInAt: null,
    })
    ;(api.get as any).mockImplementation((url: string) => {
      if (url === '/demo/workspace') {
        return Promise.resolve({
          data: {
            id: 'demo-1', name: 'Demo Workspace', slug: 'demo', is_demo: true,
            counts: { agents: 4, workflows: 3, prompts: 3, tools: 5, memory_entries: 3, artifacts: 1 },
            published_agents: [],
          },
        })
      }
      return Promise.resolve({ data: [] })
    })

    renderList()

    await waitFor(() => {
      expect(screen.getByText('Demo Workspace')).toBeInTheDocument()
    })
    expect(screen.getByText('Read-only demo')).toBeInTheDocument()
  })

  it('shows no chip when the role is missing (guest/edge responses)', async () => {
    ;(api.get as any).mockResolvedValue({
      data: [
        { id: 'ws-1', name: 'No Role', slug: 'no-role', is_personal: true, created_at: '2026-01-01T00:00:00Z' },
      ],
    })

    renderList()

    await waitFor(() => {
      expect(screen.getByText('No Role')).toBeInTheDocument()
    })
    expect(screen.queryByText(/Owner|Admin|Member|Viewer/)).not.toBeInTheDocument()
  })

  it('never lists the demo workspace twice when a stale membership row leaks it in', async () => {
    // Regression from the Dec 5 E2E run: /workspaces showed "Demo
    // Workspace" twice, once as the read-only card and once as a bare
    // "/undefined" row with no counts. The demo card is guest-only now,
    // so for a signed-in user a stale membership row renders once, as
    // a plain own-list row with no demo badge.
    ;(api.get as any).mockImplementation((url: string) => {
      if (url === '/demo/workspace') {
        return Promise.resolve({
          data: {
            id: 'demo-1', name: 'Demo Workspace', slug: 'demo', is_demo: true,
            counts: { agents: 4, workflows: 3, prompts: 3, tools: 5, memory_entries: 3, artifacts: 1 },
            published_agents: [],
          },
        })
      }
      return Promise.resolve({
        data: [
          { id: 'demo-1', name: 'Demo Workspace', slug: undefined, role: 'viewer', is_personal: false, created_at: '2026-01-01T00:00:00Z' },
          { id: 'ws-1', name: 'My Workspace', slug: 'my-workspace', role: 'owner', is_personal: true, created_at: '2026-01-01T00:00:00Z' },
        ],
      })
    })

    renderList()

    await waitFor(() => {
      expect(screen.getByText('My Workspace')).toBeInTheDocument()
    })
    expect(screen.getAllByText('Demo Workspace')).toHaveLength(1)
    expect(screen.queryByText('Read-only demo')).not.toBeInTheDocument()
    expect(screen.queryByText('/undefined')).not.toBeInTheDocument()
  })

  it('never renders "/undefined" for a row with no description and no slug', async () => {
    ;(api.get as any).mockResolvedValue({
      data: [
        { id: 'ws-1', name: 'Mystery', role: 'owner', is_personal: true, created_at: '2026-01-01T00:00:00Z' },
      ],
    })

    renderList()

    await waitFor(() => {
      expect(screen.getByText('Mystery')).toBeInTheDocument()
    })
    expect(screen.queryByText('/undefined')).not.toBeInTheDocument()
  })

  it('creates a workspace and refreshes the list', async () => {
    const fresh = { id: 'ws-new', name: 'Fresh', slug: 'fresh', role: 'owner', is_personal: false, created_at: '2026-01-01T00:00:00Z' }
    let listCalls = 0
    ;(api.get as any).mockImplementation(() => {
      listCalls += 1
      return Promise.resolve({ data: listCalls === 1 ? [] : [fresh] })
    })
    ;(api.post as any).mockResolvedValue({ data: fresh })

    const user = userEvent.setup()
    renderList()

    await user.click(screen.getByRole('button', { name: /new workspace/i }))
    await user.type(screen.getByPlaceholderText('My Workspace'), 'Fresh')
    await user.click(screen.getByRole('button', { name: /^create$/i }))

    await waitFor(() => {
      expect(api.post).toHaveBeenCalledWith('/workspaces/', { name: 'Fresh', description: '' })
      // List is invalidated so the new workspace appears with an Owner chip.
      // The refresh runs through the REST list fetcher now, not GraphQL.
      expect(screen.getByText('Fresh')).toBeInTheDocument()
      expect(screen.getByText('Owner')).toBeInTheDocument()
      expect(listCalls).toBeGreaterThanOrEqual(2)
    })
  })

  it('shows the new workspace even when the list refetch fails', async () => {
    // Regression: the list used to depend entirely on the invalidation
    // refetch, so on a slow dyno it sat stale until a manual reload.
    // The created row is appended to the cache on success now, and the
    // refetch still runs so the server stays the source of truth.
    const fresh = { id: 'ws-new', name: 'Fresh', slug: 'fresh', role: 'owner', is_personal: false, created_at: '2026-01-01T00:00:00Z' }
    let listCalls = 0
    ;(api.get as any).mockImplementation(() => {
      listCalls += 1
      if (listCalls === 1) return Promise.resolve({ data: [] })
      return Promise.reject({ response: { status: 500, data: { detail: 'boom' } } })
    })
    ;(api.post as any).mockResolvedValue({ data: fresh })

    const user = userEvent.setup()
    renderList()

    await user.click(screen.getByRole('button', { name: /new workspace/i }))
    await user.type(screen.getByPlaceholderText('My Workspace'), 'Fresh')
    await user.click(screen.getByRole('button', { name: /^create$/i }))

    await waitFor(() => {
      expect(screen.getByText('Fresh')).toBeInTheDocument()
    }, { timeout: 5000 })
  })
})

describe('Workspaces - create failure', () => {
  beforeEach(() => {
    useAuthStore.setState({
      accessToken: 'tok', refreshToken: '', isAuthenticated: true,
      user: { id: 'u1', email: 'a@b.com', username: 'a', fullName: 'A' },
    })
    queryClient.clear()
    vi.clearAllMocks()
    useToastStore.getState().clearToasts()
  })

  it('shows the failure inside the dialog instead of failing silently, and lets the user retry', async () => {
    ;(api.get as any).mockResolvedValue({ data: [] })
    ;(api.post as any).mockRejectedValue({
      response: { status: 429, data: { detail: 'Quota exceeded.' } },
    })

    const user = userEvent.setup()
    renderList()

    await waitFor(() => {
      expect(screen.getByText('No workspaces yet')).toBeInTheDocument()
    })
    await user.click(screen.getByRole('button', { name: /create workspace/i }))
    await user.type(screen.getByPlaceholderText('My Workspace'), 'Fresh')
    await user.click(screen.getByRole('button', { name: /^create$/i }))

    // The failure used to die silently: the dialog just sat there. Now
    // the error shows in the dialog, the form is kept, and Create is
    // enabled again so the user can retry.
    await waitFor(() => {
      expect(screen.getByRole('alert')).toHaveTextContent('Quota exceeded.')
    })
    expect(screen.getByPlaceholderText('My Workspace')).toHaveValue('Fresh')
    expect(screen.getByRole('button', { name: /^create$/i })).not.toBeDisabled()
    expect(screen.getByRole('dialog')).toBeInTheDocument()
  })

  it('renders the same create dialog fields on every open, with no select', async () => {
    ;(api.get as any).mockResolvedValue({ data: [] })

    const user = userEvent.setup()
    renderList()

    await waitFor(() => {
      expect(screen.getByText('No workspaces yet')).toBeInTheDocument()
    })

    const assertDialogFields = () => {
      const dialog = screen.getByRole('dialog')
      expect(within(dialog).getByPlaceholderText('My Workspace')).toBeInTheDocument()
      expect(within(dialog).getByPlaceholderText("What's this workspace for?")).toBeInTheDocument()
      // The dialog has no icon/color picker and never did: a select
      // showing up on one open and not the next was the Dec 7 UI-test
      // finding, so the field set is pinned here.
      expect(within(dialog).queryByRole('combobox')).not.toBeInTheDocument()
    }

    await user.click(screen.getByRole('button', { name: /create workspace/i }))
    assertDialogFields()
    await user.click(screen.getByRole('button', { name: /cancel/i }))
    await waitFor(() => {
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    })
    await user.click(screen.getByRole('button', { name: /create workspace/i }))
    assertDialogFields()
  })

  it('does not carry a failed-create error into the next open', async () => {
    ;(api.get as any).mockResolvedValue({ data: [] })
    ;(api.post as any).mockRejectedValue({
      response: { status: 500, data: { detail: 'Something broke.' } },
    })

    const user = userEvent.setup()
    renderList()

    await waitFor(() => {
      expect(screen.getByText('No workspaces yet')).toBeInTheDocument()
    })
    await user.click(screen.getByRole('button', { name: /create workspace/i }))
    await user.type(screen.getByPlaceholderText('My Workspace'), 'Fresh')
    await user.click(screen.getByRole('button', { name: /^create$/i }))
    await waitFor(() => {
      expect(screen.getByRole('alert')).toHaveTextContent('Something broke.')
    })
    await user.click(screen.getByRole('button', { name: /cancel/i }))
    await waitFor(() => {
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    })
    await user.click(screen.getByRole('button', { name: /create workspace/i }))
    await waitFor(() => {
      expect(screen.getByPlaceholderText('My Workspace')).toBeInTheDocument()
    })
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })
})

describe('Workspaces - demo seed failure', () => {
  beforeEach(() => {
    queryClient.clear()
    vi.clearAllMocks()
    useToastStore.getState().clearToasts()
  })

  it('shows an error and sends a guest to /login when demo seed returns 401', async () => {
    ;(api.get as any).mockResolvedValue({ data: [] })
    ;(api.post as any).mockRejectedValue({
      response: { status: 401, data: { detail: 'Not authenticated.' } },
    })

    let currentPath = '/workspaces'
    function LocationProbe() {
      const location = useLocation()
      currentPath = `${location.pathname}${location.search}`
      return null
    }

    const user = userEvent.setup()
    render(
      <MemoryRouter initialEntries={['/workspaces']}>
        <QueryClientProvider client={queryClient}>
          <LocationProbe />
          <Workspaces />
        </QueryClientProvider>
      </MemoryRouter>,
    )

    // Wait for the empty state (and its demo button) to render first.
    await waitFor(() => {
      expect(screen.getByText('No workspaces yet')).toBeInTheDocument()
    })

    await user.click(screen.getByRole('button', { name: /load demo workspace/i }))

    await waitFor(() => {
      expect(api.post).toHaveBeenCalledWith('/demo/seed')
    })
    await waitFor(() => {
      // The button used to fail silently for guests; now it tells them
      // why and sends them to sign in instead of leaving them stuck.
      const toasts = useToastStore.getState().toasts
      expect(toasts.some((t) => t.type === 'error' && /sign in/i.test(t.title))).toBe(true)
      expect(currentPath).toBe('/login?redirect=/workspaces')
    })
  })
})
