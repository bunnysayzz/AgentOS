import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import Approvals from './Approvals'
import { useAuthStore } from '@/stores/authStore'
import { useWorkspaceStore } from '@/stores/workspaceStore'
import { useToastStore } from '@/stores/toastStore'

vi.mock('@/services/api', () => ({
  default: { get: vi.fn(), post: vi.fn(), put: vi.fn(), delete: vi.fn() },
}))

import api from '@/services/api'

const INBOX = {
  items: [
    {
      kind: 'connector', id: 'ca1', connector_id: 'slack',
      action_name: 'post_message', params: { channel: '#ops' },
      created_at: '2026-12-25T00:00:00Z', expires_at: '2026-12-26T00:00:00Z',
    },
    {
      kind: 'run', id: 'run1', run_kind: 'agent', target_id: 'agent1',
      agent_name: 'Support Hero', approval_id: 'appr1', tool: 'send_email',
      args: { to: 'a@example.com' }, reason: 'write tool',
      created_at: '2026-12-25T00:00:00Z',
    },
    {
      kind: 'workflow', id: 'exec1', workflow_id: 'wf1',
      workflow_name: 'Ticket triage', tool: 'slack_notify',
      args: { channel: '#support' },
      created_at: '2026-12-25T00:00:00Z',
    },
  ],
  counts: { connector: 1, run: 1, workflow: 1, total: 3 },
  total: 3,
}

function renderApprovals() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  })
  return render(
    <MemoryRouter>
      <QueryClientProvider client={queryClient}>
        <Approvals />
      </QueryClientProvider>
    </MemoryRouter>,
  )
}

describe('Approvals inbox', () => {
  beforeEach(() => {
    useWorkspaceStore.setState({ selectedWorkspaceId: 'ws1' })
    useAuthStore.setState({
      isAuthenticated: true,
      user: { id: 'u1', email: 'a@b.c', name: 'A', isSuperuser: true } as never,
    })
    useToastStore.setState({ toasts: [] })
    vi.clearAllMocks()
    ;(api.get as any).mockImplementation((url: string) => {
      if (url.endsWith('/approvals')) return Promise.resolve({ data: INBOX })
      if (url === '/workspaces/ws1') return Promise.resolve({ data: { role: 'owner' } })
      return Promise.resolve({ data: [] })
    })
    ;(api.post as any).mockResolvedValue({ data: { status: 'completed' } })
  })

  it('lists connector, run and workflow approvals together', async () => {
    renderApprovals()
    expect(await screen.findByText('slack · post_message')).toBeInTheDocument()
    expect(screen.getByText('Support Hero · send_email')).toBeInTheDocument()
    expect(screen.getByText('Ticket triage · slack_notify')).toBeInTheDocument()
    expect(api.get).toHaveBeenCalledWith('/workspaces/ws1/approvals')
  })

  it('decides through the existing endpoints for each kind', async () => {
    const user = userEvent.setup()
    renderApprovals()
    await screen.findByText('slack · post_message')

    await user.click(screen.getByTestId('approve-ca1'))
    await waitFor(() =>
      expect(api.post).toHaveBeenCalledWith(
        '/workspaces/ws1/connectors/approvals/ca1/approve',
      ),
    )

    await user.click(screen.getByTestId('reject-run1'))
    await waitFor(() =>
      expect(api.post).toHaveBeenCalledWith(
        '/workspaces/ws1/agents/agent1/runs/run1/continue',
        { decision: 'reject', approval_id: 'appr1' },
      ),
    )

    await user.click(screen.getByTestId('approve-exec1'))
    await waitFor(() =>
      expect(api.post).toHaveBeenCalledWith(
        '/workspaces/ws1/workflows/wf1/executions/exec1/approve',
        { decision: 'approve' },
      ),
    )
  })

  it('empty state teaches where approvals come from', async () => {
    ;(api.get as any).mockImplementation((url: string) => {
      if (url.endsWith('/approvals')) {
        return Promise.resolve({
          data: { items: [], counts: { connector: 0, run: 0, workflow: 0, total: 0 }, total: 0 },
        })
      }
      if (url === '/workspaces/ws1') return Promise.resolve({ data: { role: 'owner' } })
      return Promise.resolve({ data: [] })
    })
    renderApprovals()
    expect(await screen.findByText('Nothing waiting for approval')).toBeInTheDocument()
    expect(screen.getByText(/connector writes requested over the API/)).toBeInTheDocument()
    expect(screen.getByText(/agent runs parked at an approval gate/)).toBeInTheDocument()
    expect(screen.getByText(/workflow executions waiting at an approval node/)).toBeInTheDocument()
  })

  it('guest is refused with a sign-in path and no inbox fetch', async () => {
    useAuthStore.setState({ isAuthenticated: false, user: null })
    renderApprovals()
    expect(await screen.findByText('Sign in to see approvals')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Sign in' })).toHaveAttribute(
      'href',
      '/login?next=/approvals&reason=Approvals+need+an+account',
    )
    const urls = (api.get as any).mock.calls.map((call: unknown[]) => call[0])
    expect(urls).not.toContain('/workspaces/ws1/approvals')
  })
})
