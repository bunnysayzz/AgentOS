import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, useLocation } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import WorkspaceSelector from './WorkspaceSelector'
import { useAuthStore } from '@/stores/authStore'
import { useWorkspaceStore } from '@/stores/workspaceStore'
import { keys } from '@/api/keys'

vi.mock('@/services/api', () => ({
  default: { get: vi.fn() },
}))

import api from '@/services/api'

const queryClient = new QueryClient({
  // No retry delay in tests: the query-level retry would otherwise
  // schedule the second attempt at the default 1000ms, exactly when
  // findByRole below times out.
  defaultOptions: { queries: { retry: false, retryDelay: 0 } },
})

function LocationDisplay() {
  const location = useLocation()
  return <div data-testid="location">{location.pathname}</div>
}

function renderSelector(initialEntries: string[] = ['/agents']) {
  return render(
    <MemoryRouter initialEntries={initialEntries}>
      <QueryClientProvider client={queryClient}>
        <LocationDisplay />
        <WorkspaceSelector />
      </QueryClientProvider>
    </MemoryRouter>,
  )
}

describe('WorkspaceSelector', () => {
  beforeEach(() => {
    // These tests simulate a signed-in user: the workspace list query is
    // signed-in only (guests never fire it), so the auth store must say
    // so or the list never loads.
    useAuthStore.setState({
      accessToken: 'tok', refreshToken: '', isAuthenticated: true, justSignedIn: false,
      user: { id: 'u-1', email: 'u@example.com', username: 'user', fullName: 'User' },
      signedInAt: Date.now(),
    })
    useWorkspaceStore.getState().clearSelectedWorkspace()
    queryClient.clear()
    vi.clearAllMocks()
  })

  it('shows a loading state while the list is in flight, not nothing', async () => {
    // Regression: with no selection and an empty list the switcher
    // returned null, so a fresh sign-in saw no workspace control
    // anywhere while the list was still loading.
    ;(api.get as any).mockImplementation(() => new Promise(() => {}))
    renderSelector()
    const button = screen.getByRole('button', { name: /loading workspaces/i })
    expect(button).toBeInTheDocument()
    expect(button).toBeDisabled()
  })

  it('shows a retry button when the list fails, and retrying loads the list', async () => {
    // Persistent rejection, not Once mocks: a queued Once rejection
    // left over from a failed attempt would leak into the next test
    // and fail its first fetch.
    ;(api.get as any).mockRejectedValue(new Error('boom'))
    const user = userEvent.setup()
    renderSelector()

    const retry = await screen.findByRole('button', { name: /workspaces unavailable/i })
    ;(api.get as any).mockResolvedValue({ data: [{ id: 'ws-1', name: 'Alpha' }] })
    await user.click(retry)
    expect(await screen.findByRole('button', { name: /select workspace/i })).toBeInTheDocument()
  })

  it('shows a disabled empty state when the user genuinely has no workspaces', async () => {
    ;(api.get as any).mockResolvedValue({ data: [] })
    renderSelector()
    const button = await screen.findByRole('button', { name: /no workspaces yet/i })
    expect(button).toBeDisabled()
  })

  it('opens the dropdown and selects a workspace', async () => {
    ;(api.get as any).mockResolvedValue({
      data: [
        { id: 'ws-1', name: 'Alpha' },
        { id: 'ws-2', name: 'Beta' },
      ],
    })
    const user = userEvent.setup()
    renderSelector()

    await user.click(await screen.findByRole('button', { name: /select workspace/i }))
    await user.click(await screen.findByText('Alpha'))

    expect(useWorkspaceStore.getState().selectedWorkspaceId).toBe('ws-1')
    // The name is derived from the list now, not stored: the switcher
    // button shows the selected workspace name.
    expect(screen.getByRole('button', { name: /alpha/i })).toBeInTheDocument()
  })

  it('shows the selected workspace name on the button', async () => {
    ;(api.get as any).mockResolvedValue({
      data: [{ id: 'ws-1', name: 'Alpha' }],
    })
    useWorkspaceStore.getState().setSelectedWorkspace('ws-1')
    const user = userEvent.setup()
    renderSelector()

    // Button now shows the selected workspace name
    const button = await screen.findByRole('button', { name: /alpha/i })
    expect(button).toBeInTheDocument()
    await user.click(button)
    // Dropdown opens and also lists the workspace option
    expect(await screen.findAllByText('Alpha')).toHaveLength(2)
  })

  it('closes the dropdown on Escape', async () => {
    // Regression: the dropdown had no key handler, so once open it only
    // closed by picking a workspace - Escape did nothing.
    ;(api.get as any).mockResolvedValue({
      data: [
        { id: 'ws-1', name: 'Alpha' },
        { id: 'ws-2', name: 'Beta' },
      ],
    })
    const user = userEvent.setup()
    renderSelector()

    await user.click(await screen.findByRole('button', { name: /select workspace/i }))
    expect(await screen.findByText('Beta')).toBeInTheDocument()
    await user.keyboard('{Escape}')
    expect(screen.queryByText('Beta')).not.toBeInTheDocument()
  })

  it('never lists the demo workspace for a signed-in user, even with a stale cached demo entry', async () => {
    // The demo is guest-only: a signed-in user must not see it in the
    // switcher, even when a demo summary sits in the shared cache from
    // an earlier guest session. The hook never fetches it for them,
    // and the merge is guest-gated, so the cached entry cannot leak in.
    queryClient.setQueryData(keys.demoWorkspace, {
      id: 'demo-1', name: 'Demo Workspace', slug: 'demo', is_demo: true,
      counts: { agents: 4, workflows: 3, prompts: 3, tools: 5, memory_entries: 3, artifacts: 1 },
      published_agents: [],
    })
    ;(api.get as any).mockResolvedValue({ data: [{ id: 'ws-1', name: 'Alpha' }] })
    const user = userEvent.setup()
    renderSelector()

    await user.click(await screen.findByRole('button', { name: /select workspace/i }))
    expect(await screen.findByText('Alpha')).toBeInTheDocument()
    expect(screen.queryByText('Demo Workspace')).not.toBeInTheDocument()
  })

  it('lists the demo workspace for a guest', async () => {
    // Guests have no workspace list: the demo is their only workspace,
    // merged in from the cached demo summary.
    useAuthStore.setState({
      accessToken: null, refreshToken: null, user: null,
      isAuthenticated: false, justSignedIn: false, signedInAt: null,
    })
    const demo = {
      id: 'demo-1', name: 'Demo Workspace', slug: 'demo', is_demo: true,
      counts: { agents: 4, workflows: 3, prompts: 3, tools: 5, memory_entries: 3, artifacts: 1 },
      published_agents: [],
    }
    queryClient.setQueryData(keys.demoWorkspace, demo)
    ;(api.get as any).mockResolvedValue({ data: demo })
    const user = userEvent.setup()
    renderSelector()

    await user.click(await screen.findByRole('button', { name: /select workspace/i }))
    expect(await screen.findByText('Demo Workspace')).toBeInTheDocument()
    expect(screen.getByText('demo')).toBeInTheDocument()
    await user.click(screen.getByText('Demo Workspace'))

    expect(useWorkspaceStore.getState().selectedWorkspaceId).toBe('demo-1')
    // No management gear for guests.
    expect(screen.queryByRole('button', { name: /workspace members & details/i })).not.toBeInTheDocument()
    // The name is derived from the list now, not stored: the switcher
    // button shows the demo name.
    expect(screen.getByRole('button', { name: /demo workspace/i })).toBeInTheDocument()
  })

  it('hides New workspace for a guest, but keeps View all workspaces', async () => {
    // Guests see demo only: no workspace creation anywhere.
    useAuthStore.setState({
      accessToken: null, refreshToken: null, user: null,
      isAuthenticated: false, justSignedIn: false, signedInAt: null,
    })
    const demo = {
      id: 'demo-1', name: 'Demo Workspace', slug: 'demo', is_demo: true,
      counts: { agents: 4, workflows: 3, prompts: 3, tools: 5, memory_entries: 3, artifacts: 1 },
      published_agents: [],
    }
    queryClient.setQueryData(keys.demoWorkspace, demo)
    ;(api.get as any).mockResolvedValue({ data: demo })
    const user = userEvent.setup()
    renderSelector()

    await user.click(await screen.findByRole('button', { name: /select workspace/i }))
    expect(await screen.findByText('Demo Workspace')).toBeInTheDocument()
    expect(screen.queryByText('New workspace')).not.toBeInTheDocument()
    expect(screen.getByText('View all workspaces')).toBeInTheDocument()
  })

  it('stays on the same page when switching from another page', async () => {
    ;(api.get as any).mockResolvedValue({
      data: [
        { id: 'ws-1', name: 'Alpha' },
        { id: 'ws-2', name: 'Beta' },
      ],
    })
    const user = userEvent.setup()
    renderSelector()

    expect(screen.getByTestId('location')).toHaveTextContent('/agents')
    await user.click(await screen.findByRole('button', { name: /select workspace/i }))
    await user.click(await screen.findByText('Beta'))

    expect(useWorkspaceStore.getState().selectedWorkspaceId).toBe('ws-2')
    await waitFor(() => {
      expect(screen.getByTestId('location')).toHaveTextContent('/agents')
    })
  })

  it('rewrites only a workspace-scoped URL when switching', async () => {
    ;(api.get as any).mockResolvedValue({
      data: [
        { id: 'ws-1', name: 'Alpha' },
        { id: 'ws-2', name: 'Beta' },
      ],
    })
    const user = userEvent.setup()
    renderSelector(['/workspaces/ws-1/agents'])

    expect(screen.getByTestId('location')).toHaveTextContent('/workspaces/ws-1/agents')
    await user.click(await screen.findByRole('button', { name: /select workspace/i }))
    await user.click(await screen.findByText('Beta'))

    expect(useWorkspaceStore.getState().selectedWorkspaceId).toBe('ws-2')
    await waitFor(() => {
      expect(screen.getByTestId('location')).toHaveTextContent('/workspaces/ws-2/agents')
    })
  })

  it('shows New workspace and View all workspaces in the dropdown, and a settings gear once selected', async () => {
    ;(api.get as any).mockResolvedValue({
      data: [{ id: 'ws-1', name: 'Alpha' }],
    })
    const user = userEvent.setup()
    renderSelector()

    // No gear before a workspace is selected.
    expect(screen.queryByRole('button', { name: /workspace members/i })).not.toBeInTheDocument()

    await user.click(await screen.findByRole('button', { name: /select workspace/i }))
    expect(await screen.findByText('New workspace')).toBeInTheDocument()
    expect(screen.getByText('View all workspaces')).toBeInTheDocument()

    await user.click(screen.getByText('View all workspaces'))
    await waitFor(() => {
      expect(screen.getByTestId('location')).toHaveTextContent('/workspaces')
    })

    // Back on the page, pick the workspace - the gear appears and
    // opens that workspace's management page.
    await user.click(await screen.findByRole('button', { name: /select workspace/i }))
    await user.click(await screen.findByText('Alpha'))
    const gear = await screen.findByRole('button', { name: /workspace members & details/i })
    await user.click(gear)
    await waitFor(() => {
      expect(screen.getByTestId('location')).toHaveTextContent('/workspaces/ws-1')
    })
  })

  it('dropdown is a solid panel, not glass', async () => {
    // Regression: the dropdown used glass-panel, 50% transparent in
    // dark mode, so page content showed through it. Floating surfaces
    // must be opaque in both themes.
    // The earlier test selected a workspace and the store persists it,
    // so reset the selection or the switcher button is named after it
    // instead of 'Select workspace'.
    useWorkspaceStore.getState().clearSelectedWorkspace()
    ;(api.get as any).mockResolvedValue({
      data: [{ id: 'ws-1', name: 'Alpha' }],
    })
    const user = userEvent.setup()
    renderSelector()

    await user.click(await screen.findByRole('button', { name: /select workspace/i }))
    const menu = await screen.findByText('New workspace')
    const panel = menu.closest('div[class*="solid-panel"]')
    expect(panel).not.toBeNull()
    expect(panel!.className).not.toContain('glass-panel')
  })
})
