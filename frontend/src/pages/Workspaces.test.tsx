import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, useLocation } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { useToastStore } from '@/components/Toast'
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

  it('shows the read-only demo workspace card for a signed-in user', async () => {
    // Regression: the demo workspace was unreachable once signed in -
    // the membership list never contained it and the only entry point
    // (the empty-state button) vanished once the user had a workspace.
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
    expect(screen.getByText('Demo Workspace')).toBeInTheDocument()
    expect(screen.getByText('Read-only demo')).toBeInTheDocument()
    // The heading counts every card listed, demo card included: two
    // cards on screen means "2 workspaces", not "1 workspace".
    expect(screen.getByText('2 workspaces')).toBeInTheDocument()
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

  it('shows a retry row when the demo fetch fails, and stays quiet when demo mode is off', async () => {
    // Regression: a failed demo fetch used to fail silent - no card, no
    // error, no way to retry - on every surface that reads the demo query.
    const user = userEvent.setup()
    const demoCalls = () =>
      (api.get as any).mock.calls.filter((c: unknown[]) => c[0] === '/demo/workspace').length
    ;(api.get as any).mockImplementation((url: string) => {
      if (url === '/demo/workspace') {
        return Promise.reject({ response: { status: 503, data: { detail: 'unavailable' } } })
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
    expect(await screen.findByText(/couldn.t load/i)).toBeInTheDocument()

    const before = demoCalls()
    expect(before).toBeGreaterThan(0)
    await user.click(screen.getByRole('button', { name: /retry/i }))
    await waitFor(() => {
      expect(demoCalls()).toBeGreaterThan(before)
    })
  })

  it('shows no retry row when the demo fetch 403s (demo mode off)', async () => {
    ;(api.get as any).mockImplementation((url: string) => {
      if (url === '/demo/workspace') {
        return Promise.reject({ response: { status: 403, data: { detail: 'Demo mode is disabled' } } })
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
    expect(screen.queryByText(/couldn.t load/i)).not.toBeInTheDocument()
    expect(screen.queryByText('Demo Workspace')).not.toBeInTheDocument()
    // No demo card on screen, so the heading counts only the own list.
    expect(screen.getByText('1 workspace')).toBeInTheDocument()
  })

  it('never lists the demo workspace twice when a stale membership row leaks it in', async () => {
    // Regression from the Dec 5 E2E run: /workspaces showed "Demo
    // Workspace" twice, once as the read-only card and once as a bare
    // "/undefined" row with no counts.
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
    expect(screen.getByText('Read-only demo')).toBeInTheDocument()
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
    ;(api.get as any).mockResolvedValue({ data: [] })
    ;(api.post as any).mockResolvedValue({
      data: { id: 'ws-new', name: 'Fresh', slug: 'fresh', role: 'owner' },
    })

    const user = userEvent.setup()
    renderList()

    await user.click(screen.getByRole('button', { name: /new workspace/i }))
    await user.type(screen.getByPlaceholderText('My Workspace'), 'Fresh')
    await user.click(screen.getByRole('button', { name: /^create$/i }))

    await waitFor(() => {
      expect(api.post).toHaveBeenCalledWith('/workspaces/', { name: 'Fresh', description: '' })
      // List is invalidated so the new workspace appears with an Owner chip.
      expect(api.get).toHaveBeenCalled()
    })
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
