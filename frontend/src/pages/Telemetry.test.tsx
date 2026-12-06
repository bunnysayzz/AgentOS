import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import Telemetry from './Telemetry'
import { useWorkspaceStore } from '@/stores/workspaceStore'

vi.mock('@/services/api', () => ({
  default: { get: vi.fn(), post: vi.fn(), delete: vi.fn() },
}))

vi.mock('@/services/graphql', () => ({
  fetchTelemetryStats: vi.fn(),
  fetchTelemetryEvents: vi.fn(),
  fetchAuditLogs: vi.fn(),
}))

import { fetchTelemetryStats, fetchTelemetryEvents, fetchAuditLogs } from '@/services/graphql'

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
    useWorkspaceStore.setState({ selectedWorkspaceId: 'ws-1', selectedWorkspaceName: 'Core' })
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
    // the spaces are there, and the duration unit needs none.
    expect(screen.getByText('LLM Calls · 0 tokens (7d)')).toBeInTheDocument()
    expect(screen.getByText('0ms')).toBeInTheDocument()
  })

  it('shows the empty state only once loaded with no stats', async () => {
    ;(fetchTelemetryStats as any).mockResolvedValue(null)
    renderTelemetry()

    expect(await screen.findByText('No stats yet')).toBeInTheDocument()
  })
})
