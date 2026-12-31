import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import Evaluations from './Evaluations'
import { useWorkspaceStore } from '@/stores/workspaceStore'
import { useAuthStore } from '@/stores/authStore'

vi.mock('@/services/api', () => ({
  default: { get: vi.fn(), post: vi.fn() },
}))

vi.mock('@/services/graphql', () => ({
  fetchEvalSuites: vi.fn(),
  fetchEvalRuns: vi.fn(),
}))

import api from '@/services/api'
import { fetchEvalRuns, fetchEvalSuites } from '@/services/graphql'

const queryClient = new QueryClient({
  defaultOptions: { queries: { retry: false } },
})

function renderPage() {
  return render(
    <MemoryRouter>
      <QueryClientProvider client={queryClient}>
        <Evaluations />
      </QueryClientProvider>
    </MemoryRouter>,
  )
}

describe('Evaluations', () => {
  beforeEach(() => {
    useWorkspaceStore.setState({ selectedWorkspaceId: 'ws-1' })
    useAuthStore.setState({ isAuthenticated: true })
    queryClient.clear()
    vi.clearAllMocks()
    ;(fetchEvalSuites as any).mockResolvedValue([])
    ;(fetchEvalRuns as any).mockResolvedValue([])
    ;(api.get as any).mockImplementation((url: string) => {
      if (url.includes('/agents/')) return Promise.resolve({ data: [] })
      return Promise.resolve({ data: [] })
    })
  })

  it('renders the page with an empty suites state', async () => {
    renderPage()
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Evaluations')
    expect(await screen.findByText('No evaluation suites yet')).toBeInTheDocument()
    expect(await screen.findByTestId('eval-empty-guidance')).toBeInTheDocument()
    expect(screen.getByText(/Make test from run/)).toBeInTheDocument()
  })

  it('hides New Suite from guests, including the empty state (#446)', async () => {
    useAuthStore.setState({ isAuthenticated: false, user: null })
    renderPage()
    expect(await screen.findByText('No evaluation suites yet')).toBeInTheDocument()
    expect(screen.getByText('Sign in to create suites')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /new suite/i })).not.toBeInTheDocument()
  })

  it('auto-runs a selected run via the execute endpoint', async () => {
    const suite = {
      id: 'suite-1', name: 'Quality', description: null,
      test_cases: [{ id: 'tc-1', input: 'hi', expected_output: 'hello', criteria: null, tags: [], created_at: '2026-01-01' }],
      created_at: '2026-01-01', updated_at: '2026-01-01',
    }
    const run: any = {
      id: 'run-1', suite_id: 'suite-1', agent_id: null, model_name: 'gpt-4o',
      status: 'pending', results: [], summary: null,
      created_at: '2026-01-01', completed_at: null,
    }
    const executed: any = {
      ...run, status: 'completed',
      summary: { total: 1, passed: 1, failed: 0, pass_rate: 100, avg_score: 0.9, min_score: 0.9, max_score: 0.9 },
      results: [{ id: 'r1', test_case_id: 'tc-1', input: 'hi', actual_output: 'hello', score: 0.9, judge_reasoning: 'ok', passed: true, created_at: '2026-01-01' }],
    }
    let currentRun = run
    ;(fetchEvalSuites as any).mockResolvedValue([suite])
    ;(fetchEvalRuns as any).mockImplementation(() => Promise.resolve([currentRun]))
    ;(api.get as any).mockImplementation((url: string) => {
      if (url.includes('/agents/')) return Promise.resolve({ data: [] })
      return Promise.resolve({ data: [] })
    })
    ;(api.post as any).mockImplementation((url: string) => {
      if (url.endsWith('/execute')) {
        currentRun = executed
        return Promise.resolve({ data: executed })
      }
      return Promise.resolve({ data: run })
    })

    renderPage()
    fireEvent.click(await screen.findByText('Quality'))
    fireEvent.click(await screen.findByText('run-1'))
    fireEvent.click(screen.getByRole('button', { name: /auto-run/i }))

    expect((await screen.findAllByText('100%')).length).toBeGreaterThan(0)
    expect((await screen.findAllByText('0.9')).length).toBeGreaterThan(0)
    expect(api.post).toHaveBeenCalledWith('/workspaces/ws-1/evaluations/runs/run-1/execute')
  })

  it('shows the run spend next to the pass rate', async () => {
    const suite = {
      id: 'suite-1', name: 'Quality', description: null,
      test_cases: [{ id: 'tc-1', input: 'hi', expected_output: 'hello', criteria: null, tags: [], created_at: '2026-01-01' }],
      created_at: '2026-01-01', updated_at: '2026-01-01',
    }
    const run: any = {
      id: 'run-1', suite_id: 'suite-1', agent_id: null, model_name: 'gpt-4o',
      status: 'completed',
      results: [{ id: 'r1', test_case_id: 'tc-1', input: 'hi', actual_output: 'hello', score: 0.9, judge_reasoning: 'ok', passed: true, created_at: '2026-01-01' }],
      summary: { total: 1, passed: 1, failed: 0, pass_rate: 100, avg_score: 0.9, min_score: 0.9, max_score: 0.9, total_cost_usd: 0.0023, total_tokens: 1234 },
      created_at: '2026-01-01', completed_at: '2026-01-01',
    }
    ;(fetchEvalSuites as any).mockResolvedValue([suite])
    ;(fetchEvalRuns as any).mockResolvedValue([run])

    renderPage()
    fireEvent.click(await screen.findByText('Quality'))
    fireEvent.click(await screen.findByText('run-1'))

    expect(await screen.findByText('Pass rate')).toBeInTheDocument()
    expect(await screen.findByText('Spend')).toBeInTheDocument()
    expect(await screen.findByText('$0.0023')).toBeInTheDocument()
    expect(await screen.findByText('1,234 tokens')).toBeInTheDocument()
  })

  it('shows zero spend for a completed run with no spend fields', async () => {
    const suite = {
      id: 'suite-1', name: 'Quality', description: null,
      test_cases: [{ id: 'tc-1', input: 'hi', expected_output: 'hello', criteria: null, tags: [], created_at: '2026-01-01' }],
      created_at: '2026-01-01', updated_at: '2026-01-01',
    }
    const run: any = {
      id: 'run-1', suite_id: 'suite-1', agent_id: null, model_name: 'gpt-4o',
      status: 'completed',
      results: [],
      summary: { total: 1, passed: 1, failed: 0, pass_rate: 100, avg_score: 0.9, min_score: 0.9, max_score: 0.9 },
      created_at: '2026-01-01', completed_at: '2026-01-01',
    }
    ;(fetchEvalSuites as any).mockResolvedValue([suite])
    ;(fetchEvalRuns as any).mockResolvedValue([run])

    renderPage()
    fireEvent.click(await screen.findByText('Quality'))
    fireEvent.click(await screen.findByText('run-1'))

    expect(await screen.findByText('Spend')).toBeInTheDocument()
    expect(await screen.findByText('$0.00')).toBeInTheDocument()
    expect(await screen.findByText('0 tokens')).toBeInTheDocument()
  })

  it('sends repeat_k when starting a run', async () => {
    const suite = {
      id: 'suite-1', name: 'Quality', description: null,
      test_cases: [{ id: 'tc-1', input: 'hi', expected_output: 'hello', criteria: null, tags: [], created_at: '2026-01-01' }],
      created_at: '2026-01-01', updated_at: '2026-01-01',
    }
    const run: any = {
      id: 'run-1', suite_id: 'suite-1', agent_id: null, model_name: null,
      status: 'pending', results: [], summary: null, repeat_k: 5,
      created_at: '2026-01-01', completed_at: null,
    }
    ;(fetchEvalSuites as any).mockResolvedValue([suite])
    ;(fetchEvalRuns as any).mockResolvedValue([])
    ;(api.post as any).mockResolvedValue({ data: run })
    renderPage()
    fireEvent.click(await screen.findByText('Quality'))
    fireEvent.change(await screen.findByTestId('eval-repeat-k'), { target: { value: '5' } })
    fireEvent.click(screen.getByRole('button', { name: /new run/i }))
    await screen.findByText(/Repeat each case/)
    expect(api.post).toHaveBeenCalledWith(
      '/workspaces/ws-1/evaluations/runs',
      expect.objectContaining({ suite_id: 'suite-1', repeat_k: 5 }),
    )
  })

  it('shows pass^k, pass^1, per-case consistency and honest n', async () => {
    const suite = {
      id: 'suite-1', name: 'Quality', description: null,
      test_cases: [{ id: 'tc-1', input: 'hi', expected_output: 'hello', criteria: null, tags: [], created_at: '2026-01-01' }],
      created_at: '2026-01-01', updated_at: '2026-01-01',
    }
    const run: any = {
      id: 'run-1', suite_id: 'suite-1', agent_id: null, model_name: 'gpt-4o',
      status: 'completed',
      results: [
        { id: 'r1', test_case_id: 'tc-1', input: 'hi', actual_output: 'hello', score: 0.9, passed: true, trial_index: 0, created_at: '2026-01-01' },
        { id: 'r2', test_case_id: 'tc-1', input: 'hi', actual_output: 'nope', score: 0.2, passed: false, trial_index: 1, created_at: '2026-01-01' },
      ],
      summary: {
        total: 2, passed: 1, failed: 1, pass_rate: 50, avg_score: 0.55, min_score: 0.2, max_score: 0.9,
        repeat_k: 3, pass_hat_k: 0, pass_at_1: 0.5,
        per_case: [{ test_case_id: 'tc-1', trials: 3, passed_trials: 2, pass_hat_k: 0, avg_score: 0.55 }],
      },
      created_at: '2026-01-01', completed_at: '2026-01-01',
    }
    ;(fetchEvalSuites as any).mockResolvedValue([suite])
    ;(fetchEvalRuns as any).mockResolvedValue([run])
    renderPage()
    fireEvent.click(await screen.findByText('Quality'))
    fireEvent.click(await screen.findByText('run-1'))
    const block = await screen.findByTestId('eval-consistency')
    expect(block).toHaveTextContent('pass^3 (passed every trial)')
    expect(block).toHaveTextContent('pass^1 (single trial)')
    expect(block).toHaveTextContent('50%')
    expect(block).toHaveTextContent('n = 1 case x k = 3 trials (3 trials total)')
    expect(block).toHaveTextContent('2/3 trials passed')
    expect(await screen.findByText('trial #1')).toBeInTheDocument()
  })
  it('shows one agent picker, linked agent named once, full width (#519)', async () => {
    const suite = {
      id: 'suite-1', name: 'Quality', description: null, agent_id: 'agent-1',
      test_cases: [{ id: 'tc-1', input: 'hi', expected_output: 'hello', criteria: null, tags: [], created_at: '2026-01-01' }],
      created_at: '2026-01-01', updated_at: '2026-01-01',
    }
    ;(fetchEvalSuites as any).mockResolvedValue([suite])
    ;(api.get as any).mockImplementation((url: string) => {
      if (url.includes('/agents/')) {
        return Promise.resolve({ data: [
          { id: 'agent-1', name: 'Support Hero With A Long Name' },
          { id: 'agent-2', name: 'Brief Writer' },
        ] })
      }
      return Promise.resolve({ data: [] })
    })
    renderPage()
    fireEvent.click(await screen.findByText('Quality'))
    const pickers = await screen.findAllByLabelText('Agent for new run')
    expect(pickers).toHaveLength(1)
    const picker = pickers[0] as HTMLSelectElement
    // Linked agent preselected, and listed exactly once (no duplicate
    // empty-value "Agent: X (linked)" option above the list).
    expect(picker).toHaveValue('agent-1')
    const labels = Array.from(picker.options).map((o) => o.textContent)
    expect(labels.filter((t) => t?.includes('Support Hero'))).toEqual([
      'Support Hero With A Long Name (linked)',
    ])
    expect(labels).toContain('No agent (use default)')
    // Full-width row plus title, so long names are not clipped away.
    expect(picker).toHaveClass('sm:col-span-2')
    expect(picker).toHaveAttribute('title', 'Support Hero With A Long Name')
  })

})
