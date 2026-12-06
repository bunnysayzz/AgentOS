import { describe, expect, it, vi, beforeEach } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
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
  useWorkspaceStore.setState({ selectedWorkspaceId: 'ws-1', selectedWorkspaceName: 'Personal', selectedWorkspaceMode: 'signed-in' })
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
