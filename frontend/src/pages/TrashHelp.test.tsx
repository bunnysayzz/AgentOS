import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import Trash from './Trash'
import Help from './Help'
import ConfirmDialog from '@/components/ConfirmDialog'
import ToastContainer from '@/components/Toast'
import { useWorkspaceStore } from '@/stores/workspaceStore'
import { useAuthStore } from '@/stores/authStore'
import { useToastStore } from '@/stores/toastStore'
import { deletedWithUndo } from '@/utils/trash'

vi.mock('@/services/api', () => ({
  default: { get: vi.fn(), post: vi.fn(), delete: vi.fn(), put: vi.fn() },
}))

import api from '@/services/api'

const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })

function wrap(ui: React.ReactNode) {
  return render(
    <MemoryRouter>
      <QueryClientProvider client={queryClient}>
        <ConfirmDialog />
        <ToastContainer />
        {ui}
      </QueryClientProvider>
    </MemoryRouter>,
  )
}

describe('Trash page', () => {
  beforeEach(() => {
    useWorkspaceStore.setState({ selectedWorkspaceId: 'ws1' })
    useAuthStore.setState({
      isAuthenticated: true,
      user: { id: 'u1', email: 'a@b.c', name: 'A' } as never,
    })
    useToastStore.setState({ toasts: [] })
    queryClient.clear()
    vi.clearAllMocks()
    let trashItems = [
      {
        id: 'a1',
        type: 'agent',
        name: 'Old Agent',
        deleted_at: '2026-12-16T00:00:00Z',
        created_at: '2026-12-01T00:00:00Z',
      },
    ]
    ;(api.get as any).mockImplementation((url: string) => {
      if (url === '/workspaces/ws1') return Promise.resolve({ data: { role: 'owner' } })
      if (url === '/workspaces/ws1/trash')
        return Promise.resolve({
          data: {
            retention:
              'Items stay in trash until you restore them, permanently delete them, or delete the workspace or account. Nothing is auto-deleted.',
            items: trashItems,
          },
        })
      return Promise.resolve({ data: {} })
    })
    ;(api.post as any).mockImplementation(() => {
      trashItems = []
      return Promise.resolve({ data: { restored: true } })
    })
    ;(api.delete as any).mockImplementation(() => {
      trashItems = []
      return Promise.resolve({ data: { purged: true } })
    })
  })

  it('lists trashed items with the retention note and restores', async () => {
    const user = userEvent.setup()
    wrap(<Trash />)
    expect(await screen.findByText('Old Agent')).toBeInTheDocument()
    expect(screen.getByText(/Nothing is auto-deleted/)).toBeInTheDocument()
    await user.click(screen.getByLabelText('Restore Old Agent'))
    await waitFor(() =>
      expect(api.post).toHaveBeenCalledWith('/workspaces/ws1/trash/agent/a1/restore'),
    )
  })

  it('permanent delete needs the confirm dialog', async () => {
    const user = userEvent.setup()
    wrap(<Trash />)
    await user.click(await screen.findByLabelText('Permanently delete Old Agent'))
    expect(await screen.findByText('Permanently delete?')).toBeInTheDocument()
    expect(api.delete).not.toHaveBeenCalled()
    await user.click(screen.getByRole('button', { name: 'Delete forever' }))
    await waitFor(() =>
      expect(api.delete).toHaveBeenCalledWith('/workspaces/ws1/trash/agent/a1'),
    )
    // Row leaves at once (#499), not when the refetch lands.
    await waitFor(() => expect(screen.queryByText('Old Agent')).not.toBeInTheDocument())
  })

  it('disables restore and delete while a restore is in flight (#378)', async () => {
    const user = userEvent.setup()
    ;(api.post as any).mockReturnValue(new Promise(() => {}))
    wrap(<Trash />)
    const restore = await screen.findByLabelText('Restore Old Agent')
    expect(restore.parentElement?.className).toContain('flex-wrap')
    await user.click(restore)
    // Optimistic removal (#499): the row leaves while the restore is
    // still in flight instead of staying enabled.
    await waitFor(() => expect(screen.queryByText('Old Agent')).not.toBeInTheDocument())
  })

  it('undo toast restores through the trash endpoint', async () => {
    const user = userEvent.setup()
    const onRestored = vi.fn()
    wrap(<div />)
    deletedWithUndo({
      workspaceId: 'ws1',
      type: 'workflow',
      id: 'w1',
      title: 'Workflow moved to trash',
      message: 'Restore it from Trash any time.',
      onRestored,
    })
    await user.click(await screen.findByText('Undo'))
    await waitFor(() =>
      expect(api.post).toHaveBeenCalledWith('/workspaces/ws1/trash/workflow/w1/restore'),
    )
    await waitFor(() => expect(onRestored).toHaveBeenCalled())
  })
})

describe('Help page', () => {
  beforeEach(() => {
    useWorkspaceStore.setState({ selectedWorkspaceId: 'ws1' })
    useAuthStore.setState({
      isAuthenticated: true,
      user: { id: 'u1', email: 'a@b.c', name: 'A' } as never,
    })
    queryClient.clear()
    vi.clearAllMocks()
    ;(api.get as any).mockImplementation((url: string) => {
      if (url === '/') return Promise.resolve({ data: { version: '0.4.20' } })
      if (url === '/workspaces/ws1') return Promise.resolve({ data: { role: 'admin' } })
      return Promise.resolve({ data: {} })
    })
  })

  it('shows version, support routes and a bug report preview with context', async () => {
    const user = userEvent.setup()
    wrap(<Help />)
    expect(await screen.findByText('v0.4.20')).toBeInTheDocument()
    expect(screen.getByText(/no support email/i)).toBeInTheDocument()
    expect(screen.getByRole('link', { name: /github issues/i })).toHaveAttribute(
      'href',
      'https://github.com/bunnysayzz/AgentOS/issues',
    )
    await user.type(screen.getByLabelText('What happened?'), 'Canvas went blank')
    expect(screen.getAllByText(/Canvas went blank/).length).toBeGreaterThan(0)
    expect(screen.getByText(/Workspace role: admin/)).toBeInTheDocument()
    const issue = screen.getByRole('link', { name: /open github issue/i })
    expect(issue.getAttribute('href')).toContain(
      'https://github.com/bunnysayzz/AgentOS/issues/new?',
    )
    expect(decodeURIComponent(issue.getAttribute('href') ?? '')).toContain('v0.4.20')
  })
})
