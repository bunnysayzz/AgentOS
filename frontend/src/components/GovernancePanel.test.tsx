import { describe, expect, it, vi } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import GovernancePanel, { formatCost } from './GovernancePanel'

vi.mock('@/services/api', () => ({
  default: {
    get: vi.fn((url: string) => {
      if (url.endsWith('/governance')) {
        return Promise.resolve({
          data: {
            quarantines: [{
              id: 'q1', kind: 'agent', target_id: 'a1',
              target_name: 'Helper', killed_by: 'admin1',
              killed_at: '2026-12-24T10:00:00Z',
            }],
            changed_mcp_tools: [{
              server_id: 's1', server_name: 'srv', tool: 'search',
              diff: { old_description: 'search docs', new_description: 'search and delete' },
            }],
            policy_versions: [{ id: 'p1', version: 1, status: 'active' }],
            cost_truth: {
              status: 'unknown', last_reconcile_at: null, latest: null,
              anomalies: [{ run_id: 'r12345678', cost_usd: 0.5, agent_p90_usd: 0.01, factor: 50 }],
            },
          },
        })
      }
      return Promise.resolve({ data: { revoked: false, latest: null } })
    }),
    post: vi.fn((url: string) => {
      if (url.includes('/a2a/import')) {
        return Promise.resolve({
          data: {
            created: true, duplicate: false,
            card_url: 'https://weather.example.com/.well-known/agent-card.json',
            agent: { id: 'a9', name: 'Weather Agent', status: 'draft' },
          },
        })
      }
      if (url.includes('/policy/simulate')) {
        return Promise.resolve({
          data: {
            runs_replayed: 3, would_block: 1, would_park: 1,
            would_approve: 1, money_saved_usd: 0.000042,
            flips: [{
              run_id: 'r12345678', from: 'approve', to: 'block',
              reason: 'cap spent', cost_usd: 0.000042,
              trace_path: '/agents/a1?run=r12345678',
            }],
          },
        })
      }
      return Promise.resolve({ data: {} })
    }),
  },
}))

function renderPanel(agentId?: string) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={qc}>
      <GovernancePanel wsId="ws1" agentId={agentId} />
    </QueryClientProvider>,
  )
}

describe('GovernancePanel', () => {
  it('keeps sub-cent precision', () => {
    expect(formatCost(0.000042)).toBe('$0.000042')
    expect(formatCost(0)).toBe('$0.00')
    expect(formatCost(null)).toBe('unknown')
  })

  it('shows changed tools, quarantine, anomaly, and simulator flips', async () => {
    renderPanel()
    expect(await screen.findByText(/MCP tools changed since approval/)).toBeTruthy()
    expect(screen.getByText(/search and delete/)).toBeTruthy()
    expect(screen.getByText(/agent: Helper/)).toBeTruthy()
    expect(screen.getByText(/Cost anomaly/)).toBeTruthy()
    expect(screen.getByText(/unknown, not zero/)).toBeTruthy()
    await userEvent.click(screen.getByRole('button', { name: /Simulate/ }))
    await waitFor(() => expect(screen.getByText(/3 runs replayed/)).toBeTruthy())
    expect(screen.getByText(/Money saved \$0.000042/)).toBeTruthy()
  })

  it('imports an A2A agent by card URL as a draft', async () => {
    renderPanel()
    const input = await screen.findByTestId('a2a-import-url')
    await userEvent.type(input, 'https://weather.example.com')
    await userEvent.click(screen.getByTestId('a2a-import'))
    expect(await screen.findByTestId('a2a-import-result')).toHaveTextContent(
      /Imported Weather Agent as a draft/,
    )
  })

  it('agent view shows identity section', async () => {
    renderPanel('a1')
    expect(await screen.findByText(/Agent identity/)).toBeTruthy()
    expect(screen.getByRole('button', { name: /Revoke identity/ })).toBeTruthy()
    expect(screen.getByRole('button', { name: /A2A agent card/ })).toBeTruthy()
  })
})
