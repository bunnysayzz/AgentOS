import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import Workflows from './Workflows'
import ConfirmDialog from '@/components/ConfirmDialog'
import { useWorkspaceStore } from '@/stores/workspaceStore'
import { useAuthStore } from '@/stores/authStore'

vi.mock('@/services/api', () => ({
  default: { get: vi.fn(), post: vi.fn(), delete: vi.fn(), put: vi.fn() },
}))

vi.mock('@/services/graphql', () => ({
  fetchWorkflows: vi.fn(),
}))

import api from '@/services/api'
import { fetchWorkflows } from '@/services/graphql'

const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })

const workflowList = [
  {
    id: 'wf-1', name: 'Flow One', description: 'first flow',
    status: 'draft', trigger_type: 'manual', created_at: '2026-12-06T00:00:00Z',
  },
  {
    id: 'wf-2', name: 'Flow Two', description: '',
    status: 'active', trigger_type: 'schedule', created_at: '2026-12-06T00:00:00Z',
  },
]

function renderWorkflows() {
  return render(
    <MemoryRouter>
      <QueryClientProvider client={queryClient}>
        <ConfirmDialog />
        <Workflows />
      </QueryClientProvider>
    </MemoryRouter>,
  )
}

describe('Workflows', () => {
  beforeEach(() => {
    useWorkspaceStore.setState({ selectedWorkspaceId: 'ws1' })
    useAuthStore.setState({ isAuthenticated: true, user: { id: 'u1', email: 'a@b.c', name: 'A' } as never })
    queryClient.clear()
    vi.clearAllMocks()
    ;(fetchWorkflows as any).mockResolvedValue(workflowList)
    ;(api.get as any).mockImplementation((url: string) => {
      if (url === '/workspaces/ws1') return Promise.resolve({ data: { role: 'owner' } })
      return Promise.resolve({ data: [] })
    })
  })

  it('lists workflows', async () => {
    renderWorkflows()
    expect(await screen.findByText('Flow One', {}, { timeout: 10000 })).toBeInTheDocument()
    expect(screen.getByText('Flow Two')).toBeInTheDocument()
    expect(screen.getByText('2 workflows')).toBeInTheDocument()
  })

  it('deletes a workflow from the list after confirming', async () => {
    const user = userEvent.setup()
    ;(api.delete as any).mockResolvedValue({ data: null })
    renderWorkflows()
    await user.click(await screen.findByLabelText('Delete Flow One', {}, { timeout: 10000 }))
    expect(await screen.findByText('Delete workflow?')).toBeInTheDocument()
    await user.click(screen.getByText('Delete workflow'))
    await waitFor(() =>
      expect(api.delete).toHaveBeenCalledWith('/workspaces/ws1/workflows/wf-1'),
    )
  })

  it('hides the delete button from members: workflow delete needs Admin', async () => {
    ;(api.get as any).mockImplementation((url: string) => {
      if (url === '/workspaces/ws1') return Promise.resolve({ data: { role: 'member' } })
      return Promise.resolve({ data: [] })
    })
    renderWorkflows()
    expect(await screen.findByText('Flow One', {}, { timeout: 10000 })).toBeInTheDocument()
    expect(screen.queryByLabelText('Delete Flow One')).not.toBeInTheDocument()
  })
})
