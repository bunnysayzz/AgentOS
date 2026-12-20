import { describe, expect, it, vi } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import Logs from './Logs'

vi.mock('@/api/logs', () => ({
  fetchLogTail: vi.fn(async () => ({
    events: [{
      event_id: 'e1', event_type: 'agent.run.completed',
      occurred_at: '2026-12-19T10:00:00Z', severity: 'info',
      component: 'runs', message: 'Run completed', capture_level: 'redacted',
      plane: 'observability',
    }],
    cursor: '2026-12-19T10:00:00Z|e1', tail_mode: 'polling', total: 1,
  })),
  fetchLogStats: vi.fn(async () => ({
    events_24h: 1, bytes_24h: 100, gb_per_day_estimate: 0.0000001,
    by_severity: { info: 1 }, by_component: { runs: 1 }, dead_letters: 0,
    sinks: [], alerts: [], env_sinks_active: false, capture: 'redacted',
    retention_days: 30,
  })),
  exportLogs: vi.fn(async () => undefined),
}))

describe('Logs page', () => {
  it('shows the polling tail with events and counters', async () => {
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <MemoryRouter>
        <QueryClientProvider client={queryClient}>
          <Logs />
        </QueryClientProvider>
      </MemoryRouter>,
    )
    await waitFor(() => expect(screen.getByText('Run completed')).toBeTruthy())
    expect(screen.getByText('Polling tail (2s)')).toBeTruthy()
    expect(screen.getByText('Events 24h')).toBeTruthy()
    expect(screen.getByText('Pause tail')).toBeTruthy()
    // Guests tail redacted demo logs but export needs sign-in (401).
    expect(screen.queryByText('JSONL')).toBeNull()
    expect(screen.queryByText('CSV')).toBeNull()
  })
})
