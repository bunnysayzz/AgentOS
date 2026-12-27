import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import Telemetry from './Telemetry'
import { useWorkspaceStore } from '@/stores/workspaceStore'

import { useAuthStore } from '@/stores/authStore'

vi.mock('@/services/api', () => ({
  default: { get: vi.fn(), post: vi.fn(), delete: vi.fn() },
}))

vi.mock('@/services/graphql', () => ({
  fetchTelemetryStats: vi.fn(),
  fetchTelemetryEvents: vi.fn(),
  fetchAuditLogs: vi.fn(),
}))

import { fetchTelemetryStats, fetchTelemetryEvents, fetchAuditLogs } from '@/services/graphql'
import api from '@/services/api'

const queryClient = new QueryClient({
  defaultOptions: { queries: { retry: false } },
})

const ZERO_STATS = {
  period_days: 7,
  total_events: 0,
  errors: 0,
  total_cost_usd: 0,
  telemetry_event_cost_usd: 0,
  avg_duration_ms: 0,
  events_by_type: {},
  audit_by_action: {},
  llm_calls: 0,
  total_tokens: 0,
  llm_cost_usd: 0,
  agent_runs: 0,
}

function renderTelemetry() {
  return render(
    <MemoryRouter initialEntries={['/telemetry']}>
      <QueryClientProvider client={queryClient}>
        <Telemetry />
      </QueryClientProvider>
    </MemoryRouter>,
  )
}

describe('Telemetry - stats tab loading', () => {
  beforeEach(() => {
    useAuthStore.setState({ isAuthenticated: true, user: { id: 'u1', email: 'a@b.c', name: 'A', isSuperuser: true } as never })
    useWorkspaceStore.setState({ selectedWorkspaceId: 'ws-1' })
    queryClient.clear()
    vi.clearAllMocks()
    ;(fetchTelemetryEvents as any).mockResolvedValue([])
    ;(fetchAuditLogs as any).mockResolvedValue([])
  })

  it('shows six skeleton stat cards while loading, not the empty state', async () => {
    ;(fetchTelemetryStats as any).mockImplementation(() => new Promise(() => {}))
    const { container } = renderTelemetry()

    expect(screen.queryByText('No stats yet')).not.toBeInTheDocument()
    expect(container.querySelectorAll('.card').length).toBe(6)
  })

  it('shows zeroed stat cards once loaded, still no empty state', async () => {
    ;(fetchTelemetryStats as any).mockResolvedValue(ZERO_STATS)
    renderTelemetry()

    expect(await screen.findByText('Events (7d)')).toBeInTheDocument()
    expect(screen.queryByText('No stats yet')).not.toBeInTheDocument()
    // The hunt read this label as missing spaces; the render proves
    // the spaces are there. Duration carries its unit spaced (#470).
    expect(screen.getByText('LLM Calls · 0 tokens (7d)')).toBeInTheDocument()
    expect(screen.getByText('0 ms')).toBeInTheDocument()
  })

  it('shows the empty state only once loaded with no stats', async () => {
    ;(fetchTelemetryStats as any).mockResolvedValue(null)
    renderTelemetry()

    expect(await screen.findByText('No stats yet')).toBeInTheDocument()
  })
})

describe('Telemetry - costs moved to Budget', () => {
  beforeEach(() => {
    useAuthStore.setState({ isAuthenticated: true, user: { id: 'u1', email: 'a@b.c', name: 'A', isSuperuser: true } as never })
    useWorkspaceStore.setState({ selectedWorkspaceId: 'ws-1' })
    queryClient.clear()
    vi.clearAllMocks()
    ;(fetchTelemetryStats as any).mockResolvedValue(ZERO_STATS)
    ;(fetchTelemetryEvents as any).mockResolvedValue([])
    ;(fetchAuditLogs as any).mockResolvedValue([])
  })

  function renderTelemetryAt(route: string) {
    return render(
      <MemoryRouter initialEntries={[route]}>
        <QueryClientProvider client={queryClient}>
          <Telemetry />
        </QueryClientProvider>
      </MemoryRouter>,
    )
  }

  it('has no Costs tab: stats links spend to Budget instead', async () => {
    renderTelemetryAt('/telemetry')
    expect(await screen.findByText('Events (7d)')).toBeInTheDocument()
    expect(screen.queryByRole('tab', { name: /costs/i })).not.toBeInTheDocument()
    expect(screen.queryByText('Total Cost (7d)')).not.toBeInTheDocument()
    const budgetLink = screen.getByRole('link', { name: /budget/i })
    expect(budgetLink).toHaveAttribute('href', '/budget')
  })

  it('an old ?tab=costs link lands on a pointer to Budget', async () => {
    renderTelemetryAt('/telemetry?tab=costs')
    expect(await screen.findByText('Spend moved to Budget')).toBeInTheDocument()
    const budgetLink = screen.getByRole('link', { name: /open budget/i })
    expect(budgetLink).toHaveAttribute('href', '/budget')
    expect(screen.queryByRole('tab', { name: /costs/i })).not.toBeInTheDocument()
  })
})

describe('Telemetry - per-run deep link', () => {
  beforeEach(() => {
    useAuthStore.setState({ isAuthenticated: true, user: { id: 'u1', email: 'a@b.c', name: 'A', isSuperuser: true } as never })
    useWorkspaceStore.setState({ selectedWorkspaceId: 'ws-1' })
    queryClient.clear()
    vi.clearAllMocks()
    ;(fetchTelemetryStats as any).mockResolvedValue(ZERO_STATS)
    ;(fetchAuditLogs as any).mockResolvedValue([])
  })

  function renderTelemetryWithRun() {
    return render(
      <MemoryRouter initialEntries={['/telemetry?tab=events&run=run-abc-123']}>
        <QueryClientProvider client={queryClient}>
          <Telemetry />
        </QueryClientProvider>
      </MemoryRouter>,
    )
  }

  it('passes ?run= as the execution_id filter to the events list', async () => {
    ;(fetchTelemetryEvents as any).mockResolvedValue([
      { id: 'e-1', event_name: 'run.completed', event_type: 'run', severity: 'info', created_at: '2026-12-01T00:00:00Z' },
    ])
    renderTelemetryWithRun()

    expect(await screen.findByText('run.completed')).toBeInTheDocument()
    expect(fetchTelemetryEvents).toHaveBeenCalledWith(
      expect.objectContaining({ workspaceId: 'ws-1', executionId: 'run-abc-123' }),
    )
    // The filter is visible on the page, with a way back to all events.
    expect(screen.getByText('Showing events for this run only.')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Clear run filter' })).toBeInTheDocument()
  })

  it('asks for all events when no ?run= is present', async () => {
    ;(fetchTelemetryEvents as any).mockResolvedValue([])
    renderTelemetry()

    await waitFor(() => {
      expect(fetchTelemetryEvents).toHaveBeenCalledWith(
        expect.objectContaining({ workspaceId: 'ws-1', executionId: null }),
      )
    })
  })
})

describe('Telemetry - audit chain export (#456)', () => {
  beforeEach(() => {
    useWorkspaceStore.setState({ selectedWorkspaceId: 'ws-1' })
    queryClient.clear()
    vi.clearAllMocks()
    ;(fetchTelemetryStats as any).mockResolvedValue(ZERO_STATS)
    ;(fetchTelemetryEvents as any).mockResolvedValue([])
    ;(fetchAuditLogs as any).mockResolvedValue([])
  })

  function renderAuditTab() {
    return render(
      <MemoryRouter initialEntries={['/telemetry?tab=audit']}>
        <QueryClientProvider client={queryClient}>
          <Telemetry />
        </QueryClientProvider>
      </MemoryRouter>,
    )
  }

  it('superuser can verify the chain and sees a summary, not raw JSON', async () => {
    useAuthStore.setState({ isAuthenticated: true, user: { id: 'u1', email: 'a@b.c', name: 'A', isSuperuser: true } as never })
    ;(api.get as any).mockResolvedValue({
      data: {
        format: 'agentos-audit-chain', version: 1, rows: [{ id: 'r1' }, { id: 'r2' }],
        verification: { ok: true, chained_rows: 2, unchained_rows: 1, broken: [], head_hash: 'abcdef0123456789' },
      },
    })
    const user = userEvent.setup()
    renderAuditTab()

    await user.click(await screen.findByRole('button', { name: /verify audit chain/i }))
    expect(await screen.findByText(/chain verified: 2 chained rows, 1 unchained/i)).toBeInTheDocument()
    expect(api.get).toHaveBeenCalledWith('/admin/audit-chain/export')
    expect(screen.getByRole('button', { name: /export audit chain/i })).toBeInTheDocument()
  })

  it('non-superuser sees audit chain controls disabled with the reason (#462)', async () => {
    useAuthStore.setState({ isAuthenticated: true, user: { id: 'u2', email: 'b@b.c', name: 'B', isSuperuser: false } as never })
    renderAuditTab()

    expect(await screen.findByText('No audit logs yet')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /verify audit chain/i })).toBeDisabled()
    expect(screen.getByRole('button', { name: /export audit chain/i })).toBeDisabled()
    expect(screen.getByText(/not a superuser/i)).toBeInTheDocument()
  })

  it('audit load failure shows error and retry, not an empty trail (#462)', async () => {
    useAuthStore.setState({ isAuthenticated: true, user: { id: 'u2', email: 'b@b.c', name: 'B', isSuperuser: false } as never })
    const err = Object.assign(new Error('Request failed with status code 429'), {
      response: { status: 429, data: { detail: 'Daily quota exhausted. Your data is back at 13:30 IST.' } },
    })
    ;(fetchAuditLogs as any).mockRejectedValue(err)
    renderAuditTab()

    expect(await screen.findByText('Could not load audit logs')).toBeInTheDocument()
    expect(screen.getByText(/daily quota exhausted/i)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Retry' })).toBeInTheDocument()
    expect(screen.queryByText('No audit logs yet')).not.toBeInTheDocument()
  })
})
