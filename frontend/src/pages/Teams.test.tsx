import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import Teams from './Teams'
import { useWorkspaceStore } from '@/stores/workspaceStore'
import { useAuthStore } from '@/stores/authStore'
import { useConfirmStore } from '@/stores/confirmStore'

vi.mock('@/services/api', () => ({
  default: { get: vi.fn(), post: vi.fn(), delete: vi.fn(), put: vi.fn(), patch: vi.fn() },
}))

vi.mock('@/services/graphql', () => ({
  fetchTeams: vi.fn(),
}))

import api from '@/services/api'
import { fetchTeams } from '@/services/graphql'

const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })

const teamList = [
  {
    id: 'team-1', name: 'Brief Team', description: 'research then write',
    supervisor_agent_id: 'agent-sup',
    members: [
      { agent_id: 'agent-res', agent_name: 'Researcher', role: 'researcher', tool_name: 'delegate_to_researcher' },
      { agent_id: 'agent-wri', agent_name: 'Writer', role: 'writer', tool_name: 'delegate_to_writer' },
    ],
    routing_mode: 'supervisor', max_handoffs: 10, max_retries_per_member: 1,
    created_at: '2026-12-05T00:00:00Z',
  },
]

const agentList = [
  { id: 'agent-sup', name: 'Coordinator' },
  { id: 'agent-res', name: 'Researcher' },
  { id: 'agent-wri', name: 'Writer' },
]

function renderTeams() {
  return render(
    <MemoryRouter>
      <QueryClientProvider client={queryClient}>
        <Teams />
      </QueryClientProvider>
    </MemoryRouter>,
  )
}

describe('Teams', () => {
  beforeEach(() => {
    useWorkspaceStore.setState({ selectedWorkspaceId: 'ws1' })
    useAuthStore.setState({ isAuthenticated: true, user: { id: 'u1', email: 'a@b.c', name: 'A' } as never })
    queryClient.clear()
    vi.clearAllMocks()
    ;(fetchTeams as any).mockResolvedValue(teamList)
    ;(api.get as any).mockImplementation((url: string) => {
      if (url === '/workspaces/ws1') return Promise.resolve({ data: { role: 'owner' } })
      if (url === '/workspaces/ws1/agents/') return Promise.resolve({ data: agentList })
      return Promise.resolve({ data: [] })
    })
  })

  it('lists teams with supervisor and members', async () => {
    renderTeams()
    expect(await screen.findByText('Brief Team')).toBeInTheDocument()
    expect(screen.getByText(/Supervisor: Coordinator/)).toBeInTheDocument()
    expect(screen.getByText(/Researcher \(researcher\)/)).toBeInTheDocument()
  })

  it('links the selected team to the Playground with ?type=team&teamId=', async () => {
    const user = userEvent.setup()
    renderTeams()

    await user.click(await screen.findByText('Brief Team'))

    const link = await screen.findByRole('link', { name: /open in playground/i })
    expect(link).toHaveAttribute('href', '/playground?type=team&teamId=team-1')
  })

  it('creates a team with supervisor, members and roles', async () => {
    const user = userEvent.setup()
    ;(api.post as any).mockResolvedValue({ data: { ...teamList[0], id: 'team-2', name: 'New Team' } })
    renderTeams()
    await user.click(await screen.findByText('New team'))
    await user.type(screen.getByPlaceholderText('Brief Team'), 'New Team')
    await user.selectOptions(screen.getByDisplayValue('Pick a supervisor agent'), 'agent-sup')
    const checkboxes = screen.getAllByRole('checkbox')
    await user.click(checkboxes[0])
    await user.click(checkboxes[1])
    const roleInputs = screen.getAllByPlaceholderText('role, e.g. researcher')
    await user.type(roleInputs[0], 'researcher')
    await user.type(roleInputs[1], 'writer')
    await user.click(screen.getByText('Create team'))
    await waitFor(() =>
      expect(api.post).toHaveBeenCalledWith('/workspaces/ws1/teams', {
        name: 'New Team',
        description: undefined,
        supervisor_agent_id: 'agent-sup',
        members: [
          { agent_id: 'agent-res', role: 'researcher' },
          { agent_id: 'agent-wri', role: 'writer' },
        ],
      }),
    )
  })

  it('shows a created team from the mutation response before the refetch lands (#455)', async () => {
    const user = userEvent.setup()
    // First load resolves; the post-create refetch never lands, so
    // the new team can only be on screen from the cache insert.
    ;(fetchTeams as any)
      .mockReset()
      .mockResolvedValueOnce(teamList)
      .mockImplementation(() => new Promise(() => {}))
    ;(api.post as any).mockResolvedValue({ data: { ...teamList[0], id: 'team-2', name: 'Cache Team' } })
    renderTeams()
    await user.click(await screen.findByText('New team'))
    await user.type(screen.getByPlaceholderText('Brief Team'), 'Cache Team')
    await user.selectOptions(screen.getByDisplayValue('Pick a supervisor agent'), 'agent-sup')
    await user.click(screen.getAllByRole('checkbox')[0])
    await user.click(screen.getByText('Create team'))
    expect(await screen.findByText('Cache Team')).toBeInTheDocument()
    expect(await screen.findByText('Run Cache Team')).toBeInTheDocument()
  })

  it('runs a team and shows the synthesis plus child runs', async () => {
    const user = userEvent.setup()
    ;(api.post as any).mockResolvedValue({
      data: {
        run_id: 'run-1', team_id: 'team-1', status: 'completed',
        output: 'Fusion brief: ITER first plasma is planned for the 2030s.',
        handoffs: 2, max_handoffs: 10,
        child_runs: [
          {
            run_id: 'run-res', agent_id: 'agent-res', agent_name: 'Researcher',
            role: 'researcher', status: 'completed', output: 'Fusion facts.',
            usage: { prompt_tokens: 10, completion_tokens: 5, total_tokens: 15, cost_usd: 0.0001 },
          },
          {
            run_id: 'run-wri', agent_id: 'agent-wri', agent_name: 'Writer',
            role: 'writer', status: 'completed', output: 'Draft done.',
            usage: { prompt_tokens: 10, completion_tokens: 5, total_tokens: 15, cost_usd: 0.0001 },
          },
        ],
        usage: { prompt_tokens: 30, completion_tokens: 15, total_tokens: 45, cost_usd: 0.0003 },
        total_usage: { prompt_tokens: 50, completion_tokens: 25, total_tokens: 75, cost_usd: 0.0005 },
      },
    })
    renderTeams()
    await user.click(await screen.findByText('Brief Team'))
    await user.type(
      screen.getByPlaceholderText(/What should the team do/),
      'Write a short brief on fusion energy.',
    )
    await user.click(screen.getByText('Run team'))
    expect(await screen.findByText(/Fusion brief: ITER/)).toBeInTheDocument()
    // Name and status sit in separate text nodes, so assert them apart.
    expect(screen.getByText('Researcher')).toBeInTheDocument()
    expect(screen.getByText('Writer')).toBeInTheDocument()
    expect(screen.getByText('Fusion facts.')).toBeInTheDocument()
    expect(screen.getByText('Draft done.')).toBeInTheDocument()
    await waitFor(() =>
      expect(api.post).toHaveBeenCalledWith('/workspaces/ws1/teams/team-1/runs', {
        input: 'Write a short brief on fusion energy.',
      }),
    )
  })

  it('guides to create an agent first when the workspace has none', async () => {
    ;(fetchTeams as any).mockResolvedValue([])
    ;(api.get as any).mockImplementation((url: string) => {
      if (url === '/workspaces/ws1') return Promise.resolve({ data: { role: 'owner' } })
      if (url === '/workspaces/ws1/agents/') return Promise.resolve({ data: [] })
      return Promise.resolve({ data: [] })
    })
    renderTeams()
    const links = await screen.findAllByRole('link', { name: /create an agent first/i })
    expect(links.length).toBeGreaterThanOrEqual(2)
    for (const link of links) expect(link).toHaveAttribute('href', '/agents')
    expect(screen.queryByText('New team')).not.toBeInTheDocument()
    expect(screen.getByText(/Create an agent first, then come back/)).toBeInTheDocument()
  })

  it('hides create and run from viewers', async () => {
    ;(fetchTeams as any).mockResolvedValue([])
    ;(api.get as any).mockImplementation((url: string) => {
      if (url === '/workspaces/ws1') return Promise.resolve({ data: { role: 'viewer' } })
      if (url === '/workspaces/ws1/agents/') return Promise.resolve({ data: agentList })
      return Promise.resolve({ data: [] })
    })
    renderTeams()
    expect(await screen.findByText(/Viewers can look/)).toBeInTheDocument()
    expect(screen.queryByText('New team')).not.toBeInTheDocument()
  })

  it('edits a team in the create modal prefilled and patches it', async () => {
    const user = userEvent.setup()
    ;(api.patch as any).mockResolvedValue({ data: { ...teamList[0], name: 'Renamed Team' } })
    renderTeams()
    await user.click(await screen.findByRole('button', { name: 'Edit' }))
    // Prefilled from the team: name, description, supervisor, members, roles.
    expect(screen.getByText('Edit team')).toBeInTheDocument()
    expect(screen.getByDisplayValue('Brief Team')).toBeInTheDocument()
    expect(screen.getByDisplayValue('research then write')).toBeInTheDocument()
    expect(screen.getByDisplayValue('Coordinator')).toBeInTheDocument()
    const checkboxes = screen.getAllByRole('checkbox')
    expect(checkboxes[0]).toBeChecked()
    expect(checkboxes[1]).toBeChecked()
    expect(screen.getByDisplayValue('researcher')).toBeInTheDocument()
    expect(screen.getByDisplayValue('writer')).toBeInTheDocument()
    await user.clear(screen.getByDisplayValue('Brief Team'))
    await user.type(screen.getByPlaceholderText('Brief Team'), 'Renamed Team')
    await user.click(screen.getByRole('button', { name: 'Save changes' }))
    await waitFor(() =>
      expect(api.patch).toHaveBeenCalledWith('/workspaces/ws1/teams/team-1', {
        name: 'Renamed Team',
        description: 'research then write',
        supervisor_agent_id: 'agent-sup',
        members: [
          { agent_id: 'agent-res', role: 'researcher' },
          { agent_id: 'agent-wri', role: 'writer' },
        ],
      }),
    )
    // Modal closes on success.
    await waitFor(() => expect(screen.queryByText('Edit team')).not.toBeInTheDocument())
  })

  it('deletes a team after confirm and clears the selection', async () => {
    const user = userEvent.setup()
    ;(api.delete as any).mockResolvedValue({ data: { deleted: true, team_id: 'team-1' } })
    renderTeams()
    await user.click(await screen.findByText('Brief Team'))
    expect(await screen.findByText('Run Brief Team')).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Delete' }))
    const options = useConfirmStore.getState().options
    expect(options?.title).toBe('Delete team?')
    expect(options?.confirmText).toBe('Delete Team')
    await options?.onConfirm()
    await waitFor(() =>
      expect(api.delete).toHaveBeenCalledWith('/workspaces/ws1/teams/team-1'),
    )
    // Selection cleared, so the run panel for the deleted team is gone.
    await waitFor(() => expect(screen.queryByText('Run Brief Team')).not.toBeInTheDocument())
  })

  it('hides edit and delete from viewers', async () => {
    ;(api.get as any).mockImplementation((url: string) => {
      if (url === '/workspaces/ws1') return Promise.resolve({ data: { role: 'viewer' } })
      if (url === '/workspaces/ws1/agents/') return Promise.resolve({ data: agentList })
      return Promise.resolve({ data: [] })
    })
    renderTeams()
    expect(await screen.findByText('Brief Team')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Edit' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Delete' })).not.toBeInTheDocument()
  })
})
