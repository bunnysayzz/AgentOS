import { beforeEach, describe, expect, it, vi } from 'vitest'
import { act } from 'react'
import { render, screen, waitFor, fireEvent } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import Dashboard, { DASHBOARD_LOAD_DEADLINE_MS } from './Dashboard'
import { useAuthStore } from '@/stores/authStore'
import { useWorkspaceStore } from '@/stores/workspaceStore'
import { keys } from '@/api/keys'

vi.mock('@/services/api', () => ({
  default: { get: vi.fn(), post: vi.fn() },
  refreshSessionToken: vi.fn(),
}))

// The Dashboard reads stats through the GraphQL client, not axios: the
// fetchers are mocked at the module boundary and resolve GraphQL-shaped
// (camelCase) payloads, the same shape the real client returns. The
// auth check is mocked with the same rule as the real one, so the
// fallback tests can tell an auth failure (no REST retry) apart from a
// transport failure (REST retry).
vi.mock('@/services/graphql', () => ({
  DASHBOARD_WINDOW_DAYS: 7,
  fetchDashboardStats: vi.fn(),
  // Bare mocks: no default implementation, so the list queries
  // resolve undefined and the cards fall back to the stats numbers
  // in every test that does not set them (old behaviour). Tests that
  // cover the list-derived counts set them explicitly.
  fetchAgents: vi.fn(),
  fetchWorkflows: vi.fn(),
  fetchPrompts: vi.fn(),
  fetchTools: vi.fn(),
  fetchTeams: vi.fn(),
  fetchMcpTools: vi.fn(),
  isGraphQLUnauthenticatedError: (err: unknown) =>
    (err as { response?: { status?: number } })?.response?.status === 401,
}))

import api, { refreshSessionToken } from '@/services/api'
import { fetchDashboardStats, fetchAgents, fetchWorkflows, fetchPrompts, fetchTools, fetchTeams, fetchMcpTools } from '@/services/graphql'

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

// Default guest responses: everything empty (single aggregate query)
function mockEmptyBackend() {
  ;(api.get as any).mockImplementation(() => Promise.resolve({ data: [] }))
  // clearAllMocks keeps implementations, so a list mock set by an
  // earlier test would leak into the next one and tick checklist
  // steps that should be undone. Reset the list fetchers to bare.
  ;(fetchAgents as any).mockResolvedValue(undefined)
  ;(fetchWorkflows as any).mockResolvedValue(undefined)
  ;(fetchPrompts as any).mockResolvedValue(undefined)
  ;(fetchTools as any).mockResolvedValue(undefined)
  ;(fetchTeams as any).mockResolvedValue(undefined)
  ;(fetchMcpTools as any).mockResolvedValue(undefined)
  ;(refreshSessionToken as any).mockResolvedValue(null)
}

// Empty dashboard stats, GraphQL-shaped, for the guest and new-user cases.
const EMPTY_STATS = {
  workspaces: [],
  workspaceCount: 0,
  modelCount: 0,
  callCount: 0,
  totalTokens: 0,
  totalCostUsd: 0,
  keyCount: 0,
  configuredProviders: 0,
  firstWs: null,
  demoWorkspace: null,
  workspace: null,
  isGuest: false,
  isDemo: false,
  demoAvailable: false,
}

// One GraphQL fetcher serves the dashboard: the workspace block's
// resource counts come from the dashboard stats payload itself.
function mockGraphQLStats(stats: Record<string, any>) {
  ;(fetchDashboardStats as any).mockResolvedValue(stats)
}

describe('Dashboard - guest mode', () => {
  beforeEach(() => {
    useAuthStore.setState({
      accessToken: null, refreshToken: null, user: null,
      isAuthenticated: false, justSignedIn: false,
    })
    useWorkspaceStore.setState({ selectedWorkspaceId: null })
    queryClient.clear()
    vi.clearAllMocks()
    mockEmptyBackend()
    ;(fetchDashboardStats as any).mockResolvedValue(EMPTY_STATS)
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

    // The All Domains card grid is gone: the sidebar already lists
    // all of it, so the dashboard keeps only Quick Actions.
    expect(screen.queryByText('Explore the platform')).not.toBeInTheDocument()
    expect(screen.queryByText('MCP', { exact: true })).not.toBeInTheDocument()
  }, 15_000)

  it('guest CTA is sign-in, not sign-up, when registration is closed', async () => {
    ;(api.get as any).mockImplementation((url: string) =>
      url.includes('/admin/setup/status')
        ? Promise.resolve({ data: { registration_open: false } })
        : Promise.resolve({ data: [] }),
    )
    renderDashboard()
    const heading = await screen.findByRole('heading', { level: 1 }, { timeout: 10_000 })
    expect(heading.textContent).toMatch(/Try the demo workspace/i)
    expect(await screen.findByRole('link', { name: /sign in to save your work/i })).toBeInTheDocument()
    expect(screen.queryByRole('link', { name: /sign up to save your work/i })).not.toBeInTheDocument()
    expect(screen.getByText(/Accounts are invite-only/i)).toBeInTheDocument()
  }, 15_000)

  it('guest usage cards show the same tokens, cost and runs as the stats payload', async () => {
    // Regression (#373): guests never saw usage at all, so the dashboard
    // read 0 while GraphQL, telemetry and logs reported the demo run.
    mockGraphQLStats({
      workspaces: [{ id: 'demo-1', name: 'Demo Workspace', role: 'guest' }],
      workspaceCount: 1, modelCount: 1, callCount: 1, failedCallCount: 1,
      totalTokens: 829, totalCostUsd: 0.000412, keyCount: 0,
      configuredProviders: 1, firstWs: 'demo-1',
      demoWorkspace: { id: 'demo-1', name: 'Demo Workspace' },
      isGuest: true, isDemo: true, demoAvailable: true,
      workspace: {
        agentCount: 3, workflowCount: 2, promptCount: 2, toolCount: 4,
        teamCount: 0, secretCount: 0, artifactCount: 1,
        telemetryEvents: 5, telemetryErrors: 1,
        callCount: 1, failedCallCount: 1, totalTokens: 829,
        totalCostUsd: 0.000412, runCount: 3,
        recentRuns: [
          { runId: 'run-ok', agentId: 'a1', agentName: 'Support Hero', status: 'completed', model: 'm', totalTokens: 829, costUsd: 0.000412, failedCalls: 0, createdAt: '2026-12-20T00:00:00Z' },
          { runId: 'run-bad', agentId: 'a1', agentName: 'Support Hero', status: 'failed', model: 'm', totalTokens: 0, costUsd: 0, failedCalls: 1, createdAt: '2026-12-20T00:01:00Z' },
          { runId: 'run-parked', agentId: 'a1', agentName: 'Support Hero', status: 'awaiting_approval', model: 'm', totalTokens: 0, costUsd: 0, failedCalls: 0, createdAt: '2026-12-20T00:02:00Z' },
        ],
      },
    })
    renderDashboard()
    expect(await screen.findByText('Usage & Providers')).toBeInTheDocument()
    expect(screen.getByText('829')).toBeInTheDocument()
    expect(screen.getByText('Tokens Processed')).toBeInTheDocument()
    expect(screen.getAllByText('$0.000412').length).toBeGreaterThan(0)
    expect(screen.getByText('Runs')).toBeInTheDocument()
    expect(screen.getAllByText(/in the shared demo workspace \(all visitors\)/).length).toBeGreaterThan(0)
    // Failed and parked runs keep their real status, never completed.
    expect(screen.getByText('failed')).toBeInTheDocument()
    expect(screen.getByText('awaiting_approval')).toBeInTheDocument()
    expect(screen.getAllByText('completed')).toHaveLength(1)
  }, 15_000)

  it('provider card never claims catalog models when no provider key is usable (#498)', async () => {
    // configuredProviders counts active rows with a usable key;
    // modelCount is the catalog size. 0 usable + 12 catalog must
    // read as no usable key, never "12 models available".
    mockGraphQLStats({
      workspaces: [{ id: 'demo-1', name: 'Demo Workspace', role: 'guest' }],
      workspaceCount: 1, modelCount: 12, callCount: 0, failedCallCount: 0,
      totalTokens: 0, totalCostUsd: 0, keyCount: 0,
      configuredProviders: 0, firstWs: 'demo-1',
      demoWorkspace: { id: 'demo-1', name: 'Demo Workspace' },
      isGuest: true, isDemo: true, demoAvailable: true,
      workspace: {
        agentCount: 4, workflowCount: 6, promptCount: 9, toolCount: 12,
        teamCount: 2, secretCount: 0, artifactCount: 3,
        telemetryEvents: 0, telemetryErrors: 0,
        callCount: 0, failedCallCount: 0, totalTokens: 0,
        totalCostUsd: 0, runCount: 0, recentRuns: [],
      },
    })
    renderDashboard()
    const label = await screen.findByText('Configured Providers')
    expect(label.previousElementSibling?.textContent).toBe('0')
    expect(screen.getByText(/No usable provider key on this deployment, so none of the 12 catalog models can run yet/)).toBeInTheDocument()
    expect(screen.queryByText(/12 models available/)).not.toBeInTheDocument()
  }, 15_000)

  it('guest quick actions explore the demo instead of creating', async () => {
    renderDashboard()
    const heading = await screen.findByRole('heading', { level: 1 }, { timeout: 10_000 })
    expect(heading.textContent).toMatch(/Try the demo workspace/i)

    expect(screen.queryByText('New Workspace')).not.toBeInTheDocument()
    expect(screen.queryByText('New Agent')).not.toBeInTheDocument()
    expect(screen.getByText('Read Knowledge')).toBeInTheDocument()
    expect(screen.getByText('Try Gallery')).toBeInTheDocument()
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
    localStorage.clear()
    mockAuth({ justSignedIn: true })
    useWorkspaceStore.setState({ selectedWorkspaceId: null })
    queryClient.clear()
    vi.clearAllMocks()
    mockEmptyBackend()
    ;(fetchDashboardStats as any).mockResolvedValue(EMPTY_STATS)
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
    mockGraphQLStats({
      workspaces: [{ id: 'ws-1', name: 'Prod' }], workspaceCount: 1,
      modelCount: 1, callCount: 0, totalTokens: 0, totalCostUsd: 0,
      keyCount: 1, configuredProviders: 1, firstWs: 'ws-1',
      workspace: {
        agentCount: 1, workflowCount: 1, promptCount: 0, toolCount: 0,
        secretCount: 0, artifactCount: 0, telemetryEvents: 0, telemetryErrors: 0,
        runCount: 1,
      },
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
    mockGraphQLStats({
      workspaces: [{ id: 'ws-1', name: 'Prod' }], workspaceCount: 1,
      modelCount: 3, callCount: 42, totalTokens: 12000, totalCostUsd: 0.0042,
      keyCount: 2, configuredProviders: 2, firstWs: 'ws-1',
      workspace: {
        agentCount: 2, workflowCount: 1, promptCount: 4, toolCount: 3,
        teamCount: 1, secretCount: 2, artifactCount: 5,
        callCount: 42, totalTokens: 12000, totalCostUsd: 0.0042,
        telemetryEvents: 120, telemetryErrors: 3, runCount: 9,
      },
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
    // Teams is a real page with seeded teams, so the dashboard
    // shows its count too instead of hiding it.
    expect(screen.getByText('Teams')).toBeInTheDocument()
  })

  it('shows the selected workspace usage, not the global total, when they disagree', async () => {
    // Regression: the usage cards read the global totals while the rest
    // of the page is per-workspace, so the dashboard showed 0 calls
    // next to recent runs with tokens, or a global count in a workspace
    // that had run nothing.
    mockAuth({ justSignedIn: false })
    mockGraphQLStats({
      workspaces: [{ id: 'ws-1', name: 'Prod', createdAt: '2026-12-01T00:00:00Z' }],
      workspaceCount: 1, modelCount: 3, callCount: 42, totalTokens: 12000,
      totalCostUsd: 0.0042, keyCount: 2, configuredProviders: 2, firstWs: 'ws-1',
      workspace: {
        agentCount: 0, workflowCount: 0, promptCount: 0, toolCount: 0,
        teamCount: 0, secretCount: 0, artifactCount: 0,
        callCount: 0, totalTokens: 0, totalCostUsd: 0,
        telemetryEvents: 0, telemetryErrors: 0,
      },
    })

    renderDashboard()

    expect(await screen.findByText('Overview')).toBeInTheDocument()
    // The workspace ran nothing: the card says 0, never the global 42.
    expect(screen.getByText('LLM Calls')).toBeInTheDocument()
    expect(screen.queryByText('42')).not.toBeInTheDocument()
    expect(screen.getByText('last 7 days · in this workspace')).toBeInTheDocument()
  })

  it('shows 0 usage, not the global total, when there is no workspace block', async () => {
    // No workspace block in the stats payload: the usage cards read
    // the workspace block only, so they show 0 instead of the global
    // total, which belongs to no page the cards link to.
    mockAuth({ justSignedIn: false })
    mockGraphQLStats({
      workspaces: [{ id: 'ws-1', name: 'Prod', createdAt: '2026-12-01T00:00:00Z' }],
      workspaceCount: 1, modelCount: 3, callCount: 42, totalTokens: 12000,
      totalCostUsd: 0.0042, keyCount: 2, configuredProviders: 2, firstWs: 'ws-1',
      workspace: null,
    })

    renderDashboard()

    expect(await screen.findByText('Overview')).toBeInTheDocument()
    // The workspace block is missing: the card says 0, never the global 42.
    expect(screen.getByText('LLM Calls')).toBeInTheDocument()
    expect(screen.queryByText('42')).not.toBeInTheDocument()
    expect(screen.getByText('last 7 days · in this workspace')).toBeInTheDocument()
  })

  it('switching the workspace chip updates the shared store and refetches stats', async () => {
    // Two workspaces -> the header workspace selector appears.
    mockGraphQLStats({
      workspaces: [
        { id: 'ws-1', name: 'Prod' },
        { id: 'ws-2', name: 'Staging' },
      ],
      workspaceCount: 2, modelCount: 1, callCount: 5, totalTokens: 100,
      totalCostUsd: 0.001, keyCount: 1, configuredProviders: 1,
      firstWs: 'ws-1',
      workspace: {
        agentCount: 0, workflowCount: 0, promptCount: 0, toolCount: 0,
        secretCount: 0, artifactCount: 0, telemetryEvents: 0, telemetryErrors: 0,
      },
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
    // The clicked chip shows as selected (the name now derives from the
    // list, it is not stored, so the chip state is the proof). Re-query
    // the button: the click refetches stats under the new workspace,
    // which remounts the chip list, so the pre-click node goes stale.
    await waitFor(() => {
      expect(screen.getByRole('button', { name: 'Staging' }).className).toContain('bg-primary-500/20')
    })
    await waitFor(() => {
      expect(fetchDashboardStats).toHaveBeenCalledWith({
        workspaceId: 'ws-2',
        days: 7,
      })
    })
  })

  it('shows the list counts, not the stats aggregate, when the two disagree', async () => {
    // Regression (W-P1-5): the dashboard showed 8 agents while the
    // Agents list showed 6, and 3 workflows next to a 1-workflow
    // list. The cards now read the same list queries the list pages
    // render, so they agree by construction. B3 extends the same fix
    // to Prompts, Tools and Artifacts: the aggregate counted
    // soft-deleted rows the lists had already dropped, so the
    // dashboard showed 3 prompts / 13 tools / 1 artifact next to
    // 0 / 10 / 0 lists.
    mockAuth({ justSignedIn: false })
    mockGraphQLStats({
      workspaces: [{ id: 'ws-1', name: 'Prod' }], workspaceCount: 1,
      modelCount: 1, callCount: 0, totalTokens: 0, totalCostUsd: 0,
      keyCount: 1, configuredProviders: 1, firstWs: 'ws-1',
      workspace: {
        agentCount: 8, workflowCount: 3, promptCount: 5, toolCount: 7,
        secretCount: 0, artifactCount: 4, telemetryEvents: 0, telemetryErrors: 0,
      },
    })
    const agents = Array.from({ length: 6 }, (_, i) => ({ id: `agent-${i}`, name: `Agent ${i}` }))
    ;(fetchAgents as any).mockResolvedValue(agents)
    ;(fetchWorkflows as any).mockResolvedValue([{ id: 'wf-1', name: 'Flow 1' }])
    ;(fetchPrompts as any).mockResolvedValue([
      { id: 'p-1', name: 'Prompt 1' },
      { id: 'p-2', name: 'Prompt 2' },
    ])
    ;(fetchTools as any).mockResolvedValue([
      { id: 't-1', name: 'Tool 1' },
      { id: 't-2', name: 'Tool 2' },
      { id: 't-3', name: 'Tool 3' },
    ])
    ;(api.get as any).mockImplementation((url: string) =>
      url.includes('/artifacts/')
        ? Promise.resolve({ data: [{ id: 'art-1', name: 'Artifact 1' }] })
        : Promise.resolve({ data: [] }),
    )

    renderDashboard()

    expect(await screen.findByText('Resources')).toBeInTheDocument()
    // The cards start on the stats numbers and flip to the list
    // counts once the list queries land: wait for the flip, then
    // check the stats numbers are gone.
    await waitFor(() => {
      const agentsCard = screen.getByText('Agents', { exact: true }).closest('a')
      expect(agentsCard?.textContent).toContain('6')
    })
    await waitFor(() => {
      const workflowsCard = screen.getByText('Workflows', { exact: true }).closest('a')
      expect(workflowsCard?.textContent).toContain('1')
    })
    await waitFor(() => {
      const promptsCard = screen.getByText('Prompts', { exact: true }).closest('a')
      expect(promptsCard?.textContent).toContain('2')
    })
    await waitFor(() => {
      const toolsCard = screen.getByText('Tools', { exact: true }).closest('a')
      expect(toolsCard?.textContent).toContain('3')
    })
    await waitFor(() => {
      const artifactsCard = screen.getByText('Artifacts', { exact: true }).closest('a')
      expect(artifactsCard?.textContent).toContain('1')
    })
    const agentsCard = screen.getByText('Agents', { exact: true }).closest('a')
    expect(agentsCard?.textContent).not.toContain('8')
    const workflowsCard = screen.getByText('Workflows', { exact: true }).closest('a')
    expect(workflowsCard?.textContent).not.toContain('3')
    const promptsCard = screen.getByText('Prompts', { exact: true }).closest('a')
    expect(promptsCard?.textContent).not.toContain('5')
    const toolsCard = screen.getByText('Tools', { exact: true }).closest('a')
    expect(toolsCard?.textContent).not.toContain('7')
    const artifactsCard = screen.getByText('Artifacts', { exact: true }).closest('a')
    expect(artifactsCard?.textContent).not.toContain('4')
  })

  it('labels failed calls in usage instead of silently dropping them', async () => {
    // Regression (B3): failed runs were invisible in usage - the
    // dashboard showed 1 call / 119 tokens while Telemetry showed
    // more, and failed recent runs read "0 tokens" as if they never
    // ran. Failed attempts stay out of the token totals (their rows
    // carry estimated tokens for a call that never happened), but
    // the usage card and the run row now say how many calls failed.
    mockAuth({ justSignedIn: false })
    mockGraphQLStats({
      workspaces: [{ id: 'ws-1', name: 'Prod' }], workspaceCount: 1,
      modelCount: 1, callCount: 1, failedCallCount: 2, totalTokens: 119,
      totalCostUsd: 0.000019, keyCount: 1, configuredProviders: 1, firstWs: 'ws-1',
      workspace: {
        agentCount: 1, workflowCount: 0, promptCount: 0, toolCount: 0,
        secretCount: 0, artifactCount: 0,
        callCount: 1, failedCallCount: 2, totalTokens: 119, totalCostUsd: 0.000019,
        telemetryEvents: 0, telemetryErrors: 0,
        recentRuns: [
          {
            runId: 'r-1', agentId: 'a-1', agentName: 'Agent One',
            status: 'failed', model: 'deepseek/deepseek-v4-flash',
            totalTokens: 0, costUsd: 0, failedCalls: 2,
            createdAt: '2026-12-08T10:00:00Z',
          },
        ],
      },
    })

    renderDashboard()

    expect(await screen.findByText('Overview')).toBeInTheDocument()
    expect(screen.getByText('LLM Calls')).toBeInTheDocument()
    expect(screen.getByText('in the last 7 days · in this workspace · 2 failed calls excluded from this count')).toBeInTheDocument()
    // The failed run still reads 0 tokens, but the failed attempts
    // are labelled next to it instead of vanishing.
    expect(screen.getByText('failed')).toBeInTheDocument()
    expect(screen.getByText('0 tokens')).toBeInTheDocument()
    expect(screen.getByText('2 failed calls')).toBeInTheDocument()
  })

  it('heals a stale persisted workspace selection to the first real workspace', async () => {
    // Regression: the store persists the selection, so an id that no
    // longer exists (a deleted workspace, or the demo workspace after
    // its hourly reset rotated its id) made the dashboard show that
    // phantom's zeros until the user re-selects a real workspace.
    mockGraphQLStats({
      workspaces: [{ id: 'ws-1', name: 'Prod' }], workspaceCount: 1,
      modelCount: 1, callCount: 0, totalTokens: 0, totalCostUsd: 0,
      keyCount: 1, configuredProviders: 1, firstWs: 'ws-1',
      workspace: {
        agentCount: 1, workflowCount: 0, promptCount: 0, toolCount: 2,
        secretCount: 0, artifactCount: 0, telemetryEvents: 0, telemetryErrors: 0,
      },
    })
    mockAuth({ justSignedIn: false })
    useWorkspaceStore.setState({ selectedWorkspaceId: 'phantom-id' })

    renderDashboard()

    await waitFor(() => {
      expect(useWorkspaceStore.getState().selectedWorkspaceId).toBe('ws-1')
    })
  })

  it('heals a demo selection carried over from guest mode to the first real workspace', async () => {
    // Same regression as the Layout heal: a signed-in user holding a
    // demo selection stored while a guest must land on their own
    // workspace, not stay on demo. The demo carve-out only applies to
    // a demo selection the user picked while signed in.
    mockGraphQLStats({
      workspaces: [{ id: 'ws-1', name: 'Prod' }], workspaceCount: 1,
      modelCount: 1, callCount: 0, totalTokens: 0, totalCostUsd: 0,
      keyCount: 1, configuredProviders: 1, firstWs: 'ws-1',
      workspace: {
        agentCount: 1, workflowCount: 0, promptCount: 0, toolCount: 2,
        secretCount: 0, artifactCount: 0, telemetryEvents: 0, telemetryErrors: 0,
      },
    })
    // The current demo id, seeded into the shared query cache so the
    // heal can tell this selection is the demo workspace.
    queryClient.setQueryData(keys.demoWorkspace, { id: 'demo-new', name: 'Demo Workspace' })
    mockAuth({ justSignedIn: false })
    useWorkspaceStore.setState({ selectedWorkspaceId: 'demo-new', selectedWorkspaceMode: 'guest' })

    renderDashboard()

    await waitFor(() => {
      expect(useWorkspaceStore.getState().selectedWorkspaceId).toBe('ws-1')
    })
  })

  it('shows the checklist for a fresh Personal workspace with no progress', async () => {
    // Regression: Personal is auto-created, so workspaceCount is 1
    // from the first login and the old workspaceCount === 0 gate
    // never showed the checklist. A fresh account landed on zeros.
    mockAuth({ justSignedIn: false })
    mockGraphQLStats({
      workspaces: [{ id: 'ws-1', name: 'Personal' }], workspaceCount: 1,
      modelCount: 0, callCount: 0, totalTokens: 0, totalCostUsd: 0,
      keyCount: 0, configuredProviders: 0, firstWs: 'ws-1',
      workspace: {
        agentCount: 0, workflowCount: 0, promptCount: 0, toolCount: 0,
        secretCount: 0, artifactCount: 0, telemetryEvents: 0, telemetryErrors: 0,
        runCount: 0, recentRuns: [],
      },
    })

    renderDashboard()

    expect(await screen.findByText('Getting Started')).toBeInTheDocument()
    expect(await screen.findByText('0/3 complete')).toBeInTheDocument()
    // Every step is one click to the page that does it.
    expect(screen.getByText('Add an AI provider').closest('a')).toHaveAttribute('href', '/providers?new=1')
    expect(screen.getByText('Create your first agent').closest('a')).toHaveAttribute('href', '/agents?new=1')
    expect(screen.getByText('Run it in the Playground').closest('a')).toHaveAttribute('href', '/playground')
    expect(screen.getByText('Connect a tool or connector').closest('a')).toHaveAttribute('href', '/connectors')
    // No zero-stat wall while nothing is set up yet.
    expect(screen.queryByText('Resources')).not.toBeInTheDocument()
    expect(screen.queryByText('Usage & Providers')).not.toBeInTheDocument()
  })

  it('ticks steps from real progress and hides the checklist once provider, agent and run are done', async () => {
    mockAuth({ justSignedIn: false })
    mockGraphQLStats({
      workspaces: [{ id: 'ws-1', name: 'Personal' }], workspaceCount: 1,
      modelCount: 1, callCount: 0, totalTokens: 0, totalCostUsd: 0,
      keyCount: 1, configuredProviders: 1, firstWs: 'ws-1',
      workspace: {
        agentCount: 1, workflowCount: 0, promptCount: 0, toolCount: 0,
        secretCount: 0, artifactCount: 0, telemetryEvents: 0, telemetryErrors: 0,
        runCount: 0, recentRuns: [],
      },
    })

    renderDashboard()

    expect(await screen.findByText('Getting Started')).toBeInTheDocument()
    expect(screen.getByText('2/3 complete')).toBeInTheDocument()
    expect(screen.getByText('Next')).toBeInTheDocument()
  })

  it('dismissing the checklist persists per user and brings the data view back', async () => {
    mockAuth({ justSignedIn: false })
    mockGraphQLStats({
      workspaces: [{ id: 'ws-1', name: 'Personal' }], workspaceCount: 1,
      modelCount: 0, callCount: 0, totalTokens: 0, totalCostUsd: 0,
      keyCount: 0, configuredProviders: 0, firstWs: 'ws-1',
      workspace: {
        agentCount: 0, workflowCount: 0, promptCount: 0, toolCount: 0,
        secretCount: 0, artifactCount: 0, telemetryEvents: 0, telemetryErrors: 0,
        runCount: 0, recentRuns: [],
      },
    })

    const first = renderDashboard()
    expect(await screen.findByText('Getting Started')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /dismiss getting started/i }))
    await waitFor(() => {
      expect(screen.queryByText('Getting Started')).not.toBeInTheDocument()
    })
    expect(localStorage.getItem('agentos-onboarding-dismissed:u1')).toBe('1')
    expect(await screen.findByText('Resources')).toBeInTheDocument()
    first.unmount()

    // A fresh mount for the same user stays dismissed.
    renderDashboard()
    expect(await screen.findByText('Resources')).toBeInTheDocument()
    expect(screen.queryByText('Getting Started')).not.toBeInTheDocument()
  })
})

describe('Dashboard - stats fallback', () => {
  // REST twin payload, snake_case, shaped like the live guest response:
  // the demo workspace with real resource counts.
  const REST_GUEST_STATS = {
    workspaces: [{ id: 'e189847d-df4f-4655-8538-542cfe9784e2', name: 'Demo Workspace', role: 'guest' }],
    workspace_count: 1,
    model_count: 11,
    call_count: 0,
    total_tokens: 0,
    total_cost_usd: 0.0,
    key_count: 0,
    configured_providers: 5,
    first_ws: 'e189847d-df4f-4655-8538-542cfe9784e2',
    workspace: {
      agent_count: 4, workflow_count: 3, prompt_count: 3, tool_count: 10,
      team_count: 0, secret_count: 0, artifact_count: 1,
      telemetry_events: 0, telemetry_errors: 0,
      call_count: 0, total_tokens: 0, total_cost_usd: 0.0,
      run_count: 0, recent_runs: [],
    },
    is_guest: true, is_demo: true, demo_available: true,
  }

  beforeEach(() => {
    useAuthStore.setState({
      accessToken: null, refreshToken: null, user: null,
      isAuthenticated: false, justSignedIn: false,
    })
    useWorkspaceStore.setState({ selectedWorkspaceId: null })
    queryClient.clear()
    vi.clearAllMocks()
    ;(fetchDashboardStats as any).mockResolvedValue(EMPTY_STATS)
  })

  it('falls back to the REST twin when the GraphQL request fails, and renders the demo stats', async () => {
    ;(fetchDashboardStats as any).mockRejectedValue(new Error('graphQL down'))
    ;(api.get as any).mockImplementation((url: string) =>
      url === '/dashboard/stats'
        ? Promise.resolve({ data: REST_GUEST_STATS })
        : Promise.resolve({ data: [] }),
    )

    renderDashboard()

    const heading = await screen.findByRole('heading', { level: 1 }, { timeout: 10_000 })
    expect(heading.textContent).toMatch(/Try the demo workspace/i)
    expect(api.get).toHaveBeenCalledWith(
      '/dashboard/stats',
      expect.objectContaining({ params: expect.objectContaining({ days: 7 }) }),
    )
    // The mapped REST numbers render: 4 demo agents, not a skeleton.
    expect(screen.getByText('Agents', { exact: true })).toBeInTheDocument()
  }, 15_000)

  it('does not fall back to REST on an auth failure', async () => {
    ;(fetchDashboardStats as any).mockRejectedValue({ response: { status: 401 } })
    ;(api.get as any).mockImplementation(() => Promise.resolve({ data: [] }))

    renderDashboard()

    await screen.findByRole('alert', {}, { timeout: 10_000 })
    expect(api.get).not.toHaveBeenCalledWith(
      '/dashboard/stats',
      expect.anything(),
    )
  }, 15_000)

  it('shows an error card with a Retry button when both transports fail, never an eternal skeleton', async () => {
    ;(fetchDashboardStats as any).mockRejectedValue(new Error('graphQL down'))
    ;(api.get as any).mockRejectedValue(new Error('REST down'))

    renderDashboard()

    expect(await screen.findByRole('alert', {}, { timeout: 10_000 })).toBeInTheDocument()
    expect(screen.getByText('Could not load the dashboard')).toBeInTheDocument()
    const retry = screen.getByRole('button', { name: /Try again/ })
    fireEvent.click(retry)

    // Retry re-fires the GraphQL query (and the REST fallback after it).
    // 2 calls, not 3: the first mount fired once, the Retry click fired
    // once. The query itself does not retry (retry: false): the queryFn
    // already tries two transports, so a retry would just replay the
    // whole 20s sequence before the error card comes back.
    await waitFor(() => {
      expect(fetchDashboardStats).toHaveBeenCalledTimes(2)
    })
    // The refetch does not retry either, so the error card comes back
    // after the skeleton flashes, it never sticks on the skeleton.
    expect(
      await screen.findByText('Could not load the dashboard', {}, { timeout: 10_000 }),
    ).toBeInTheDocument()
  }, 15_000)

  it('shows a short error card, never the raw abort text, when both transports abort', async () => {
    // Regression: an aborted request (GraphQL 10s abort, axios
    // timeout) showed "The user aborted a request." with no status,
    // which says nothing about what went wrong. The card now shows one
    // short line plus Retry; the timeout wording goes to a toast, and
    // the raw error goes to the console only, never to the page.
    const abortError = new Error('The user aborted a request.')
    abortError.name = 'AbortError'
    ;(fetchDashboardStats as any).mockRejectedValue(abortError)
    ;(api.get as any).mockRejectedValue({ code: 'ECONNABORTED', message: 'timeout of 10000ms exceeded' })

    renderDashboard()

    expect(await screen.findByText('Could not load the dashboard', {}, { timeout: 10_000 })).toBeInTheDocument()
    expect(screen.queryByText(/The user aborted a request/)).not.toBeInTheDocument()
    expect(screen.queryByText(/timeout of 10000ms exceeded/)).not.toBeInTheDocument()
    expect(screen.queryByText(/The request timed out/)).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Try again/ })).toBeInTheDocument()
  }, 15_000)

  it('shows the quota reset time and no raw failure dump on a quota failure', async () => {
    // The live Dec 7 failure: demo workspace 503 with the quota detail,
    // dashboard stats 500. The owner then ruled (Dec 9) that the card
    // must never list the failing requests, statuses, or server
    // messages: one short line naming the 13:30 IST reset, plus Retry.
    // The detail goes to a toast, the raw error to the console only.
    ;(fetchDashboardStats as any).mockRejectedValue(new Error('graphQL down'))
    ;(api.get as any).mockImplementation((url: string) => {
      if (url === '/dashboard/stats') {
        return Promise.reject({ response: { status: 500, data: 'Internal Server Error' } })
      }
      if (url === '/demo/workspace') {
        return Promise.reject({
          response: {
            status: 503,
            data: { detail: 'Demo workspace is not available right now: 429 Quota exceeded' },
          },
        })
      }
      return Promise.resolve({ data: [] })
    })

    renderDashboard()

    expect(await screen.findByText('Could not load the dashboard', {}, { timeout: 10_000 })).toBeInTheDocument()
    expect(await screen.findByText(/Daily quota exhausted/, {}, { timeout: 10_000 })).toBeInTheDocument()
    expect(screen.getByText(/13:30 IST/)).toBeInTheDocument()
    expect(screen.queryByText(/Dashboard stats \(500\)/)).not.toBeInTheDocument()
    expect(screen.queryByText(/Demo workspace \(503\)/)).not.toBeInTheDocument()
    expect(screen.queryByText(/429 Quota exceeded/)).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Try again/ })).toBeInTheDocument()
  }, 15_000)

  it('shows a short error card with Retry and no quota note when the failure is not quota', async () => {
    ;(fetchDashboardStats as any).mockRejectedValue(new Error('graphQL down'))
    ;(api.get as any).mockImplementation((url: string) => {
      if (url === '/dashboard/stats') {
        return Promise.reject({ response: { status: 500, data: 'Internal Server Error' } })
      }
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

    renderDashboard()

    expect(await screen.findByText('Could not load the dashboard', {}, { timeout: 10_000 })).toBeInTheDocument()
    expect(screen.queryByText(/Dashboard stats \(500\)/)).not.toBeInTheDocument()
    expect(screen.queryByText(/13:30/)).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Try again/ })).toBeInTheDocument()
  }, 15_000)

  it('keeps the error card when the workspace selection lands after the failure', async () => {
    // B1 retest: the stats query failed (toast fired) but no error card
    // ever appeared. The demo id landed late, the query key flipped,
    // the settled error vanished back into a skeleton and the deadline
    // re-armed. A failed load stays failed until Retry, whatever lands
    // in the workspace store meanwhile.
    ;(fetchDashboardStats as any).mockRejectedValue(new Error('graphQL down'))
    ;(api.get as any).mockImplementation((url: string) => {
      if (url === '/dashboard/stats') {
        return Promise.reject({ response: { status: 500, data: 'Internal Server Error' } })
      }
      return Promise.resolve({ data: [] })
    })

    renderDashboard()

    expect(await screen.findByText('Could not load the dashboard', {}, { timeout: 10_000 })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Try again/ })).toBeInTheDocument()
    // Late demo id: the selection lands after the failure, and the
    // retry attempt itself hangs, so a re-armed query would sit on the
    // skeleton again instead of the card.
    ;(fetchDashboardStats as any).mockImplementation(() => new Promise(() => {}))
    await act(async () => {
      useWorkspaceStore.setState({ selectedWorkspaceId: 'demo-1' })
    })
    expect(screen.getByText('Could not load the dashboard')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Try again/ })).toBeInTheDocument()
  }, 15_000)

  it('shows the error card after the load deadline even when the transports never settle', async () => {
    // B1: the guest dashboard sat on its skeleton for minutes with no
    // content and no error. Both transports have 10s caps, but a hung
    // request can outlive them; past the deadline the skeleton gives
    // way to the same error card + Retry as a settled failure. Both
    // transports hang here: the race starts the REST twin once GraphQL
    // is proven slow, so a REST twin that answers would resolve the
    // page instead of the deadline.
    ;(fetchDashboardStats as any).mockImplementation(() => new Promise(() => {}))
    ;(api.get as any).mockImplementation((url: string) => {
      if (url === '/dashboard/stats') return new Promise(() => {})
      return Promise.resolve({ data: [] })
    })

    vi.useFakeTimers()
    try {
      renderDashboard()
      expect(screen.queryByText('Could not load the dashboard')).not.toBeInTheDocument()
      await act(async () => {
        await vi.advanceTimersByTimeAsync(DASHBOARD_LOAD_DEADLINE_MS)
      })
      expect(screen.getByText('Could not load the dashboard')).toBeInTheDocument()
      expect(screen.getByRole('button', { name: /Try again/ })).toBeInTheDocument()
    } finally {
      vi.useRealTimers()
    }
  }, 15_000)
})

describe('Dashboard - guest payload guard (#423)', () => {
  const GUEST_STATS = {
    ...EMPTY_STATS,
    workspaceCount: 99,
    isGuest: true,
    isDemo: true,
    demoAvailable: true,
    demoWorkspace: { id: 'demo-1', name: 'Demo Workspace' },
    firstWs: 'demo-1',
  }
  beforeEach(() => {
    localStorage.clear()
    useAuthStore.setState({
      accessToken: 'tok', refreshToken: '', isAuthenticated: true, justSignedIn: false,
      user: { id: 'u1', email: 'a@b.com', username: 'a', fullName: 'Ada Lovelace' },
    })
    useWorkspaceStore.setState({ selectedWorkspaceId: null })
    queryClient.clear()
    vi.clearAllMocks()
    mockEmptyBackend()
  })

  it('refreshes once and refetches when a signed-in session gets guest demo stats', async () => {
    ;(fetchDashboardStats as any)
      .mockResolvedValueOnce(GUEST_STATS)
      .mockResolvedValue(EMPTY_STATS)
    ;(refreshSessionToken as any).mockResolvedValue('fresh-token')
    renderDashboard()
    expect(await screen.findByText('Getting Started')).toBeInTheDocument()
    expect(refreshSessionToken).toHaveBeenCalledTimes(1)
    expect(fetchDashboardStats).toHaveBeenCalledTimes(2)
    expect(screen.queryByText('99')).not.toBeInTheDocument()
  }, 15_000)

  it('shows the error card, never demo counts, when the refresh fails', async () => {
    ;(fetchDashboardStats as any).mockResolvedValue(GUEST_STATS)
    ;(refreshSessionToken as any).mockResolvedValue(null)
    renderDashboard()
    expect(await screen.findByText('Could not load the dashboard')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Try again/ })).toBeInTheDocument()
    expect(screen.queryByText('99')).not.toBeInTheDocument()
    expect(screen.queryByText('Getting Started')).not.toBeInTheDocument()
  }, 15_000)

  it('tools card counts registered plus MCP tools, like the Tools page', async () => {
    mockGraphQLStats({
      workspaces: [{ id: 'ws-1', name: 'Prod' }], workspaceCount: 1,
      modelCount: 1, callCount: 0, totalTokens: 0, totalCostUsd: 0,
      keyCount: 1, configuredProviders: 1, firstWs: 'ws-1',
      isGuest: false, isDemo: false, demoAvailable: false,
      workspace: {
        agentCount: 1, workflowCount: 0, promptCount: 0, toolCount: 3,
        teamCount: 0, secretCount: 0, artifactCount: 0,
        telemetryEvents: 0, telemetryErrors: 0,
        callCount: 0, failedCallCount: 0, totalTokens: 0,
        totalCostUsd: 0, runCount: 1, recentRuns: [],
      },
    })
    ;(fetchTools as any).mockResolvedValue([
      { id: 't-1' }, { id: 't-2' }, { id: 't-3' },
    ])
    ;(fetchMcpTools as any).mockResolvedValue([{ id: 'mcp:1' }, { id: 'mcp:2' }])
    renderDashboard()
    await waitFor(() => {
      const toolsCard = screen.getByText('Tools', { exact: true }).closest('a')
      expect(toolsCard?.textContent).toContain('5')
    })
  }, 15_000)
})
