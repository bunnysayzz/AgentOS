import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import Logs from './Logs'
import { fetchLogStats, fetchLogTail } from '@/api/logs'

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

const STATS = (events24h: number) => ({
  events_24h: events24h, bytes_24h: 100, gb_per_day_estimate: 0.0000001,
  by_severity: { info: events24h }, by_component: { runs: events24h },
  dead_letters: 0, sinks: [], alerts: [], env_sinks_active: false,
  capture: 'redacted', retention_days: 30,
})

const EVENT = {
  event_id: 'e1', event_type: 'agent.run.completed',
  occurred_at: '2026-12-19T10:00:00Z', severity: 'info',
  component: 'runs', message: 'Run completed', capture_level: 'redacted',
  plane: 'observability',
}

function renderLogs() {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <MemoryRouter>
      <QueryClientProvider client={queryClient}>
        <Logs />
      </QueryClientProvider>
    </MemoryRouter>,
  )
}

describe('Logs page', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    ;(fetchLogTail as any).mockResolvedValue({
      events: [EVENT], cursor: '2026-12-19T10:00:00Z|e1',
      tail_mode: 'polling', total: 1,
    })
    ;(fetchLogStats as any).mockResolvedValue(STATS(1))
  })

  it('shows the polling tail with events and counters', async () => {
    renderLogs()
    await waitFor(() => expect(screen.getByText('Run completed')).toBeTruthy())
    expect(screen.getByText('Polling tail (2s)')).toBeTruthy()
    expect(screen.getByText('Events 24h')).toBeTruthy()
    expect(screen.getByText('Pause tail')).toBeTruthy()
    // Guests tail redacted demo logs but export needs sign-in (401).
    expect(screen.queryByText('JSONL')).toBeNull()
    expect(screen.queryByText('CSV')).toBeNull()
  })

  it('shows a loading skeleton, not the empty state, until the first tail settles (#456)', async () => {
    ;(fetchLogTail as any).mockImplementation(() => new Promise(() => {}))
    ;(fetchLogStats as any).mockResolvedValue(STATS(7))
    renderLogs()

    expect(await screen.findByText('7')).toBeInTheDocument()
    expect(screen.getByText(/loading log events/i)).toBeInTheDocument()
    expect(screen.queryByText('No log events yet')).not.toBeInTheDocument()
    expect(screen.queryByText('No matching log events')).not.toBeInTheDocument()
  })

  it('shows an error card with retry on tail failure, then the empty state after a successful retry (#456)', async () => {
    const user = userEvent.setup()
    ;(fetchLogTail as any)
      .mockRejectedValueOnce(new Error('tail exploded'))
      .mockResolvedValue({ events: [], cursor: null, tail_mode: 'polling', total: 0 })
    ;(fetchLogStats as any).mockResolvedValue(STATS(0))
    renderLogs()

    expect(await screen.findByText('Could not load log events')).toBeInTheDocument()
    expect(screen.getByText(/tail exploded/)).toBeInTheDocument()
    expect(screen.queryByText('No log events yet')).not.toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: 'Retry' }))
    expect(await screen.findByText('No log events yet')).toBeInTheDocument()
    expect(screen.queryByText('Could not load log events')).not.toBeInTheDocument()
  })

  it('empty tail with events in the last 24h does not claim there are no events (#456)', async () => {
    ;(fetchLogTail as any).mockResolvedValue({
      events: [], cursor: null, tail_mode: 'polling', total: 0,
    })
    ;(fetchLogStats as any).mockResolvedValue(STATS(7))
    renderLogs()

    expect(await screen.findByText('No matching log events')).toBeInTheDocument()
    expect(screen.getByText(/7 events landed in the last 24h/)).toBeInTheDocument()
    expect(screen.queryByText('No log events yet')).not.toBeInTheDocument()
  })
})
