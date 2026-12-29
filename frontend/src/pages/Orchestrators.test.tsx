import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, Route, Routes, useParams } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import Orchestrators from './Orchestrators'
import ConfirmDialog from '@/components/ConfirmDialog'
import { useWorkspaceStore } from '@/stores/workspaceStore'
import { useAuthStore } from '@/stores/authStore'

vi.mock('@/services/api', () => ({
  default: { get: vi.fn(), post: vi.fn(), delete: vi.fn(), put: vi.fn(), patch: vi.fn() },
}))

vi.mock('@/services/graphql', () => ({
  fetchOrchestrators: vi.fn(),
  fetchWorkflows: vi.fn(),
}))

import api from '@/services/api'
import { fetchOrchestrators, fetchWorkflows } from '@/services/graphql'

const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })

const orchestratorList = [
  {
    id: 'orch-1', name: 'Fusion Flow', description: 'research then write',
    supervisor_agent_id: null,
    members: [
      { agent_id: 'agent-res', agent_name: 'Researcher', role: 'researcher', tool_name: 'delegate_to_researcher', order: 0 },
      { agent_id: 'agent-wri', agent_name: 'Writer', role: 'writer', tool_name: 'delegate_to_writer', order: 1 },
    ],
    strategy: 'sequential', max_handoffs: 10, max_retries_per_member: 1,
    created_at: '2026-12-06T00:00:00Z',
  },
]

const agentList = [
  { id: 'agent-sup', name: 'Coordinator' },
  { id: 'agent-res', name: 'Researcher' },
  { id: 'agent-wri', name: 'Writer' },
]

function renderOrchestrators() {
  return render(
    <MemoryRouter>
      <QueryClientProvider client={queryClient}>
        <Orchestrators />
      </QueryClientProvider>
    </MemoryRouter>,
  )
}

// Routes wrapper for tests that navigate: the canvas button lands on
// the workflow detail route, and the ?selected= deep link needs a
// real location. The probe just shows which workflow id we landed on.
function WorkflowProbe() {
  const { id } = useParams()
  return <div>canvas for {id}</div>
}

function renderOrchestratorsWithRoutes(initialEntries: string[]) {
  return render(
    <MemoryRouter initialEntries={initialEntries}>
      <QueryClientProvider client={queryClient}>
        <Routes>
          <Route path="/orchestrators" element={<Orchestrators />} />
          <Route path="/workflows/:id" element={<WorkflowProbe />} />
        </Routes>
      </QueryClientProvider>
    </MemoryRouter>,
  )
}

describe('Orchestrators', () => {
  beforeEach(() => {
    useWorkspaceStore.setState({ selectedWorkspaceId: 'ws1' })
    useAuthStore.setState({ isAuthenticated: true, user: { id: 'u1', email: 'a@b.c', name: 'A' } as never })
    queryClient.clear()
    vi.clearAllMocks()
    ;(fetchOrchestrators as any).mockResolvedValue(orchestratorList)
    ;(fetchWorkflows as any).mockResolvedValue([])
    ;(api.get as any).mockImplementation((url: string) => {
      if (url === '/workspaces/ws1') return Promise.resolve({ data: { role: 'owner' } })
      if (url === '/workspaces/ws1/agents/') return Promise.resolve({ data: agentList })
      return Promise.resolve({ data: [] })
    })
  })

  it('lists orchestrators with strategy and members', async () => {
    renderOrchestrators()
    // Long find timeout: the first test in the file runs while the
    // jsdom environment is still warming up on a slow machine, and the
    // default 1s find timeout is too short there.
    expect(await screen.findByText('Fusion Flow', {}, { timeout: 10000 })).toBeInTheDocument()
    expect(screen.getByText(/sequential strategy/)).toBeInTheDocument()
    expect(screen.getByText(/Members: Researcher, Writer/)).toBeInTheDocument()
  })

  it('creates a sequential orchestrator without a supervisor', async () => {
    const user = userEvent.setup()
    ;(api.post as any).mockResolvedValue({ data: { ...orchestratorList[0], id: 'orch-2', name: 'New Flow' } })
    renderOrchestrators()
    await user.click(await screen.findByText('New orchestrator'))
    await user.type(screen.getByPlaceholderText('Fusion Pipeline'), 'New Flow')
    // Strategy hides behind Advanced; supervisor is the default.
    await user.click(screen.getByText('Advanced options'))
    await user.click(screen.getByRole('radio', { name: /Sequential/ }))
    // No supervisor is picked, so all three agents are listed as
    // members: [0] Coordinator, [1] Researcher, [2] Writer.
    const checkboxes = screen.getAllByRole('checkbox')
    await user.click(checkboxes[1])
    await user.click(checkboxes[2])
    await user.click(screen.getByText('Create orchestrator'))
    await waitFor(() =>
      expect(api.post).toHaveBeenCalledWith('/workspaces/ws1/orchestrators', {
        name: 'New Flow',
        description: undefined,
        strategy: 'sequential',
        supervisor_agent_id: undefined,
        // No per-member role field anymore: every member is a member.
        members: [
          { agent_id: 'agent-res', role: 'member' },
          { agent_id: 'agent-wri', role: 'member' },
        ],
      }),
    )
  })

  it('strategy picker changes the supervisor requirement', async () => {
    const user = userEvent.setup()
    renderOrchestrators()
    await user.click(await screen.findByText('New orchestrator'))
    await user.type(screen.getByPlaceholderText('Fusion Pipeline'), 'New Flow')
    // Strategy hides behind Advanced; supervisor is the default.
    await user.click(screen.getByText('Advanced options'))
    const checkboxes = screen.getAllByRole('checkbox')
    await user.click(checkboxes[0])
    // Supervisor strategy (the default) needs a supervisor agent.
    expect(screen.getByText('Create orchestrator')).toBeDisabled()
    // Sequential does not: the same form becomes submittable.
    await user.click(screen.getByRole('radio', { name: /Sequential/ }))
    expect(screen.getByText('Create orchestrator')).toBeEnabled()
    // Back to supervisor: disabled again without a supervisor picked.
    await user.click(screen.getByRole('radio', { name: /Supervisor/ }))
    expect(screen.getByText('Create orchestrator')).toBeDisabled()
  })

  it('member order is the order they were checked', async () => {
    const user = userEvent.setup()
    ;(api.post as any).mockResolvedValue({ data: { ...orchestratorList[0], id: 'orch-2', name: 'New Flow' } })
    renderOrchestrators()
    await user.click(await screen.findByText('New orchestrator'))
    await user.type(screen.getByPlaceholderText('Fusion Pipeline'), 'New Flow')
    await user.click(screen.getByText('Advanced options'))
    await user.click(screen.getByRole('radio', { name: /Sequential/ }))
    // No supervisor is picked, so all three agents are listed as
    // members: [0] Coordinator, [1] Researcher, [2] Writer. Check
    // Writer first: it runs first, no Up/Down controls needed.
    const checkboxes = screen.getAllByRole('checkbox')
    await user.click(checkboxes[2])
    await user.click(checkboxes[1])
    expect(screen.queryByLabelText(/Move /)).not.toBeInTheDocument()
    await user.click(screen.getByText('Create orchestrator'))
    await waitFor(() =>
      expect(api.post).toHaveBeenCalledWith('/workspaces/ws1/orchestrators', {
        name: 'New Flow',
        description: undefined,
        strategy: 'sequential',
        supervisor_agent_id: undefined,
        members: [
          { agent_id: 'agent-wri', role: 'member' },
          { agent_id: 'agent-res', role: 'member' },
        ],
      }),
    )
  })

  it('says plainly that members must be agents', async () => {
    renderOrchestrators()
    expect(await screen.findByText(/Members must be agents/, {}, { timeout: 10000 })).toBeInTheDocument()
    expect(screen.getByText(/cannot be a member of another orchestrator/)).toBeInTheDocument()
  })

  it('shows a schedules card for the selected orchestrator', async () => {
    const user = userEvent.setup()
    renderOrchestrators()
    await user.click(await screen.findByText('Fusion Flow', {}, { timeout: 10000 }))
    expect(await screen.findByText('Schedules')).toBeInTheDocument()
    expect(screen.getByText(/No schedules yet/)).toBeInTheDocument()
    expect(api.get).toHaveBeenCalledWith(
      '/workspaces/ws1/schedules',
      { params: { target_type: 'orchestrator', target_id: 'orch-1' } },
    )
  })

  it('runs an orchestrator and shows the result plus child runs', async () => {
    const user = userEvent.setup()
    ;(api.post as any).mockResolvedValue({
      data: {
        run_id: 'run-1', orchestrator_id: 'orch-1', strategy: 'sequential', status: 'completed',
        output: 'Draft: fusion energy is making steady progress.',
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
        usage: { prompt_tokens: 0, completion_tokens: 0, total_tokens: 0, cost_usd: 0 },
        total_usage: { prompt_tokens: 20, completion_tokens: 10, total_tokens: 30, cost_usd: 0.0002 },
      },
    })
    renderOrchestrators()
    await user.click(await screen.findByText('Fusion Flow'))
    await user.type(
      screen.getByPlaceholderText(/What should the orchestrator do/),
      'Research fusion energy, then write a brief.',
    )
    await user.click(screen.getByText('Run orchestrator'))
    expect(await screen.findByText(/Draft: fusion energy/)).toBeInTheDocument()
    expect(screen.getByText('Researcher')).toBeInTheDocument()
    expect(screen.getByText('Writer')).toBeInTheDocument()
    expect(screen.getByText('Fusion facts.')).toBeInTheDocument()
    expect(screen.getByText('Draft done.')).toBeInTheDocument()
    await waitFor(() =>
      expect(api.post).toHaveBeenCalledWith('/workspaces/ws1/orchestrators/orch-1/runs', {
        input: 'Research fusion energy, then write a brief.',
      }),
    )
  })

  it('selects the orchestrator from a ?selected= deep link (agent page membership)', async () => {
    renderOrchestratorsWithRoutes(['/orchestrators?selected=orch-1'])
    // No click: the Run panel for Fusion Flow is already open.
    expect(await screen.findByText('Run Fusion Flow', {}, { timeout: 10000 })).toBeInTheDocument()
    expect(screen.getByText('Schedules')).toBeInTheDocument()
  })

  it('Edit opens the orchestrator editor prefilled and saves with PATCH (#500)', async () => {
    const user = userEvent.setup()
    ;(api.patch as any).mockResolvedValue({
      data: { ...orchestratorList[0], name: 'Fusion Flow v2' },
    })
    ;(fetchOrchestrators as any)
      .mockResolvedValueOnce(orchestratorList)
      .mockResolvedValue([{ ...orchestratorList[0], name: 'Fusion Flow v2' }])
    renderOrchestratorsWithRoutes(['/orchestrators'])
    await user.click(await screen.findByText('Fusion Flow', {}, { timeout: 10000 }))
    await user.click(await screen.findByRole('button', { name: /^Edit$/ }))
    // Prefilled with the supervisor/member structure, not an empty canvas.
    expect(await screen.findByText('Edit orchestrator')).toBeInTheDocument()
    expect(screen.getByDisplayValue('Fusion Flow')).toBeInTheDocument()
    const nameInput = screen.getByDisplayValue('Fusion Flow')
    await user.clear(nameInput)
    await user.type(nameInput, 'Fusion Flow v2')
    await user.click(screen.getByRole('button', { name: 'Save changes' }))
    await waitFor(() =>
      expect(api.patch).toHaveBeenCalledWith('/workspaces/ws1/orchestrators/orch-1', {
        name: 'Fusion Flow v2',
        description: 'research then write',
        strategy: 'sequential',
        supervisor_agent_id: null,
        members: [
          { agent_id: 'agent-res', role: 'researcher' },
          { agent_id: 'agent-wri', role: 'writer' },
        ],
      }),
    )
    // No empty same-named workflow is created any more.
    expect(api.post).not.toHaveBeenCalledWith('/workspaces/ws1/workflows/', expect.anything())
    expect(await screen.findByText('Fusion Flow v2')).toBeInTheDocument()
  })

  it('shows deleted members by stored name and keeps the strategy', async () => {
    // Every member agent and the supervisor are gone, so the agents
    // list is empty: the card must still show the stored names, not
    // an empty Members line, and the strategy stays supervisor.
    ;(fetchOrchestrators as any).mockResolvedValue([
      {
        id: 'orch-1', name: 'Support Triage', description: 'old squad',
        supervisor_agent_id: 'agent-sup', supervisor_agent_name: 'Support Hero', supervisor_deleted: true,
        members: [
          { agent_id: 'agent-res', agent_name: 'Researcher', role: 'researcher', tool_name: 'delegate_to_researcher', order: 0, deleted: true },
          { agent_id: 'agent-wri', agent_name: 'Writer', role: 'writer', tool_name: 'delegate_to_writer', order: 1, deleted: true },
        ],
        strategy: 'supervisor', max_handoffs: 10, max_retries_per_member: 1,
        created_at: '2026-12-06T00:00:00Z',
      },
    ])
    ;(api.get as any).mockImplementation((url: string) => {
      if (url === '/workspaces/ws1') return Promise.resolve({ data: { role: 'owner' } })
      if (url === '/workspaces/ws1/agents/') return Promise.resolve({ data: [] })
      return Promise.resolve({ data: [] })
    })
    renderOrchestrators()
    expect(await screen.findByText('Support Triage', {}, { timeout: 10000 })).toBeInTheDocument()
    expect(screen.getByText(/supervisor strategy/)).toBeInTheDocument()
    expect(screen.getByText(/Members: Researcher \(deleted\), Writer \(deleted\)/)).toBeInTheDocument()
    expect(screen.getByText(/Supervisor: Support Hero \(deleted\)/)).toBeInTheDocument()
  })

  it('a newly created orchestrator shows its detail at once, no reload needed', async () => {
    const user = userEvent.setup()
    // The refetch after create returns the server list with the new
    // row in it, as the live server would; the point of the test is
    // the detail opens before that refetch lands, from the cache.
    ;(fetchOrchestrators as any).mockResolvedValue([
      ...orchestratorList,
      { ...orchestratorList[0], id: 'orch-2', name: 'New Flow' },
    ])
    ;(api.post as any).mockResolvedValue({ data: { ...orchestratorList[0], id: 'orch-2', name: 'New Flow' } })
    renderOrchestrators()
    await user.click(await screen.findByText('New orchestrator'))
    await user.type(screen.getByPlaceholderText('Fusion Pipeline'), 'New Flow')
    await user.click(screen.getByText('Advanced options'))
    await user.click(screen.getByRole('radio', { name: /Sequential/ }))
    const checkboxes = screen.getAllByRole('checkbox')
    await user.click(checkboxes[1])
    await user.click(checkboxes[2])
    await user.click(screen.getByText('Create orchestrator'))
    // The created row is in the cache before the refetch lands, so
    // the selected detail panel opens right away.
    expect(await screen.findByText('Run New Flow')).toBeInTheDocument()
  })

  it('deletes an orchestrator from the list after confirming', async () => {
    const user = userEvent.setup()
    ;(api.delete as any).mockResolvedValue({ data: { deleted: true } })
    render(
      <MemoryRouter>
        <QueryClientProvider client={queryClient}>
          <ConfirmDialog />
          <Orchestrators />
        </QueryClientProvider>
      </MemoryRouter>,
    )
    await user.click(await screen.findByLabelText('Delete Fusion Flow', {}, { timeout: 10000 }))
    expect(await screen.findByText('Delete orchestrator?')).toBeInTheDocument()
    await user.click(screen.getByText('Delete orchestrator'))
    await waitFor(() =>
      expect(api.delete).toHaveBeenCalledWith('/workspaces/ws1/orchestrators/orch-1'),
    )
  })
})
