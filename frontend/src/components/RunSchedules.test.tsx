import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import RunSchedules from './RunSchedules'
import RunList from './RunList'

vi.mock('@/services/api', () => ({
  default: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), delete: vi.fn() },
}))

import api from '@/services/api'

const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })

const schedules = [
  {
    id: 'sched-1', target_type: 'team', target_id: 'team-1',
    input: 'Summarize the inbox.', schedule_type: 'cron', cron: '0 9 * * 1-5',
    timezone: 'UTC', next_run_at: '2026-12-07T09:00:00Z', enabled: true,
    next_runs: ['2026-12-07T09:00:00Z', '2026-12-08T09:00:00Z'],
    overlap_policy: 'skip', queued_overlap: false,
    last_run_at: null, last_run_id: null, run_count: 3, last_error: null,
    created_at: '2026-12-05T00:00:00Z',
  },
]

const runs = [
  {
    run_id: 'run-1', agent_name: 'Researcher', status: 'completed',
    trigger_source: 'schedule', input: 'Summarize the inbox.',
    output: 'Done.', usage: { prompt_tokens: 100, completion_tokens: 50, total_tokens: 150, cost_usd: 0.001 },
    created_at: '2026-12-05T09:00:00Z',
    steps: [{ seq: 1, kind: 'model', name: 'Researcher', status: 'completed' }],
  },
  {
    run_id: 'run-2', agent_name: 'Researcher', status: 'failed',
    trigger_source: 'api', input: 'Outside call.',
    usage: { prompt_tokens: 10, completion_tokens: 0, total_tokens: 10, cost_usd: 0.0001 },
    created_at: '2026-12-05T10:00:00Z',
  },
]

function renderWithClient(ui: React.ReactNode) {
  return render(<QueryClientProvider client={queryClient}>{ui}</QueryClientProvider>)
}

describe('RunSchedules', () => {
  beforeEach(() => {
    queryClient.clear()
    vi.clearAllMocks()
    ;(api.get as any).mockImplementation((url: string) => {
      if (url.includes('/schedules')) return Promise.resolve({ data: { schedules, total: 1 } })
      return Promise.resolve({ data: [] })
    })
  })

  it('lists schedules with next run and run count', async () => {
    renderWithClient(
      <RunSchedules wsId="ws1" targetType="team" targetId="team-1" targetName="Brief Team" />,
    )
    expect(await screen.findByText('Summarize the inbox.')).toBeInTheDocument()
    expect(screen.getByText(/Runs: 3/)).toBeInTheDocument()
    expect(screen.getByText(/Every 0 9 \* \* 1-5/)).toBeInTheDocument()
    expect(screen.getByText(/Overlap: skip/)).toBeInTheDocument()
    expect(screen.getByText(/Next runs \(UTC\):/)).toBeInTheDocument()
  })

  it('creates a cron schedule from the form', async () => {
    const user = userEvent.setup()
    ;(api.post as any).mockResolvedValue({ data: { id: 'sched-2' } })
    renderWithClient(
      <RunSchedules wsId="ws1" targetType="team" targetId="team-1" targetName="Brief Team" />,
    )
    await user.click(await screen.findByText('New schedule'))
    await user.type(screen.getByPlaceholderText(/Summarize the inbox/), 'Weekly digest.')
    await user.click(screen.getByText('Recurring'))
    await user.click(screen.getByText('Create schedule'))
    await waitFor(() => {
      expect(api.post).toHaveBeenCalledWith(
        '/workspaces/ws1/schedules',
        expect.objectContaining({
          target_type: 'team',
          target_id: 'team-1',
          input: 'Weekly digest.',
          schedule_type: 'cron',
          cron: '0 9 * * *',
        }),
      )
    })
  })
})

describe('RunList', () => {
  it('shows trigger source, tokens and cost for each run', () => {
    renderWithClient(<RunList runs={runs} />)
    expect(screen.getByText('Schedule')).toBeInTheDocument()
    expect(screen.getByText('API')).toBeInTheDocument()
    expect(screen.getByText(/150 tokens · \$0.00100/)).toBeInTheDocument()
    expect(screen.getByText('Summarize the inbox.')).toBeInTheDocument()
  })

  it('expands a run to show its trace steps', async () => {
    const user = userEvent.setup()
    renderWithClient(<RunList runs={runs} />)
    await user.click(screen.getByText('Summarize the inbox.'))
    expect(await screen.findByText('Trace')).toBeInTheDocument()
    expect(screen.getByText('model')).toBeInTheDocument()
    expect(screen.getByText(/Researcher - completed/)).toBeInTheDocument()
  })
})
