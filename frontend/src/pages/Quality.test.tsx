import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import Quality from './Quality'
import { useWorkspaceStore } from '@/stores/workspaceStore'
import { useAuthStore } from '@/stores/authStore'

vi.mock('@/services/api', () => ({
  default: { get: vi.fn(), post: vi.fn(), put: vi.fn(), patch: vi.fn(), delete: vi.fn() },
}))

import api from '@/services/api'

const queryClient = new QueryClient({
  defaultOptions: { queries: { retry: false } },
})

function renderPage() {
  return render(
    <MemoryRouter>
      <QueryClientProvider client={queryClient}>
        <Quality />
      </QueryClientProvider>
    </MemoryRouter>,
  )
}

const queueItem = {
  run_id: 'run-1',
  agent_name: 'Support',
  input: 'What is the refund window?',
  output: '30 days.',
  annotation: { status: 'pending', assignee_id: 'user-1', assignee_name: 'Test User' },
  online_eval: { score: 0.9, passed: true },
  prompt_label: 'production',
  prompt_version: 2,
}

describe('Quality Review Queue', () => {
  beforeEach(() => {
    useWorkspaceStore.setState({ selectedWorkspaceId: 'ws-1' })
    useAuthStore.setState({
      isAuthenticated: true,
      user: { id: 'user-1', email: 'test@example.com', username: 'testuser' } as any,
    })
    queryClient.clear()
    vi.clearAllMocks()
    ;(api.get as any).mockImplementation((url: string) => {
      if (url.endsWith('/quality/annotations')) {
        return Promise.resolve({ data: { items: [queueItem], pending_count: 1, unassigned_count: 0 } })
      }
      if (url.endsWith('/quality/online-eval')) {
        return Promise.resolve({
          data: {
            settings: { enabled: true, sample_percent: 10, daily_budget_usd: 1 },
            summary: { scored_count: 3, average_score: 0.9, spend_today_usd: 0.01, recent: [] },
          },
        })
      }
      if (url.endsWith('/quality/alert-rules')) {
        return Promise.resolve({
          data: [{
            id: 'rule-1', name: 'Daily cost', metric: 'cost_per_day', threshold: 5,
            window_hours: 24, channel: 'slack', enabled: true,
          }],
        })
      }
      if (url.endsWith('/members')) {
        return Promise.resolve({ data: [{ user_id: 'user-1', username: 'testuser', role: 'owner' }] })
      }
      if (url === '/workspaces/ws-1') return Promise.resolve({ data: { role: 'owner' } })
      return Promise.resolve({ data: [] })
    })
    ;(api.post as any).mockResolvedValue({ data: {} })
  })

  it('shows pending count, annotation controls, online eval and alert rules', async () => {
    renderPage()
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Review Queue')
    await waitFor(() => expect(screen.getByTestId('pending-count')).toHaveTextContent('1 awaiting review (1 assigned, 0 unassigned)'))
    expect(await screen.findByText('What is the refund window?')).toBeInTheDocument()
    expect(screen.getByText(/Prompt production v2/)).toBeInTheDocument()
    expect(screen.getByText(/Judge 0.90/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /good/i })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /bad/i })).toBeInTheDocument()
    expect(await screen.findByText('Daily cost')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /send test alert/i })).toBeInTheDocument()
  })

  it('annotates with verdict and note', async () => {
    renderPage()
    const note = await screen.findByLabelText('Annotation note')
    fireEvent.change(note, { target: { value: 'Wrong window' } })
    fireEvent.click(screen.getByRole('button', { name: /bad/i }))
    await waitFor(() => {
      expect(api.post).toHaveBeenCalledWith(
        '/workspaces/ws-1/quality/runs/run-1/annotate',
        { verdict: 'down', note: 'Wrong window' },
      )
    })
  })

  it('count agrees with rows when runs are unassigned, not 0 pending above them (#532)', async () => {
    ;(api.get as any).mockImplementation((url: string) => {
      if (url.endsWith('/quality/annotations')) {
        return Promise.resolve({ data: {
          items: [{ ...queueItem, annotation: null }],
          pending_count: 0, unassigned_count: 51,
        } })
      }
      if (url.endsWith('/members')) return Promise.resolve({ data: [{ user_id: 'user-1', username: 'testuser', role: 'owner' }] })
      if (url === '/workspaces/ws-1') return Promise.resolve({ data: { role: 'owner' } })
      return Promise.resolve({ data: [] })
    })
    renderPage()
    await waitFor(() => expect(screen.getByTestId('pending-count'))
      .toHaveTextContent('51 awaiting review (0 assigned, 51 unassigned)'))
  })

  it('disable flips the rule to Off at once with feedback, delete removes the row at once (#532, #537)', async () => {
    ;(api.patch as any).mockImplementation(() => new Promise(() => {}))
    ;(api.delete as any).mockImplementation(() => new Promise(() => {}))
    renderPage()
    expect(await screen.findByText('Daily cost')).toBeInTheDocument()
    expect(screen.getByText('On')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Disable' }))
    await waitFor(() => expect(screen.getByText('Off')).toBeInTheDocument())
    expect(screen.getByRole('button', { name: 'Enable' })).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /delete daily cost/i }))
    await waitFor(() => expect(screen.queryByText('Daily cost')).not.toBeInTheDocument())
  })

  it('guests see the sign-in reason, not write forms', async () => {
    useAuthStore.setState({ isAuthenticated: false, user: null })
    renderPage()
    expect(await screen.findByText(/Sign in to review runs/)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /good/i })).not.toBeInTheDocument()
  })
})
