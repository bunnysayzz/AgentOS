import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen, waitFor, fireEvent } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import Dashboard from './Dashboard'
import { useAuthStore } from '@/stores/authStore'
import { useWorkspaceStore } from '@/stores/workspaceStore'

vi.mock('@/services/api', () => ({
  default: { get: vi.fn() },
}))

import api from '@/services/api'

const queryClient = new QueryClient({
  defaultOptions: { queries: { retry: false } },
})

function renderDashboard() {
  return render(
    <MemoryRouter>
      <QueryClientProvider client={queryClient}>
        <Dashboard />
      </QueryClientProvider>
    </MemoryRouter>,
  )
}

// Default guest responses: everything empty (single aggregate endpoint)
function mockEmptyBackend() {
  ;(api.get as any).mockImplementation((url: string) => {
    if (url === '/dashboard/stats') {
      return Promise.resolve({
        data: {
          workspaces: [], workspace_count: 0, model_count: 0, call_count: 0,
          total_tokens: 0, total_cost_usd: 0, key_count: 0, configured_providers: 0,
          first_ws: null, workspace: null,
        },
      })
    }
    return Promise.resolve({ data: [] })
  })
}

describe('Dashboard - guest mode', () => {
  beforeEach(() => {
    useAuthStore.setState({
      accessToken: null, refreshToken: null, user: null,
      isAuthenticated: false, justSignedIn: false,
    })
    useWorkspaceStore.setState({ selectedWorkspaceId: null, selectedWorkspaceName: null })
    queryClient.clear()
    vi.clearAllMocks()
    mockEmptyBackend()
  })

  it('shows the demo workspace to guests, not the landing hero', async () => {
    renderDashboard()

    // Demo workspace heading, not the landing hero
    const heading = await screen.findByRole('heading', { level: 1 }, { timeout: 10_000 })
    expect(heading.textContent).toMatch(/Try the demo workspace/i)
    expect(screen.queryByText(/Build agents that work while you sleep/i)).not.toBeInTheDocument()

    // One clear sign-in CTA
    expect(screen.getByRole('link', { name: /sign up to save your work/i })).toBeInTheDocument()

    // No getting-started checklist for guests - the demo stats replace it
    expect(screen.queryByText('Getting Started')).not.toBeInTheDocument()

    // Demo stat cards (zero here: the mocked backend has no demo content)
    expect(screen.getByText('Agents', { exact: true })).toBeInTheDocument()
    expect(screen.getByText('Workflows', { exact: true })).toBeInTheDocument()

    // Zero-stats platform sections stay hidden for guests
    expect(screen.queryByText('Usage & Providers')).not.toBeInTheDocument()
    expect(screen.queryByText('Resources')).not.toBeInTheDocument()

    // Feature discovery remains
    expect(screen.getByText('Explore the platform')).toBeInTheDocument()
    expect(screen.getByText('MCP', { exact: true })).toBeInTheDocument()
  }, 15_000)

  it('links the domain cards to the right pages', async () => {
    renderDashboard()
    const heading = await screen.findByRole('heading', { level: 1 }, { timeout: 10_000 })
    expect(heading.textContent).toMatch(/Try the demo workspace/i)

    expect(screen.getByRole('link', { name: /connect external mcp servers/i })).toHaveAttribute('href', '/mcp')
    expect(screen.getByRole('link', { name: /prompt registry/i })).toHaveAttribute('href', '/prompts')
    expect(screen.getByRole('link', { name: /artifact store/i })).toHaveAttribute('href', '/artifacts')
  }, 15_000)
})

describe('Dashboard - authenticated', () => {
  // Fresh login: justSignedIn is true, so the one-time welcome hero shows.
  function mockAuth(overrides: Record<string, unknown> = {}) {
    useAuthStore.setState({
      accessToken: 'tok', refreshToken: '', isAuthenticated: true,
      user: { id: 'u1', email: 'a@b.com', username: 'a', fullName: 'Ada Lovelace' },
      ...overrides,
    })
  }

  beforeEach(() => {
    mockAuth({ justSignedIn: true })
    useWorkspaceStore.setState({ selectedWorkspaceId: null, selectedWorkspaceName: null })
    queryClient.clear()
    vi.clearAllMocks()
    mockEmptyBackend()
  })

  it('shows the getting-started checklist, not broken zero-stats, when the user has no workspace yet', async () => {
    renderDashboard()

    expect(await screen.findByText(/Welcome back, Ada/i)).toBeInTheDocument()

    // New user with no data gets guided, not shown a wall of zeros
    expect(await screen.findByText('Getting Started')).toBeInTheDocument()
    expect(screen.queryByText('Resources')).not.toBeInTheDocument()
    expect(screen.queryByText('Usage & Providers')).not.toBeInTheDocument()
  })

  it('welcomes the user and shows real stats when a workspace exists', async () => {
    ;(api.get as any).mockImplementation((url: string) => {
      if (url === '/dashboard/stats') {
        return Promise.resolve({
          data: {
            workspaces: [{ id: 'ws-1', name: 'Prod' }], workspace_count: 1,
            model_count: 1, call_count: 0, total_tokens: 0, total_cost_usd: 0,
            key_count: 1, configured_providers: 1, first_ws: 'ws-1',
            workspace: {
              agent_count: 1, workflow_count: 1, prompt_count: 0, tool_count: 0,
              secret_count: 0, artifact_count: 0, telemetry_events: 0, telemetry_errors: 0,
            },
          },
        })
      }
      return Promise.resolve({ data: [] })
    })

    renderDashboard()

    expect(await screen.findByText(/Welcome back, Ada/i)).toBeInTheDocument()
    expect(await screen.findByText('Resources')).toBeInTheDocument()
    expect(screen.getByText('Usage & Providers')).toBeInTheDocument()

    // Single workspace renders a stat card, not the multi-workspace selector
    expect(screen.queryByText('Prod')).not.toBeInTheDocument()
    expect(screen.getByText('Workspaces').closest('a')).toHaveAttribute('href', '/workspaces')

    // Metric cards are links, not dead divs
    expect(screen.getByText('Configured Providers').closest('a')).toHaveAttribute('href', '/providers')
    expect(screen.getByText('Total Spend').closest('a')).toHaveAttribute('href', '/budget')
    expect(screen.getByText('LLM Calls').closest('a')).toHaveAttribute('href', '/telemetry')

    // Once stats resolve with a workspace, the checklist and guest CTA disappear
    await waitFor(() => {
      expect(screen.queryByText('Getting Started')).not.toBeInTheDocument()
    })
    expect(screen.queryByText('Sign in to save your work')).not.toBeInTheDocument()
  })

  it('skips the welcome hero after a refresh (justSignedIn cleared) and shows data first', async () => {
    // Return visit after refresh: the ephemeral flag did not survive.
    mockAuth({ justSignedIn: false })
    ;(api.get as any).mockImplementation((url: string) => {
      if (url === '/dashboard/stats') {
        return Promise.resolve({
          data: {
            workspaces: [{ id: 'ws-1', name: 'Prod' }], workspace_count: 1,
            model_count: 3, call_count: 42, total_tokens: 12000, total_cost_usd: 0.0042,
            key_count: 2, configured_providers: 2, first_ws: 'ws-1',
            workspace: {
              agent_count: 2, workflow_count: 1, prompt_count: 4, tool_count: 3,
              team_count: 1, secret_count: 2, artifact_count: 5,
              call_count: 42, total_tokens: 12000, total_cost_usd: 0.0042,
              telemetry_events: 120, telemetry_errors: 3,
            },
          },
        })
      }
      return Promise.resolve({ data: [] })
    })

    renderDashboard()

    // No welcome hero - straight to the premium data dashboard.
    expect(screen.queryByText(/Welcome back/i)).not.toBeInTheDocument()
    expect(await screen.findByText('Overview')).toBeInTheDocument()
    expect(await screen.findByText('Resources')).toBeInTheDocument()
    expect(screen.getByText('Usage & Providers')).toBeInTheDocument()

    // Detailed data renders instead of onboarding copy
    expect(screen.getByText('42')).toBeInTheDocument()
    expect(screen.getByText('LLM Calls')).toBeInTheDocument()
    expect(screen.getByText('Activity pulse')).toBeInTheDocument()
    expect(screen.queryByText('Getting Started')).not.toBeInTheDocument()
    // Teams card reads the same team_count the Teams page lists
    expect(screen.getByText('Teams')).toBeInTheDocument()
  })

  it('shows the selected workspace usage, not the global total, when they disagree', async () => {
    // Regression: the usage cards read the global totals while the rest
    // of the page is per-workspace, so the dashboard showed 0 calls
    // next to recent runs with tokens, or a global count in a workspace
    // that had run nothing.
    mockAuth({ justSignedIn: false })
    ;(api.get as any).mockImplementation((url: string) => {
      if (url === '/dashboard/stats') {
        return Promise.resolve({
          data: {
            workspaces: [{ id: 'ws-1', name: 'Prod', created_at: '2026-12-01T00:00:00Z' }],
            workspace_count: 1, model_count: 3, call_count: 42, total_tokens: 12000,
            total_cost_usd: 0.0042, key_count: 2, configured_providers: 2, first_ws: 'ws-1',
            workspace: {
              agent_count: 0, workflow_count: 0, prompt_count: 0, tool_count: 0,
              team_count: 0, secret_count: 0, artifact_count: 0,
              call_count: 0, total_tokens: 0, total_cost_usd: 0,
              telemetry_events: 0, telemetry_errors: 0,
            },
          },
        })
      }
      return Promise.resolve({ data: [] })
    })

    renderDashboard()

    expect(await screen.findByText('Overview')).toBeInTheDocument()
    // The workspace ran nothing: the card says 0, never the global 42.
    expect(screen.getByText('LLM Calls')).toBeInTheDocument()
    expect(screen.queryByText('42')).not.toBeInTheDocument()
    expect(screen.getByText('last 7 days · in this workspace')).toBeInTheDocument()
  })

  it('switching the workspace chip updates the shared store and refetches stats', async () => {
    // Two workspaces -> the header workspace selector appears.
    ;(api.get as any).mockImplementation((url: string) => {
      if (url === '/dashboard/stats') {
        return Promise.resolve({
          data: {
            workspaces: [
              { id: 'ws-1', name: 'Prod' },
              { id: 'ws-2', name: 'Staging' },
            ],
            workspace_count: 2, model_count: 1, call_count: 5, total_tokens: 100,
            total_cost_usd: 0.001, key_count: 1, configured_providers: 1,
            first_ws: 'ws-1',
            workspace: {
              agent_count: 0, workflow_count: 0, prompt_count: 0, tool_count: 0,
              secret_count: 0, artifact_count: 0, telemetry_events: 0, telemetry_errors: 0,
            },
          },
        })
      }
      return Promise.resolve({ data: [] })
    })
    // Returning user (no welcome hero) so the Overview header with the
    // workspace selector chips is on screen.
    mockAuth({ justSignedIn: false })

    renderDashboard()

    // Established view -> selector chips for both workspaces.
    const staging = await screen.findByRole('button', { name: 'Staging' })
    fireEvent.click(staging)

    // Dashboard now drives the shared, persisted store.
    expect(useWorkspaceStore.getState().selectedWorkspaceId).toBe('ws-2')
    expect(useWorkspaceStore.getState().selectedWorkspaceName).toBe('Staging')
    await waitFor(() => {
      expect(api.get).toHaveBeenCalledWith('/dashboard/stats', {
        params: { workspace_id: 'ws-2', days: 7 },
      })
    })
  })

  it('heals a stale persisted workspace selection to the first real workspace', async () => {
    // Regression: the store persists the selection, so an id that no
    // longer exists (a deleted workspace, or the demo workspace after
    // its hourly reset rotated its id) made the dashboard show that
    // phantom's zeros until the user re-selected a real workspace.
    ;(api.get as any).mockImplementation((url: string) => {
      if (url === '/dashboard/stats') {
        return Promise.resolve({
          data: {
            workspaces: [{ id: 'ws-1', name: 'Prod' }], workspace_count: 1,
            model_count: 1, call_count: 0, total_tokens: 0, total_cost_usd: 0,
            key_count: 1, configured_providers: 1, first_ws: 'ws-1',
            workspace: {
              agent_count: 1, workflow_count: 0, prompt_count: 0, tool_count: 2,
              secret_count: 0, artifact_count: 0, telemetry_events: 0, telemetry_errors: 0,
            },
          },
        })
      }
      return Promise.resolve({ data: [] })
    })
    mockAuth({ justSignedIn: false })
    useWorkspaceStore.setState({ selectedWorkspaceId: 'phantom-id', selectedWorkspaceName: 'Gone' })

    renderDashboard()

    await waitFor(() => {
      expect(useWorkspaceStore.getState().selectedWorkspaceId).toBe('ws-1')
    })
    expect(useWorkspaceStore.getState().selectedWorkspaceName).toBe('Prod')
  })

  it('heals a demo selection carried over from guest mode to the first real workspace', async () => {
    // Same regression as the Layout heal: a signed-in user holding a
    // demo selection stored while a guest must land on their own
    // workspace, not stay on demo. The demo carve-out only applies to
    // a demo selection the user picked while signed in.
    ;(api.get as any).mockImplementation((url: string) => {
      if (url === '/dashboard/stats') {
        return Promise.resolve({
          data: {
            workspaces: [{ id: 'ws-1', name: 'Prod' }], workspace_count: 1,
            model_count: 1, call_count: 0, total_tokens: 0, total_cost_usd: 0,
            key_count: 1, configured_providers: 1, first_ws: 'ws-1',
            workspace: {
              agent_count: 1, workflow_count: 0, prompt_count: 0, tool_count: 2,
              secret_count: 0, artifact_count: 0, telemetry_events: 0, telemetry_errors: 0,
            },
          },
        })
      }
      return Promise.resolve({ data: [] })
    })
    // The current demo id, seeded into the shared query cache so the
    // heal can tell this selection is the demo workspace.
    queryClient.setQueryData(['demo-workspace'], { id: 'demo-new', name: 'Demo Workspace' })
    mockAuth({ justSignedIn: false })
    useWorkspaceStore.setState({ selectedWorkspaceId: 'demo-new', selectedWorkspaceName: 'Demo Workspace', selectedWorkspaceMode: 'guest' })

    renderDashboard()

    await waitFor(() => {
      expect(useWorkspaceStore.getState().selectedWorkspaceId).toBe('ws-1')
    })
    expect(useWorkspaceStore.getState().selectedWorkspaceName).toBe('Prod')
  })
})
