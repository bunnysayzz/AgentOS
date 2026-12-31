import { describe, expect, it, vi, beforeEach } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import Budget from './Budget'
import { useWorkspaceStore } from '@/stores/workspaceStore'
import { useAuthStore } from '@/stores/authStore'

vi.mock('@/services/api', () => ({
  default: {
    get: vi.fn(() => Promise.resolve({ data: [] })),
    post: vi.fn(),
    patch: vi.fn(),
    delete: vi.fn(),
  },
}))

// The budget headline reads through the GraphQL client; the cost
// breakdown reads its REST twin, which carries the accepted-outcome
// fields. Mock both at the module boundary.
vi.mock('@/services/graphql', () => ({
  fetchBudget: vi.fn(),
}))

import api from '@/services/api'
import { fetchBudget } from '@/services/graphql'

const queryClient = new QueryClient({
  defaultOptions: { queries: { retry: false } },
})

const EMPTY_COSTS = { total_cost_usd: 0, total_calls: 0, total_tokens: 0, by_model: {} }
const EMPTY_BREAKDOWN = { total_cost_usd: 0, total_calls: 0, by_agent: [], by_user: [] }

function mockBreakdown(breakdown: Record<string, unknown>) {
  ;(api.get as any).mockImplementation((url: string) => {
    if (url.includes('/budget/costs/breakdown')) return Promise.resolve({ data: breakdown })
    return Promise.resolve({ data: [] })
  })
}

function mockBudget(
  budget: Record<string, unknown>,
  blocked = false,
  caps: { per_agent?: unknown[]; per_user?: unknown[] } = {},
  monthly: Record<string, unknown> = EMPTY_COSTS,
  daily: Record<string, unknown> = EMPTY_COSTS,
) {
  ;(fetchBudget as any).mockResolvedValue({
    budget,
    monthly,
    daily,
    alerts: [],
    blocked,
    per_agent: caps.per_agent ?? [],
    per_user: caps.per_user ?? [],
  })
  mockBreakdown(EMPTY_BREAKDOWN)
}

function renderBudget() {
  return render(
    <MemoryRouter>
      <QueryClientProvider client={queryClient}>
        <Budget />
      </QueryClientProvider>
    </MemoryRouter>,
  )
}

beforeEach(() => {
  queryClient.clear()
  vi.clearAllMocks()
  mockBreakdown(EMPTY_BREAKDOWN)
  useWorkspaceStore.setState({ selectedWorkspaceId: 'ws-1', selectedWorkspaceMode: 'signed-in' })
})

describe('Budget status card', () => {
  it('reads "Not set" when no limits are configured, agreeing with the empty state', async () => {
    mockBudget({
      monthly_limit_usd: null,
      daily_limit_usd: null,
      alert_threshold_pct: 80,
      hard_limit: false,
      alert_webhook: null,
    })
    renderBudget()
    await waitFor(() => expect(screen.getByText('No budget configured')).toBeInTheDocument())
    expect(screen.getByText('Not set')).toBeInTheDocument()
    expect(screen.queryByText('Active')).not.toBeInTheDocument()
  })

  it('reads "Active" when a limit is configured', async () => {
    mockBudget({
      monthly_limit_usd: 25,
      daily_limit_usd: 5,
      alert_threshold_pct: 80,
      hard_limit: true,
      alert_webhook: null,
    })
    renderBudget()
    await waitFor(() => expect(screen.getByText('Active')).toBeInTheDocument())
    expect(screen.queryByText('No budget configured')).not.toBeInTheDocument()
  })

  it('reads "BLOCKED" when the budget is exceeded', async () => {
    mockBudget(
      {
        monthly_limit_usd: 25,
        daily_limit_usd: null,
        alert_threshold_pct: 80,
        hard_limit: true,
        alert_webhook: null,
      },
      true,
    )
    renderBudget()
    await waitFor(() => expect(screen.getByText('BLOCKED')).toBeInTheDocument())
  })
})

describe('Budget cap line (B8)', () => {
  it('a workspace with no budget reads its own state, never the demo cap', async () => {
    mockBudget({
      monthly_limit_usd: null,
      daily_limit_usd: null,
      alert_threshold_pct: 80,
      hard_limit: false,
      alert_webhook: null,
    })
    renderBudget()
    await waitFor(() => expect(screen.getByText('No budget configured')).toBeInTheDocument())
    expect(screen.getByText('No budget cap set for this workspace.')).toBeInTheDocument()
    expect(screen.queryByText(/Demo workspace/)).not.toBeInTheDocument()
  })

  it('a workspace with limits reads its own cap', async () => {
    mockBudget({
      monthly_limit_usd: 25,
      daily_limit_usd: 5,
      alert_threshold_pct: 80,
      hard_limit: true,
      alert_webhook: null,
    })
    renderBudget()
    await waitFor(() =>
      expect(screen.getByText('Capped at $25/month and $5/day, hard limit on.')).toBeInTheDocument(),
    )
    expect(screen.queryByText(/Demo workspace/)).not.toBeInTheDocument()
  })

  it('a monthly-only cap names just the monthly limit', async () => {
    mockBudget({
      monthly_limit_usd: 10,
      daily_limit_usd: null,
      alert_threshold_pct: 80,
      hard_limit: false,
      alert_webhook: null,
    })
    renderBudget()
    await waitFor(() =>
      expect(screen.getByText('Capped at $10/month, hard limit off.')).toBeInTheDocument(),
    )
  })
})

describe('Budget headline counts (B8)', () => {
  it('calls card shows Loading while loading, never a dash or false 0, then the real count (#523)', async () => {
    let resolveBudget!: (v: unknown) => void
    const budgetPromise = new Promise((resolve) => {
      resolveBudget = resolve
    })
    ;(fetchBudget as any).mockReturnValue(budgetPromise)
    mockBreakdown(EMPTY_BREAKDOWN)
    renderBudget()
    const label = screen.getByText('Calls This Month')
    expect(label.previousElementSibling?.textContent).toBe('Loading…')
    expect(screen.getByText('This Month').previousElementSibling?.textContent).toBe('Loading…')
    expect(screen.getByText('Budget Status').previousElementSibling?.textContent).toBe('Loading…')
    resolveBudget({
      budget: {
        monthly_limit_usd: null,
        daily_limit_usd: null,
        alert_threshold_pct: 80,
        hard_limit: false,
        alert_webhook: null,
      },
      monthly: { total_cost_usd: 0.00002, total_calls: 1, total_tokens: 119, by_model: {} },
      daily: EMPTY_COSTS,
      alerts: [],
      blocked: false,
      per_agent: [],
      per_user: [],
    })
    await waitFor(() => expect(label.previousElementSibling?.textContent).toBe('1'))
  })
})

describe('Budget spend formatting', () => {
  it('headline and breakdown agree: sub-cent spend keeps precision in both (#411)', async () => {
    // The audit's case: a $0.000019 run while the headline said $0.0000.
    mockBudget(
      {
        monthly_limit_usd: null,
        daily_limit_usd: null,
        alert_threshold_pct: 80,
        hard_limit: false,
        alert_webhook: null,
      },
      false,
      {},
      {
        total_cost_usd: 0.00002,
        total_calls: 1,
        total_tokens: 119,
        by_model: { 'agentrouter/deepseek/deepseek-v4-flash': { calls: 1, tokens: 119, cost_usd: 0.000019 } },
      },
    )
    renderBudget()
    await waitFor(() => expect(screen.getByText('agentrouter/deepseek/deepseek-v4-flash')).toBeInTheDocument())
    // A real sub-cent cost never rounds to $0.00 (#411): This Month
    // reads $0.00002, the by-model row reads $0.000019, and only the
    // genuinely empty Today card reads $0.00.
    expect(screen.getAllByText('$0.00002')).toHaveLength(1)
    expect(screen.getByText('$0.000019')).toBeInTheDocument()
    expect(screen.getAllByText('$0.00')).toHaveLength(1)
  })

  it('past $0.01 the headline shows real precision', async () => {
    mockBudget(
      {
        monthly_limit_usd: null,
        daily_limit_usd: null,
        alert_threshold_pct: 80,
        hard_limit: false,
        alert_webhook: null,
      },
      false,
      {},
      {
        total_cost_usd: 0.02,
        total_calls: 1,
        total_tokens: 119,
        by_model: { 'agentrouter/deepseek/deepseek-v4-flash': { calls: 1, tokens: 119, cost_usd: 0.02 } },
      },
    )
    renderBudget()
    await waitFor(() => expect(screen.getByText('agentrouter/deepseek/deepseek-v4-flash')).toBeInTheDocument())
    expect(screen.getAllByText('$0.02').length).toBeGreaterThan(0)
  })
})

describe('Budget configure modal', () => {
  beforeEach(() => {
    ;(api as any).patch?.mockResolvedValue?.({ data: {} })
  })

  it('starts blank with no cap, offers the preset cap button and alert chips', async () => {
    mockBudget({
      monthly_limit_usd: null,
      daily_limit_usd: null,
      alert_threshold_pct: 80,
      hard_limit: false,
      alert_webhook: null,
    })
    const user = userEvent.setup()
    renderBudget()
    await user.click(await screen.findByRole('button', { name: /configure budget/i }))

    // No cap set means blank fields, not a $25/$5 prefill that a
    // plain save would silently turn into a real cap (#457).
    const limitInputs = screen.getAllByPlaceholderText('Leave empty for unlimited')
    expect(limitInputs).toHaveLength(2)
    for (const input of limitInputs) expect(input).toHaveValue(null)
    expect(screen.queryByDisplayValue('25')).not.toBeInTheDocument()
    // The demo cap is still one explicit click away.
    expect(screen.getByRole('button', { name: /set a \$25\/month cap/i })).toBeInTheDocument()
    // Chips, not a slider: no range input and no dead email panel.
    expect(screen.queryByRole('slider')).not.toBeInTheDocument()
    expect(screen.queryByText('Email alerts not available')).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: '50%' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '80%' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '100%' })).toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: '100%' }))
    await user.click(screen.getByRole('button', { name: /save budget/i }))
    await waitFor(() =>
      expect((api as any).patch).toHaveBeenCalledWith(
        '/workspaces/ws-1/budget',
        expect.objectContaining({ monthly_limit_usd: null, daily_limit_usd: null, alert_threshold_pct: 100 }),
      ),
    )
  })

  it('one click in the modal sets the $25/month cap', async () => {
    mockBudget({
      monthly_limit_usd: null,
      daily_limit_usd: null,
      alert_threshold_pct: 80,
      hard_limit: false,
      alert_webhook: null,
    })
    const user = userEvent.setup()
    renderBudget()
    await user.click(await screen.findByRole('button', { name: /configure budget/i }))
    await user.click(screen.getByRole('button', { name: /set a \$25\/month cap/i }))
    await waitFor(() =>
      expect((api as any).patch).toHaveBeenCalledWith(
        '/workspaces/ws-1/budget',
        expect.objectContaining({ monthly_limit_usd: 25, daily_limit_usd: 5, hard_limit: true }),
      ),
    )
  })

  it('empty state offers the $25/month cap in one click', async () => {
    mockBudget({
      monthly_limit_usd: null,
      daily_limit_usd: null,
      alert_threshold_pct: 80,
      hard_limit: false,
      alert_webhook: null,
    })
    const user = userEvent.setup()
    renderBudget()
    expect(await screen.findByText('Set a spending limit for this workspace to control costs')).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: /set the \$25\/month cap/i }))
    await waitFor(() =>
      expect((api as any).patch).toHaveBeenCalledWith(
        '/workspaces/ws-1/budget',
        expect.objectContaining({ monthly_limit_usd: 25, daily_limit_usd: 5, hard_limit: true }),
      ),
    )
  })
})

describe('Budget names, caps and alert labels', () => {
  beforeEach(() => {
    ;(api as any).patch?.mockResolvedValue?.({ data: {} })
  })

  it('cost breakdown shows agent and user names, not raw UUIDs', async () => {
    mockBudget({
      monthly_limit_usd: 25,
      daily_limit_usd: 5,
      alert_threshold_pct: 80,
      hard_limit: true,
      alert_webhook: null,
    })
    mockBreakdown({
      total_cost_usd: 0.02,
      total_calls: 2,
      by_agent: [{ agent_id: 'agent-uuid-1', name: 'Researcher', calls: 1, tokens: 50, cost_usd: 0.01 }],
      by_user: [{ user_id: 'user-uuid-1', name: 'Test User', calls: 1, tokens: 50, cost_usd: 0.01 }],
    })
    renderBudget()
    await waitFor(() => expect(screen.getByText('Researcher')).toBeInTheDocument())
    expect(screen.getByText('Test User')).toBeInTheDocument()
    expect(screen.queryByText('agent-uuid-1')).not.toBeInTheDocument()
    expect(screen.queryByText('user-uuid-1')).not.toBeInTheDocument()
  })

  it('per-agent and per-user caps render with spent vs limit', async () => {
    mockBudget(
      {
        monthly_limit_usd: 25,
        daily_limit_usd: 5,
        alert_threshold_pct: 80,
        hard_limit: true,
        alert_webhook: null,
      },
      false,
      {
        per_agent: [{ agent_id: 'a1', name: 'Researcher', limit: 5, spent: 1, blocked: false }],
        per_user: [{ user_id: 'u1', name: 'Test User', limit: 5, spent: 5, blocked: true }],
      },
    )
    renderBudget()
    await waitFor(() => expect(screen.getByText('Per-Agent Caps (This Month)')).toBeInTheDocument())
    expect(screen.getByText('Per-User Caps (This Month)')).toBeInTheDocument()
    expect(screen.getByText('Researcher')).toBeInTheDocument()
    expect(screen.getByText('Test User')).toBeInTheDocument()
    expect(screen.getByText('blocked')).toBeInTheDocument()
  })

  it('a blown per-agent cap is labelled Agent, never Daily', async () => {
    ;(fetchBudget as any).mockResolvedValue({
      budget: {
        monthly_limit_usd: 25,
        daily_limit_usd: 5,
        alert_threshold_pct: 80,
        hard_limit: true,
        alert_webhook: null,
      },
      monthly: EMPTY_COSTS,
      daily: EMPTY_COSTS,
      alerts: [{ type: 'agent_budget_exceeded', agent_id: 'a1', limit: 5, current: 5 }],
      blocked: false,
      per_agent: [{ agent_id: 'a1', name: 'Researcher', limit: 5, spent: 5, blocked: true }],
      per_user: [],
    })
    renderBudget()
    await waitFor(() => expect(screen.getByText(/Agent \(Researcher\)/)).toBeInTheDocument())
    expect(screen.queryByText(/Daily:/)).not.toBeInTheDocument()
  })

  it('the modal edits an existing per-agent cap and saves it', async () => {
    mockBudget(
      {
        monthly_limit_usd: 25,
        daily_limit_usd: 5,
        alert_threshold_pct: 80,
        hard_limit: true,
        alert_webhook: null,
      },
      false,
      {
        per_agent: [{ agent_id: 'a1', name: 'Researcher', limit: 5, spent: 1, blocked: false }],
      },
    )
    const user = userEvent.setup()
    renderBudget()
    await user.click(await screen.findByRole('button', { name: /configure budget/i }))
    const capInput = await screen.findByLabelText('Cap for a1')
    await user.clear(capInput)
    await user.type(capInput, '8')
    await user.click(screen.getByRole('button', { name: /save budget/i }))
    await waitFor(() =>
      expect((api as any).patch).toHaveBeenCalledWith(
        '/workspaces/ws-1/budget',
        expect.objectContaining({ per_agent_limits: { a1: 8 } }),
      ),
    )
  })
})

describe('Budget cost attribution', () => {
  it('shows tool, outcome, trigger, cost per completed run and reservations', async () => {
    mockBudget({
      monthly_limit_usd: 25,
      daily_limit_usd: 5,
      alert_threshold_pct: 80,
      hard_limit: true,
      alert_webhook: null,
    })
    ;(fetchBudget as any).mockResolvedValue({
      budget: { monthly_limit_usd: 25, daily_limit_usd: 5, alert_threshold_pct: 80, hard_limit: true, alert_webhook: null },
      monthly: EMPTY_COSTS,
      daily: EMPTY_COSTS,
      alerts: [],
      blocked: false,
      per_agent: [],
      per_user: [],
      active_reservations: { count: 2, amount_usd: 0.5 },
    })
    mockBreakdown({
      total_cost_usd: 1.75,
      total_calls: 3,
      completed_runs: 1,
      cost_per_completed_run_usd: 1.75,
      by_agent: [],
      by_user: [],
      by_tool: [{ label: 'calculator', name: 'calculator', calls: 1.5, tokens: 30, cost_usd: 0.75 }],
      by_outcome: [{ label: 'completed', name: 'completed', calls: 2, tokens: 40, cost_usd: 1.5 }],
      by_trigger: [{ label: 'api', name: 'api', calls: 2, tokens: 40, cost_usd: 1.5 }],
    })
    renderBudget()
    await waitFor(() => expect(screen.getByText('Cost by Tool (This Month)')).toBeInTheDocument())
    expect(screen.getByText('Cost by Outcome (This Month)')).toBeInTheDocument()
    expect(screen.getByText('Cost by Trigger (This Month)')).toBeInTheDocument()
    expect(screen.getByText('calculator')).toBeInTheDocument()
    expect(screen.getByTestId('cost-per-completed-run')).toHaveTextContent('per completed run')
    expect(screen.getByTestId('active-reservations')).toHaveTextContent('2 running call(s) have reserved')
  })
})

describe('Budget cost per accepted outcome', () => {
  it('shows the card, definition, counts and per-agent accepted cost', async () => {
    mockBudget({
      monthly_limit_usd: 25,
      daily_limit_usd: 5,
      alert_threshold_pct: 80,
      hard_limit: true,
      alert_webhook: null,
    })
    mockBreakdown({
      total_cost_usd: 3,
      total_calls: 4,
      accepted_runs: 2,
      rejected_runs: 1,
      unmarked_completed_runs: 1,
      cost_per_accepted_outcome_usd: 1.5,
      by_agent: [{ agent_id: 'a1', name: 'Researcher', calls: 4, tokens: 100, cost_usd: 3, accepted_runs: 2, cost_per_accepted_outcome_usd: 1.5 }],
      by_user: [],
    })
    renderBudget()
    const card = await screen.findByTestId('cost-per-accepted-outcome')
    expect(card).toHaveTextContent('$1.50')
    expect(card).toHaveTextContent('Total spend including failed runs, divided by runs marked accepted.')
    expect(card).toHaveTextContent('2 accepted, 1 rejected, 1 completed unmarked')
    expect(await screen.findByText(/2 accepted · \$1\.50 per accepted/)).toBeInTheDocument()
    expect(api.get).toHaveBeenCalledWith(
      '/workspaces/ws-1/budget/costs/breakdown',
      { params: { period: 'monthly' } },
    )
  })

  it('shows a dash when no run is marked accepted', async () => {
    mockBudget({
      monthly_limit_usd: 25,
      daily_limit_usd: 5,
      alert_threshold_pct: 80,
      hard_limit: true,
      alert_webhook: null,
    })
    mockBreakdown({
      total_cost_usd: 1,
      total_calls: 1,
      accepted_runs: 0,
      rejected_runs: 0,
      unmarked_completed_runs: 1,
      cost_per_accepted_outcome_usd: null,
      by_agent: [{ agent_id: 'a1', name: 'Researcher', calls: 1, tokens: 10, cost_usd: 1, accepted_runs: 0, cost_per_accepted_outcome_usd: null }],
      by_user: [],
    })
    renderBudget()
    const card = await screen.findByTestId('cost-per-accepted-outcome')
    expect(card).toHaveTextContent('No runs marked accepted yet')
    expect(await screen.findByText(/0 accepted · - per accepted/)).toBeInTheDocument()
  })
})

describe('Budget error states (#424)', () => {
  it('budget query failure shows an error card with retry, never fake $0.00 or Not set', async () => {
    ;(fetchBudget as any)
      .mockRejectedValueOnce(new Error('timeout'))
      .mockResolvedValue({
        budget: { monthly_limit_usd: 25, daily_limit_usd: 5, alert_threshold_pct: 80, hard_limit: true, alert_webhook: null },
        monthly: EMPTY_COSTS, daily: EMPTY_COSTS, alerts: [], blocked: false,
        per_agent: [], per_user: [],
      })
    mockBreakdown(EMPTY_BREAKDOWN)
    renderBudget()
    expect(await screen.findByText('Could not load the budget')).toBeInTheDocument()
    expect(screen.queryByText('$0.00')).not.toBeInTheDocument()
    expect(screen.queryByText('Not set')).not.toBeInTheDocument()
    expect(screen.queryByText('No budget configured')).not.toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: /Try again/ }))
    expect(await screen.findByText('Active')).toBeInTheDocument()
  })

  it('breakdown failure shows its own error card and keeps the budget totals', async () => {
    mockBudget({
      monthly_limit_usd: 25, daily_limit_usd: 5,
      alert_threshold_pct: 80, hard_limit: true, alert_webhook: null,
    })
    ;(api.get as any).mockImplementation((url: string) =>
      url.includes('/budget/costs/breakdown')
        ? Promise.reject(new Error('timeout'))
        : Promise.resolve({ data: [] }),
    )
    renderBudget()
    expect(await screen.findByText('Could not load the cost breakdown')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Try again/ })).toBeInTheDocument()
    expect(await screen.findByText('Active')).toBeInTheDocument()
  })
})

describe('Budget both queries failing (#469)', () => {
  it('breakdown card does not claim totals are unaffected when totals failed too', async () => {
    ;(fetchBudget as any).mockRejectedValue(new Error('quota'))
    ;(api.get as any).mockImplementation((url: string) =>
      url.includes('/budget/costs/breakdown')
        ? Promise.reject(new Error('quota'))
        : Promise.resolve({ data: [] }),
    )
    renderBudget()
    expect(await screen.findByText('Could not load the cost breakdown')).toBeInTheDocument()
    expect(screen.getByText(/totals above failed too/i)).toBeInTheDocument()
    expect(screen.queryByText(/totals above are unaffected/i)).not.toBeInTheDocument()
  })
})

describe('Budget workspace and period (#431)', () => {
  it('names the workspace and the monthly period start with the totals', async () => {
    useAuthStore.setState({
      accessToken: 'tok', isAuthenticated: true,
      user: { id: 'u1', email: 'a@b.com', username: 'a', fullName: 'A' },
    })
    mockBudget(
      {
        monthly_limit_usd: 25, daily_limit_usd: 5,
        alert_threshold_pct: 80, hard_limit: true, alert_webhook: null,
      },
      false,
      {},
      { ...EMPTY_COSTS, total_cost_usd: 0.02, total_calls: 23, start_date: '2026-12-01T00:00:00+00:00' },
    )
    ;(api.get as any).mockImplementation((url: string) => {
      if (url.includes('/budget/costs/breakdown')) return Promise.resolve({ data: EMPTY_BREAKDOWN })
      if (url === '/workspaces/') {
        return Promise.resolve({
          data: [{ id: 'ws-1', name: 'Personal', slug: 'personal', is_personal: true, role: 'owner' }],
        })
      }
      return Promise.resolve({ data: [] })
    })
    renderBudget()
    const line = await screen.findByTestId('budget-workspace-period')
    expect(line.textContent).toContain('Workspace: Personal')
    expect(line.textContent).toContain('monthly period from December 1, 2026')
  })
})

describe('Budget windows and reconciliation (#538)', () => {
  it('defines each window and reconciles model rows with the headline', async () => {
    mockBudget(
      { monthly_limit_usd: null, daily_limit_usd: null, alert_threshold_pct: 80, hard_limit: false, alert_webhook: null },
      false,
      {},
      {
        total_cost_usd: 0.01, total_calls: 59, total_tokens: 1000,
        start_date: '2026-12-01T00:00:00+00:00',
        by_model: {
          'mistral/mistral-small-latest-with-a-very-long-model-name': { calls: 40, tokens: 700, cost_usd: 0.007 },
          'google/gemini-2.0-flash': { calls: 19, tokens: 300, cost_usd: 0.003 },
        },
      },
    )
    mockBreakdown({ total_cost_usd: 0.01, total_calls: 59, by_agent: [], by_user: [] })
    renderBudget()
    const windows = await screen.findByTestId('budget-window-definitions')
    expect(windows).toHaveTextContent(/calendar month in UTC/)
    expect(windows).toHaveTextContent(/Telemetry shows the last 7 days/)
    expect(windows).toHaveTextContent(/dashboard the last 30 days/)
    const reconciliation = await screen.findByTestId('budget-model-reconciliation')
    expect(reconciliation).toHaveTextContent(/Model rows total 59 calls/)
    expect(reconciliation).toHaveTextContent(/same calendar-month window as the headline/)
    const breakdown = await screen.findByTestId('budget-breakdown-reconciliation')
    expect(breakdown).toHaveTextContent(/They agree/)
    // Clipped model names carry the full name as a title.
    const model = screen.getByText(/mistral-small-latest-with-a-very-long/)
    expect(model).toHaveAttribute('title', 'mistral/mistral-small-latest-with-a-very-long-model-name')
  })
})
