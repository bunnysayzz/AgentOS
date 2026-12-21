import { describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import LogsTab from './LogsTab'

vi.mock('@/api/logs', () => ({
  fetchLogSinks: vi.fn(async () => ({
    sinks: [{
      id: 's1', name: 'collector', type: 'otlp', enabled: true, level: 'info',
      sampling_rate: 1, retention_days: 30, daily_byte_cap: 0, config: {},
      source: 'settings', has_secret: true, health: 'healthy',
      bytes_today: 0, gb_today_estimate: 0, queue_depth: 0,
      counters: { dropped: 0, rejected: 0, dead: 0, delivered: 3, sampled: 0 },
      capabilities: { native_tail: false, full_text: false, aggregations: false },
    }],
    env_sinks_active: false, sink_types: ['otlp'],
  })),
  createLogSink: vi.fn(async () => ({})),
  updateLogSink: vi.fn(async () => ({})),
  deleteLogSink: vi.fn(async () => undefined),
  testLogSink: vi.fn(async () => ({ ok: true, health: 'healthy', note: 'Write accepted.' })),
  replayDeadLetters: vi.fn(async () => ({ replayed: 0, delivered: 0 })),
}))

describe('Logs settings tab', () => {
  it('lists sinks and shows guided fields per type', async () => {
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <MemoryRouter>
        <QueryClientProvider client={queryClient}>
          <LogsTab />
        </QueryClientProvider>
      </MemoryRouter>,
    )
    await waitFor(() => expect(screen.getByText(/collector/)).toBeTruthy())
    expect(screen.getByText(/never sampled/)).toBeTruthy()
    fireEvent.change(screen.getByLabelText('Sink type'), { target: { value: 'gcp_logging' } })
    expect(screen.getByLabelText('GCP project id')).toBeTruthy()
    expect(screen.getByLabelText('Sink secret')).toBeTruthy()
  })
})
