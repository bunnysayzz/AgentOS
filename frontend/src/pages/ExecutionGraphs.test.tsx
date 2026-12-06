import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import ExecutionGraphs from './ExecutionGraphs'
import { useWorkspaceStore } from '@/stores/workspaceStore'

vi.mock('@/services/api', () => ({
  default: { get: vi.fn(), post: vi.fn(), delete: vi.fn() },
}))

import api from '@/services/api'

const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })

const executions = [
  {
    id: 'ex-1', workflow_id: 'wf-1', workflow_name: 'My Flow', status: 'completed',
    created_at: '2026-12-01T00:00:00Z',
  },
]

const emptyGraph = { nodes: [], total_duration_ms: 0, total_cost_usd: 0, total_tokens: 0 }

const emptyTrace = {
  execution_id: 'ex-1', kind: 'workflow', workspace_id: 'ws-1',
  graph: emptyGraph, runs: [], steps: [], llm_calls: [], telemetry_events: [],
  totals: {
    tokens: 0, cost_usd: 0, ledger_tokens: 0, ledger_cost_usd: 0,
    graph_tokens: 0, graph_cost_usd: 0, run_tokens: 0, run_cost_usd: 0, totals_agree: true,
  },
}

function renderGraphs() {
  return render(
    <MemoryRouter>
      <QueryClientProvider client={queryClient}>
        <ExecutionGraphs />
      </QueryClientProvider>
    </MemoryRouter>,
  )
}

describe('ExecutionGraphs back link', () => {
  beforeEach(() => {
    useWorkspaceStore.setState({ selectedWorkspaceId: 'ws-1', selectedWorkspaceName: 'Core' })
    queryClient.clear()
    vi.clearAllMocks()
    ;(api.get as any).mockImplementation((url: string) => {
      if (url === '/workspaces/ws-1/executions') return Promise.resolve({ data: executions })
      if (url === '/workspaces/ws-1/executions/ex-1/graph') return Promise.resolve({ data: emptyGraph })
      if (url === '/workspaces/ws-1/executions/ex-1/trace') return Promise.resolve({ data: emptyTrace })
      return Promise.resolve({ data: [] })
    })
  })

  it('shows no back link until an execution is loaded', async () => {
    renderGraphs()

    expect(await screen.findByText('My Flow')).toBeInTheDocument()
    expect(screen.queryByRole('link', { name: /back to workflow/i })).not.toBeInTheDocument()
  })

  it('links back to the workflow the loaded execution came from', async () => {
    const user = userEvent.setup()
    renderGraphs()

    await user.click(await screen.findByText('My Flow'))

    const link = await screen.findByRole('link', { name: /back to workflow/i })
    expect(link).toHaveAttribute('href', '/workspaces/ws-1/workflows/wf-1')
  })
})
