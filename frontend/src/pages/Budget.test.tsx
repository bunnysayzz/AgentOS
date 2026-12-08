import { describe, expect, it, vi, beforeEach } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import Budget from './Budget'
import { useWorkspaceStore } from '@/stores/workspaceStore'

vi.mock('@/services/api', () => ({
  default: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), delete: vi.fn() },
}))

// The Budget page reads through the GraphQL client: mock the fetchers
// at the module boundary with the row shape the real client returns.
vi.mock('@/services/graphql', () => ({
  fetchBudget: vi.fn(),
  fetchCostBreakdown: vi.fn(),
  fetchCostSummary: vi.fn(),
}))

import api from '@/services/api'
import { fetchBudget, fetchCostBreakdown, fetchCostSummary } from '@/services/graphql'

const queryClient = new QueryClient({
  defaultOptions: { queries: { retry: false } },
})

const EMPTY_COSTS = { total_cost_usd: 0, total_calls: 0, total_tokens: 0, by_model: {} }
const EMPTY_BREAKDOWN = { total_cost_usd: 0, total_calls: 0, by_agent: [], by_user: [] }

function mockBudget(budget: Record<string, unknown>, blocked = false) {
  ;(fetchBudget as any).mockResolvedValue({
    budget,
    monthly: EMPTY_COSTS,
    daily: EMPTY_COSTS,
    alerts: [],
    blocked,
    per_agent: [],
    per_user: [],
  })
  ;(fetchCostSummary as any).mockResolvedValue(EMPTY_COSTS)
  ;(fetchCostBreakdown as any).mockResolvedValue(EMPTY_BREAKDOWN)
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

describe('Budget spend formatting', () => {
  it('headline and breakdown agree: sub-cent spend reads $0.00 in both', async () => {
    mockBudget({
      monthly_limit_usd: null,
      daily_limit_usd: null,
      alert_threshold_pct: 80,
      hard_limit: false,
      alert_webhook: null,
    })
    // The audit's case: a $0.000019 run while the headline said $0.0000.
    ;(fetchCostSummary as any).mockResolvedValue({
      total_cost_usd: 0.00002,
      total_calls: 1,
      total_tokens: 119,
      by_model: { 'agentrouter/deepseek/deepseek-v4-flash': { calls: 1, tokens: 119, cost_usd: 0.000019 } },
    })
    renderBudget()
    await waitFor(() => expect(screen.getByText('agentrouter/deepseek/deepseek-v4-flash')).toBeInTheDocument())
    // This Month, Today, and the by-model row all read $0.00.
    expect(screen.getAllByText('$0.00')).toHaveLength(3)
    expect(screen.queryByText('$0.0000')).not.toBeInTheDocument()
    expect(screen.queryByText('$0.000019')).not.toBeInTheDocument()
  })

  it('past $0.01 the headline shows real precision', async () => {
    mockBudget({
      monthly_limit_usd: null,
      daily_limit_usd: null,
      alert_threshold_pct: 80,
      hard_limit: false,
      alert_webhook: null,
    })
    ;(fetchCostSummary as any).mockResolvedValue({
      total_cost_usd: 0.02,
      total_calls: 1,
      total_tokens: 119,
      by_model: { 'agentrouter/deepseek/deepseek-v4-flash': { calls: 1, tokens: 119, cost_usd: 0.02 } },
    })
    renderBudget()
    await waitFor(() => expect(screen.getByText('agentrouter/deepseek/deepseek-v4-flash')).toBeInTheDocument())
    expect(screen.getAllByText('$0.02').length).toBeGreaterThan(0)
  })
})

describe('Budget configure modal', () => {
  beforeEach(() => {
    ;(api as any).patch?.mockResolvedValue?.({ data: {} })
  })

  it('prefills the demo default, offers preset alert chips, and one cap button', async () => {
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

    expect(screen.getByDisplayValue('25')).toBeInTheDocument()
    expect(screen.getByDisplayValue('5')).toBeInTheDocument()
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
        expect.objectContaining({ monthly_limit_usd: 25, daily_limit_usd: 5, alert_threshold_pct: 100 }),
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

  it('empty state names the demo default and sets it in one click', async () => {
    mockBudget({
      monthly_limit_usd: null,
      daily_limit_usd: null,
      alert_threshold_pct: 80,
      hard_limit: false,
      alert_webhook: null,
    })
    const user = userEvent.setup()
    renderBudget()
    expect(await screen.findByText('Demo workspaces cap at $25/month. Set the same for this workspace')).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: /set the \$25\/month cap/i }))
    await waitFor(() =>
      expect((api as any).patch).toHaveBeenCalledWith(
        '/workspaces/ws-1/budget',
        expect.objectContaining({ monthly_limit_usd: 25, daily_limit_usd: 5, hard_limit: true }),
      ),
    )
  })
})
