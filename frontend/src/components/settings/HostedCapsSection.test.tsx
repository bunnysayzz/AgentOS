import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import HostedCapsSection from './HostedCapsSection'

vi.mock('@/services/hosted', () => ({
  fetchHostedCaps: vi.fn(),
  saveHostedCaps: vi.fn(),
}))

import { fetchHostedCaps, saveHostedCaps } from '@/services/hosted'

const CAPS = {
  switches: {
    hosted_signup_enabled: false,
    free_credits_enabled: false,
    kill_switch: false,
    waitlist_enabled: false,
  },
  global_caps: { monthly_spend_usd: 10, signups_per_day: 50 },
  plan_caps: {
    monthly_spend_usd: 1, daily_spend_usd: 0.1, runs_per_day: 30,
    runs_per_month: 300, concurrent_runs: 1, agents: 10, teams: 3,
    orchestrators: 3, workflows: 10, prompts: 50, tools: 20,
    knowledge_collections: 5, knowledge_mb: 50, storage_mb: 100,
    members: 3, pending_invites: 5, api_keys: 3, mcp_servers: 3,
    connectors: 5, schedules: 3, schedule_min_interval_hours: 1,
    retention_days: 30,
  },
  user_overrides: {},
  global_usage: {
    spent_usd: 0, held_reserved_usd: 0, cap_usd: 10,
    resets_at: '2027-02-01T00:00:00Z',
  },
}

function renderSection() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  })
  return render(
    <QueryClientProvider client={queryClient}>
      <HostedCapsSection />
    </QueryClientProvider>,
  )
}

describe('HostedCapsSection', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    ;(fetchHostedCaps as any).mockResolvedValue(CAPS)
    ;(saveHostedCaps as any).mockResolvedValue(CAPS)
  })

  it('shows switches off and the default caps', async () => {
    renderSection()
    expect(await screen.findByText('Hosted free tier caps')).toBeInTheDocument()
    expect(screen.getByRole('switch', { name: 'Free credits' })).toHaveAttribute('aria-checked', 'false')
    expect(screen.getByRole('switch', { name: 'Kill switch' })).toHaveAttribute('aria-checked', 'false')
    expect(screen.getByLabelText('Global platform spend / month (USD)')).toHaveValue(10)
    expect(screen.getByLabelText('Free credits / month (USD)')).toHaveValue(1)
    expect(screen.getByLabelText('Agents')).toHaveValue(10)
  })

  it('saves switch, cap and per-user override edits', async () => {
    renderSection()
    await screen.findByText('Hosted free tier caps')
    fireEvent.click(screen.getByRole('switch', { name: 'Free credits' }))
    fireEvent.change(screen.getByLabelText('Free credits / month (USD)'), {
      target: { value: '2' },
    })
    fireEvent.change(screen.getByLabelText('Override user id'), {
      target: { value: 'user-9' },
    })
    fireEvent.change(screen.getByLabelText('Override free credits / month (USD)'), {
      target: { value: '5' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Save hosted caps' }))
    await waitFor(() => expect(saveHostedCaps).toHaveBeenCalled())
    const patch = (saveHostedCaps as any).mock.calls[0][0]
    expect(patch.switches.free_credits_enabled).toBe(true)
    expect(patch.plan_caps.monthly_spend_usd).toBe(2)
    expect(patch.user_overrides).toEqual({ 'user-9': { monthly_spend_usd: 5 } })
  })
})
