import { describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import ActiveAgentsNotice from './ActiveAgentsNotice'
import api from '@/services/api'

vi.mock('@/services/api', () => ({
  default: { patch: vi.fn().mockResolvedValue({ data: {} }) },
}))

function renderNotice(agents: { id: string; name: string; status?: string }[]) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter>
        <ActiveAgentsNotice wsId="ws1" agents={agents} kind="team" />
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

describe('ActiveAgentsNotice (#489)', () => {
  it('explains the dead end and activates a draft inline', async () => {
    renderNotice([
      { id: 'a1', name: 'Reviewer', status: 'active' },
      { id: 'a2', name: 'Writer', status: 'draft' },
    ])
    expect(screen.getByTestId('active-agents-notice')).toHaveTextContent(
      'needs at least 2 active agents',
    )
    expect(screen.getByTestId('active-agents-notice')).toHaveTextContent('Writer (draft)')
    fireEvent.click(screen.getByTestId('activate-agent-a2'))
    await waitFor(() =>
      expect(api.patch).toHaveBeenCalledWith('/workspaces/ws1/agents/a2', {
        status: 'active',
      }),
    )
  })

  it('renders nothing once two agents are active', () => {
    renderNotice([
      { id: 'a1', name: 'Reviewer', status: 'active' },
      { id: 'a2', name: 'Writer', status: 'active' },
    ])
    expect(screen.queryByTestId('active-agents-notice')).not.toBeInTheDocument()
  })
})
